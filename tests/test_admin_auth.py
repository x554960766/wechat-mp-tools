import json
import time

import pytest
from flask import Flask, jsonify

from backend import admin_auth, config


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(config, "APP_SETTINGS_FILE", tmp_path / "app_settings.json")
    monkeypatch.setenv("WMP_PBKDF2_ITERS", "1000")
    monkeypatch.setenv("WMP_AUTH_ENABLED", "1")
    monkeypatch.setenv("WMP_ADMIN_PASSWORD", "admin-pass-123")
    for key in ("ADMIN_PASSWORD", "WMP_ADMIN_USERNAME", "WMP_USERS_FILE",
                "WMP_SESSION_DAYS", "WMP_SESSION_IDLE_HOURS", "WMP_SECURE_COOKIE",
                "WMP_TRUST_PROXY", "WMP_SERVER_MODE", "USE_PYWEBVIEW"):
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

    @app.route("/api/articles/rss")
    def rss():
        return jsonify({"items": []})

    @app.route("/api/articles/list/123")
    def article_list():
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


# ── 密码与存储 ────────────────────────────────────────────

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
    assert admin_auth.verify_pwd("admin-pass-123", users[0]["pwd_hash"])
    assert cfg["secret"]
    assert not admin_auth.initial_password_file().exists()


def test_bootstrap_default_credentials_when_no_env(env, monkeypatch):
    monkeypatch.delenv("WMP_ADMIN_PASSWORD", raising=False)
    cfg = admin_auth.load_users()
    users = cfg["users"]
    assert len(users) == 1
    assert users[0]["username"] == "admin"
    assert users[0]["role"] == "admin"
    # 默认账号 admin / xadmin999，并标记需要修改默认密码
    assert admin_auth.verify_pwd("xadmin999", users[0]["pwd_hash"])
    assert users[0]["must_change_password"] is True
    assert admin_auth.needs_password_change(users[0]) is True
    # 不再落盘 initial-admin-password.txt
    assert not admin_auth.initial_password_file().exists()


def test_needs_password_change_falls_back_to_hash_for_legacy_record(env, monkeypatch):
    monkeypatch.delenv("WMP_ADMIN_PASSWORD", raising=False)
    admin_auth.load_users()
    path = admin_auth.users_file()
    raw = json.loads(path.read_text(encoding="utf-8"))
    raw["users"][0].pop("must_change_password", None)  # 模拟旧版 users.json
    path.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")

    cfg = admin_auth.load_users()
    assert admin_auth.needs_password_change(cfg["users"][0]) is True
    assert admin_auth.default_login_prefill() == {"username": "admin", "password": "xadmin999"}


def test_bootstrap_migrates_legacy_password_and_clears_plaintext(env, monkeypatch):
    monkeypatch.delenv("WMP_ADMIN_PASSWORD", raising=False)
    monkeypatch.setenv("ADMIN_PASSWORD", "legacy-pass-456")
    settings_path = config.APP_SETTINGS_FILE
    settings_path.write_text(
        json.dumps({"admin_password": "legacy-pass-456", "page_size": 20}, ensure_ascii=False),
        encoding="utf-8",
    )

    cfg = admin_auth.load_users()
    assert admin_auth.verify_pwd("legacy-pass-456", cfg["users"][0]["pwd_hash"])

    saved = json.loads(settings_path.read_text(encoding="utf-8"))
    assert saved.get("admin_password") == ""
    assert saved.get("page_size") == 20


def test_bootstrap_random_migrates_legacy_setting_without_env(env, monkeypatch):
    monkeypatch.delenv("WMP_ADMIN_PASSWORD", raising=False)
    settings_path = config.APP_SETTINGS_FILE
    settings_path.write_text(json.dumps({"admin_password": "only-in-file-789"}), encoding="utf-8")

    cfg = admin_auth.load_users()
    assert admin_auth.verify_pwd("only-in-file-789", cfg["users"][0]["pwd_hash"])
    assert json.loads(settings_path.read_text(encoding="utf-8"))["admin_password"] == ""
    assert not admin_auth.initial_password_file().exists()


def test_wmp_admin_password_takes_priority_over_legacy(env, monkeypatch):
    monkeypatch.setenv("ADMIN_PASSWORD", "legacy-pass")
    cfg = admin_auth.load_users()
    assert admin_auth.verify_pwd("admin-pass-123", cfg["users"][0]["pwd_hash"])
    assert not admin_auth.verify_pwd("legacy-pass", cfg["users"][0]["pwd_hash"])


def test_corrupted_users_file_raises_and_preserves_file(env):
    path = admin_auth.users_file()
    path.write_text("{broken-json", encoding="utf-8")
    with pytest.raises(RuntimeError):
        admin_auth.load_users()
    assert path.read_text(encoding="utf-8") == "{broken-json"


