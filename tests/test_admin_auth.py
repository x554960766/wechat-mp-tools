import json
import os
import stat
import threading
import time

import pytest
from flask import Flask, jsonify

from backend import admin_auth, config


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(config, "APP_SETTINGS_FILE", tmp_path / "app_settings.json")
    monkeypatch.setattr(admin_auth, "_in_docker", lambda: False)
    monkeypatch.setattr(admin_auth.sys, "frozen", False, raising=False)
    monkeypatch.setenv("WMP_PBKDF2_ITERS", "1000")
    monkeypatch.setenv("WMP_AUTH_ENABLED", "1")
    monkeypatch.setenv("WMP_ADMIN_PASSWORD", "admin-pass-123")
    for key in (
        "ADMIN_PASSWORD",
        "WMP_ADMIN_USERNAME",
        "WMP_USERS_FILE",
        "WMP_SESSION_DAYS",
        "WMP_SESSION_IDLE_HOURS",
        "WMP_SECURE_COOKIE",
        "WMP_TRUST_PROXY",
        "WMP_SERVER_MODE",
        "USE_PYWEBVIEW",
    ):
        monkeypatch.delenv(key, raising=False)
    admin_auth._reset_runtime_state()
    return tmp_path


def _make_app():
    app = Flask(__name__)
    admin_auth.init_admin_auth(app)

    @app.route("/healthz")
    def healthz():
        return jsonify({"status": "ok"})

    @app.route("/api/capabilities")
    def capabilities():
        return jsonify({"mode": "full"})

    @app.route("/api/ping")
    def ping():
        return jsonify({"pong": True})

    @app.route("/api/settings")
    def settings():
        return jsonify({"page_size": 10})

    @app.route("/api/accounts", methods=["GET", "POST"])
    def accounts():
        return jsonify({"ok": True})

    @app.route("/api/accounts/<fakeid>", methods=["DELETE"])
    def account_delete(fakeid):
        return jsonify({"ok": True})

    @app.route("/api/accounts/user-mps")
    def accounts_user_mps():
        return jsonify({"mps": []})

    @app.route("/api/accounts/rss-subscriptions")
    def accounts_rss_subscriptions():
        return jsonify([])

    @app.route("/api/accounts/rss-upload-log")
    def accounts_rss_upload_log():
        return jsonify({"logs": []})

    @app.route("/api/account-pool")
    def account_pool_list():
        return jsonify({"accounts": []})

    @app.route("/api/account-pool/summary")
    def account_pool_summary():
        return jsonify({"total": 0})

    @app.route("/api/account-pool/events")
    def account_pool_events():
        return jsonify({"events": []})

    @app.route("/api/auth/status")
    def auth_status():
        return jsonify({"logged_in": False})

    @app.route("/api/transcode/check-ffmpeg")
    def check_ffmpeg():
        return jsonify({"available": True})

    @app.route("/api/version/check")
    def version_check():
        return jsonify({"has_update": False})

    @app.route("/api/articles/rss")
    @app.route("/api/articles/rss/<account>")
    def rss(account=None):
        return jsonify({"items": []})

    @app.route("/api/articles/rss-private")
    def rss_private():
        return jsonify({"secret": True})

    @app.route("/api/articles/avatars/<filename>")
    def avatars(filename):
        return jsonify({"avatar": filename})

    @app.route("/api/articles/serve-file")
    @app.route("/api/articles/serve-file/<path:filepath>")
    def serve_file(filepath=""):
        return jsonify({"file": filepath or "query"})

    @app.route("/api/articles/list/123")
    def article_list():
        return jsonify({"items": []})

    @app.route("/api/articles/history")
    def article_history():
        return jsonify({"items": []})

    @app.route("/api/articles/download", methods=["POST"])
    def article_download():
        return jsonify({"ok": True})

    return app


@pytest.fixture
def app(env):
    return _make_app()


@pytest.fixture
def client(app):
    return app.test_client()


def _login(client, username="admin", password="admin-pass-123"):
    return client.post("/api/admin/login", json={"username": username, "password": password})


