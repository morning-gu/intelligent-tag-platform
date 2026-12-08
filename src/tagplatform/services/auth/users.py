"""配置用户装载（数据层重构 Task 11：账号配置文件化）。

用户不再落库：`settings.users_file` 指向的 yaml 是唯一账号来源——顶层
列表，每条 username / password_hash / role 三字段，**口令是哈希值**
（hash_password 产物，`pbkdf2$200000$salt_hex$hash_hex`，不是明文）；
文件为空时回落单管理员 admin，口令取 `settings.admin_password`
（TAGPLT_ADMIN_PASSWORD：进程 env 与 .env 均生效、进程 env 优先——走
Settings 字段而非直读 os.environ，否则 load_users 在 create_app 里早于
make_llm_client 的 load_dotenv，只在 .env 配的口令会被静默丢掉）。

产品语义：换用户/改口令 = 改配置（yaml 或环境变量）后重启——无运行时
建号/改密 API（users 路由与 DB 账号服务已退役）。装载在 create_app 一次
完成（挂 app.state.users），请求期零额外 IO。

分层红线：本模块不得 import fastapi（设计文档 §9.4）。
"""

import hashlib
from dataclasses import dataclass
from pathlib import Path

import yaml

from tagplatform.services.auth.password import hash_password
from tagplatform.settings import Settings

# 回落管理员的固定用户名与角色（users_file 为空时）
ADMIN_USERNAME = "admin"
ADMIN_ROLE = "admin"

# 合法角色取值（与旧建号 API 的 Literal["admin", "reviewer"] 同口径）
_ROLES = ("admin", "reviewer")


@dataclass(frozen=True)
class AuthUser:
    """配置用户：username / password_hash / role 三字段（无 DB 主键）。"""

    username: str
    password_hash: str
    role: str


def stable_user_id(username: str) -> str:
    """配置用户的稳定 user_id：`user_` + sha256(username) 前 8 hex。

    无 DB 主键后，登录摘要与令牌载荷仍保持 `user_` 前缀的旧形状；同一
    username 恒得同一 id——改配置重启后存量令牌仍能回查到该用户。
    """
    return "user_" + hashlib.sha256(username.encode("utf-8")).hexdigest()[:8]


def load_users(settings: Settings) -> list[AuthUser]:
    """装载配置用户：`users_file` 非空读 yaml；为空回落单管理员 admin。

    回落口令走 `settings.admin_password`（TAGPLT_ADMIN_PASSWORD：进程 env
    与 .env 均生效、进程 env 优先）——不直读 os.environ：load_users 在
    create_app 里早于 make_llm_client 的 load_dotenv（.env 合并进进程
    env 发生在 llm 工厂里），直读进程 env 会把只在 .env 配置的口令静默
    丢掉、回落 admin123。

    坏配置（文件缺失/YAML 解析失败/顶层非列表/字段缺失或为空/角色非法/
    口令不是哈希/重名/空列表）一律抛 ValueError——fail fast，不带着半套
    账号上线（指了 users_file 却读不出来时静默回落单 admin，等于把鉴权
    面悄悄改掉，宁可启动炸）。
    """
    if not settings.users_file:
        return [AuthUser(username=ADMIN_USERNAME,
                         password_hash=hash_password(settings.admin_password),
                         role=ADMIN_ROLE)]
    return _load_users_file(settings.users_file)


def _load_users_file(path: str) -> list[AuthUser]:
    """读 users yaml 并逐条校验装载（错误信息带条目定位与文件路径）。"""
    file_path = Path(path)
    if not file_path.is_file():
        raise ValueError(f"用户配置文件不存在：{path}")
    try:
        raw = yaml.safe_load(file_path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ValueError(f"用户配置文件 YAML 解析失败：{path}（{exc}）") from exc
    if not isinstance(raw, list):
        raise ValueError(f"用户配置文件顶层需为用户列表：{path}")
    users: list[AuthUser] = []
    seen: set[str] = set()
    for index, entry in enumerate(raw, start=1):
        if not isinstance(entry, dict):
            raise ValueError(f"用户配置第 {index} 条不是对象：{path}")
        username = entry.get("username")
        password_hash = entry.get("password_hash")
        role = entry.get("role")
        if not isinstance(username, str) or not username:
            raise ValueError(f"用户配置第 {index} 条 username 缺失或为空：{path}")
        if not isinstance(password_hash, str) or not (
                password_hash.startswith("pbkdf2$") and password_hash.count("$") == 3):
            # yaml 里放的是哈希值：最常见的错是把明文口令写进来——结构校验
            # 在启动期拦下，而不是等该用户永远登录失败
            raise ValueError(
                f"用户配置第 {index} 条 password_hash 需为 hash_password 产物"
                f"（pbkdf2$轮数$盐$哈希）：{path}")
        if role not in _ROLES:
            raise ValueError(
                f"用户配置第 {index} 条 role 需为 {list(_ROLES)}：{path}")
        if username in seen:
            raise ValueError(f"用户配置重名：{username}（{path}）")
        seen.add(username)
        users.append(AuthUser(username=username, password_hash=password_hash,
                              role=role))
    if not users:
        raise ValueError(f"用户配置为空列表（无任何可登录账号）：{path}")
    return users
