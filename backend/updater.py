"""
版本检查与更新模块
通过 GitHub Releases API 检查新版本，支持下载更新包与一键自动覆盖安装重启。
"""

import os
import platform
import re
import secrets
import shlex
import shutil
import subprocess
import sys
import threading
import time
import zipfile
from pathlib import Path, PurePosixPath
from urllib.parse import unquote, urlparse

from flask import Blueprint, jsonify, request
import requests

from backend.config import APP_VERSION, app_dir, get_proxies_dict
from backend.runtime import is_frozen

updater_bp = Blueprint("updater", __name__)

GITHUB_REPO = "x554960766/wechat-mp-tools"
GITHUB_API_URL = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"

# 更新状态（进程内单例）
_download_state = {
    "status": "idle",      # idle / downloading / done / extracting / installing / restarting / error
    "progress": 0,         # 0-100
    "total_size": 0,
    "downloaded": 0,
    "save_path": "",
    "error": "",
    "message": "",
}
_download_lock = threading.Lock()
_ACTIVE_TASK_STATUSES = frozenset({"downloading", "extracting", "installing", "restarting"})


def _compare_versions(current: str, latest: str) -> bool:
    """返回 True 如果 latest 比 current 更新"""
    try:
        cur_parts = [int(x) for x in current.strip().lstrip("v").split(".")]
        lat_parts = [int(x) for x in latest.strip().lstrip("v").split(".")]
        max_len = max(len(cur_parts), len(lat_parts))
        cur_parts += [0] * (max_len - len(cur_parts))
        lat_parts += [0] * (max_len - len(lat_parts))
        return lat_parts > cur_parts
    except (ValueError, AttributeError):
        return False


def _get_platform_keyword() -> str:
    """根据当前平台返回对应的 asset 文件名关键词"""
    if sys.platform == "darwin":
        return "macOS"
    if sys.platform == "win32":
        return "Windows"
    return "Linux"


def _get_arch_keyword() -> str:
    """macOS 下返回发布包对应的架构关键词（ARM64 / x86-64）"""
    if sys.platform != "darwin":
        return ""
    machine = (platform.machine() or "").strip().lower()
    if machine in ("arm64", "aarch64"):
        return "ARM64"
    if machine in ("x86_64", "amd64"):
        return "x86-64"
    return ""


def _get_variant_keyword() -> str:
    """根据是否内置浏览器返回 Full / Lite"""
    from backend.runtime import bundled_browsers_available
    return "Full" if bundled_browsers_available() else "Lite"


def _select_release_asset(
    assets: list[dict],
    platform_kw: str,
    variant_kw: str,
    arch_kw: str = "",
) -> tuple[str, int, str]:
    """按平台、架构、Full/Lite 精确匹配发布包（macOS 严禁跨架构错配）。"""
    tiers: list[tuple[str, ...]] = []
    if platform_kw == "macOS" and arch_kw:
        tiers.append((platform_kw, arch_kw, variant_kw))
        tiers.append((platform_kw, arch_kw))
    else:
        tiers.append((platform_kw, variant_kw))
        tiers.append((platform_kw,))

    for required in tiers:
        for asset in assets or []:
            name = str(asset.get("name") or "")
            if all(kw in name for kw in required):
                url = str(asset.get("browser_download_url") or "")
                size = int(asset.get("size") or 0)
                if url:
                    return url, size, name
    return "", 0, ""


def _updates_dir() -> Path:
    """更新包下载与临时解压目录"""
    d = app_dir() / "updates"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _is_dir_writable(directory: Path) -> bool:
    """通过创建并删除探针文件检测目录实际可写性（兼容只读 DMG / NTFS ACL）。"""
    try:
        if not directory.is_dir():
            return False
        probe = directory / f".wmp_write_probe_{os.getpid()}_{secrets.token_hex(4)}.tmp"
        with open(probe, "w", encoding="utf-8") as fh:
            fh.write("1")
        probe.unlink(missing_ok=True)
        return True
    except OSError:
        return False