def _make_aged_cookie(client, age_hours=5, username="admin", role="admin", sv=0):
    cfg = admin_auth.load_users()
    now = int(time.time())
    orig = now - 86400
    payload = json.dumps(
        {
            "u": username,
            "r": role,
            "sv": sv,
            "iat": now - age_hours * 3600,
            "orig": orig,
            "exp": orig + 7 * 86400,
        }
    )
    token = admin_auth._sign(payload, cfg["secret"])
    client.set_cookie(admin_auth.COOKIE_NAME, token)
    return token


# ── 运行形态与按需启用矩阵 ────────────────────────────────

def test_desktop_and_local_clients_never_enable_auth_by_default(env, app, monkeypatch):
    monkeypatch.delenv("WMP_AUTH_ENABLED", raising=False)
    monkeypatch.setenv("ADMIN_PASSWORD", "configured-in-env")

    # 1. 普通本地源码运行（无 WMP_SERVER_MODE、无 /.dockerenv）
    assert admin_auth.auth_required() is False

    # 2. 桌面 pywebview 模式（即使在 Docker 内模拟也保持免登录）
    monkeypatch.setenv("USE_PYWEBVIEW", "1")
    monkeypatch.setattr(admin_auth, "_in_docker", lambda: True)
    assert admin_auth.auth_required() is False

    # 3. PyInstaller 打包桌面端
    monkeypatch.delenv("USE_PYWEBVIEW", raising=False)
    monkeypatch.setattr(admin_auth.sys, "frozen", True, raising=False)
    assert admin_auth.auth_required() is False

    # 免登录模式下所有写/管理接口一律返回 400 AUTH_DISABLED 且不生成 users.json
    client = app.test_client()
    assert client.get("/api/ping").status_code == 200
    me = client.get("/api/admin/me").get_json()
    assert me == {"auth_enabled": False, "username": "local", "role": "admin"}
    assert client.post("/api/admin/sessions/revoke").status_code == 400
    assert client.post("/api/admin/sessions/revoke").get_json()["code"] == "AUTH_DISABLED"
    assert client.get("/api/admin/users").status_code == 400
    assert client.post("/api/admin/login", json={"username": "admin", "password": "x"}).status_code == 400
    assert client.post("/api/admin/password", json={}).status_code == 400
    assert client.post("/api/admin/logout").status_code == 200
    assert not admin_auth.users_file().exists()


def test_docker_or_server_mode_is_optional_and_opt_in(env, monkeypatch):
    monkeypatch.delenv("WMP_AUTH_ENABLED", raising=False)
    monkeypatch.delenv("WMP_ADMIN_PASSWORD", raising=False)
    monkeypatch.delenv("ADMIN_PASSWORD", raising=False)

    # Docker / 服务端部署但未配置任何密码、users.json 或显式开关 → 默认免登录
    monkeypatch.setattr(admin_auth, "_in_docker", lambda: True)
    assert admin_auth.auth_required() is False

    monkeypatch.setattr(admin_auth, "_in_docker", lambda: False)
    monkeypatch.setenv("WMP_SERVER_MODE", "1")
    assert admin_auth.auth_required() is False

    # 配置 ADMIN_PASSWORD → 自动开启
    monkeypatch.setenv("ADMIN_PASSWORD", "docker-strong-pass")
    assert admin_auth.auth_required() is True

    # 显式 WMP_AUTH_ENABLED=0 可强制关闭
    monkeypatch.setenv("WMP_AUTH_ENABLED", "0")
    assert admin_auth.auth_required() is False

    # 清除显式覆盖与密码后，仅存在 legacy app_settings.json 明文密码 → 自动开启
    monkeypatch.delenv("WMP_AUTH_ENABLED", raising=False)
    monkeypatch.delenv("ADMIN_PASSWORD", raising=False)
    config.APP_SETTINGS_FILE.write_text(json.dumps({"admin_password": "legacy-secret"}), encoding="utf-8")
    admin_auth._reset_runtime_state()
    assert admin_auth.auth_required() is True

    # 清空 legacy 后若已生成 users.json → 保持开启
    config.APP_SETTINGS_FILE.write_text(json.dumps({"admin_password": ""}), encoding="utf-8")
    admin_auth._reset_runtime_state()
    assert admin_auth.auth_required() is False
    admin_auth.users_file().write_text(json.dumps({"version": 1, "secret": "s", "users": []}), encoding="utf-8")
    assert admin_auth.auth_required() is True


