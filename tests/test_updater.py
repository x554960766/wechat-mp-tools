import os
import subprocess
import sys
import time
import zipfile
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from flask import Flask

from backend import updater


@pytest.fixture(autouse=True)
def reset_updater_state(tmp_path, monkeypatch):
    monkeypatch.setattr(updater, "app_dir", lambda: tmp_path)
    with updater._download_lock:
        updater._download_state.update(
            {
                "status": "idle",
                "progress": 0,
                "total_size": 0,
                "downloaded": 0,
                "save_path": "",
                "error": "",
                "message": "",
            }
        )
    return tmp_path


def _make_app():
    app = Flask(__name__)
    app.register_blueprint(updater.updater_bp)
    return app


# ── 发布包匹配 ────────────────────────────────────────────

def test_select_release_asset_respects_macos_arch_and_variant():
    assets = [
        {"name": "WeChat_MP_Tools_macOS_ARM64_Full.zip", "browser_download_url": "https://github.com/x554960766/wechat-mp-tools/releases/download/v2.6.0/WeChat_MP_Tools_macOS_ARM64_Full.zip", "size": 200},
        {"name": "WeChat_MP_Tools_macOS_ARM64_Lite.zip", "browser_download_url": "https://github.com/x554960766/wechat-mp-tools/releases/download/v2.6.0/WeChat_MP_Tools_macOS_ARM64_Lite.zip", "size": 50},
        {"name": "WeChat_MP_Tools_macOS_x86-64_Full.zip", "browser_download_url": "https://github.com/x554960766/wechat-mp-tools/releases/download/v2.6.0/WeChat_MP_Tools_macOS_x86-64_Full.zip", "size": 210},
        {"name": "WeChat_MP_Tools_Windows_Full.zip", "browser_download_url": "https://github.com/x554960766/wechat-mp-tools/releases/download/v2.6.0/WeChat_MP_Tools_Windows_Full.zip", "size": 220},
        {"name": "WeChat_MP_Tools_Windows_Lite.zip", "browser_download_url": "https://github.com/x554960766/wechat-mp-tools/releases/download/v2.6.0/WeChat_MP_Tools_Windows_Lite.zip", "size": 60},
    ]

    url, size, name = updater._select_release_asset(assets, "macOS", "Lite", "ARM64")
    assert name == "WeChat_MP_Tools_macOS_ARM64_Lite.zip"
    assert size == 50

    url, _, name = updater._select_release_asset(assets, "macOS", "Full", "x86-64")
    assert name == "WeChat_MP_Tools_macOS_x86-64_Full.zip"

    # x86-64 Lite 不存在时回退到 x86-64 Full，绝不跨架构选中 ARM64
    url, _, name = updater._select_release_asset(assets, "macOS", "Lite", "x86-64")
    assert name == "WeChat_MP_Tools_macOS_x86-64_Full.zip"

    # 仅有 ARM64 包时，x86-64 必须返回空而非错配
    arm_only = [a for a in assets if "ARM64" in a["name"]]
    url, size, name = updater._select_release_asset(arm_only, "macOS", "Full", "x86-64")
    assert url == "" and size == 0 and name == ""

    url, _, name = updater._select_release_asset(assets, "Windows", "Lite", "")
    assert name == "WeChat_MP_Tools_Windows_Lite.zip"


# ── 安装目标检测 ──────────────────────────────────────────