def _detect_install_target() -> dict:
    """检测当前运行环境是否支持一键自动覆盖安装。"""
    if os.path.exists("/.dockerenv"):
        return {
            "can_auto_install": False,
            "install_mode": "docker",
            "install_target": "",
            "executable_path": "",
            "reason": "Docker 容器部署请通过重建或拉取最新镜像完成更新",
        }
    if not is_frozen():
        return {
            "can_auto_install": False,
            "install_mode": "source",
            "install_target": "",
            "executable_path": "",
            "reason": "当前为源码运行模式，请通过 git pull 更新源码或使用打包版客户端",
        }

    exe_path = Path(sys.executable).resolve()
    if sys.platform == "darwin":
        target_app = next(
            (p for p in (exe_path, *exe_path.parents) if p.name.endswith(".app")),
            None,
        )
        if target_app is None:
            return {
                "can_auto_install": False,
                "install_mode": "unsupported",
                "install_target": "",
                "executable_path": str(exe_path),
                "reason": "未检测到 .app 应用包结构，暂不支持自动覆盖安装",
            }
        if "/AppTranslocation/" in str(target_app):
            return {
                "can_auto_install": False,
                "install_mode": "macos_app",
                "install_target": str(target_app),
                "executable_path": str(exe_path),
                "reason": "当前应用运行在 macOS 安全隔离路径中，请先将其拖入「应用程序 (/Applications)」目录后再使用一键更新",
            }
        if not _is_dir_writable(target_app.parent) or not _is_dir_writable(target_app):
            return {
                "can_auto_install": False,
                "install_mode": "macos_app",
                "install_target": str(target_app),
                "executable_path": str(exe_path),
                "reason": "当前应用所在目录不可写（如正在只读 DMG 中运行或缺少权限），请拖入「应用程序」目录后再试",
            }
        return {
            "can_auto_install": True,
            "install_mode": "macos_app",
            "install_target": str(target_app),
            "executable_path": str(exe_path),
            "reason": "",
        }

    if sys.platform == "win32":
        target_dir = exe_path.parent
        if not _is_dir_writable(target_dir):
            return {
                "can_auto_install": False,
                "install_mode": "windows_dir",
                "install_target": str(target_dir),
                "executable_path": str(exe_path),
                "reason": "当前安装目录缺少写入权限（例如位于 Program Files），请以管理员身份运行或手动覆盖安装",
            }
        return {
            "can_auto_install": True,
            "install_mode": "windows_dir",
            "install_target": str(target_dir),
            "executable_path": str(exe_path),
            "reason": "",
        }

    return {
        "can_auto_install": False,
        "install_mode": "unsupported",
        "install_target": "",
        "executable_path": str(exe_path),
        "reason": "当前平台暂不支持一键自动覆盖安装，请手动下载更新包",
    }


def _validate_download_url(url: str) -> str | None:
    """校验更新包下载地址必须来自本仓库官方 GitHub Releases。"""
    try:
        parsed = urlparse(url.strip())
    except Exception:
        return "无效的下载地址"
    if parsed.scheme != "https" or parsed.netloc.lower() != "github.com":
        return "仅允许从官方 GitHub Releases 下载更新包"
    expected_prefix = f"/{GITHUB_REPO}/releases/download/"
    if not parsed.path.startswith(expected_prefix):
        return "仅允许从当前项目的官方 Releases 下载更新包"
    return None


def _safe_archive_name(url: str) -> str:
    raw_name = Path(unquote(urlparse(url).path)).name
    if (
        not raw_name
        or raw_name in (".", "..")
        or "/" in raw_name
        or "\\" in raw_name
        or not raw_name.lower().endswith(".zip")
    ):
        raise ValueError("更新包文件名无效（必须为 .zip 压缩包）")
    return raw_name


def _cleanup_stale_stages(updates_dir: Path) -> None:
    for item in updates_dir.glob("stage_*"):
        if item.is_dir():
            shutil.rmtree(item, ignore_errors=True)


