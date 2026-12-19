"""管理面板登录认证模块（仅服务端部署形态启用）。

参考 workbuddy-manager 的管理端鉴权实现，适配本项目的 Flask + 原生 JS SPA 架构：

- 密码哈希：PBKDF2-SHA256（260000 次迭代 + 随机 salt）
- 用户存储：data/users.json（原子写入 + 0600，损坏拒绝自动重建）
- 会话：HMAC-SHA256 签名的无状态 Cookie（HttpOnly / SameSite=Lax / Secure 自适应），
  载荷 {u, r, sv, iat, orig, exp}：iat 控制滑动闲置超时，orig 控制绝对寿命，
  sv 会话版本号实现改密 / 改角色 / 吊销后旧 Cookie 立即失效
- 登录防爆破：按 IP + 按用户名双维度，5 次失败锁定 10 分钟
- 审计：data/auth_audit.jsonl（追加写入，旁路失败不影响请求）
- 首次引导：优先 WMP_ADMIN_PASSWORD → ADMIN_PASSWORD 环境变量 / 旧设置项 admin_password
  （平滑迁移，并清空设置文件中的明文）→ 内置默认账号 admin / xadmin999。
  仍在使用默认密码的账号会带 must_change_password 标记，登录页自动预填默认凭据，
  登录后前端弹窗引导修改密码（改密后标记自动清除）

运行形态判定见 auth_required()：桌面版（pywebview / 本地回环）免登录，
服务端部署（app_mp.py / 非回环监听 / WMP_SERVER_MODE=1）强制登录。
"""

from __future__ import annotations

import base64
import functools
import hashlib
import hmac
import json
import logging
import os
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
PASSWORD_MIN = 8

# 默认管理员账号 / 密码（首次启动引导用；登录页默认填充并在登录后引导修改）
DEFAULT_ADMIN_USERNAME = "admin"
DEFAULT_ADMIN_PASSWORD = "xadmin999"

MAX_FAILS = 5
LOCK_SECONDS = 600
MAX_TRACKED = 5000

_DEFAULT_PBKDF2_ITERS = 260000

admin_auth_bp = Blueprint("admin_auth", __name__, url_prefix="/api/admin")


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


# ── 运行形态判定 ──────────────────────────────────────────
def auth_required() -> bool:
    """当前进程是否需要登录认证。

    优先级：WMP_AUTH_ENABLED 显式覆盖 > WMP_SERVER_MODE=1 > USE_PYWEBVIEW=1（免登录）> 默认免登录
    """
    override = os.environ.get("WMP_AUTH_ENABLED", "").strip().lower()
    if override in ("1", "true", "yes", "on"):
        return True
    if override in ("0", "false", "no", "off"):
        return False
    if os.environ.get("WMP_SERVER_MODE", "").strip() == "1":
        return True
    if os.environ.get("USE_PYWEBVIEW", "").strip() == "1":
        return False
    return False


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
    """账号是否仍在使用默认密码（或显式标记为必须修改）。

    兼容旧 users.json：无 must_change_password 字段时按「哈希是否仍匹配默认密码」判定。
    """
    flag = row.get("must_change_password")
    if flag is not None:
        return bool(flag)
    return verify_pwd(DEFAULT_ADMIN_PASSWORD, str(row.get("pwd_hash") or ""))


def default_login_prefill() -> dict | None:
    """仍有管理员账号在使用默认密码时，返回登录页预填凭据（用于首次登录默认填充）。"""
    try:
        cfg = load_users()
    except Exception:  # noqa: BLE001
        return None
    for u in cfg.get("users", []):
        if u.get("role") == "admin" and needs_password_change(u):
            name = str(u.get("username") or "").strip()
            if name:
                return {"username": name, "password": DEFAULT_ADMIN_PASSWORD}
    return None


# ── 原子写与权限 ──────────────────────────────────────────
def _restrict_permissions(path) -> None:
    try:
        os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
    except OSError:
        pass