# ── 密码、引导与存储安全 ──────────────────────────────────

def test_hash_and_verify():
    stored = admin_auth.make_hash("s3cret-pass", iterations=1000)
    assert stored.startswith("pbkdf2_sha256$1000$")
    assert admin_auth.verify_pwd("s3cret-pass", stored)
    assert not admin_auth.verify_pwd("wrong", stored)
    assert not admin_auth.verify_pwd("s3cret-pass", "garbage")
    assert not admin_auth.verify_pwd("s3cret-pass", "")


def test_bootstrap_with_env_password(env):
    cfg = admin_auth.load_users()
    users = cfg["users"]
    assert len(users) == 1
    assert users[0]["username"] == "admin"
    assert users[0]["role"] == "admin"
    assert users[0]["must_change_password"] is False
    assert admin_auth.verify_pwd("admin-pass-123", users[0]["pwd_hash"])
    assert cfg["secret"]
    assert not admin_auth.initial_password_file().exists()


def test_bootstrap_random_password_when_enabled_without_password_and_enforced(env, app, monkeypatch):
    monkeypatch.delenv("WMP_ADMIN_PASSWORD", raising=False)
    monkeypatch.delenv("ADMIN_PASSWORD", raising=False)
    cfg = admin_auth.load_users()
    users = cfg["users"]
    assert len(users) == 1
    assert users[0]["username"] == "admin"
    assert users[0]["must_change_password"] is True

    pw_file = admin_auth.initial_password_file()
    assert pw_file.exists()
    initial_pwd = pw_file.read_text(encoding="utf-8").strip()
    assert len(initial_pwd) >= 12
    assert admin_auth.verify_pwd(initial_pwd, users[0]["pwd_hash"])
    if os.name == "posix":
        assert stat.S_IMODE(pw_file.stat().st_mode) == 0o600
        assert stat.S_IMODE(admin_auth.users_file().stat().st_mode) == 0o600

    # /api/admin/me 绝不泄露任何密码或 default_login
    client = app.test_client()
    resp = client.get("/api/admin/me")
    assert resp.status_code == 401
    body = resp.get_json()
    assert "default_login" not in body
    assert initial_pwd not in json.dumps(body)

    # 登录后未改密前，后端拦截业务与管理写接口（403 PASSWORD_CHANGE_REQUIRED）
    login_resp = _login(client, "admin", initial_pwd)
    assert login_resp.status_code == 200
    assert login_resp.get_json()["must_change_password"] is True
    assert client.get("/api/admin/me").get_json()["must_change_password"] is True
    for blocked in ("/api/ping", "/api/settings", "/api/accounts", "/api/admin/users"):
        r = client.get(blocked)
        assert r.status_code == 403
        assert r.get_json()["code"] == "PASSWORD_CHANGE_REQUIRED"

    # 改密后解除限制并清理 initial-admin-password.txt
    chg = client.post(
        "/api/admin/password",
        json={"old_password": initial_pwd, "new_password": "StrongNewPass#2026"},
    )
    assert chg.status_code == 200
    assert not pw_file.exists()
    assert _login(client, "admin", "StrongNewPass#2026").status_code == 200
    assert client.get("/api/ping").status_code == 200
    assert client.get("/api/admin/users").status_code == 200


def test_bootstrap_migrates_and_clears_legacy_plaintext_even_with_wmp_password(env, monkeypatch):
    settings_path = config.APP_SETTINGS_FILE
    settings_path.write_text(
        json.dumps({"admin_password": "legacy-secret", "page_size": 20}, ensure_ascii=False),
        encoding="utf-8",
    )
    cfg = admin_auth.load_users()
    assert admin_auth.verify_pwd("admin-pass-123", cfg["users"][0]["pwd_hash"])
    saved = json.loads(settings_path.read_text(encoding="utf-8"))
    assert saved.get("admin_password") == ""
    assert saved.get("page_size") == 20