# ── 登录 / 登出 / 会话 ────────────────────────────────────

def test_login_me_logout_flow(client):
    assert client.get("/api/ping").status_code == 401

    resp = client.get("/api/admin/me")
    assert resp.status_code == 401
    assert resp.get_json()["code"] == "AUTH_REQUIRED"

    resp = _login(client)
    assert resp.status_code == 200
    data = resp.get_json()
    assert data["username"] == "admin" and data["role"] == "admin"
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


def test_public_whitelist_accessible_without_login(client):
    assert client.get("/healthz").status_code == 200
    assert client.get("/api/capabilities").status_code == 200
    assert client.get("/api/articles/rss").status_code == 200


def test_login_wrong_password_and_lockout(client):
    for _ in range(admin_auth.MAX_FAILS):
        resp = _login(client, password="wrong-password")
        assert resp.status_code == 401
        assert resp.get_json()["code"] == "BAD_CREDENTIALS"

    resp = _login(client)
    assert resp.status_code == 429
    assert resp.get_json()["code"] == "LOCKED"


def test_lockout_username_dimension_across_ips(env):
    for i in range(admin_auth.MAX_FAILS):
        admin_auth.record_fail(f"10.0.0.{i}", "admin")
    assert admin_auth.login_blocked("10.0.0.99", "admin")
    admin_auth.clear_fail("10.0.0.99", "admin")
    assert not admin_auth.login_blocked("10.0.0.99", "admin")


def test_login_bad_body_returns_400(client):
    resp = client.post("/api/admin/login", json=["not", "a", "dict"])
    assert resp.status_code == 400


def test_password_change_revokes_old_session(app, client):
    _login(client)
    assert client.get("/api/ping").status_code == 200

    resp = client.post(
        "/api/admin/password",
        json={"old_password": "admin-pass-123", "new_password": "new-pass-4567"},
    )
    assert resp.status_code == 200
    assert resp.get_json()["relogin_required"] is True
    assert client.get("/api/ping").status_code == 401

    # 旧密码失效，新密码可用
    assert _login(client).status_code == 401
    assert _login(client, password="new-pass-4567").status_code == 200
    assert client.get("/api/ping").status_code == 200


def test_password_change_rejects_wrong_old_and_weak_new(client):
    _login(client)
    resp = client.post(
        "/api/admin/password",
        json={"old_password": "wrong", "new_password": "new-pass-4567"},
    )
    assert resp.status_code == 400
    resp = client.post(
        "/api/admin/password",
        json={"old_password": "admin-pass-123", "new_password": "short"},
    )
    assert resp.status_code == 400
    assert client.get("/api/ping").status_code == 200


def test_sessions_revoke_invalidates_all_cookies(app):
    c1 = app.test_client()
    c2 = app.test_client()
    _login(c1)
    _login(c2)
    assert c1.get("/api/ping").status_code == 200
    assert c2.get("/api/ping").status_code == 200

    resp = c1.post("/api/admin/sessions/revoke")
    assert resp.status_code == 200
    assert c1.get("/api/ping").status_code == 401
    assert c2.get("/api/ping").status_code == 401


def test_idle_expiry_and_renewal(env, app, monkeypatch):
    monkeypatch.setenv("WMP_SESSION_IDLE_HOURS", "12")
    now = int(time.time())
    assert admin_auth.idle_expired({"iat": now - 13 * 3600})
    assert not admin_auth.idle_expired({"iat": now - 3600})
    assert admin_auth.needs_renewal({"iat": now - 5 * 3600})
    assert not admin_auth.needs_renewal({"iat": now - 3600})

    monkeypatch.setenv("WMP_SESSION_IDLE_HOURS", "0")
    assert not admin_auth.idle_expired({"iat": now - 999 * 3600})
    assert not admin_auth.needs_renewal({"iat": now - 999 * 3600})


def test_sliding_renewal_keeps_orig_and_idle_timeout_rejects(env, app, monkeypatch):
    monkeypatch.setenv("WMP_SESSION_IDLE_HOURS", "12")
    admin_auth.load_users()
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
    cookie_header = resp.headers.get("Set-Cookie", "")
    assert "wmp_session=" in cookie_header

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


# ── 用户管理与角色 ────────────────────────────────────────

