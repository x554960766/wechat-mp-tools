"""管理面板登录认证模块（仅 Docker / 服务端部署按需启用）。

默认行为：
- 普通桌面客户端（pywebview / 源码本地运行 / PyInstaller 打包）完全不启用登录，不生成 users.json。
- Docker / 服务端部署（/.dockerenv / app_mp.py / WMP_SERVER_MODE=1）下，认证默认关闭，
  仅在配置了 ADMIN_PASSWORD / WMP_ADMIN_PASSWORD、存在 data/users.json、
  旧 app_settings.json 残留明文 admin_password，或显式设置 WMP_AUTH_ENABLED=1 时启用。

安全特性：
- 密码哈希：PBKDF2-SHA256（260000 次迭代 + 随机 salt）
- 用户存储：data/users.json（线程锁保护 + 原子写入 + 0600 权限，损坏拒绝自动重建）
- 会话：HMAC-SHA256 签名的无状态 Cookie（HttpOnly / SameSite=Lax / Secure 自适应），
  载荷 {u, r, sv, iat, orig, exp}：iat 控制滑动闲置超时，orig 控制绝对寿命，
  sv 会话版本号实现改密 / 改角色 / 吊销后旧 Cookie 立即失效
- 登录防爆破：IP / (IP, 用户名) / 用户名全局三维度限制，锁定 10 分钟
- 审计：data/auth_audit.jsonl（0600 权限、追加写入、超限自动裁剪）
"""

from __future__ import annotations

import functools  # noqa: F401
import base64
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import stat
import sys
import threading
import time
from pathlib import Path

from flask import Blueprint, g, jsonify, request

from backend import config

logger = logging.getLogger(__name__)

# ── 常量与配置 ────────────────────────────────────────────
COOKIE_NAME = "wmp_session"
USERNAME_MAX = 32
USERNAME_RE = re.compile(r"^[A-Za-z0-9._@-]{1,32}$")
PASSWORD_MIN = 8

DEFAULT_ADMIN_USERNAME = "admin"

MAX_FAILS = 5
USER_MAX_FAILS = 15
LOCK_SECONDS = 600
MAX_TRACKED = 5000

_DEFAULT_PBKDF2_ITERS = 260000

AUDIT_MAX_BYTES = 5 * 1024 * 1024
AUDIT_KEEP_LINES = 2000
AUDIT_READ_TAIL_BYTES = 256 * 1024

_NO_RENEW_PATHS = frozenset({
    "/api/admin/logout",
    "/api/admin/password",
    "/api/admin/sessions/revoke",
})
_MUST_CHANGE_ALLOWED_PATHS = frozenset({
    "/api/admin/me",
    "/api/admin/password",
    "/api/admin/logout",
    "/api/admin/sessions/revoke",
    "/api/capabilities",
})

admin_auth_bp = Blueprint("admin_auth", __name__, url_prefix="/api/admin")


class AuthStoreError(RuntimeError):
    """users.json 损坏或结构异常时抛出，拒绝自动覆写以保留现场。"""


@admin_auth_bp.errorhandler(AuthStoreError)
def _handle_auth_store_error(_exc: AuthStoreError):
    return _err("用户数据文件异常，请联系管理员检查服务端日志", 500, "AUTH_STORE_ERROR")


# ── 运行时配置（环境变量，按调用时读取，便于测试与部署覆盖） ──
def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    try:
        return int(raw) if raw != "" else default
    except ValueError:
        return default


def session_days() -> int:
    return max(1, _env_int("WMP_SESSION_DAYS", 7))


def session_idle_hours() -> int:
    # 0 表示关闭闲置超时，仅受绝对寿命约束
    return max(0, _env_int("WMP_SESSION_IDLE_HOURS", 12))


def _pbkdf2_iterations() -> int:
    return max(1000, _env_int("WMP_PBKDF2_ITERS", _DEFAULT_PBKDF2_ITERS))


def _truthy(raw: str) -> bool:
    return raw.strip().lower() in ("1", "true", "yes", "on")


# ── 运行形态判定（仅 Docker / 服务端按需启用，正常客户端默认免登录） ──
def _in_docker() -> bool:
    return os.path.exists("/.dockerenv")


def is_desktop_client() -> bool:
    return _truthy(os.environ.get("USE_PYWEBVIEW", "")) or bool(getattr(sys, "frozen", False))


def is_server_deployment() -> bool:
    if is_desktop_client() and not _truthy(os.environ.get("WMP_SERVER_MODE", "")):
        return False
    return _truthy(os.environ.get("WMP_SERVER_MODE", "")) or _in_docker()


_users_lock = threading.RLock()
_legacy_setting_cache: tuple[str, int, int, bool] | None = None


def _has_legacy_setting_password() -> bool:
    global _legacy_setting_cache
    path = _legacy_settings_path()
    path_str = str(path)
    try:
        st = path.stat()
    except OSError:
        with _users_lock:
            _legacy_setting_cache = None
        return False

    with _users_lock:
        if (
            _legacy_setting_cache is not None
            and _legacy_setting_cache[0] == path_str
            and _legacy_setting_cache[1] == st.st_mtime_ns
            and _legacy_setting_cache[2] == st.st_size
        ):
            return _legacy_setting_cache[3]

    has_pwd = bool(_legacy_setting_password())
    with _users_lock:
        _legacy_setting_cache = (path_str, st.st_mtime_ns, st.st_size, has_pwd)
    return has_pwd