def _validate_zip_safe(zip_path: Path) -> None:
    """校验 ZIP 完整性并阻断 Zip Slip 路径穿越条目。"""
    if not zip_path.is_file() or not zipfile.is_zipfile(zip_path):
        raise RuntimeError("更新包不是有效的 ZIP 文件")
    with zipfile.ZipFile(zip_path, "r") as zf:
        infos = zf.infolist()
        if not infos:
            raise RuntimeError("更新包内容为空")
        for info in infos:
            norm = info.filename.replace("\\", "/")
            if norm.startswith("/") or re.match(r"^[A-Za-z]:", norm):
                raise RuntimeError(f"更新包包含非法绝对路径条目: {info.filename}")
            parts = PurePosixPath(norm).parts
            if ".." in parts:
                raise RuntimeError(f"更新包包含非法路径穿越条目: {info.filename}")


def _extract_update_archive(zip_path: Path, stage_dir: Path, install_mode: str) -> None:
    """安全解压更新包到独立暂存目录（macOS 保留 .app 符号链接与权限）。"""
    _validate_zip_safe(zip_path)
    stage_dir.mkdir(parents=True, exist_ok=True)
    if install_mode == "macos_app":
        res = subprocess.run(
            ["ditto", "-x", "-k", str(zip_path), str(stage_dir)],
            capture_output=True,
            text=True,
            timeout=300,
        )
        if res.returncode != 0:
            raise RuntimeError(res.stderr.strip() or "解压 macOS 更新包失败")
        return

    stage_root = stage_dir.resolve()
    with zipfile.ZipFile(zip_path, "r") as zf:
        for info in zf.infolist():
            dest = (stage_root / info.filename).resolve()
            if dest != stage_root and not dest.is_relative_to(stage_root):
                raise RuntimeError(f"检测到非法解压目标路径: {info.filename}")
            zf.extract(info, stage_root)


def _locate_macos_app(stage_dir: Path, preferred_name: str) -> Path:
    """在暂存目录中定位完整的 .app 包并清理 quarantine 标记。"""
    candidates = [
        p for p in stage_dir.iterdir()
        if p.is_dir() and p.name != "__MACOSX" and p.name.endswith(".app")
    ]
    if not candidates:
        for sub in stage_dir.iterdir():
            if sub.is_dir() and sub.name != "__MACOSX":
                candidates.extend(
                    p for p in sub.iterdir()
                    if p.is_dir() and p.name.endswith(".app")
                )
    if not candidates:
        raise RuntimeError("更新包中未找到 .app 应用包")

    chosen = next((c for c in candidates if c.name == preferred_name), candidates[0])
    info_plist = chosen / "Contents" / "Info.plist"
    macos_dir = chosen / "Contents" / "MacOS"
    if not info_plist.is_file() or not macos_dir.is_dir() or not any(macos_dir.iterdir()):
        raise RuntimeError("解压后的 .app 结构不完整，已中止覆盖安装")

    if sys.platform == "darwin":
        subprocess.run(
            ["xattr", "-dr", "com.apple.quarantine", str(chosen)],
            capture_output=True,
            text=True,
            check=False,
        )
    return chosen


def _locate_windows_payload(stage_dir: Path, exe_name: str) -> Path:
    """在暂存目录中定位 Windows 安装目录负载（含主可执行文件）。"""
    if (stage_dir / exe_name).is_file() and (stage_dir / exe_name).stat().st_size > 0:
        return stage_dir

    subdirs = [p for p in sorted(stage_dir.iterdir()) if p.is_dir() and p.name != "__MACOSX"]
    for sub in subdirs:
        exe = sub / exe_name
        if exe.is_file() and exe.stat().st_size > 0:
            return sub

    root_exes = [p for p in stage_dir.glob("*.exe") if p.is_file() and p.stat().st_size > 0]
    if len(root_exes) == 1:
        return stage_dir
    if len(subdirs) == 1:
        sub_exes = [p for p in subdirs[0].glob("*.exe") if p.is_file() and p.stat().st_size > 0]
        if len(sub_exes) == 1:
            return subdirs[0]
    raise RuntimeError("更新包中未找到有效的 Windows 可执行程序")