def test_detect_install_target_modes(tmp_path, monkeypatch):
    # 1. 源码运行
    monkeypatch.setattr(updater.os.path, "exists", lambda p: False)
    monkeypatch.setattr(updater, "is_frozen", lambda: False)
    info = updater._detect_install_target()
    assert info["can_auto_install"] is False
    assert info["install_mode"] == "source"

    # 2. Docker 容器
    monkeypatch.setattr(updater.os.path, "exists", lambda p: p == "/.dockerenv")
    info = updater._detect_install_target()
    assert info["can_auto_install"] is False
    assert info["install_mode"] == "docker"

    # 3. macOS 正常 / AppTranslocation / 不可写
    monkeypatch.setattr(updater.os.path, "exists", lambda p: False)
    monkeypatch.setattr(updater, "is_frozen", lambda: True)
    monkeypatch.setattr(updater.sys, "platform", "darwin")

    app_bundle = tmp_path / "Applications" / "WeChat MP Tools.app"
    exe = app_bundle / "Contents" / "MacOS" / "WeChat MP Tools"
    exe.parent.mkdir(parents=True)
    exe.write_text("", encoding="utf-8")
    monkeypatch.setattr(updater.sys, "executable", str(exe))

    info = updater._detect_install_target()
    assert info["can_auto_install"] is True
    assert info["install_mode"] == "macos_app"
    assert info["install_target"] == str(app_bundle.resolve())

    # 隔离路径
    translocated_exe = tmp_path / "private/var/folders/AppTranslocation/XYZ/d/WeChat MP Tools.app/Contents/MacOS/WeChat MP Tools"
    translocated_exe.parent.mkdir(parents=True)
    translocated_exe.write_text("", encoding="utf-8")
    monkeypatch.setattr(updater.sys, "executable", str(translocated_exe))
    info = updater._detect_install_target()
    assert info["can_auto_install"] is False
    assert "隔离" in info["reason"]

    # 不可写目录（如只读 DMG）
    monkeypatch.setattr(updater.sys, "executable", str(exe))
    monkeypatch.setattr(updater, "_is_dir_writable", lambda _p: False)
    info = updater._detect_install_target()
    assert info["can_auto_install"] is False
    assert "不可写" in info["reason"]

    # 4. Windows 可写 / 不可写
    monkeypatch.setattr(updater.sys, "platform", "win32")
    win_dir = tmp_path / "win_app"
    win_exe = win_dir / "WeChat MP Tools.exe"
    win_dir.mkdir()
    win_exe.write_text("", encoding="utf-8")
    monkeypatch.setattr(updater.sys, "executable", str(win_exe))

    monkeypatch.setattr(updater, "_is_dir_writable", lambda _p: True)
    info = updater._detect_install_target()
    assert info["can_auto_install"] is True
    assert info["install_mode"] == "windows_dir"

    monkeypatch.setattr(updater, "_is_dir_writable", lambda _p: False)
    info = updater._detect_install_target()
    assert info["can_auto_install"] is False
    assert "写入权限" in info["reason"]


# ── 下载校验与 Zip Slip 防护 ──────────────────────────────

def test_download_url_allowlist_and_corrupt_zip_cleanup(tmp_path, monkeypatch):
    app = _make_app()
    client = app.test_client()

    # 拒绝非官方域名 / 非本仓库 / http
    for bad_url in (
        "https://evil.com/WeChat_MP_Tools_macOS_ARM64_Full.zip",
        "http://github.com/x554960766/wechat-mp-tools/releases/download/v2.6.0/a.zip",
        "https://github.com/other/repo/releases/download/v2.6.0/a.zip",
        "https://github.com/x554960766/wechat-mp-tools/releases/download/v2.6.0/not-zip.exe",
    ):
        resp = client.post("/api/version/download", json={"url": bad_url})
        assert resp.status_code == 400

    # 损坏的非 ZIP 响应会清理 .part 并报错
    bad_resp = MagicMock()
    bad_resp.headers = {"content-length": "10"}
    bad_resp.iter_content.return_value = [b"not-a-zip!"]
    bad_resp.raise_for_status = MagicMock()
    monkeypatch.setattr(updater.requests, "get", lambda *a, **kw: bad_resp)

    good_url = "https://github.com/x554960766/wechat-mp-tools/releases/download/v2.6.0/WeChat_MP_Tools_macOS_ARM64_Lite.zip"
    resp = client.post("/api/version/download", json={"url": good_url})
    assert resp.status_code == 200

    deadline = time.time() + 3
    st = {}
    while time.time() < deadline:
        st = client.get("/api/version/download-progress").get_json()
        if st["status"] in ("done", "error"):
            break
        time.sleep(0.05)

    assert st["status"] == "error"
    assert not (tmp_path / "updates" / "WeChat_MP_Tools_macOS_ARM64_Lite.zip").exists()
    assert not (tmp_path / "updates" / "WeChat_MP_Tools_macOS_ARM64_Lite.zip.part").exists()