def auth_required() -> bool:
    """当前进程是否需要登录认证。

    规则：
    1. WMP_AUTH_ENABLED 显式覆盖（1/true/yes/on 强制开启，0/false/no/off 强制关闭）
    2. 非服务端/Docker 部署（正常桌面端与本地运行）一律免登录
    3. Docker / 服务端部署下可选开启：存在 WMP_ADMIN_PASSWORD / ADMIN_PASSWORD、
       已初始化 users.json、或旧 app_settings.json 含明文 admin_password 时开启；否则免登录
    """
    override = os.environ.get("WMP_AUTH_ENABLED", "").strip().lower()
    if override in ("1", "true", "yes", "on"):
        return True
    if override in ("0", "false", "no", "off"):
        return False
    if not is_server_deployment():
        return False
    if os.environ.get("WMP_ADMIN_PASSWORD", "").strip() or os.environ.get("ADMIN_PASSWORD", "").strip():
        return True
    if users_file().exists():
        return True
    return _has_legacy_setting_password()


def bootstrap_on_startup() -> None:
    """若当前部署启用了登录且尚未生成 users.json，则在启动期完成初始化。"""
    if not auth_required() or users_file().exists():
        return
    try:
        load_users()
    except Exception as exc:  # noqa: BLE001
        logger.error("管理认证初始化失败: %s", exc)


# ── 文件路径（运行时动态解析，便于测试替换 DATA_DIR） ────────
def _data_dir() -> Path:
    p = Path(config.DATA_DIR)
    p.mkdir(parents=True, exist_ok=True)
    return p


def users_file() -> Path:
    env = os.environ.get("WMP_USERS_FILE", "").strip()
    if env:
        return Path(env)
    return _data_dir() / "users.json"


def initial_password_file() -> Path:
    return users_file().with_name("initial-admin-password.txt")


def audit_file() -> Path:
    return _data_dir() / "auth_audit.jsonl"


# ── 密码哈希 ──────────────────────────────────────────────
def make_hash(pwd: str, iterations: int | None = None) -> str:
    iters = iterations or _pbkdf2_iterations()
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", pwd.encode("utf-8"), bytes.fromhex(salt), iters)
    return f"pbkdf2_sha256${iters}${salt}${digest.hex()}"


def verify_pwd(pwd: str, stored: str) -> bool:
    try:
        algo, iters, salt, expect = str(stored).split("$")
        if algo != "pbkdf2_sha256":
            return False
        digest = hashlib.pbkdf2_hmac("sha256", pwd.encode("utf-8"), bytes.fromhex(salt), int(iters))
        return hmac.compare_digest(digest.hex(), expect)
    except Exception:
        return False


def needs_password_change(row: dict) -> bool:
    return bool(row.get("must_change_password"))


# ── 原子写与权限 ──────────────────────────────────────────
def _restrict_permissions(path) -> None:
    try:
        os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
    except OSError:
        pass


def _atomic_write_text(target: Path, text: str) -> None:
    """唯一临时文件 → fsync → os.replace，保证并发安全与读者视图完整。"""
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.{os.getpid()}.{secrets.token_hex(6)}.tmp")
    fd = None
    try:
        try:
            fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except OSError:
            fd = None
        if fd is not None:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fd = None
                fh.write(text)
                fh.flush()
                os.fsync(fh.fileno())
        else:
            tmp.write_text(text, encoding="utf-8")
        _restrict_permissions(tmp)
        os.replace(tmp, target)
        _restrict_permissions(target)
    except OSError:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


# ── 用户存储 ──────────────────────────────────────────────
def _legacy_settings_path() -> Path:
    return Path(config.APP_SETTINGS_FILE)


def _legacy_setting_password() -> str:
    try:
        path = _legacy_settings_path()
        if path.exists():
            data = json.loads(path.read_bytes().decode("utf-8-sig", errors="replace"))
            if isinstance(data, dict):
                return str(data.get("admin_password") or "").strip()
    except Exception:
        pass
    return ""


def _clear_legacy_setting_password() -> None:
    """迁移完成后清空 app_settings.json 中的明文 admin_password。"""
    global _legacy_setting_cache
    try:
        path = _legacy_settings_path()
        if not path.exists():
            return
        data = json.loads(path.read_bytes().decode("utf-8-sig", errors="replace"))
        if isinstance(data, dict) and data.get("admin_password"):
            data["admin_password"] = ""
            text = json.dumps(data, ensure_ascii=False, indent=2)
            _atomic_write_text(path, text)
            logger.info("已清理旧设置文件中的明文 admin_password")
    except Exception as exc:  # noqa: BLE001
        logger.warning("清理旧设置项 admin_password 失败（不影响登录）：%s", exc)
    finally:
        with _users_lock:
            _legacy_setting_cache = None