def _write_macos_apply_script(
    script_path: Path,
    *,
    old_pid: int,
    target_app: Path,
    staged_app: Path,
    stage_dir: Path,
    zip_path: Path,
    log_path: Path,
) -> None:
    """生成脱离主进程执行的 macOS .app 原子替换、回滚与重启脚本。"""
    content = f"""#!/bin/bash
set -u
OLD_PID={int(old_pid)}
TARGET_APP={shlex.quote(str(target_app))}
STAGED_APP={shlex.quote(str(staged_app))}
STAGE_DIR={shlex.quote(str(stage_dir))}
ZIP_PATH={shlex.quote(str(zip_path))}
LOG_PATH={shlex.quote(str(log_path))}

exec >> "$LOG_PATH" 2>&1
echo "[$(date '+%Y-%m-%d %H:%M:%S')] 开始 macOS 覆盖更新: old_pid=$OLD_PID target=$TARGET_APP"

if [ ! -d "$STAGED_APP/Contents/MacOS" ] || [ ! -f "$STAGED_APP/Contents/Info.plist" ]; then
    echo "新版本 .app 缺失或不完整，取消覆盖: $STAGED_APP"
    exit 1
fi

for i in $(seq 1 60); do
    if ! kill -0 "$OLD_PID" 2>/dev/null; then
        break
    fi
    if [ "$i" -eq 50 ]; then
        kill "$OLD_PID" 2>/dev/null || true
    fi
    sleep 0.5
done

sleep 0.5

TARGET_PARENT="$(dirname "$TARGET_APP")"
APP_NAME="$(basename "$TARGET_APP")"
BACKUP_APP="$TARGET_PARENT/.${{APP_NAME}}.update_backup.$OLD_PID"

if [ ! -e "$TARGET_APP" ]; then
    echo "目标应用不存在，中止更新: $TARGET_APP"
    exit 1
fi

rm -rf "$BACKUP_APP"
if ! mv "$TARGET_APP" "$BACKUP_APP"; then
    echo "无法备份旧版本应用，中止更新"
    exit 1
fi

install_ok=0
if mv "$STAGED_APP" "$TARGET_APP" 2>/dev/null; then
    install_ok=1
else
    rm -rf "$TARGET_APP"
    if ditto "$STAGED_APP" "$TARGET_APP"; then
        install_ok=1
    fi
fi

if [ "$install_ok" -ne 1 ] || [ ! -d "$TARGET_APP/Contents/MacOS" ] || [ ! -f "$TARGET_APP/Contents/Info.plist" ]; then
    echo "覆盖安装失败，正在自动回滚旧版本..."
    rm -rf "$TARGET_APP"
    mv "$BACKUP_APP" "$TARGET_APP" || true
    if [ "${{WMP_UPDATER_SKIP_LAUNCH:-0}}" != "1" ]; then
        open "$TARGET_APP" >/dev/null 2>&1 || true
    fi
    exit 1
fi

xattr -dr com.apple.quarantine "$TARGET_APP" >/dev/null 2>&1 || true
rm -rf "$BACKUP_APP" "$STAGE_DIR" "$ZIP_PATH"
echo "[$(date '+%Y-%m-%d %H:%M:%S')] 更新成功"

if [ "${{WMP_UPDATER_SKIP_LAUNCH:-0}}" != "1" ]; then
    open -n "$TARGET_APP" >/dev/null 2>&1 || open "$TARGET_APP" >/dev/null 2>&1 || true
fi

rm -f "$0"
"""
    script_path.write_text(content, encoding="utf-8")
    os.chmod(script_path, 0o700)