def test_user_crud_and_viewer_permissions(app, client):
    _login(client)

    resp = client.post("/api/admin/users", json={"username": "viewer1", "password": "viewer-pass-1", "role": "viewer"})
    assert resp.status_code == 201
    assert client.post("/api/admin/users", json={"username": "viewer1", "password": "viewer-pass-2", "role": "viewer"}).status_code == 409
    assert client.post("/api/admin/users", json={"username": "x", "password": "short", "role": "viewer"}).status_code == 400
    assert client.post("/api/admin/users", json={"username": "has space", "password": "long-enough-1", "role": "viewer"}).status_code == 400
    assert client.post("/api/admin/users", json={"username": "y", "password": "long-enough-1", "role": "root"}).status_code == 400

    users = client.get("/api/admin/users").get_json()["users"]
    assert {u["username"] for u in users} == {"admin", "viewer1"}
    assert all("pwd_hash" not in u for u in users)

    viewer = app.test_client()
    assert _login(viewer, "viewer1", "viewer-pass-1").status_code == 200
    me = viewer.get("/api/admin/me").get_json()
    assert me["role"] == "viewer"

    # viewer 只读白名单
    assert viewer.get("/api/accounts").status_code == 200
    assert viewer.get("/api/articles/list/123").status_code == 200
    assert viewer.post("/api/accounts").status_code == 403
    assert viewer.post("/api/articles/download").status_code == 403
    assert viewer.delete("/api/accounts/abc").status_code == 403
    assert viewer.get("/api/settings").status_code == 403
    assert viewer.get("/api/ping").status_code == 403
    assert viewer.get("/api/admin/users").status_code == 403
    assert viewer.get("/api/admin/audit").status_code == 403
    assert viewer.get("/api/admin/me").status_code == 200

    # viewer 可以改自己的密码
    assert viewer.post(
        "/api/admin/password",
        json={"old_password": "viewer-pass-1", "new_password": "viewer-pass-2"},
    ).status_code == 200

    # 管理员改 viewer 角色为 admin → 旧会话立即失效
    viewer2 = app.test_client()
    _login(viewer2, "viewer1", "viewer-pass-2")
    assert viewer2.get("/api/ping").status_code == 403
    resp = client.patch("/api/admin/users/viewer1", json={"role": "admin"})
    assert resp.status_code == 200
    assert resp.get_json()["sessions_revoked"] is True
    assert viewer2.get("/api/ping").status_code == 401
    _login(viewer2, "viewer1", "viewer-pass-2")
    assert viewer2.get("/api/ping").status_code == 200

    # 管理员不能删除自己；不能降级最后一个管理员
    assert client.delete("/api/admin/users/admin").status_code == 400
    assert client.patch("/api/admin/users/viewer1", json={"role": "viewer"}).status_code == 200
    resp = client.patch("/api/admin/users/admin", json={"role": "viewer"})
    assert resp.status_code == 400
    assert resp.get_json()["code"] == "LAST_ADMIN"


def test_last_admin_protection(env, client):
    _login(client)
    # 唯一 admin 降级 → 拒绝
    resp = client.patch("/api/admin/users/admin", json={"role": "viewer"})
    assert resp.status_code == 400
    assert resp.get_json()["code"] == "LAST_ADMIN"
    # 唯一 admin 删除 → 拒绝（删除自己先被 SELF_DELETE 拦截）
    assert client.delete("/api/admin/users/admin").status_code == 400
    # 新增第二个 admin 后可以降级原 admin
    client.post("/api/admin/users", json={"username": "admin2", "password": "admin2-pass", "role": "admin"})
    resp = client.patch("/api/admin/users/admin", json={"role": "viewer"})
    assert resp.status_code == 200
    assert resp.get_json()["relogin_required"] is True


def test_delete_user_invalidates_their_session(app, client):
    _login(client)
    client.post("/api/admin/users", json={"username": "temp", "password": "temp-pass-1", "role": "viewer"})
    temp = app.test_client()
    _login(temp, "temp", "temp-pass-1")
    assert temp.get("/api/accounts").status_code == 200
    assert client.delete("/api/admin/users/temp").status_code == 200
    assert temp.get("/api/accounts").status_code == 401
    assert _login(temp, "temp", "temp-pass-1").status_code == 401


def test_admin_reset_password_revokes_session(env, app, client, monkeypatch):
    # 用默认凭据引导
    monkeypatch.delenv("WMP_ADMIN_PASSWORD", raising=False)
    admin_auth._reset_runtime_state()
    cfg = admin_auth.load_users()
    pwd = admin_auth.DEFAULT_ADMIN_PASSWORD
    assert admin_auth.verify_pwd(pwd, cfg["users"][0]["pwd_hash"])

    _login(client, "admin", pwd)
    resp = client.patch("/api/admin/users/admin", json={"password": "brand-new-pass"})
    assert resp.status_code == 200
    assert resp.get_json()["relogin_required"] is True
    assert client.get("/api/ping").status_code == 401
    assert _login(client, "admin", pwd).status_code == 401
    assert _login(client, "admin", "brand-new-pass").status_code == 200