def load_users() -> dict:
    """读取 users.json（线程安全）。

    文件不存在 → 首次启动引导；文件存在但损坏 / 结构异常 → 抛 AuthStoreError 保留现场，
    绝不自动重建（否则会静默清空全部账号并生成新密码）。
    """
    with _users_lock:
        path = users_file()
        if not path.exists():
            return bootstrap_users()
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            raise AuthStoreError(
                f"用户文件损坏，拒绝自动重建以保护现场：{path}（{exc}）。"
                "请先备份该文件；若确需重置，手动删除该文件后重启。"
            ) from exc
        if not isinstance(data, dict) or not isinstance(data.get("users"), list):
            raise AuthStoreError(f"用户文件结构异常：{path}")
        if not data.get("secret"):
            raise AuthStoreError(f"用户文件缺少 secret：{path}")
        return data


def save_users(data: dict) -> None:
    with _users_lock:
        payload = json.dumps(data, ensure_ascii=False, indent=2)
        _atomic_write_text(users_file(), payload)


def _write_initial_password_file(pwd: str) -> None:
    try:
        _atomic_write_text(initial_password_file(), f"{pwd}\n")
    except OSError:
        pass


def clear_initial_password_file() -> None:
    try:
        initial_password_file().unlink(missing_ok=True)
    except OSError:
        pass


def bootstrap_users() -> dict:
    """首次启动：创建 admin 用户。

    密码来源优先级：WMP_ADMIN_PASSWORD > ADMIN_PASSWORD > 旧 app_settings.json 明文 > 随机初始密码。
    随机密码仅写入 0600 文件与 stderr，不会通过任何 HTTP 接口下发；首次登录后强制修改。
    """
    with _users_lock:
        if users_file().exists():
            return load_users()

        raw_user = (os.environ.get("WMP_ADMIN_USERNAME") or DEFAULT_ADMIN_USERNAME).strip()
        username = raw_user if _valid_username(raw_user) else DEFAULT_ADMIN_USERNAME

        explicit = os.environ.get("WMP_ADMIN_PASSWORD", "").strip()
        env_legacy = os.environ.get("ADMIN_PASSWORD", "").strip()
        file_legacy = _legacy_setting_password()
        pwd = explicit or env_legacy or file_legacy
        using_generated = not pwd
        if using_generated:
            pwd = secrets.token_urlsafe(12)

        data = {
            "version": 1,
            "secret": secrets.token_hex(32),
            "users": [
                {
                    "username": username,
                    "role": "admin",
                    "pwd_hash": make_hash(pwd),
                    "sv": 0,
                    "must_change_password": using_generated,
                }
            ],
        }
        save_users(data)

        if file_legacy:
            _clear_legacy_setting_password()

        if env_legacy or file_legacy:
            logger.info("已使用配置密码初始化管理员账号 %s", username)

        if using_generated:
            _write_initial_password_file(pwd)
            logger.warning("已生成随机初始管理员密码并写入 %s，请登录后立即修改", initial_password_file())
            try:
                print("=" * 60, file=sys.stderr)
                print("[WeChat MP Tools] 已初始化管理后台账号（首次登录需修改密码）", file=sys.stderr)
                print(f"  用户名: {username}", file=sys.stderr)
                print(f"  初始密码: {pwd}", file=sys.stderr)
                print(f"  密码文件: {initial_password_file()}", file=sys.stderr)
                print("=" * 60, file=sys.stderr)
            except Exception:
                pass
        return data


def _user_sv(row: dict) -> int:
    try:
        return int(row.get("sv") or 0)
    except (TypeError, ValueError):
        return 0


def session_version(cfg: dict, username: str) -> int:
    for u in cfg.get("users", []):
        if u.get("username") == username:
            return _user_sv(u)
    return 0


def revoke_sessions(username: str) -> int:
    """递增该用户的会话版本号，其全部既有 Cookie 立即失效。"""
    with _users_lock:
        cfg = load_users()
        new_sv = 0
        for u in cfg.get("users", []):
            if u.get("username") == username:
                new_sv = _user_sv(u) + 1
                u["sv"] = new_sv
                break
        save_users(cfg)
        return new_sv


# ── 会话签名 ──────────────────────────────────────────────
def _sign(payload: str, secret: str) -> str:
    sig = hmac.new(secret.encode(), payload.encode(), hashlib.sha256).hexdigest()
    return base64.urlsafe_b64encode(f"{payload}|{sig}".encode()).decode()


def _unsign(token: str, secret: str) -> dict | None:
    try:
        raw = base64.urlsafe_b64decode(token.encode()).decode()
        payload, sig = raw.rsplit("|", 1)
        expect = hmac.new(secret.encode(), payload.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expect, sig):
            return None
        obj = json.loads(payload)
        if not isinstance(obj, dict):
            return None
        if obj.get("exp", 0) < time.time():
            return None
        return obj
    except Exception:
        return None


def issue_token(
    username: str,
    role: str = "",
    *,
    orig: int | None = None,
    cfg: dict | None = None,
) -> str:
    """签发会话 Cookie（登录与滑动续期共用）。"""
    now = int(time.time())
    started = int(orig or now)
    if cfg is None:
        cfg = load_users()
    sv = session_version(cfg, username)
    payload = json.dumps(
        {
            "u": username,
            "r": role,
            "sv": sv,
            "iat": now,
            "orig": started,
            "exp": started + session_days() * 86400,
        },
        separators=(",", ":"),
    )
    return _sign(payload, cfg["secret"])