def _ps_quote(value: Path | str) -> str:
    return "'" + str(value).replace("'", "''") + "'"


def _write_windows_apply_script(
    script_path: Path,
    *,
    old_pid: int,
    target_dir: Path,
    target_exe: Path,
    staged_dir: Path,
    stage_dir: Path,
    zip_path: Path,
    log_path: Path,
) -> None:
    """生成脱离主进程执行的 Windows 目录替换（保护用户数据）、回滚与重启脚本。"""
    content = f"""$ErrorActionPreference = 'Stop'
$OldPid = {int(old_pid)}
$TargetDir = {_ps_quote(target_dir)}
$TargetExe = {_ps_quote(target_exe)}
$StagedDir = {_ps_quote(staged_dir)}
$StageDir = {_ps_quote(stage_dir)}
$ZipPath = {_ps_quote(zip_path)}
$LogPath = {_ps_quote(log_path)}
$ScriptPath = $MyInvocation.MyCommand.Path
$ProtectedNames = @('data', 'ffmpeg', 'updates')

function Write-UpdateLog([string]$Message) {{
    $ts = Get-Date -Format 'yyyy-MM-dd HH:mm:ss'
    Add-Content -LiteralPath $LogPath -Value "[$ts] $Message" -Encoding UTF8 -ErrorAction SilentlyContinue
}}

function Invoke-MoveWithRetry([string]$SourcePath, [string]$DestPath) {{
    $sameRoot = ([System.IO.Path]::GetPathRoot($SourcePath) -eq [System.IO.Path]::GetPathRoot($DestPath))
    for ($attempt = 1; $attempt -le 20; $attempt++) {{
        try {{
            if ($sameRoot) {{
                Move-Item -LiteralPath $SourcePath -Destination $DestPath -Force
            }} else {{
                Copy-Item -LiteralPath $SourcePath -Destination $DestPath -Recurse -Force
            }}
            return
        }} catch {{
            if ($attempt -eq 20) {{
                throw
            }}
            Start-Sleep -Milliseconds 500
        }}
    }}
}}

Write-UpdateLog "开始 Windows 覆盖更新: old_pid=$OldPid target=$TargetDir"

for ($i = 0; $i -lt 60; $i++) {{
    $proc = Get-Process -Id $OldPid -ErrorAction SilentlyContinue
    if (-not $proc) {{ break }}
    if ($i -eq 50) {{
        Stop-Process -Id $OldPid -Force -ErrorAction SilentlyContinue
    }}
    Start-Sleep -Milliseconds 500
}}
Start-Sleep -Milliseconds 1000

$BackupDir = Join-Path $TargetDir ".update_backup_$OldPid"
if (Test-Path -LiteralPath $BackupDir) {{
    Remove-Item -LiteralPath $BackupDir -Recurse -Force -ErrorAction SilentlyContinue
}}
New-Item -ItemType Directory -Path $BackupDir -Force | Out-Null

$MovedBackups = @()
$InstalledItems = @()

try {{
    if (-not (Test-Path -LiteralPath $StagedDir)) {{
        throw "暂存更新目录不存在: $StagedDir"
    }}
    $items = Get-ChildItem -LiteralPath $StagedDir -Force
    foreach ($item in $items) {{
        $lowerName = $item.Name.ToLowerInvariant()
        if ($ProtectedNames -contains $lowerName) {{
            continue
        }}
        $destPath = Join-Path $TargetDir $item.Name
        if (Test-Path -LiteralPath $destPath) {{
            $backupPath = Join-Path $BackupDir $item.Name
            Invoke-MoveWithRetry -SourcePath $destPath -DestPath $backupPath
            $MovedBackups += [PSCustomObject]@{{ Target = $destPath; Backup = $backupPath }}
        }}
        Invoke-MoveWithRetry -SourcePath $item.FullName -DestPath $destPath
        $InstalledItems += $destPath
    }}
    if (-not (Test-Path -LiteralPath $TargetExe)) {{
        throw "覆盖后未找到主程序: $TargetExe"
    }}
}} catch {{
    Write-UpdateLog "覆盖失败，正在回滚: $($_.Exception.Message)"
    foreach ($placed in $InstalledItems) {{
        if (Test-Path -LiteralPath $placed) {{
            Remove-Item -LiteralPath $placed -Recurse -Force -ErrorAction SilentlyContinue
        }}
    }}
    foreach ($entry in $MovedBackups) {{
        if (Test-Path -LiteralPath $entry.Backup) {{
            Move-Item -LiteralPath $entry.Backup -Destination $entry.Target -Force -ErrorAction SilentlyContinue
        }}
    }}
    Remove-Item -LiteralPath $BackupDir -Recurse -Force -ErrorAction SilentlyContinue
    if ($env:WMP_UPDATER_SKIP_LAUNCH -ne '1' -and (Test-Path -LiteralPath $TargetExe)) {{
        Start-Process -FilePath $TargetExe -WorkingDirectory $TargetDir
    }}
    exit 1
}}

Remove-Item -LiteralPath $BackupDir -Recurse -Force -ErrorAction SilentlyContinue
Remove-Item -LiteralPath $StageDir -Recurse -Force -ErrorAction SilentlyContinue
Remove-Item -LiteralPath $ZipPath -Force -ErrorAction SilentlyContinue
Write-UpdateLog "更新成功"

if ($env:WMP_UPDATER_SKIP_LAUNCH -ne '1') {{
    Start-Process -FilePath $TargetExe -WorkingDirectory $TargetDir
}}

if ($ScriptPath -and (Test-Path -LiteralPath $ScriptPath)) {{
    Remove-Item -LiteralPath $ScriptPath -Force -ErrorAction SilentlyContinue
}}
"""
    script_path.write_text(content, encoding="utf-8-sig")