def test_bootstrap_migrates_legacy_setting_without_env(env, monkeypatch):
    monkeypatch.delenv("WMP_ADMIN_PASSWORD", raising=False)
    settings_path = config.APP_SETTINGS_FILE
    settings_path.write_text(json.dumps({"admin_password": "only-in-file-789"}), encoding="utf-8")

    cfg = admin_auth.load_users()
    assert admin_auth.verify_pwd("only-in-file-789", cfg["users"][0]["pwd_hash"])
    assert json.loads(settings_path.read_text(encoding="utf-8"))["admin_password"] == ""
    assert not admin_auth.initial_password_file().exists()


def test_corrupted_users_file_returns_500_json_and_preserves_file(env, app):
    path = admin_auth.users_file()
    path.write_text("{broken-json", encoding="utf-8")
    with pytest.raises(admin_auth.AuthStoreError):
        admin_auth.load_users()
    assert path.read_text(encoding="utf-8") == "{broken-json"

    client = app.test_client()
    assert client.get("/api/ping").status_code == 401
    for method, url, kwargs in (
        ("get", "/api/admin/me", {}),
        ("post", "/api/admin/login", {"json": {"username": "admin", "password": "x"}}),
    ):
        resp = getattr(client, method)(url, **kwargs)
        assert resp.status_code == 500
        assert resp.get_json()["code"] == "AUTH_STORE_ERROR"

    # 携带 Cookie 访问受保护接口时同样返回 500 AUTH_STORE_ERROR
    client.set_cookie(admin_auth.COOKIE_NAME, "any-token")
    resp = client.get("/api/ping")
    assert resp.status_code == 500
    assert resp.get_json()["code"] == "AUTH_STORE_ERROR"


# ── 会话生命周期与续期回归 ────────────────────────────────

def test_login_me_logout_flow(client):
    assert client.get("/api/ping").status_code == 401
    resp = client.get("/api/admin/me")
    assert resp.status_code == 401
    assert resp.get_json()["code"] == "AUTH_REQUIRED"

    resp = _login(client)
    assert resp.status_code == 200
    cookie_header = resp.headers.get("Set-Cookie", "")
    assert "wmp_session=" in cookie_header
    assert "HttpOnly" in cookie_header
    assert "SameSite=Lax" in cookie_header

    me = client.get("/api/admin/me").get_json()
    assert me == {"auth_enabled": True, "username": "admin", "role": "admin", "must_change_password": False}
    assert client.get("/api/ping").status_code == 200

    resp = client.post("/api/admin/logout")
    assert resp.status_code == 200
    assert client.get("/api/admin/me").status_code == 401
    assert client.get("/api/ping").status_code == 401


def test_aged_session_does_not_get_reissued_on_logout_password_revoke_or_self_patch(env, app, monkeypatch):
    """回归：超过 idle_hours/3 的会话调用 logout/password/revoke/self-patch 时，after_request 不得回写新 Cookie。"""
    monkeypatch.setenv("WMP_SESSION_IDLE_HOURS", "12")
    admin_auth.load_users()

    # 1. logout
    c1 = app.test_client()
    _make_aged_cookie(c1, age_hours=5)
    resp = c1.post("/api/admin/logout")
    assert resp.status_code == 200
    cookies = resp.headers.getlist("Set-Cookie")
    assert len(cookies) == 1
    assert "wmp_session=;" in cookies[0] or "Expires=Thu, 01 Jan 1970" in cookies[0]
    assert c1.get("/api/ping").status_code == 401

    # 2. sessions/revoke
    c2 = app.test_client()
    _make_aged_cookie(c2, age_hours=5)
    resp = c2.post("/api/admin/sessions/revoke")
    assert resp.status_code == 200
    cookies = resp.headers.getlist("Set-Cookie")
    assert len(cookies) == 1
    assert "Expires=Thu, 01 Jan 1970" in cookies[0] or "Max-Age=0" in cookies[0]
    assert c2.get("/api/ping").status_code == 401

    # 3. self PATCH /api/admin/users/admin
    c3 = app.test_client()
    _make_aged_cookie(c3, age_hours=5, sv=1)
    resp = c3.patch("/api/admin/users/admin", json={"password": "new-admin-pass-1"})
    assert resp.status_code == 200
    cookies = resp.headers.getlist("Set-Cookie")
    assert len(cookies) == 1
    assert "Expires=Thu, 01 Jan 1970" in cookies[0] or "Max-Age=0" in cookies[0]
    assert c3.get("/api/ping").status_code == 401

    # 4. change_password
    c4 = app.test_client()
    _make_aged_cookie(c4, age_hours=5, sv=2)
    resp = c4.post(
        "/api/admin/password",
        json={"old_password": "new-admin-pass-1", "new_password": "new-admin-pass-2"},
    )
    assert resp.status_code == 200
    cookies = resp.headers.getlist("Set-Cookie")
    assert len(cookies) == 1
    assert "Expires=Thu, 01 Jan 1970" in cookies[0] or "Max-Age=0" in cookies[0]
    assert c4.get("/api/ping").status_code == 401