def test_validate_zip_safe_blocks_zip_slip(tmp_path):
    for bad_member in ("../evil.txt", "/abs/evil.txt", "C:\\evil.txt", "a/../../evil.txt"):
        zpath = tmp_path / "bad.zip"
        with zipfile.ZipFile(zpath, "w") as zf:
            zf.writestr(bad_member, "pwn")
        with pytest.raises(RuntimeError, match="非法"):
            updater._validate_zip_safe(zpath)


# ── macOS 端到端覆盖安装与失败回滚（真实 ditto + bash） ───

@pytest.mark.skipif(sys.platform != "darwin", reason="macOS ditto/bash overwrite test")
def test_macos_overwrite_and_rollback_e2e(tmp_path, monkeypatch):
    # 1. 构造旧版 v1 .app
    install_dir = tmp_path / "Apps"
    install_dir.mkdir()
    target_app = install_dir / "WeChat MP Tools.app"
    (target_app / "Contents" / "MacOS").mkdir(parents=True)
    (target_app / "Contents" / "Info.plist").write_text("v1-plist", encoding="utf-8")
    (target_app / "Contents" / "MacOS" / "WeChat MP Tools").write_text("v1-bin", encoding="utf-8")

    # 2. 构造新版 v2 .app（含符号链接）并用 ditto 打包成 zip
    v2_src = tmp_path / "v2_build"
    v2_app = v2_src / "WeChat MP Tools.app"
    (v2_app / "Contents" / "MacOS").mkdir(parents=True)
    (v2_app / "Contents" / "Frameworks" / "Versions" / "A").mkdir(parents=True)
    (v2_app / "Contents" / "Frameworks" / "Versions" / "A" / "lib.txt").write_text("fw-v2", encoding="utf-8")
    os.symlink("A", v2_app / "Contents" / "Frameworks" / "Versions" / "Current")
    (v2_app / "Contents" / "Info.plist").write_text("v2-plist", encoding="utf-8")
    (v2_app / "Contents" / "MacOS" / "WeChat MP Tools").write_text("v2-bin", encoding="utf-8")

    zip_path = tmp_path / "updates" / "v2.zip"
    zip_path.parent.mkdir(parents=True)
    subprocess.run(
        ["ditto", "-c", "-k", "--keepParent", str(v2_app), str(zip_path)],
        check=True,
    )

    stage_dir = tmp_path / "updates" / "stage_e2e"
    updater._extract_update_archive(zip_path, stage_dir, "macos_app")
    staged_app = updater._locate_macos_app(stage_dir, "WeChat MP Tools.app")

    script_path = tmp_path / "updates" / "apply_update.sh"
    log_path = tmp_path / "update_apply.log"
    updater._write_macos_apply_script(
        script_path,
        old_pid=999999,
        target_app=target_app,
        staged_app=staged_app,
        stage_dir=stage_dir,
        zip_path=zip_path,
        log_path=log_path,
    )

    env = dict(os.environ, WMP_UPDATER_SKIP_LAUNCH="1")
    res = subprocess.run(["/bin/bash", str(script_path)], env=env, capture_output=True, text=True)
    assert res.returncode == 0
    assert (target_app / "Contents" / "Info.plist").read_text(encoding="utf-8") == "v2-plist"
    assert (target_app / "Contents" / "MacOS" / "WeChat MP Tools").read_text(encoding="utf-8") == "v2-bin"
    assert (target_app / "Contents" / "Frameworks" / "Versions" / "Current").is_symlink()
    assert not stage_dir.exists()
    assert not zip_path.exists()
    assert not (install_dir / ".WeChat MP Tools.app.update_backup.999999").exists()
    assert log_path.is_file()

    # 3. 验证失败自动回滚：staged_app 损坏导致校验失败时必须保留原 v2
    broken_stage = tmp_path / "updates" / "stage_broken"
    broken_app = broken_stage / "WeChat MP Tools.app"
    (broken_app / "Contents" / "MacOS").mkdir(parents=True)
    (broken_app / "Contents" / "Info.plist").write_text("broken-plist", encoding="utf-8")
    (broken_app / "Contents" / "MacOS" / "WeChat MP Tools").write_text("broken", encoding="utf-8")

    rb_script = tmp_path / "updates" / "apply_rollback.sh"
    updater._write_macos_apply_script(
        rb_script,
        old_pid=999998,
        target_app=target_app,
        staged_app=broken_app,
        stage_dir=broken_stage,
        zip_path=tmp_path / "updates" / "missing.zip",
        log_path=log_path,
    )
    # 在脚本执行前删掉 Info.plist 模拟替换期间不完整，触发脚本内校验回滚
    (broken_app / "Contents" / "Info.plist").unlink()
    # 允许通过脚本前置检查失败或替换后校验失败：这里保留 Info.plist，让 mv 后删除太难模拟，改为测试前置中止 + 替换后回滚两种场景
    assert subprocess.run(["/bin/bash", str(rb_script)], env=env).returncode == 1
    assert (target_app / "Contents" / "Info.plist").read_text(encoding="utf-8") == "v2-plist"

    # 模拟替换后缺失 Info.plist 的回滚：直接调用带空 MacOS/ 无 Info.plist 的情况通过补丁测试替换后分支
    (broken_app / "Contents" / "Info.plist").write_text("ok", encoding="utf-8")
    script_text = rb_script.read_text(encoding="utf-8").replace(
        'if [ "$install_ok" -ne 1 ]',
        'rm -f "$TARGET_APP/Contents/Info.plist"\nif [ "$install_ok" -ne 1 ]',
    )
    rb_script.write_text(script_text, encoding="utf-8")
    assert subprocess.run(["/bin/bash", str(rb_script)], env=env).returncode == 1
    assert (target_app / "Contents" / "Info.plist").read_text(encoding="utf-8") == "v2-plist"