def _spawn_apply_script(script_path: Path, install_mode: str, log_path: Path) -> None:
    """以脱离主进程的会话拉起覆盖安装脚本。"""
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with open(log_path, "a", encoding="utf-8") as log_fh:
        if install_mode == "macos_app":
            subprocess.Popen(
                ["/bin/bash", str(script_path)],
                stdin=subprocess.DEVNULL,
                stdout=log_fh,
                stderr=subprocess.STDOUT,
                start_new_session=True,
                close_fds=True,
            )
            return

        creationflags = (
            getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
            | getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
        )
        subprocess.Popen(
            [
                "powershell.exe",
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-WindowStyle",
                "Hidden",
                "-File",
                str(script_path),
            ],
            stdin=subprocess.DEVNULL,
            stdout=log_fh,
            stderr=subprocess.STDOUT,
            creationflags=creationflags,
            close_fds=True,
        )


def _schedule_app_exit(delay: float = 0.8) -> None:
    """延迟关闭代理与桌面窗口并退出当前进程，让覆盖脚本完成替换。"""
    def _exit_later():
        time.sleep(delay)
        try:
            from backend.mitm_proxy import ProxyManager
            ProxyManager.get_instance().stop()
        except Exception:
            pass
        try:
            import webview
            for win in list(getattr(webview, "windows", []) or []):
                try:
                    win.destroy()
                except Exception:
                    pass
            time.sleep(0.2)
        except Exception:
            pass
        os._exit(0)

    threading.Thread(target=_exit_later, daemon=True).start()