def idle_expired(obj: dict) -> bool:
    hours = session_idle_hours()
    if hours <= 0:
        return False
    iat = obj.get("iat")
    if not isinstance(iat, int) or iat <= 0:
        return True
    return (time.time() - iat) > hours * 3600


def needs_renewal(obj: dict) -> bool:
    iat = obj.get("iat")
    if not isinstance(iat, int) or iat <= 0:
        return False
    hours = session_idle_hours()
    if hours <= 0:
        return False
    return (time.time() - iat) > (hours * 3600) / 3


def cookie_secure() -> bool:
    setting = os.environ.get("WMP_SECURE_COOKIE", "auto").strip().lower()
    if setting in ("true", "1", "yes", "on"):
        return True
    if setting in ("false", "0", "no", "off"):
        return False
    proto = request.headers.get("X-Forwarded-Proto", request.scheme or "http")
    return proto.split(",")[0].strip().lower() == "https"


def _set_session_cookie(resp, token: str):
    resp.set_cookie(
        COOKIE_NAME,
        token,
        max_age=session_days() * 86400,
        httponly=True,
        samesite="Lax",
        secure=cookie_secure(),
        path="/",
    )
    return resp


def _delete_session_cookie(resp):
    try:
        g.pop("_admin_renew", None)
    except RuntimeError:
        pass
    resp.delete_cookie(COOKIE_NAME, path="/")
    return resp


def _client_ip() -> str:
    if _truthy(os.environ.get("WMP_TRUST_PROXY", "")):
        xff = request.headers.get("X-Forwarded-For", "")
        if xff:
            return xff.split(",")[0].strip()
    return request.remote_addr or "unknown"


# ── 登录防爆破 ────────────────────────────────────────────
_fail_ip: dict[str, list] = {}
_fail_pair: dict[tuple[str, str], list] = {}
_fail_user: dict[str, list] = {}
_dummy_hash_cache: dict[int, str] = {}
_lock_guard = threading.Lock()


def _dummy_hash() -> str:
    iters = _pbkdf2_iterations()
    with _lock_guard:
        cached = _dummy_hash_cache.get(iters)
    if cached is not None:
        return cached
    computed = make_hash("timing-mitigation-dummy", iterations=iters)
    with _lock_guard:
        return _dummy_hash_cache.setdefault(iters, computed)


def _prune(store: dict) -> None:
    if len(store) <= MAX_TRACKED:
        return
    now = time.time()
    expired = [k for k, v in store.items() if (now - v[1]) >= LOCK_SECONDS]
    for k in sorted(expired, key=lambda key: store[key][1]):
        store.pop(k, None)


def _bump_fail(store: dict, key, now: float) -> None:
    cnt, first = store.get(key, [0, now])
    if (now - first) >= LOCK_SECONDS:
        cnt, first = 0, now
    store[key] = [cnt + 1, first]
    _prune(store)


def _is_locked(store: dict, key, limit: int, now: float) -> bool:
    cnt, first = store.get(key, [0, 0.0])
    return cnt >= limit and (now - first) < LOCK_SECONDS


def login_blocked(ip: str, username: str | None = None) -> bool:
    now = time.time()
    with _lock_guard:
        if _is_locked(_fail_ip, ip, MAX_FAILS, now):
            return True
        if username:
            uname = username.lower()
            if _is_locked(_fail_pair, (ip, uname), MAX_FAILS, now):
                return True
            if _is_locked(_fail_user, uname, USER_MAX_FAILS, now):
                return True
    return False


def record_fail(ip: str, username: str | None = None) -> None:
    now = time.time()
    with _lock_guard:
        _bump_fail(_fail_ip, ip, now)
        if username:
            uname = username.lower()
            _bump_fail(_fail_pair, (ip, uname), now)
            _bump_fail(_fail_user, uname, now)


def clear_fail(ip: str, username: str | None = None) -> None:
    with _lock_guard:
        _fail_ip.pop(ip, None)
        if username:
            uname = username.lower()
            _fail_pair.pop((ip, uname), None)
            _fail_user.pop(uname, None)


def _reset_runtime_state() -> None:
    """清空内存态（防爆破计数与设置缓存），供测试使用。"""
    global _legacy_setting_cache
    with _lock_guard:
        _fail_ip.clear()
        _fail_pair.clear()
        _fail_user.clear()
    with _users_lock:
        _legacy_setting_cache = None


# ── 审计日志 ──────────────────────────────────────────────
_audit_lock = threading.Lock()