def _atomic_write_text(target: Path, text: str) -> None:
    """临时文件 → fsync → os.replace，保证读者只见旧内容或新内容。"""
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.tmp")
    try:
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    except OSError:
        fd = None
    try:
        if fd is not None:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(text)
                fh.flush()
                os.fsync(fh.fileno())
        else:
            tmp.write_text(text, encoding="utf-8")
        _restrict_permissions(tmp)
        os.replace(tmp, target)
        _restrict_permissions(target)
    except OSError:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


# ── 用户存储 ──────────────────────────────────────────────
def _legacy_settings_path() -> Path:
    return Path(config.APP_SETTINGS_FILE)


def _legacy_password() -> str:
    """旧配置来源：环境变量 ADMIN_PASSWORD 或设置文件里的明文 admin_password。"""
    env_pwd = os.environ.get("ADMIN_PASSWORD", "").strip()
    if env_pwd:
        return env_pwd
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


def load_users() -> dict:
    """读取 users.json。

    文件不存在 → 首次启动引导；文件存在但损坏 / 结构异常 → 抛错并保留现场，
    绝不自动重建（否则会静默清空全部账号并生成新密码）。
    """
    path = users_file()
    if not path.exists():
        return bootstrap_users()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(
            f"用户文件损坏，拒绝自动重建以保护现场：{path}（{exc}）。"
            "请先备份该文件；若确需重置，手动删除该文件后重启。"
        ) from exc
    if not isinstance(data, dict) or not isinstance(data.get("users"), list):
        raise RuntimeError(f"用户文件结构异常：{path}")
    if not data.get("secret"):
        raise RuntimeError(f"用户文件缺少 secret：{path}")
    return data


def save_users(data: dict) -> None:
    payload = json.dumps(data, ensure_ascii=False, indent=2)
    _atomic_write_text(users_file(), payload)