@updater_bp.route("/api/version/check", methods=["GET"])
def check_update():
    """检查是否有新版本"""
    target_info = _detect_install_target()
    try:
        headers = {
            "Accept": "application/vnd.github.v3+json",
            "User-Agent": f"wechat-mp-tools/{APP_VERSION}",
        }
        resp = requests.get(GITHUB_API_URL, timeout=10, headers=headers, proxies=get_proxies_dict())
        resp.raise_for_status()
        data = resp.json()

        tag = data.get("tag_name", "").lstrip("v").strip()
        has_update = _compare_versions(APP_VERSION, tag)

        download_url, asset_size, asset_name = _select_release_asset(
            data.get("assets", []),
            _get_platform_keyword(),
            _get_variant_keyword(),
            _get_arch_keyword(),
        )

        return jsonify({
            "has_update": has_update,
            "current_version": APP_VERSION,
            "latest_version": tag,
            "release_url": data.get("html_url", ""),
            "download_url": download_url,
            "asset_name": asset_name,
            "asset_size": asset_size,
            "release_notes": data.get("body", ""),
            "can_auto_install": target_info["can_auto_install"],
            "install_mode": target_info["install_mode"],
            "install_target": target_info["install_target"],
            "auto_install_reason": target_info["reason"],
        })

    except requests.RequestException as e:
        error_msg = f"检查更新失败: {str(e)}"
        if e.response is not None and e.response.status_code in (403, 429):
            error_msg = "检查更新过于频繁或被 GitHub 限制 (403/429)，请稍后再试或配置代理网络。"

        return jsonify({
            "has_update": False,
            "current_version": APP_VERSION,
            "latest_version": APP_VERSION,
            "error": error_msg,
            "can_auto_install": target_info["can_auto_install"],
            "install_mode": target_info["install_mode"],
            "install_target": target_info["install_target"],
            "auto_install_reason": target_info["reason"],
        })


@updater_bp.route("/api/version/download", methods=["POST"])
def start_download():
    """开始下载更新包（流式写入 .part 并校验 ZIP 后原子重命名）"""
    global _download_state

    body = request.get_json() or {}
    url = str(body.get("url") or "").strip()
    if not url:
        return jsonify({"error": "缺少下载地址"}), 400

    url_err = _validate_download_url(url)
    if url_err:
        return jsonify({"error": url_err}), 400

    try:
        filename = _safe_archive_name(url)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    updates_dir = _updates_dir()
    _cleanup_stale_stages(updates_dir)
    save_path = str(updates_dir / filename)
    part_path = Path(save_path + ".part")

    with _download_lock:
        if _download_state["status"] in _ACTIVE_TASK_STATUSES:
            return jsonify({"error": "已有更新任务进行中"}), 400
        _download_state = {
            "status": "downloading",
            "progress": 0,
            "total_size": 0,
            "downloaded": 0,
            "save_path": save_path,
            "error": "",
            "message": "正在下载更新包...",
        }

    def _do_download():
        try:
            resp = requests.get(url, stream=True, timeout=300, proxies=get_proxies_dict())
            resp.raise_for_status()
            total = int(resp.headers.get("content-length", 0) or 0)

            with _download_lock:
                _download_state["total_size"] = total

            downloaded = 0
            with open(part_path, "wb") as fh:
                for chunk in resp.iter_content(chunk_size=65536):
                    if chunk:
                        fh.write(chunk)
                        downloaded += len(chunk)
                        pct = int(downloaded * 100 / total) if total else 0
                        with _download_lock:
                            _download_state["downloaded"] = downloaded
                            _download_state["progress"] = pct

            if total > 0 and downloaded != total:
                raise RuntimeError(f"更新包下载不完整（预期 {total} 字节，实际 {downloaded} 字节）")
            if not zipfile.is_zipfile(part_path):
                raise RuntimeError("下载的文件不是有效的 ZIP 更新包")

            os.replace(part_path, save_path)
            with _download_lock:
                _download_state["status"] = "done"
                _download_state["progress"] = 100
                _download_state["message"] = "更新包下载完成"

        except Exception as exc:
            try:
                part_path.unlink(missing_ok=True)
            except OSError:
                pass
            with _download_lock:
                _download_state["status"] = "error"
                _download_state["error"] = str(exc)
                _download_state["message"] = ""

    threading.Thread(target=_do_download, daemon=True).start()
    return jsonify({"success": True, "save_path": save_path})