def audit(actor, action: str, target: str = "", detail: str = "", ip: str = "") -> None:
    """追加一条管理端审计日志（0600 权限 + 自动体积裁剪）；旁路操作，任何异常都不影响请求。"""
    try:
        if isinstance(actor, dict):
            actor_name = str(actor.get("username") or "anonymous")
        else:
            actor_name = str(actor or "anonymous")
        entry = {
            "ts": int(time.time()),
            "actor": actor_name,
            "action": str(action),
            "target": str(target or ""),
            "detail": str(detail or "")[:500],
            "ip": str(ip or ""),
        }
        line = json.dumps(entry, ensure_ascii=False)
        with _audit_lock:
            path = audit_file()
            path.parent.mkdir(parents=True, exist_ok=True)
            fd = None
            try:
                fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            except OSError:
                fd = None
            if fd is not None:
                with os.fdopen(fd, "a", encoding="utf-8") as fh:
                    fh.write(line + "\n")
            else:
                with open(path, "a", encoding="utf-8") as fh:
                    fh.write(line + "\n")
            _restrict_permissions(path)
            try:
                if path.stat().st_size > AUDIT_MAX_BYTES:
                    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
                    kept = lines[-AUDIT_KEEP_LINES:]
                    _atomic_write_text(path, "\n".join(kept) + "\n")
            except OSError:
                pass
    except Exception:  # noqa: BLE001
        pass


def read_audit(limit: int = 200) -> list[dict]:
    limit = max(1, min(int(limit or 200), 500))
    try:
        path = audit_file()
        if not path.exists():
            return []
        size = path.stat().st_size
        offset = max(0, size - AUDIT_READ_TAIL_BYTES)
        with open(path, "rb") as fh:
            if offset > 0:
                fh.seek(offset)
            raw = fh.read().decode("utf-8", errors="replace")
        lines = raw.splitlines()
        if offset > 0 and lines:
            lines = lines[1:]
        out = []
        for line in reversed(lines):
            if not line.strip():
                continue
            try:
                obj = json.loads(line)
                if isinstance(obj, dict):
                    out.append(obj)
                    if len(out) >= limit:
                        break
            except Exception:
                continue
        return out
    except Exception:
        return []


# ── 会话解析 ──────────────────────────────────────────────
def _resolve_session():
    """从请求 Cookie 解析当前会话。"""
    token = request.cookies.get(COOKIE_NAME)
    if not token:
        return None, None, "请先登录", "AUTH_REQUIRED"
    try:
        cfg = load_users()
    except Exception as exc:  # noqa: BLE001
        logger.error("用户数据加载失败: %s", exc)
        return None, None, "用户数据文件异常，请联系管理员检查服务端日志", "AUTH_STORE_ERROR"

    obj = _unsign(token, cfg.get("secret", ""))
    if not obj:
        return None, None, "登录已过期，请重新登录", "AUTH_REQUIRED"

    username = str(obj.get("u") or "")
    if not username:
        return None, None, "请先登录", "AUTH_REQUIRED"
    row = next((u for u in cfg.get("users", []) if u.get("username") == username), None)
    if not row:
        return None, None, "账号已不存在，请重新登录", "AUTH_REQUIRED"
    if int(obj.get("sv") or 0) != _user_sv(row):
        return None, None, "登录状态已失效，请重新登录", "AUTH_REQUIRED"
    if idle_expired(obj):
        return None, None, "登录已超时（长时间未操作），请重新登录", "AUTH_REQUIRED"

    user = {
        "username": username,
        "role": row.get("role", "viewer"),
        "must_change_password": needs_password_change(row),
    }
    return user, obj, None, None


def _current_user():
    """当前请求用户：启用登录时来自门禁写入的 g.admin_user；免登录模式视为本地 admin。"""
    if not auth_required():
        return {"username": "local", "role": "admin", "local": True}
    return getattr(g, "admin_user", None)


def _err(message: str, status: int, code: str = "", **extra):
    body = {"error": message}
    if code:
        body["code"] = code
    body.update(extra)
    return jsonify(body), status


# ── 请求门禁 ──────────────────────────────────────────────
def _is_public_api_path(path: str) -> bool:
    if path in ("/api/admin/login", "/api/admin/me", "/api/capabilities"):
        return True
    if path == "/api/articles/rss" or path.startswith("/api/articles/rss/"):
        return True
    if path.startswith("/api/articles/avatars/"):
        return True
    if path.startswith("/api/articles/serve-file/"):
        return True
    return False


# viewer（只读角色）可访问的精确 GET 路由与前缀；未命中一律 403
_VIEWER_EXACT_GET_PATHS = frozenset({
    "/api/accounts",
    "/api/accounts/rss-subscriptions",
    "/api/accounts/rss-upload-log",
    "/api/articles/history",
    "/api/articles/serve-file",
    "/api/account-pool",
    "/api/account-pool/summary",
    "/api/auth/status",
    "/api/douyin-auth/status",
    "/api/xhs-auth/status",
    "/api/bilibili-auth/status",
    "/api/kuaishou-auth/status",
    "/api/capabilities",
    "/api/transcode/check-ffmpeg",
    "/api/version/check",
})

_VIEWER_GET_PREFIXES = (
    "/api/articles/list/",
)


def _viewer_allowed(path: str, method: str) -> bool:
    if method not in ("GET", "HEAD"):
        return False
    if path in _VIEWER_EXACT_GET_PATHS:
        return True
    return any(path.startswith(prefix) for prefix in _VIEWER_GET_PREFIXES)