def test_sliding_renewal_keeps_orig_and_idle_timeout_rejects(env, app, monkeypatch):
    monkeypatch.setenv("WMP_SESSION_IDLE_HOURS", "12")
    cfg = admin_auth.load_users()
    now = int(time.time())
    orig = now - 3 * 86400
    payload = json.dumps(
        {"u": "admin", "r": "admin", "sv": 0, "iat": now - 5 * 3600, "orig": orig, "exp": orig + 7 * 86400}
    )
    token = admin_auth._sign(payload, cfg["secret"])
    client = app.test_client()
    client.set_cookie(admin_auth.COOKIE_NAME, token)
    resp = client.get("/api/ping")
    assert resp.status_code == 200
    assert "wmp_session=" in resp.headers.get("Set-Cookie", "")

    new_token = client.get_cookie(admin_auth.COOKIE_NAME).value
    new_payload = admin_auth._unsign(new_token, cfg["secret"])
    assert new_payload["orig"] == orig
    assert new_payload["iat"] >= now - 5

    # 闲置超时（> 12h 未活动）→ 401
    stale = json.dumps(
        {"u": "admin", "r": "admin", "sv": 0, "iat": now - 13 * 3600, "orig": now - 86400, "exp": now + 86400}
    )
    client2 = app.test_client()
    client2.set_cookie(admin_auth.COOKIE_NAME, admin_auth._sign(stale, cfg["secret"]))
    resp = client2.get("/api/ping")
    assert resp.status_code == 401
    assert "超时" in resp.get_json()["error"]


def test_absolute_expiry_rejected(env, app):
    cfg = admin_auth.load_users()
    now = int(time.time())
    expired = json.dumps({"u": "admin", "r": "admin", "sv": 0, "iat": now - 60, "orig": now - 8 * 86400, "exp": now - 10})
    client = app.test_client()
    client.set_cookie(admin_auth.COOKIE_NAME, admin_auth._sign(expired, cfg["secret"]))
    assert client.get("/api/ping").status_code == 401


# ── 并发安全 ──────────────────────────────────────────────

def test_concurrent_bootstrap_produces_single_secret_without_errors(env):
    errors = []
    secrets_seen = []
    barrier = threading.Barrier(8)

    def worker():
        try:
            barrier.wait(timeout=5)
            cfg = admin_auth.load_users()
            secrets_seen.append(cfg["secret"])
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)

    assert not errors
    assert len(set(secrets_seen)) == 1


def test_concurrent_add_users_loses_zero_updates(env, app):
    admin_auth.load_users()
    barrier = threading.Barrier(6)
    errors = []

    def worker(idx):
        c = app.test_client()
        assert _login(c).status_code == 200
        barrier.wait(timeout=5)
        resp = c.post(
            "/api/admin/users",
            json={"username": f"user_{idx}", "password": f"pass_user_{idx}", "role": "viewer"},
        )
        if resp.status_code != 201:
            errors.append((idx, resp.status_code, resp.get_json()))

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)

    assert not errors
    cfg = admin_auth.load_users()
    assert {u["username"] for u in cfg["users"]} == {"admin"} | {f"user_{i}" for i in range(6)}


# ── 白名单、RBAC 与输入校验 ──────────────────────────────