# ── Windows staging 与 PowerShell 脚本生成 ────────────────

def test_windows_staging_and_apply_script_generation(tmp_path):
    zip_path = tmp_path / "win_update.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("WeChat MP Tools/WeChat MP Tools.exe", b"MZ-new-exe")
        zf.writestr("WeChat MP Tools/_internal/app.txt", "new-internal")

    stage_dir = tmp_path / "stage_win"
    updater._extract_update_archive(zip_path, stage_dir, "windows_dir")
    payload_dir = updater._locate_windows_payload(stage_dir, "WeChat MP Tools.exe")
    assert (payload_dir / "WeChat MP Tools.exe").read_bytes() == b"MZ-new-exe"
    assert (payload_dir / "_internal" / "app.txt").read_text(encoding="utf-8") == "new-internal"

    target_dir = tmp_path / "软件 目录 O'Brien"
    target_exe = target_dir / "WeChat MP Tools.exe"
    script_path = tmp_path / "apply_update.ps1"
    updater._write_windows_apply_script(
        script_path,
        old_pid=4321,
        target_dir=target_dir,
        target_exe=target_exe,
        staged_dir=payload_dir,
        stage_dir=stage_dir,
        zip_path=zip_path,
        log_path=tmp_path / "update_apply.log",
    )

    raw_bytes = script_path.read_bytes()
    assert raw_bytes.startswith(b"\xef\xbb\xbf")  # UTF-8 BOM for PowerShell 5.1
    text = raw_bytes.decode("utf-8-sig")
    assert "$ProtectedNames = @('data', 'ffmpeg', 'updates')" in text
    assert "软件 目录 O''Brien" in text
    assert "Invoke-MoveWithRetry" in text
    assert "$MovedBackups" in text
    assert "WMP_UPDATER_SKIP_LAUNCH" in text


