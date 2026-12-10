"""会话认证与 API 保护（B2）测试；账号来源为配置用户（Task 11 配置化）。

契约咬合面：
- 令牌：`base64url(payload JSON)` + "." + HMAC-SHA256 签名 hex；载荷
  {"user_id","role","exp"}；parse 对 篡改/错密钥/过期（ttl_days=0）/坏格式
  返回 None 不抛。
- 路由：login（错 → 401 {"detail": "用户名或密码错误"}，成功下发 HttpOnly
  cookie `tagplatform_session`）、logout（清 cookie）、me（登录态摘要）。
- 全 API 保护：/api/v1/* 无 cookie 401（/health 例外开放）；admin 门槛
  require_admin 对配置用户角色判 403。
- 用户来源（Task 11）：`users_file` yaml（自建 app 覆盖）或空值回落单
  admin（conftest client fixture 登录即证明，fixture 零改动）；users 建号
  API 已随 DB 账号服务退役，换用户/改口令 = 改配置重启。
- 既有 1/2 阶段 API 测试断言零改动：conftest client fixture 登录后全绿
  （本文件用同一 fixture，即默认处于已登录 admin 上下文）。
"""

import pytest
import yaml
from fastapi.testclient import TestClient

from tagplatform.services.auth.password import hash_password
from tagplatform.services.auth.session import create_session_token, parse_session_token

# conftest client fixture 的 Settings 未覆盖 session_secret，默认即此值
# （仅测试环境；生产经 TAGPLT_SESSION_SECRET 覆盖）
_DEV_SECRET = "dev-secret"


# ---------- 令牌编解码（纯函数层） ----------

def test_token_roundtrip():
    """签发→解析往返：载荷 user_id/role 原样返回，exp 为数值。"""
    token = create_session_token("user_abc123", "reviewer", _DEV_SECRET)
    payload = parse_session_token(token, _DEV_SECRET)
    assert payload is not None
    assert payload["user_id"] == "user_abc123"
    assert payload["role"] == "reviewer"
    assert isinstance(payload["exp"], (int, float))


def test_token_wrong_secret_none():
    """错密钥签名不匹配 → None（不抛）。"""
    token = create_session_token("u1", "admin", "secret-a")
    assert parse_session_token(token, "secret-b") is None


def test_token_expired_ttl_zero_none():
    """ttl_days=0 签发即过期 → None。"""
    token = create_session_token("u1", "admin", _DEV_SECRET, ttl_days=0)
    assert parse_session_token(token, _DEV_SECRET) is None


def test_token_tampered_signature_none():
    """篡改签名一位 → None（签名比对不通过）。"""
    token = create_session_token("u1", "admin", _DEV_SECRET)
    payload_b64, sig = token.split(".")
    # 翻转签名末位 hex 字符（0 ↔ f 保证必然改变）
    tampered_char = "f" if sig[-1] != "f" else "0"
    tampered = f"{payload_b64}.{sig[:-1]}{tampered_char}"
    assert tampered != token
    assert parse_session_token(tampered, _DEV_SECRET) is None


def test_token_tampered_payload_none():
    """篡改载荷（换用户）→ 签名不符 → None。"""
    token = create_session_token("u1", "admin", _DEV_SECRET)
    payload_b64, sig = token.split(".")
    other_payload = payload_b64[:-4] + "AAAA"  # 破坏 base64 载荷内容
    assert parse_session_token(f"{other_payload}.{sig}", _DEV_SECRET) is None


@pytest.mark.parametrize("bad", [
    "",
    "no-dot-token",
    "a.b.c",  # 段数超过 2
    "!!!.@@@",  # 载荷非 base64
])
def test_token_bad_format_none(bad):
    """坏格式令牌一律 None 不抛（与未认证同路径）。"""
    assert parse_session_token(bad, _DEV_SECRET) is None


# ---------- 登录 / 登出 / me ----------