@updater_bp.route("/api/version/install", methods=["POST"])
def start_install():
    """解压校验已下载的更新包，并以脱离进程方式自动覆盖安装后重启。"""
    target_info = _detect_install_target()
    if not target_info["can_auto_install"]:
        return jsonify({"error": target_info["reason"] or "当前环境不支持自动覆盖安装"}), 400

    with _download_lock:
        if _download_state["status"] in _ACTIVE_TASK_STATUSES:
            return jsonify({"error": "已有更新任务进行中"}), 400
        save_path = _download_state.get("save_path", "")
        if not save_path or not os.path.isfile(save_path):
            return jsonify({"error": "未找到已下载的更新包，请先下载"}), 400
        _download_state["status"] = "extracting"
        _download_state["error"] = ""
        _download_state["message"] = "正在解压并校验更新包..."

    zip_path = Path(save_path)
    updates_dir = _updates_dir()
    stage_dir = updates_dir / f"stage_{int(time.time())}_{secrets.token_hex(3)}"
    install_mode = target_info["install_mode"]
    log_path = app_dir() / "update_apply.log"

    def _do_install():
        try:
            _cleanup_stale_stages(updates_dir)
            _extract_update_archive(zip_path, stage_dir, install_mode)

            if install_mode == "macos_app":
                target_app = Path(target_info["install_target"])
                staged_app = _locate_macos_app(stage_dir, target_app.name)
                script_path = updates_dir / "apply_update.sh"
                _write_macos_apply_script(
                    script_path,
                    old_pid=os.getpid(),
                    target_app=target_app,
                    staged_app=staged_app,
                    stage_dir=stage_dir,
                    zip_path=zip_path,
                    log_path=log_path,
                )
            elif install_mode == "windows_dir":
                target_dir = Path(target_info["install_target"])
                target_exe = Path(target_info["executable_path"])
                staged_dir = _locate_windows_payload(stage_dir, target_exe.name)
                script_path = updates_dir / "apply_update.ps1"
                _write_windows_apply_script(
                    script_path,
                    old_pid=os.getpid(),
                    target_dir=target_dir,
                    target_exe=target_exe,
                    staged_dir=staged_dir,
                    stage_dir=stage_dir,
                    zip_path=zip_path,
                    log_path=log_path,
                )
            else:
                raise RuntimeError("当前运行模式不支持自动覆盖安装")

            with _download_lock:
                _download_state["status"] = "installing"
                _download_state["message"] = "正在准备覆盖安装程序..."

            _spawn_apply_script(script_path, install_mode, log_path)

            with _download_lock:
                _download_state["status"] = "restarting"
                _download_state["message"] = "更新准备就绪，软件正在自动关闭、覆盖安装并重启..."

            _schedule_app_exit(0.8)

        except Exception as exc:
            shutil.rmtree(stage_dir, ignore_errors=True)
            with _download_lock:
                _download_state["status"] = "error"
                _download_state["error"] = str(exc)
                _download_state["message"] = ""

    threading.Thread(target=_do_install, daemon=True).start()
    return jsonify({"success": True, "install_mode": install_mode})


@updater_bp.route("/api/version/download-progress", methods=["GET"])
def download_progress():
    """获取下载/安装进度"""
    with _download_lock:
        return jsonify(dict(_download_state))


@updater_bp.route("/api/version/open-update-folder", methods=["POST"])
def open_update_folder():
    """打开更新包所在目录"""
    folder = str(_updates_dir())

    with _download_lock:
        save_path = _download_state.get("save_path", "")

    if save_path and os.path.isfile(save_path):
        folder = os.path.dirname(save_path)

    if sys.platform == "darwin":
        subprocess.run(["open", folder])
    elif sys.platform == "win32":
        try:
            if hasattr(os, "startfile"):
                os.startfile(folder)
            else:
                subprocess.run(["explorer", folder])
        except Exception:
            subprocess.run(["explorer", folder])
    else:
        subprocess.run(["xdg-open", folder])

    return jsonify({"success": True, "path": folder})