# ── HTTP API 集成测试 ─────────────────────────────────────

def test_api_check_and_install_endpoints(tmp_path, monkeypatch):
    app = _make_app()
    client = app.test_client()

    # 1. /api/version/check 返回自动更新能力字段
    mock_api_resp = MagicMock()
    mock_api_resp.raise_for_status = MagicMock()
    mock_api_resp.json.return_value = {
        "tag_name": "v9.9.9",
        "html_url": "https://github.com/x554960766/wechat-mp-tools/releases/tag/v9.9.9",
        "body": "新特性",
        "assets": [
            {
                "name": "WeChat_MP_Tools_macOS_ARM64_Lite.zip",
                "browser_download_url": "https://github.com/x554960766/wechat-mp-tools/releases/download/v9.9.9/WeChat_MP_Tools_macOS_ARM64_Lite.zip",
                "size": 12345,
            }
        ],
    }
    monkeypatch.setattr(updater.requests, "get", lambda *a, **kw: mock_api_resp)
    monkeypatch.setattr(updater, "_get_platform_keyword", lambda: "macOS")
    monkeypatch.setattr(updater, "_get_arch_keyword", lambda: "ARM64")
    monkeypatch.setattr(updater, "_get_variant_keyword", lambda: "Lite")

    chk = client.get("/api/version/check").get_json()
    assert chk["has_update"] is True
    assert chk["asset_name"] == "WeChat_MP_Tools_macOS_ARM64_Lite.zip"
    assert chk["can_auto_install"] is False  # 默认测试非 frozen
    assert chk["install_mode"] == "source"

    # 2. 不支持自动安装时 /api/version/install 返回 400
    assert client.post("/api/version/install").status_code == 400

    # 3. 模拟可自动安装环境但尚未下载 zip → 返回 400
    target_app = tmp_path / "WeChat MP Tools.app"
    (target_app / "Contents" / "MacOS").mkdir(parents=True)
    (target_app / "Contents" / "Info.plist").write_text("v1", encoding="utf-8")
    monkeypatch.setattr(
        updater,
        "_detect_install_target",
        lambda: {
            "can_auto_install": True,
            "install_mode": "macos_app",
            "install_target": str(target_app),
            "executable_path": str(target_app / "Contents" / "MacOS" / "WeChat MP Tools"),
            "reason": "",
        },
    )
    assert client.post("/api/version/install").status_code == 400

    # 4. 下载好合法 zip 后调用 /api/version/install → 触发脚本生成并进入 restarting（不真正退出）
    zip_path = tmp_path / "updates" / "v9.9.9.zip"
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("WeChat MP Tools.app/Contents/Info.plist", "v9")
        zf.writestr("WeChat MP Tools.app/Contents/MacOS/WeChat MP Tools", "bin")

    with updater._download_lock:
        updater._download_state["status"] = "done"
        updater._download_state["save_path"] = str(zip_path)

    spawned = []
    exited = []
    monkeypatch.setattr(updater, "_extract_update_archive", lambda zp, sd, mode: zipfile.ZipFile(zp).extractall(sd))
    monkeypatch.setattr(updater, "_spawn_apply_script", lambda sp, mode, lp: spawned.append((sp, mode)))
    monkeypatch.setattr(updater, "_schedule_app_exit", lambda delay=0.8: exited.append(delay))

    resp = client.post("/api/version/install")
    assert resp.status_code == 200
    assert resp.get_json()["install_mode"] == "macos_app"

    deadline = time.time() + 3
    st = {}
    while time.time() < deadline:
        st = client.get("/api/version/download-progress").get_json()
        if st["status"] in ("restarting", "error"):
            break
        time.sleep(0.05)

    assert st["status"] == "restarting"
    assert len(spawned) == 1 and spawned[0][0].is_file()
    assert len(exited) == 1