def test_public_whitelist_boundaries(client):
    assert client.get("/healthz").status_code == 200
    assert client.get("/api/capabilities").status_code == 200
    assert client.get("/api/articles/rss").status_code == 200
    assert client.get("/api/articles/rss/my-acc").status_code == 200
    assert client.get("/api/articles/avatars/a.png").status_code == 200
    assert client.get("/api/articles/serve-file/dir/a.html").status_code == 200
    # 精确前缀匹配：rss-private 与无斜杠 serve-file 不对未登录开放
    assert client.get("/api/articles/rss-private").status_code == 401
    assert client.get("/api/articles/serve-file?path=/tmp/a.html").status_code == 401


def test_user_crud_validation_and_viewer_rbac(app, client):
    _login(client)

    assert client.post("/api/admin/users", json={"username": "viewer1", "password": "viewer-pass-1", "role": "viewer"}).status_code == 201
    # 大小写重复、非法字符、空白密码均拦截
    assert client.post("/api/admin/users", json={"username": "VIEWER1", "password": "viewer-pass-2", "role": "viewer"}).status_code == 409
    for bad_name in ("has space", "a/b", "..", ".", 'a"b', "中文名"):
        assert client.post("/api/admin/users", json={"username": bad_name, "password": "long-enough-1", "role": "viewer"}).status_code == 400
    assert client.post("/api/admin/users", json={"username": "ok_user", "password": "        ", "role": "viewer"}).status_code == 400
    assert client.post("/api/admin/users", json={"username": "ok_user", "password": "short", "role": "viewer"}).status_code == 400
    assert client.post("/api/admin/users", json={"username": "ok_user", "password": "long-enough-1", "role": "root"}).status_code == 400

    # 空 PATCH 不修改 sv / 不吊销会话；纯空白密码被拒绝
    assert client.patch("/api/admin/users/viewer1", json={}).get_json()["sessions_revoked"] is False
    assert client.patch("/api/admin/users/viewer1", json={"password": "        "}).status_code == 400

    viewer = app.test_client()
    assert _login(viewer, "viewer1", "viewer-pass-1").status_code == 200
    assert viewer.get("/api/admin/me").get_json()["role"] == "viewer"

    # viewer 精确只读白名单放行
    for url in (
        "/api/accounts",
        "/api/accounts/rss-subscriptions",
        "/api/accounts/rss-upload-log",
        "/api/articles/list/123",
        "/api/articles/history",
        "/api/articles/serve-file?path=x",
        "/api/account-pool",
        "/api/account-pool/summary",
        "/api/auth/status",
        "/api/transcode/check-ffmpeg",
        "/api/version/check",
        "/api/admin/me",
    ):
        assert viewer.get(url).status_code == 200, f"expected 200 for {url}"

    # 破坏性读 / 上游请求 / 写操作 / 管理接口一律 403
    for url in (
        "/api/account-pool/events",
        "/api/accounts/user-mps",
        "/api/settings",
        "/api/ping",
        "/api/admin/users",
        "/api/admin/audit",
    ):
        assert viewer.get(url).status_code == 403, f"expected 403 for {url}"

    assert viewer.post("/api/accounts").status_code == 403
    assert viewer.post("/api/articles/download").status_code == 403
    assert viewer.delete("/api/accounts/abc").status_code == 403

    # viewer 可修改自己的密码
    assert viewer.post(
        "/api/admin/password",
        json={"old_password": "viewer-pass-1", "new_password": "viewer-pass-2"},
    ).status_code == 200

    # 管理员改 viewer 角色 → 旧会话立即失效
    viewer2 = app.test_client()
    _login(viewer2, "viewer1", "viewer-pass-2")
    assert viewer2.get("/api/ping").status_code == 403
    resp = client.patch("/api/admin/users/viewer1", json={"role": "admin"})
    assert resp.status_code == 200
    assert resp.get_json()["sessions_revoked"] is True
    assert viewer2.get("/api/ping").status_code == 401
    _login(viewer2, "viewer1", "viewer-pass-2")
    assert viewer2.get("/api/ping").status_code == 200

    # 不能删除自己；不能降级最后一个管理员
    assert client.delete("/api/admin/users/admin").status_code == 400
    assert client.patch("/api/admin/users/viewer1", json={"role": "viewer"}).status_code == 200
    resp = client.patch("/api/admin/users/admin", json={"role": "viewer"})
    assert resp.status_code == 400
    assert resp.get_json()["code"] == "LAST_ADMIN"