def _admin_gate():
    if request.method == "OPTIONS":
        return None
    if not auth_required():
        return None
    path = request.path or "/"
    if not path.startswith("/api/"):
        # 静态资源与 SPA 壳放行；页面数据由 /api/admin/me 决定是否显示登录遮罩
        return None
    if _is_public_api_path(path):
        return None

    user, payload, err, code = _resolve_session()
    if not user:
        status = 500 if code == "AUTH_STORE_ERROR" else 401
        return _err(err or "请先登录", status, code or "AUTH_REQUIRED")

    g.admin_user = user

    if user.get("must_change_password") and path not in _MUST_CHANGE_ALLOWED_PATHS:
        return _err("请先修改初始密码", 403, "PASSWORD_CHANGE_REQUIRED")

    if user.get("role") != "admin":
        if not path.startswith("/api/admin/") and not _viewer_allowed(path, request.method):
            return _err("需要管理员权限", 403, "FORBIDDEN")

    if path not in _NO_RENEW_PATHS and payload is not None and needs_renewal(payload):
        g._admin_renew = payload
    return None


def init_admin_auth(app):
    """注册管理登录蓝图与全局门禁/续期中间件。"""
    if "admin_auth" not in app.blueprints:
        app.register_blueprint(admin_auth_bp)

    @app.before_request
    def _check_admin_auth():
        return _admin_gate()

    @app.after_request
    def _renew_admin_session(response):
        payload = getattr(g, "_admin_renew", None)
        if not payload:
            return response
        try:
            username = str(payload.get("u") or "")
            with _users_lock:
                cfg = load_users()
                row = next((u for u in cfg.get("users", []) if u.get("username") == username), None)
                if not row or _user_sv(row) != int(payload.get("sv") or 0):
                    return response
                fresh = issue_token(
                    username,
                    row.get("role", "viewer"),
                    orig=int(payload.get("orig") or 0) or None,
                    cfg=cfg,
                )
            _set_session_cookie(response, fresh)
        except Exception as exc:  # noqa: BLE001
            logger.warning("会话续期失败（不影响本次请求）: %s", exc)
        return response


# ── 接口：会话 ────────────────────────────────────────────
@admin_auth_bp.route("/me", methods=["GET"])
def admin_me():
    if not auth_required():
        return jsonify({"auth_enabled": False, "username": "local", "role": "admin"})
    user, _payload, err, code = _resolve_session()
    if not user:
        if code == "AUTH_STORE_ERROR":
            return _err(err or "用户数据文件异常，请联系管理员检查服务端日志", 500, code)
        if users_file().exists():
            # 即使请求未携带 Cookie，也校验存储可读性，让首屏直接暴露存储异常而非等登录提交才报错
            load_users()
        return _err(err or "请先登录", 401, code or "AUTH_REQUIRED")
    g.admin_user = user
    return jsonify(
        {
            "auth_enabled": True,
            "username": user["username"],
            "role": user.get("role", "viewer"),
            "must_change_password": bool(user.get("must_change_password")),
        }
    )


@admin_auth_bp.route("/login", methods=["POST"])
def admin_login():
    if not auth_required():
        return _err("当前未启用管理面板登录", 400, "AUTH_DISABLED")
    ip = _client_ip()
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return _err("请求格式错误", 400, "BAD_REQUEST")
    username = str(body.get("username") or "").strip()[:64]
    raw_pwd = body.get("password")
    password = raw_pwd if isinstance(raw_pwd, str) else ""

    if login_blocked(ip, username):
        return _err("失败次数过多，请 10 分钟后再试", 429, "LOCKED")

    cfg = load_users()
    row = next((u for u in cfg.get("users", []) if u.get("username") == username), None)
    if not row:
        verify_pwd(password, _dummy_hash())
        record_fail(ip, username)
        audit(username or "(空)", "login_failed", username, f"来源 {ip}", ip)
        return _err("用户名或密码错误", 401, "BAD_CREDENTIALS")

    if not verify_pwd(password, row.get("pwd_hash", "")):
        record_fail(ip, username)
        audit(username or "(空)", "login_failed", username, f"来源 {ip}", ip)
        return _err("用户名或密码错误", 401, "BAD_CREDENTIALS")

    clear_fail(ip, username)
    token = issue_token(username, row.get("role", "viewer"), cfg=cfg)
    audit(row, "login", username, f"来源 {ip}", ip)
    resp = jsonify(
        {
            "ok": True,
            "username": username,
            "role": row.get("role", "viewer"),
            "auth_enabled": True,
            "must_change_password": needs_password_change(row),
        }
    )
    return _set_session_cookie(resp, token)


@admin_auth_bp.route("/logout", methods=["POST"])
def admin_logout():
    if not auth_required():
        return jsonify({"ok": True})
    user = _current_user()
    if user:
        audit(user, "logout", user.get("username", ""), f"来源 {_client_ip()}", _client_ip())
    return _delete_session_cookie(jsonify({"ok": True}))


