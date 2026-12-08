"""认证域（B1）测试：密码哈希/校验与配置用户装载（数据层重构 Task 11）。

DB 账号服务（create_user / get_user_by_username / bootstrap_admin）与
users 建号路由已随账号配置文件化退役：账号来源是 users.load_users——
`users_file` yaml（口令为哈希值）或空值回落单管理员 admin（口令取
TAGPLT_ADMIN_PASSWORD，默认 admin123）。坏配置启动即抛 ValueError
（fail fast，不带着半套账号上线）。
"""

import pytest
import yaml

from tagplatform.settings import Settings
from tagplatform.services.auth import (
    AuthUser,
    hash_password,
    load_users,
    verify_password,
)


# ---------- 密码哈希与校验 ----------

def test_hash_is_salted():
    """同一密码两次哈希结果不同（盐随机），但都能通过校验。"""
    a, b = hash_password("same-pwd"), hash_password("same-pwd")
    assert a != b
    assert verify_password("same-pwd", a) and verify_password("same-pwd", b)


def test_verify_wrong_password_false():
    """错密码返回 False（不抛）。"""
    stored = hash_password("right-password")
    assert verify_password("wrong-password", stored) is False
    assert verify_password("", stored) is False


@pytest.mark.parametrize("stored", [
    "",
    "not-a-hash",
    "md5$200000$abcd",  # 未知 scheme 前缀
    "pbkdf2$200000$aa",  # 段数不足
    "pbkdf2$abc$0011$0011",  # 轮数非数字
    "pbkdf2$200000$zzzz$0011",  # 盐非十六进制
    "pbkdf2$200000$0011$éé",  # hash 段非 ASCII（compare_digest 抛 TypeError）
])
def test_verify_bad_format_false_no_raise(stored):
    """坏格式一律返回 False，绝不抛异常（与错密码同路径）。"""
    assert verify_password("anything", stored) is False


# ---------- 配置用户装载（users.py，Task 11 配置化） ----------

def test_load_users_from_yaml(tmp_path):
    """yaml 多用户装载：username/password_hash/role 三字段逐条映射、文件
    序保持；口令是哈希值——由 hash_password 生成再装载，同算法可校验
    （yaml 哈希格式与 hash_password 咬合）。"""
    users_file = tmp_path / "users.yaml"
    users_file.write_text(yaml.safe_dump([
        {"username": "admin", "password_hash": hash_password("pw-admin-1"),
         "role": "admin"},
        {"username": "bob", "password_hash": hash_password("pw-bob-1"),
         "role": "reviewer"},
    ]), encoding="utf-8")

    users = load_users(Settings(users_file=str(users_file)))

    assert isinstance(users[0], AuthUser)
    assert [(u.username, u.role) for u in users] == [
        ("admin", "admin"), ("bob", "reviewer")]
    assert verify_password("pw-admin-1", users[0].password_hash)
    assert verify_password("pw-bob-1", users[1].password_hash)


def test_load_users_empty_file_falls_back_admin(monkeypatch):
    """users_file 空 → 回落单管理员 admin（口令 TAGPLT_ADMIN_PASSWORD，
    默认 admin123）——conftest client fixture 登录走的就是这条路（零改动）。"""
    monkeypatch.delenv("TAGPLT_ADMIN_PASSWORD", raising=False)
    users = load_users(Settings(users_file=""))
    assert len(users) == 1
    admin = users[0]
    assert admin.username == "admin"
    assert admin.role == "admin"
    assert verify_password("admin123", admin.password_hash)


def test_load_users_fallback_password_from_env(tmp_path, monkeypatch):
    """回落口令取 TAGPLT_ADMIN_PASSWORD（与 conftest 登录同源）。"""
    monkeypatch.setenv("TAGPLT_ADMIN_PASSWORD", "e2e-admin-pw")
    users = load_users(Settings(users_file=""))
    assert verify_password("e2e-admin-pw", users[0].password_hash)
    assert not verify_password("admin123", users[0].password_hash)