def _write_initial_password_file(pwd: str) -> None:
    try:
        target = initial_password_file()
        target.parent.mkdir(parents=True, exist_ok=True)
        fd = None
        try:
            fd = os.open(str(target), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        except OSError:
            fd = None
        if fd is not None:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(f"{pwd}\n")
        else:
            target.write_text(f"{pwd}\n", encoding="utf-8")
        _restrict_permissions(target)
    except OSError:
        pass


def clear_initial_password_file() -> None:
    try:
        initial_password_file().unlink(missing_ok=True)
    except OSError:
        pass


def bootstrap_users() -> dict:
    """首次启动：创建 admin 用户。

    密码来源优先级：WMP_ADMIN_PASSWORD > 旧 ADMIN_PASSWORD / 设置项 > 内置默认密码 xadmin999。
    使用默认密码创建的账号带 must_change_password=True，登录页自动预填并引导改密。
    旧密码迁移后清空设置文件中的明文副本。
    """
    username = (os.environ.get("WMP_ADMIN_USERNAME") or DEFAULT_ADMIN_USERNAME).strip() or DEFAULT_ADMIN_USERNAME
    explicit = os.environ.get("WMP_ADMIN_PASSWORD", "").strip()
    legacy = "" if explicit else _legacy_password()
    using_default = not (explicit or legacy)
    pwd = explicit or legacy or DEFAULT_ADMIN_PASSWORD

    data = {
        "version": 1,
        "secret": secrets.token_hex(32),
        "users": [
            {
                "username": username,
                "role": "admin",
                "pwd_hash": make_hash(pwd),
                "sv": 0,
                "must_change_password": using_default,
            }
        ],
    }
    save_users(data)

    if legacy:
        _clear_legacy_setting_password()
        logger.info("已用旧 ADMIN_PASSWORD 初始化管理员账号 %s（明文设置项已清理）", username)

    if using_default:
        logger.warning("已使用默认管理员账号 %s 与默认密码初始化，请登录后立即修改默认密码", username)
        try:
            print("=" * 60, file=sys.stderr)
            print("[WeChat MP Tools] 已使用内置默认管理员账号", file=sys.stderr)
            print(f"  用户名: {username}（默认密码已启用，登录后请立即修改）", file=sys.stderr)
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


def issue_token(username: str, role: str = "", *, orig: int | None = None) -> str:
    """签发会话 Cookie（登录与滑动续期共用）。

    iat：本次签发/续期时刻（滑动基准）；orig：首次登录时刻（绝对上限基准，续期不延长）；
    sv：用户当前会话版本号，改密 / 改角色 / 吊销后旧 Cookie 立即失效。
    """
    now = int(time.time())
    started = int(orig or now)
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
    resp.delete_cookie(COOKIE_NAME, path="/")
    return resp


def _client_ip() -> str:
    if _truthy(os.environ.get("WMP_TRUST_PROXY", "")):
        xff = request.headers.get("X-Forwarded-For", "")
        if xff:
            return xff.split(",")[0].strip()
    return request.remote_addr or "unknown"


# ── 登录防爆破 ────────────────────────────────────────────
_fail: dict[str, list] = {}
_user_fail: dict[str, list] = {}
_lock_guard = threading.Lock()


def _prune(store: dict[str, list]) -> None:
    if len(store) <= MAX_TRACKED:
        return
    now = time.time()
    expired = [k for k, v in store.items() if (now - v[1]) >= LOCK_SECONDS]
    if not expired:
        return
    for k in sorted(expired, key=lambda k: store[k][1]):
        store.pop(k, None)


def login_blocked(ip: str, username: str | None = None) -> bool:
    now = time.time()
    with _lock_guard:
        cnt, first = _fail.get(ip, [0, 0.0])
        if cnt >= MAX_FAILS and (now - first) < LOCK_SECONDS:
            return True
        if username:
            ucnt, ufirst = _user_fail.get(username.lower(), [0, 0.0])
            if ucnt >= MAX_FAILS and (now - ufirst) < LOCK_SECONDS:
                return True
    return False


def record_fail(ip: str, username: str | None = None) -> None:
    now = time.time()
    with _lock_guard:
        cnt, first = _fail.get(ip, [0, now])
        if (now - first) >= LOCK_SECONDS:
            cnt, first = 0, now
        _fail[ip] = [cnt + 1, first]
        if username:
            key = username.lower()
            ucnt, ufirst = _user_fail.get(key, [0, now])
            if (now - ufirst) >= LOCK_SECONDS:
                ucnt, ufirst = 0, now
            _user_fail[key] = [ucnt + 1, ufirst]
        _prune(_fail)
        _prune(_user_fail)


def clear_fail(ip: str, username: str | None = None) -> None:
    with _lock_guard:
        _fail.pop(ip, None)
        if username:
            _user_fail.pop(username.lower(), None)


def _reset_runtime_state() -> None:
    """清空内存态（防爆破计数），供测试使用。"""
    with _lock_guard:
        _fail.clear()
        _user_fail.clear()


# ── 审计日志 ──────────────────────────────────────────────
_audit_lock = threading.Lock()


def audit(actor, action: str, target: str = "", detail: str = "", ip: str = "") -> None:
    """追加一条管理端审计日志；旁路操作，任何异常都不影响请求。"""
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
            with open(path, "a", encoding="utf-8") as fh:
                fh.write(line + "\n")
    except Exception:  # noqa: BLE001
        pass


def read_audit(limit: int = 200) -> list[dict]:
    limit = max(1, min(int(limit or 200), 500))
    try:
        path = audit_file()
        if not path.exists():
            return []
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        out = []
        for line in reversed(lines[-limit:]):
            try:
                obj = json.loads(line)
                if isinstance(obj, dict):
                    out.append(obj)
            except Exception:
                continue
        return out
    except Exception:
        return []


# ── 会话解析 ──────────────────────────────────────────────
def _resolve_session():
    """从请求 Cookie 解析当前会话。

    返回 (user, payload, error_message, error_code)；
    用户不存在 / sv 不匹配 / 闲置超时 / 绝对过期一律视为未登录。
    """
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
_PUBLIC_API_PREFIXES = (
    "/api/articles/rss",
    "/api/articles/avatars/",
    "/api/articles/serve-file/",
)

# viewer（只读角色）可访问的 GET 前缀；未命中一律 403（新增接口默认仅 admin）
_VIEWER_GET_PREFIXES = (
    "/api/admin/",
    "/api/accounts",
    "/api/articles/list/",
    "/api/articles/history",
    "/api/account-pool",
    "/api/auth/status",
    "/api/douyin-auth/status",
    "/api/xhs-auth/status",
    "/api/bilibili-auth/status",
    "/api/kuaishou-auth/status",
    "/api/capabilities",
)


def _viewer_allowed(path: str, method: str) -> bool:
    if method not in ("GET", "HEAD"):
        return False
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
    if path in ("/api/admin/login", "/api/admin/me") or path == "/api/capabilities":
        return None
    if any(path.startswith(prefix) for prefix in _PUBLIC_API_PREFIXES):
        return None

    user, payload, err, code = _resolve_session()
    if not user:
        status = 500 if code == "AUTH_STORE_ERROR" else 401
        return _err(err or "请先登录", status, code or "AUTH_REQUIRED")

    g.admin_user = user
    if user.get("role") != "admin":
        # /api/admin/* 内部自行区分：me/logout/password/sessions 允许本人操作，
        # users / audit 等管理接口在蓝图里要求 admin；其余业务接口走只读白名单。
        if not path.startswith("/api/admin/") and not _viewer_allowed(path, request.method):
            return _err("需要管理员权限", 403, "FORBIDDEN")

    if payload is not None and needs_renewal(payload):
        g._admin_renew = payload
    return None


def init_admin_auth(app):
    """注册管理登录蓝图与全局门禁/续期中间件（替代旧的 Basic Auth 实现）。"""
    if "admin_auth" not in app.blueprints:
        app.register_blueprint(admin_auth_bp)

    @app.before_request
    def _check_admin_auth():
        return _admin_gate()

    @app.after_request
    def _renew_admin_session(response):
        payload = getattr(g, "_admin_renew", None)
        if payload:
            try:
                fresh = issue_token(
                    str(payload.get("u") or ""),
                    "",
                    orig=int(payload.get("orig") or 0) or None,
                )
                _set_session_cookie(response, fresh)
            except Exception as exc:  # noqa: BLE001
                # 续期失败不影响本次请求
                logger.warning("会话续期失败（不影响本次请求）: %s", exc)
        return response


# ── 接口：会话 ────────────────────────────────────────────
@admin_auth_bp.route("/me", methods=["GET"])
def admin_me():
    if not auth_required():
        return jsonify({"auth_enabled": False, "username": "local", "role": "admin"})
    user, _payload, err, code = _resolve_session()
    if not user:
        extra = {}
        prefill = default_login_prefill()
        if prefill:
            # 仅当仍有管理员使用默认密码时下发；前端登录页据此默认填充账号与密码
            extra["default_login"] = prefill
        if code == "AUTH_STORE_ERROR":
            return _err(err or "用户数据文件异常，请联系管理员检查服务端日志", 500, code, **extra)
        return _err(err or "请先登录", 401, code or "AUTH_REQUIRED", **extra)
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
    ip = _client_ip()
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return _err("请求格式错误", 400, "BAD_REQUEST")
    username = str(body.get("username", "")).strip()[:64]
    password = str(body.get("password", ""))

    if login_blocked(ip, username):
        return _err("失败次数过多，请 10 分钟后再试", 429, "LOCKED")

    cfg = load_users()
    row = next((u for u in cfg.get("users", []) if u.get("username") == username), None)
    if not row or not verify_pwd(password, row.get("pwd_hash", "")):
        record_fail(ip, username)
        audit(username or "(空)", "login_failed", username, f"来源 {ip}", ip)
        return _err("用户名或密码错误", 401, "BAD_CREDENTIALS")

    clear_fail(ip, username)
    token = issue_token(username, row.get("role", "viewer"))
    audit(row, "login", username, f"来源 {ip}", ip)
    resp = jsonify(
        {
            "ok": True,
            "username": username,
            "role": row.get("role", "viewer"),
            "auth_enabled": auth_required(),
            "must_change_password": needs_password_change(row),
        }
    )
    return _set_session_cookie(resp, token)


@admin_auth_bp.route("/logout", methods=["POST"])
def admin_logout():
    user = _current_user()
    if user:
        audit(user, "logout", user.get("username", ""), f"来源 {_client_ip()}", _client_ip())
    return _delete_session_cookie(jsonify({"ok": True}))


@admin_auth_bp.route("/password", methods=["POST"])
def admin_change_password():
    if not auth_required():
        return _err("当前运行模式无需登录密码", 400, "AUTH_DISABLED")
    user = _current_user()
    if not user:
        return _err("请先登录", 401, "AUTH_REQUIRED")
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return _err("请求格式错误", 400, "BAD_REQUEST")
    old_password = str(body.get("old_password", ""))
    new_password = str(body.get("new_password", ""))
    if len(new_password) < PASSWORD_MIN:
        return _err(f"新密码至少 {PASSWORD_MIN} 位", 400, "WEAK_PASSWORD")
    if new_password == DEFAULT_ADMIN_PASSWORD:
        return _err("新密码不能使用默认密码", 400, "DEFAULT_PASSWORD")
    if new_password == old_password:
        return _err("新密码不能与原密码相同", 400, "SAME_PASSWORD")

    cfg = load_users()
    row = next((u for u in cfg.get("users", []) if u.get("username") == user["username"]), None)
    if not row or not verify_pwd(old_password, row.get("pwd_hash", "")):
        return _err("原密码不正确", 400, "BAD_PASSWORD")

    row["pwd_hash"] = make_hash(new_password)
    row["must_change_password"] = False
    row["sv"] = _user_sv(row) + 1
    save_users(cfg)
    if user["username"] == "admin":
        clear_initial_password_file()
    audit(row, "change_password", user["username"], f"来源 {_client_ip()}", _client_ip())
    resp = jsonify({"ok": True, "relogin_required": True})
    return _delete_session_cookie(resp)


@admin_auth_bp.route("/sessions/revoke", methods=["POST"])
def admin_revoke_sessions():
    user = _current_user()
    if not user:
        return _err("请先登录", 401, "AUTH_REQUIRED")
    if getattr(user, "local", False):
        return _err("当前运行模式无需登录会话", 400, "AUTH_DISABLED")
    revoke_sessions(user["username"])
    audit(user, "revoke_sessions", user["username"], f"来源 {_client_ip()}", _client_ip())
    resp = jsonify({"ok": True, "relogin_required": True})
    return _delete_session_cookie(resp)


# ── 接口：用户管理（admin） ────────────────────────────────
def _require_admin():
    user = _current_user()
    if not user:
        return None, _err("请先登录", 401, "AUTH_REQUIRED")
    if user.get("role") != "admin":
        return None, _err("需要管理员权限", 403, "FORBIDDEN")
    return user, None


def _public_user(u: dict) -> dict:
    return {"username": u.get("username", ""), "role": u.get("role", "viewer")}


def _valid_username(name: str) -> bool:
    return bool(name) and len(name) <= USERNAME_MAX and not any(ch.isspace() for ch in name)


@admin_auth_bp.route("/users", methods=["GET"])
def admin_list_users():
    user, err = _require_admin()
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
    username = str(body.get("username", "")).strip()
    password = str(body.get("password", ""))
    role = str(body.get("role", "viewer")).strip() or "viewer"
    if not _valid_username(username):
        return _err(f"用户名不合法（1-{USERNAME_MAX} 位且不能含空白字符）", 400, "BAD_USERNAME")
    if len(password) < PASSWORD_MIN:
        return _err(f"密码至少 {PASSWORD_MIN} 位", 400, "WEAK_PASSWORD")
    if role not in ("admin", "viewer"):
        return _err("角色只能是 admin 或 viewer", 400, "BAD_ROLE")

    cfg = load_users()
    if any(u.get("username") == username for u in cfg.get("users", [])):
        return _err("用户名已存在", 409, "USER_EXISTS")
    cfg.setdefault("users", []).append(
        {
            "username": username,
            "role": role,
            "pwd_hash": make_hash(password),
            # 随机初始 sv：删号重建后旧 Cookie 不会复活
            "sv": secrets.randbelow(1 << 30),
            "must_change_password": password == DEFAULT_ADMIN_PASSWORD,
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

    cfg = load_users()
    users = cfg.get("users", [])
    target = next((u for u in users if u.get("username") == username), None)
    if not target:
        return _err("用户不存在", 404, "USER_NOT_FOUND")

    changed_pwd = changed_role = False
    password = body.get("password")
    if password:
        password = str(password)
        if len(password) < PASSWORD_MIN:
            return _err(f"密码至少 {PASSWORD_MIN} 位", 400, "WEAK_PASSWORD")
        target["pwd_hash"] = make_hash(password)
        target["must_change_password"] = password == DEFAULT_ADMIN_PASSWORD
        changed_pwd = True
    role = body.get("role")
    if role and role != target.get("role"):
        if role not in ("admin", "viewer"):
            return _err("角色只能是 admin 或 viewer", 400, "BAD_ROLE")
        if target.get("role") == "admin":
            admins = [u for u in users if u.get("role") == "admin"]
            if len(admins) <= 1:
                return _err("至少保留一个管理员", 400, "LAST_ADMIN")
        target["role"] = role
        changed_role = True

    if changed_pwd or changed_role:
        target["sv"] = _user_sv(target) + 1
        save_users(cfg)
        parts = []
        if changed_pwd:
            parts.append("改密码")
        if changed_role:
            parts.append(f"改角色→{role}")
        audit(actor, "update_user", username, "、".join(parts) + f"；来源 {_client_ip()}", _client_ip())
        if changed_pwd and username == "admin":
            clear_initial_password_file()
    else:
        save_users(cfg)

    self_changed = bool((changed_pwd or changed_role) and username == actor.get("username"))
    return jsonify(
        {
            "ok": True,
            "username": target.get("username", username),
            "role": target.get("role", "viewer"),
            "sessions_revoked": bool(changed_pwd or changed_role),
            "relogin_required": self_changed,
        }
    )


@admin_auth_bp.route("/users/<username>", methods=["DELETE"])
def admin_delete_user(username: str):
    actor, err = _require_admin()
    if err:
        return err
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
    if username == "admin":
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

    p_add = sub.add_parser("enable-auth", help="（预留）")
    del p_add
    p_reset = sub.add_parser("reset-password", help="重置指定用户密码并吊销其会话")
    p_reset.add_argument("username", nargs="?", default="admin")
    p_reset.add_argument("--password", default="")
    p_list = sub.add_parser("list-users", help="列出用户")

    args = parser.parse_args(argv)
    if args.cmd == "list-users":
        cfg = load_users()
        for u in cfg.get("users", []):
            print(f"{u.get('username')}\t{u.get('role', 'viewer')}\tsv={_user_sv(u)}")
        return 0
    if args.cmd == "reset-password":
        cfg = load_users()
        row = next((u for u in cfg.get("users", []) if u.get("username") == args.username), None)
        if not row:
            print(f"用户不存在: {args.username}", file=sys.stderr)
            return 1
        pwd = args.password.strip() or secrets.token_urlsafe(9)
        row["pwd_hash"] = make_hash(pwd)
        row["must_change_password"] = pwd == DEFAULT_ADMIN_PASSWORD
        row["sv"] = _user_sv(row) + 1
        save_users(cfg)
        if args.username == "admin":
            clear_initial_password_file()
        print(f"已重置 {args.username} 的密码：{pwd}")
        print("该用户所有已登录会话已失效，请登录后立即修改密码。")
        return 0
    parser.print_help()
    return 1


if __name__ == "__main__":
    raise SystemExit(_cli_reset_password(sys.argv[1:]))