@admin_auth_bp.route("/password", methods=["POST"])
def admin_change_password():
    if not auth_required():
        return _err("当前运行模式未启用登录密码", 400, "AUTH_DISABLED")
    user = _current_user()
    if not user:
        return _err("请先登录", 401, "AUTH_REQUIRED")
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return _err("请求格式错误", 400, "BAD_REQUEST")
    raw_old = body.get("old_password")
    raw_new = body.get("new_password")
    old_password = raw_old if isinstance(raw_old, str) else ""
    new_password = raw_new if isinstance(raw_new, str) else ""
    if len(new_password) < PASSWORD_MIN or not new_password.strip():
        return _err(f"新密码至少 {PASSWORD_MIN} 位且不能全为空白", 400, "WEAK_PASSWORD")
    if new_password == old_password:
        return _err("新密码不能与原密码相同", 400, "SAME_PASSWORD")

    with _users_lock:
        cfg = load_users()
        row = next((u for u in cfg.get("users", []) if u.get("username") == user["username"]), None)
        if not row or not verify_pwd(old_password, row.get("pwd_hash", "")):
            return _err("原密码不正确", 400, "BAD_PASSWORD")

        row["pwd_hash"] = make_hash(new_password)
        row["must_change_password"] = False
        row["sv"] = _user_sv(row) + 1
        save_users(cfg)

    if row.get("role") == "admin":
        clear_initial_password_file()
    audit(row, "change_password", user["username"], f"来源 {_client_ip()}", _client_ip())
    resp = jsonify({"ok": True, "relogin_required": True})
    return _delete_session_cookie(resp)


@admin_auth_bp.route("/sessions/revoke", methods=["POST"])
def admin_revoke_sessions():
    if not auth_required():
        return _err("当前运行模式未启用登录会话", 400, "AUTH_DISABLED")
    user = _current_user()
    if not user:
        return _err("请先登录", 401, "AUTH_REQUIRED")
    if user.get("local"):
        return _err("当前运行模式未启用登录会话", 400, "AUTH_DISABLED")
    revoke_sessions(user["username"])
    audit(user, "revoke_sessions", user["username"], f"来源 {_client_ip()}", _client_ip())
    resp = jsonify({"ok": True, "relogin_required": True})
    return _delete_session_cookie(resp)


# ── 接口：用户管理（admin） ────────────────────────────────
def _require_admin():
    if not auth_required():
        return None, _err("当前未启用管理面板登录", 400, "AUTH_DISABLED")
    user = _current_user()
    if not user:
        return None, _err("请先登录", 401, "AUTH_REQUIRED")
    if user.get("role") != "admin":
        return None, _err("需要管理员权限", 403, "FORBIDDEN")
    return user, None


def _public_user(u: dict) -> dict:
    return {"username": u.get("username", ""), "role": u.get("role", "viewer")}


def _valid_username(name: str) -> bool:
    return bool(name and name not in (".", "..") and USERNAME_RE.fullmatch(name))


@admin_auth_bp.route("/users", methods=["GET"])
def admin_list_users():
    _user, err = _require_admin()
    if err:
        return err
    cfg = load_users()
    return jsonify({"users": [_public_user(u) for u in cfg.get("users", [])]})


@admin_auth_bp.route("/users", methods=["POST"])
def admin_add_user():
    actor, err = _require_admin()
    if err:
        return err
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return _err("请求格式错误", 400, "BAD_REQUEST")
    username = str(body.get("username") or "").strip()
    raw_pwd = body.get("password")
    password = raw_pwd if isinstance(raw_pwd, str) else ""
    raw_role = body.get("role", "viewer")
    if raw_role is None or raw_role == "":
        role = "viewer"
    elif isinstance(raw_role, str):
        role = raw_role.strip() or "viewer"
    else:
        return _err("角色只能是 admin 或 viewer", 400, "BAD_ROLE")

    if not _valid_username(username):
        return _err(f"用户名仅支持 1-{USERNAME_MAX} 位字母、数字、._@-", 400, "BAD_USERNAME")
    if len(password) < PASSWORD_MIN or not password.strip():
        return _err(f"密码至少 {PASSWORD_MIN} 位且不能全为空白", 400, "WEAK_PASSWORD")
    if role not in ("admin", "viewer"):
        return _err("角色只能是 admin 或 viewer", 400, "BAD_ROLE")

    with _users_lock:
        cfg = load_users()
        if any(str(u.get("username", "")).lower() == username.lower() for u in cfg.get("users", [])):
            return _err("用户名已存在", 409, "USER_EXISTS")
        cfg.setdefault("users", []).append(
            {
                "username": username,
                "role": role,
                "pwd_hash": make_hash(password),
                "sv": secrets.randbelow(1 << 30),
                "must_change_password": False,
            }
        )
        save_users(cfg)

    audit(actor, "add_user", username, f"角色={role}；来源 {_client_ip()}", _client_ip())
    return jsonify({"ok": True, "user": {"username": username, "role": role}}), 201