# ── 默认账号 / 默认密码引导 ───────────────────────────────

def test_me_prefill_and_default_password_guide_flow(env, app, monkeypatch):
    monkeypatch.delenv("WMP_ADMIN_PASSWORD", raising=False)
    admin_auth._reset_runtime_state()
    client = app.test_client()

    # 未登录：/me 下发默认登录凭据供登录页默认填充
    resp = client.get("/api/admin/me")
    assert resp.status_code == 401
    body = resp.get_json()
    assert body["default_login"] == {"username": "admin", "password": "xadmin999"}

    # 默认密码登录成功 → must_change_password=True
    resp = _login(client, "admin", "xadmin999")
    assert resp.status_code == 200
    assert resp.get_json()["must_change_password"] is True
    me = client.get("/api/admin/me").get_json()
    assert me["must_change_password"] is True

    # 新密码不能是默认密码
    resp = client.post("/api/admin/password", json={"old_password": "xadmin999", "new_password": "xadmin999"})
    assert resp.status_code == 400
    assert resp.get_json()["code"] == "DEFAULT_PASSWORD"

    # 改成强密码成功 → 会话立即失效，需重新登录，且不再带 must_change_password
    resp = client.post("/api/admin/password", json={"old_password": "xadmin999", "new_password": "MyNewPass#2026"})
    assert resp.status_code == 200
    assert client.get("/api/admin/me").status_code == 401

    # 登录页不再预填默认凭据
    resp = client.get("/api/admin/me")
    assert resp.status_code == 401
    assert "default_login" not in resp.get_json()

    resp = _login(client, "admin", "MyNewPass#2026")
    assert resp.status_code == 200
    assert resp.get_json()["must_change_password"] is False
    assert client.get("/api/admin/me").get_json()["must_change_password"] is False


def test_change_password_rejects_same_as_old(env, client):
    _login(client)
    resp = client.post("/api/admin/password", json={"old_password": "admin-pass-123", "new_password": "admin-pass-123"})
    assert resp.status_code == 400
    assert resp.get_json()["code"] == "SAME_PASSWORD"


# ── 运行形态判定 ──────────────────────────────────────────

def test_desktop_mode_disabled(env, app, monkeypatch):
    monkeypatch.delenv("WMP_AUTH_ENABLED", raising=False)
    monkeypatch.setenv("USE_PYWEBVIEW", "1")
    client = app.test_client()
    assert client.get("/api/ping").status_code == 200
    me = client.get("/api/admin/me").get_json()
    assert me == {"auth_enabled": False, "username": "local", "role": "admin"}
    assert client.get("/api/admin/users").status_code == 200
    assert client.post("/api/admin/password", json={}).status_code == 400


def test_auth_flag_precedence(env, monkeypatch):
    monkeypatch.delenv("WMP_AUTH_ENABLED", raising=False)
    monkeypatch.delenv("USE_PYWEBVIEW", raising=False)
    assert admin_auth.auth_required() is False

    monkeypatch.setenv("WMP_SERVER_MODE", "1")
    assert admin_auth.auth_required() is True

    monkeypatch.setenv("USE_PYWEBVIEW", "1")
    # 服务端模式优先于桌面窗口
    assert admin_auth.auth_required() is True

    monkeypatch.setenv("WMP_AUTH_ENABLED", "0")
    assert admin_auth.auth_required() is False

    monkeypatch.setenv("WMP_AUTH_ENABLED", "on")
    assert admin_auth.auth_required() is True


# ── 审计与 CLI ────────────────────────────────────────────

def test_audit_records_login_events(client):
    _login(client, password="wrong-password")
    _login(client)
    client.post("/api/admin/users", json={"username": "u2", "password": "u2-password", "role": "viewer"})
    items = client.get("/api/admin/audit?limit=50").get_json()["items"]
    actions = [it["action"] for it in items]
    assert "login_failed" in actions
    assert "login" in actions
    assert "add_user" in actions
    assert items[0]["actor"] == "admin"
    assert any(it["action"] == "add_user" and it["target"] == "u2" for it in items)


def test_cli_reset_password(env, app):
    admin_auth.load_users()
    rc = admin_auth._cli_reset_password(["reset-password", "admin", "--password", "cli-reset-123"])
    assert rc == 0
    client = app.test_client()
    assert _login(client, "admin", "admin-pass-123").status_code == 401
    assert _login(client, "admin", "cli-reset-123").status_code == 200


def test_config_settings_never_expose_admin_password(env, monkeypatch):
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