def test_delete_user_invalidates_their_session(app, client):
    _login(client)
    client.post("/api/admin/users", json={"username": "temp", "password": "temp-pass-1", "role": "viewer"})
    temp = app.test_client()
    _login(temp, "temp", "temp-pass-1")
    assert temp.get("/api/accounts").status_code == 200
    assert client.delete("/api/admin/users/temp").status_code == 200
    assert temp.get("/api/accounts").status_code == 401
    assert _login(temp, "temp", "temp-pass-1").status_code == 401


# ── 防爆破、审计与 CLI ────────────────────────────────────

def test_login_lockout_ip_pair_and_global_cap(env, client):
    # 同 IP 失败 MAX_FAILS 次锁定
    for _ in range(admin_auth.MAX_FAILS):
        resp = _login(client, password="wrong-password")
        assert resp.status_code == 401
        assert resp.get_json()["code"] == "BAD_CREDENTIALS"

    resp = _login(client)
    assert resp.status_code == 429
    assert resp.get_json()["code"] == "LOCKED"

    # 跨 IP 单点未达全局阈值不被锁，达到 USER_MAX_FAILS 后全局锁定
    admin_auth._reset_runtime_state()
    for i in range(admin_auth.MAX_FAILS):
        admin_auth.record_fail(f"10.0.0.{i}", "admin")
    assert not admin_auth.login_blocked("10.0.0.99", "admin")

    for i in range(admin_auth.USER_MAX_FAILS - admin_auth.MAX_FAILS):
        admin_auth.record_fail(f"10.0.1.{i}", "admin")
    assert admin_auth.login_blocked("10.0.0.99", "admin")

    admin_auth.clear_fail("10.0.0.99", "admin")
    assert not admin_auth.login_blocked("10.0.0.99", "admin")


def test_audit_records_permissions_tail_and_rotation(env, client, monkeypatch):
    _login(client, password="wrong-password")
    _login(client)
    client.post("/api/admin/users", json={"username": "u2", "password": "u2-password", "role": "viewer"})
    items = client.get("/api/admin/audit?limit=50").get_json()["items"]
    actions = [it["action"] for it in items]
    assert "login_failed" in actions
    assert "login" in actions
    assert "add_user" in actions
    assert items[0]["actor"] == "admin"
    if os.name == "posix":
        assert stat.S_IMODE(admin_auth.audit_file().stat().st_mode) == 0o600

    # 验证超限裁剪与 tail 读取
    monkeypatch.setattr(admin_auth, "AUDIT_MAX_BYTES", 500)
    monkeypatch.setattr(admin_auth, "AUDIT_KEEP_LINES", 3)
    for i in range(15):
        admin_auth.audit("admin", "bulk", f"target_{i}", "x" * 40, "127.0.0.1")
    lines = admin_auth.audit_file().read_text(encoding="utf-8").splitlines()
    assert len(lines) <= 4
    tail_items = admin_auth.read_audit(10)
    assert tail_items[0]["target"] == "target_14"


def test_cli_reset_password_and_config_never_exposes_admin_password(env, app):
    admin_auth.load_users()
    assert admin_auth._cli_reset_password(["reset-password", "admin", "--password", "short"]) == 1
    rc = admin_auth._cli_reset_password(["reset-password", "admin", "--password", "cli-reset-123"])
    assert rc == 0
    client = app.test_client()
    assert _login(client, "admin", "admin-pass-123").status_code == 401
    assert _login(client, "admin", "cli-reset-123").status_code == 200

    # 无 --password 时生成随机密码并标记 must_change_password
    assert admin_auth._cli_reset_password(["reset-password", "admin"]) == 0
    cfg = admin_auth.load_users()
    assert cfg["users"][0]["must_change_password"] is True

    settings_path = config.APP_SETTINGS_FILE
    settings_path.write_text(
        json.dumps({"admin_password": "legacy-secret", "page_size": 15}),
        encoding="utf-8",
    )
    loaded = config.get_settings()
    assert "admin_password" not in loaded
    assert loaded["page_size"] == 15

    config.save_settings({"admin_password": "should-not-persist", "page_size": 25})
    saved = json.loads(settings_path.read_text(encoding="utf-8"))
    assert "admin_password" not in saved
    assert saved["page_size"] == 25