@admin_auth_bp.route("/users/<username>", methods=["PATCH"])
def admin_update_user(username: str):
    actor, err = _require_admin()
    if err:
        return err
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return _err("请求格式错误", 400, "BAD_REQUEST")

    changed_pwd = changed_role = False
    new_role = None
    password = body.get("password")
    role = body.get("role")

    if password is not None and password != "":
        if not isinstance(password, str):
            return _err("请求格式错误", 400, "BAD_REQUEST")
        if len(password) < PASSWORD_MIN or not password.strip():
            return _err(f"密码至少 {PASSWORD_MIN} 位且不能全为空白", 400, "WEAK_PASSWORD")

    if role is not None and role != "":
        if not isinstance(role, str):
            return _err("角色只能是 admin 或 viewer", 400, "BAD_ROLE")
        new_role = role.strip()
        if new_role not in ("admin", "viewer"):
            return _err("角色只能是 admin 或 viewer", 400, "BAD_ROLE")

    with _users_lock:
        cfg = load_users()
        users = cfg.get("users", [])
        target = next((u for u in users if u.get("username") == username), None)
        if not target:
            return _err("用户不存在", 404, "USER_NOT_FOUND")

        if password is not None and password != "":
            target["pwd_hash"] = make_hash(password)
            target["must_change_password"] = False
            changed_pwd = True

        if new_role and new_role != target.get("role"):
            if target.get("role") == "admin":
                admins = [u for u in users if u.get("role") == "admin"]
                if len(admins) <= 1:
                    return _err("至少保留一个管理员", 400, "LAST_ADMIN")
            target["role"] = new_role
            changed_role = True

        if changed_pwd or changed_role:
            target["sv"] = _user_sv(target) + 1
            save_users(cfg)

        target_role = target.get("role", "viewer")
        target_name = target.get("username", username)

    if changed_pwd or changed_role:
        parts = []
        if changed_pwd:
            parts.append("改密码")
        if changed_role:
            parts.append(f"改角色→{new_role}")
        audit(actor, "update_user", username, "、".join(parts) + f"；来源 {_client_ip()}", _client_ip())
        if changed_pwd and target_role == "admin":
            clear_initial_password_file()

    self_changed = bool((changed_pwd or changed_role) and username == actor.get("username"))
    resp = jsonify(
        {
            "ok": True,
            "username": target_name,
            "role": target_role,
            "sessions_revoked": bool(changed_pwd or changed_role),
            "relogin_required": self_changed,
        }
    )
    if self_changed:
        _delete_session_cookie(resp)
    return resp


@admin_auth_bp.route("/users/<username>", methods=["DELETE"])
def admin_delete_user(username: str):
    actor, err = _require_admin()
    if err:
        return err

    with _users_lock:
        cfg = load_users()
        users = cfg.get("users", [])
        target = next((u for u in users if u.get("username") == username), None)
        if not target:
            return _err("用户不存在", 404, "USER_NOT_FOUND")
        if username == actor.get("username"):
            return _err("不能删除当前登录用户", 400, "SELF_DELETE")
        if target.get("role") == "admin":
            admins = [u for u in users if u.get("role") == "admin"]
            if len(admins) <= 1:
                return _err("至少保留一个管理员", 400, "LAST_ADMIN")
        cfg["users"] = [u for u in users if u.get("username") != username]
        save_users(cfg)

    if username == DEFAULT_ADMIN_USERNAME:
        clear_initial_password_file()
    audit(actor, "delete_user", username, f"来源 {_client_ip()}", _client_ip())
    return jsonify({"ok": True})


@admin_auth_bp.route("/audit", methods=["GET"])
def admin_read_audit():
    _actor, err = _require_admin()
    if err:
        return err
    limit = request.args.get("limit", "200")
    try:
        limit_val = int(limit)
    except ValueError:
        limit_val = 200
    return jsonify({"items": read_audit(limit_val)})


# ── CLI：忘记密码时的重置入口 ──────────────────────────────
def _cli_reset_password(argv: list[str]) -> int:
    import argparse

    parser = argparse.ArgumentParser(prog="python -m backend.admin_auth")
    sub = parser.add_subparsers(dest="cmd")

    p_reset = sub.add_parser("reset-password", help="重置指定用户密码并吊销其会话")
    p_reset.add_argument("username", nargs="?", default="admin")
    p_reset.add_argument("--password", default="")
    sub.add_parser("list-users", help="列出用户")

    args = parser.parse_args(argv)
    if args.cmd == "list-users":
        cfg = load_users()
        for u in cfg.get("users", []):
            print(f"{u.get('username')}\t{u.get('role', 'viewer')}\tsv={_user_sv(u)}")
        return 0
    if args.cmd == "reset-password":
        if args.password:
            pwd = args.password
            if len(pwd) < PASSWORD_MIN or not pwd.strip():
                print(f"密码至少 {PASSWORD_MIN} 位且不能全为空白", file=sys.stderr)
                return 1
            must_change = False
        else:
            pwd = secrets.token_urlsafe(12)
            must_change = True

        with _users_lock:
            cfg = load_users()
            row = next((u for u in cfg.get("users", []) if u.get("username") == args.username), None)
            if not row:
                print(f"用户不存在: {args.username}", file=sys.stderr)
                return 1
            row["pwd_hash"] = make_hash(pwd)
            row["must_change_password"] = must_change
            row["sv"] = _user_sv(row) + 1
            save_users(cfg)
            is_admin = row.get("role") == "admin"

        if is_admin:
            clear_initial_password_file()
        print(f"已重置 {args.username} 的密码：{pwd}")
        print("该用户所有已登录会话已失效，请登录后立即修改密码。")
        return 0
    parser.print_help()
    return 1


if __name__ == "__main__":
    raise SystemExit(_cli_reset_password(sys.argv[1:]))