def test_load_users_fallback_password_from_env_file(tmp_path, monkeypatch):
    """回落口令支持 .env 口径（审查修复钉死用例）：TAGPLT_ADMIN_PASSWORD
    只写在 .env（进程 env 未设）也必须生效——Settings 字段化
    （admin_password）后 pydantic-settings 直接读 .env，不依赖
    make_llm_client 里 load_dotenv 的合并时机（旧实现直读 os.environ，
    而 load_users 在 create_app 早于该合并——.env 口令被静默丢掉回落
    admin123）。"""
    monkeypatch.delenv("TAGPLT_ADMIN_PASSWORD", raising=False)
    env_file = tmp_path / ".env"
    env_file.write_text("TAGPLT_ADMIN_PASSWORD=strong-pass-1\n",
                        encoding="utf-8")
    users = load_users(Settings(users_file="", _env_file=str(env_file)))
    assert users[0].username == "admin"
    assert verify_password("strong-pass-1", users[0].password_hash)
    assert not verify_password("admin123", users[0].password_hash)


def test_admin_password_process_env_overrides_env_file(tmp_path, monkeypatch):
    """进程 env 优先于 .env（与 load_dotenv override=False 的旧口径等价：
    两者并存时以进程 env 为准）。"""
    monkeypatch.setenv("TAGPLT_ADMIN_PASSWORD", "proc-pass-1")
    env_file = tmp_path / ".env"
    env_file.write_text("TAGPLT_ADMIN_PASSWORD=file-pass-1\n",
                        encoding="utf-8")
    users = load_users(Settings(users_file="", _env_file=str(env_file)))
    assert verify_password("proc-pass-1", users[0].password_hash)
    assert not verify_password("file-pass-1", users[0].password_hash)


@pytest.mark.parametrize("content", [
    "username: admin\n",  # 顶层非列表
    "[]\n",  # 空列表（无任何可登录账号）
    "- password_hash: pbkdf2$200000$aa$bb\n  role: admin\n",  # 缺 username
    "- username: admin\n  role: admin\n",  # 缺 password_hash
    "- username: admin\n  password_hash: pbkdf2$200000$aa$bb\n",  # 缺 role
    "- username: admin\n  password_hash: pbkdf2$200000$aa$bb\n"
    "  role: superuser\n",  # 非法角色
    "- username: admin\n  password_hash: plaintext-not-hash\n"
    "  role: admin\n",  # 口令放明文（不是 hash_password 产物）
    "- username: a\n  password_hash: pbkdf2$200000$aa$bb\n  role: admin\n"
    "- username: a\n  password_hash: pbkdf2$200000$cc$dd\n  role: reviewer\n",
])
def test_load_users_rejects_bad_yaml(tmp_path, content):
    """坏配置一律 ValueError（启动即炸）：结构/字段/角色/明文口令/重名。"""
    users_file = tmp_path / "users.yaml"
    users_file.write_text(content, encoding="utf-8")
    with pytest.raises(ValueError):
        load_users(Settings(users_file=str(users_file)))


def test_load_users_missing_file_fails_fast(tmp_path):
    """users_file 指向不存在的文件 → ValueError（不静默回落默认 admin：
    指了文件就是想要多用户，静默回落会把鉴权面悄悄变成单 admin）。"""
    with pytest.raises(ValueError):
        load_users(Settings(users_file=str(tmp_path / "nope.yaml")))


def test_create_app_loads_users_state(tmp_path, monkeypatch):
    """create_app 装载配置用户到 app.state.users（请求期零 IO）：回落路径
    的 TAGPLT_ADMIN_PASSWORD 在构建期生效（原 lifespan 引导的等价物，
    Task 11 配置化）。"""
    from tagplatform.api import create_app

    monkeypatch.setenv("TAGPLT_ADMIN_PASSWORD", "e2e-admin-pw")
    settings = Settings(database_path=str(tmp_path / "tagplatform.db"),
                        use_mock_embedder=True, use_mock_llm=True,
                        generation_workers=0)
    app = create_app(settings)
    try:
        users = app.state.users
        assert [u.username for u in users] == ["admin"]
        assert users[0].role == "admin"
        assert verify_password("e2e-admin-pw", users[0].password_hash)
    finally:
        app.state.engine.dispose()