def test_login_success_sets_httponly_cookie(client):
    """登录成功：200 + {user_id,username,role}，下发 HttpOnly 会话 cookie。

    client fixture 未配 users_file → 走默认回落单 admin（口令
    TAGPLT_ADMIN_PASSWORD，默认 admin123）——conftest fixture 零改动登录
    成功，即「默认回落 admin 可登录」的证明（Task 11 配置化验收项）。"""
    resp = client.post("/api/v1/auth/login",
                       json={"username": "admin", "password": "admin123"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["username"] == "admin"
    assert body["role"] == "admin"
    assert body["user_id"].startswith("user_")
    set_cookie = resp.headers["set-cookie"]
    assert "tagplatform_session=" in set_cookie
    assert "httponly" in set_cookie.lower()
    assert "samesite=lax" in set_cookie.lower()


def test_login_wrong_password_401(client):
    """密码错 → 401，detail 固定文案（不区分用户名/密码哪个错）。"""
    resp = client.post("/api/v1/auth/login",
                       json={"username": "admin", "password": "wrong"})
    assert resp.status_code == 401
    assert resp.json() == {"detail": "用户名或密码错误"}


def test_login_unknown_user_401(client):
    """用户名不存在 → 401 同一文案（不泄漏账号存在性）。"""
    resp = client.post("/api/v1/auth/login",
                       json={"username": "nobody", "password": "whatever"})
    assert resp.status_code == 401
    assert resp.json() == {"detail": "用户名或密码错误"}


def test_login_unknown_user_runs_dummy_verify(client, monkeypatch):
    """用户不存在路径也执行一次真实代价的密码校验（固定 dummy 存储串），
    抹平"用户存在但密码错（真 verify）vs 用户不存在（旧代码零 verify）"
    的响应时序差——账号存在性探测侧信道消除（Task 12 auth 加固）。
    （凭据校验随配置化收进 services.auth.service.authenticate——spy
    目标同步迁移。）"""
    from tagplatform.services.auth import DUMMY_VERIFY_HASH
    from tagplatform.services.auth import service as auth_service

    calls: list[tuple[str, str]] = []
    real = auth_service.verify_password

    def spy(pwd, stored):
        calls.append((pwd, stored))
        return real(pwd, stored)

    monkeypatch.setattr(auth_service, "verify_password", spy)
    resp = client.post("/api/v1/auth/login",
                       json={"username": "nobody", "password": "guess-1"})
    assert resp.status_code == 401
    assert resp.json() == {"detail": "用户名或密码错误"}
    # 旧行为（零 verify）在此 RED：用户不存在时也必须走一次 verify_password
    assert len(calls) == 1
    pwd, stored = calls[0]
    assert pwd == "guess-1"
    assert stored == DUMMY_VERIFY_HASH  # 固定 dummy 串（真实 pbkdf2 代价）


def test_login_empty_password_401(client):
    """空密码输入 → 401（B1 遗留守卫：verify_password 对空串可正常比对
    通过，不守卫则空密码 admin 可登录）。"""
    resp = client.post("/api/v1/auth/login",
                       json={"username": "admin", "password": ""})
    assert resp.status_code == 401
    assert resp.json() == {"detail": "用户名或密码错误"}


def test_me_returns_current_user(client):
    """me：登录态返回当前用户摘要（含角色）。"""
    resp = client.get("/api/v1/auth/me")
    assert resp.status_code == 200
    body = resp.json()
    assert body["username"] == "admin"
    assert body["role"] == "admin"
    assert body["user_id"].startswith("user_")


def test_logout_clears_session(client):
    """登出：清 cookie，之后再访问受保护 API → 401。"""
    resp = client.post("/api/v1/auth/logout")
    assert resp.status_code == 200
    assert not client.cookies.get("tagplatform_session")  # 已清除/过期均为假值
    assert client.get("/api/v1/tags").status_code == 401


# ---------- 全 API 保护（/health 除外） ----------

def test_protected_api_without_cookie_401_health_open(client):
    """/api/v1/*（含 auth/me）无 cookie → 401；/health 无需登录（开放例外）。"""
    client.cookies.delete("tagplatform_session")
    assert client.get("/api/v1/auth/me").status_code == 401
    assert client.get("/api/v1/tags").status_code == 401
    assert client.post("/api/v1/imports/tasks").status_code == 401
    assert client.get("/api/v1/dataset/assets").status_code == 401
    assert client.get("/api/v1/generation/runs").status_code == 401
    assert client.get("/api/v1/prompts").status_code == 401
    # health 例外：无 cookie 仍 200 且返回 ok
    health = client.get("/health")
    assert health.status_code == 200
    assert health.json() == {"status": "ok"}


def test_tampered_session_cookie_401(client):
    """cookie 内容被篡改/伪造 → 401（签名校验在 API 路径同样生效）。

    先删后设：登录态 cookie 在 jar 内是 host-only 键，直接 set(domain=...)
    会并存另一条目而非覆盖。
    """
    client.cookies.delete("tagplatform_session")
    client.cookies.set("tagplatform_session", "forged.payload.deadbeef",
                       domain="testserver")
    assert client.get("/api/v1/tags").status_code == 401


def test_expired_session_cookie_401(client):
    """过期令牌（ttl_days=0 签发）作 cookie → 401。"""
    token = create_session_token("user_admin", "admin", _DEV_SECRET, ttl_days=0)
    client.cookies.delete("tagplatform_session")
    client.cookies.set("tagplatform_session", token, domain="testserver")
    assert client.get("/api/v1/tags").status_code == 401


# ---------- 配置用户（yaml 多用户，Task 11 配置化） ----------

def _build_users_yaml_app(tmp_path, entries: list[dict]):
    """写 users yaml 并构建 app（mock 嵌入器/LLM + 临时文件库，与 conftest
    client fixture 同参数集，仅 users_file 指向临时 yaml）。"""
    from tagplatform.api import create_app
    from tagplatform.capabilities.storage import create_engine_for
    from tagplatform.capabilities.storage.models import Base
    from tagplatform.settings import Settings

    users_file = tmp_path / "users.yaml"
    users_file.write_text(yaml.safe_dump(entries), encoding="utf-8")
    db_path = tmp_path / "tagplatform.db"
    settings = Settings(database_path=str(db_path), use_mock_embedder=True,
                        use_mock_llm=True, generation_workers=0,
                        users_file=str(users_file))
    engine = create_engine_for(str(db_path))
    Base.metadata.create_all(engine)
    engine.dispose()  # 建表引擎即弃，app 内部自建引擎
    return create_app(settings)


def test_yaml_users_login_and_role_gates(tmp_path):
    """yaml 多用户登录与角色断言：admin/reviewer 均可登录（哈希由
    hash_password 生成——算法与 yaml 内哈希咬合）；reviewer 对 admin 端点
    403、普通业务 API 放行；错误口令 401。"""
    app = _build_users_yaml_app(tmp_path, [
        {"username": "admin", "password_hash": hash_password("pw-admin-1"),
         "role": "admin"},
        {"username": "bob", "password_hash": hash_password("pw-bob-1"),
         "role": "reviewer"},
    ])
    try:
        with TestClient(app) as c:
            admin_login = c.post("/api/v1/auth/login", json={
                "username": "admin", "password": "pw-admin-1"})
            assert admin_login.status_code == 200
            body = admin_login.json()
            assert body["username"] == "admin"
            assert body["role"] == "admin"
            assert body["user_id"].startswith("user_")

            reviewer_login = c.post("/api/v1/auth/login", json={
                "username": "bob", "password": "pw-bob-1"})
            assert reviewer_login.status_code == 200
            assert c.get("/api/v1/auth/me").json()["role"] == "reviewer"

            # reviewer 是合法登录用户：普通业务 API 放行；admin 端点 403
            assert c.get("/api/v1/tags").status_code == 200
            assert c.get("/api/v1/config").status_code == 403

            # 错误口令 → 401 固定文案（不区分用户名/密码哪个错）
            wrong = c.post("/api/v1/auth/login",
                           json={"username": "bob", "password": "wrong"})
            assert wrong.status_code == 401
            assert wrong.json() == {"detail": "用户名或密码错误"}
    finally:
        app.state.engine.dispose()


def test_yaml_removed_user_session_401(tmp_path):
    """账号从配置移除（重启后）→ 存量令牌回查不到用户 → 401：配置用户是
    会话身份回查的唯一来源（令牌仅承载身份，不保登录态）。"""
    app = _build_users_yaml_app(tmp_path, [
        {"username": "bob", "password_hash": hash_password("pw-bob-1"),
         "role": "reviewer"},
    ])
    try:
        with TestClient(app) as c:
            assert c.post("/api/v1/auth/login", json={
                "username": "bob", "password": "pw-bob-1"}).status_code == 200
            assert c.get("/api/v1/tags").status_code == 200
            # 模拟「重启后 bob 已从配置移除」：替换启动时装载的用户列表
            from tagplatform.services.auth.users import AuthUser

            c.app.state.users = [AuthUser(
                username="admin", password_hash=hash_password("admin123"),
                role="admin")]
            assert c.get("/api/v1/tags").status_code == 401
    finally:
        app.state.engine.dispose()


def test_yaml_role_change_effective_without_relogin(tmp_path):
    """配置改角色（重启后）→ 存量令牌按当前配置角色生效：reviewer 令牌升
    admin 即可过 admin 门槛（角色以配置现值为准，令牌载荷不承载授权）。"""
    app = _build_users_yaml_app(tmp_path, [
        {"username": "bob", "password_hash": hash_password("pw-bob-1"),
         "role": "reviewer"},
    ])
    try:
        with TestClient(app) as c:
            assert c.post("/api/v1/auth/login", json={
                "username": "bob", "password": "pw-bob-1"}).status_code == 200
            assert c.get("/api/v1/config").status_code == 403
            # 模拟「重启后 bob 角色改为 admin」
            from tagplatform.services.auth.users import AuthUser

            c.app.state.users = [AuthUser(
                username="bob", password_hash=hash_password("pw-bob-1"),
                role="admin")]
            assert c.get("/api/v1/config").status_code == 200
    finally:
        app.state.engine.dispose()


# ---------- 会话密钥来自 Settings（TAGPLT_SESSION_SECRET 生效） ----------

def test_custom_session_secret_is_honored(tmp_path):
    """app 配置了自定义密钥时：dev-secret 签的令牌被拒，自签令牌通过——
    证明签发与校验都取 Settings.session_secret（生产 TAGPLT_SESSION_SECRET
    生效的依据）。自建 app（不经 conftest client，密钥是 app 级配置）。"""
    from tagplatform.api import create_app
    from tagplatform.capabilities.storage import create_engine_for
    from tagplatform.capabilities.storage.models import Base
    from tagplatform.settings import Settings

    db_path = tmp_path / "tagplatform.db"
    settings = Settings(database_path=str(db_path), use_mock_embedder=True,
                        use_mock_llm=True, generation_workers=0,
                        session_secret="prod-ish-secret")
    engine = create_engine_for(str(db_path))
    Base.metadata.create_all(engine)
    engine.dispose()

    app = create_app(settings)
    with TestClient(app) as custom_client:
        # 登录 cookie 以自定义密钥签发 → 校验通过
        login = custom_client.post("/api/v1/auth/login", json={
            "username": "admin", "password": "admin123"})
        assert login.status_code == 200
        assert custom_client.get("/api/v1/tags").status_code == 200
        # dev-secret（默认值）签发的合法格式令牌 → 401（密钥不匹配）
        stale = create_session_token("user_x", "admin", _DEV_SECRET)
        custom_client.cookies.delete("tagplatform_session")
        custom_client.cookies.set("tagplatform_session", stale,
                                  domain="testserver")
        assert custom_client.get("/api/v1/tags").status_code == 401
    app.state.engine.dispose()
