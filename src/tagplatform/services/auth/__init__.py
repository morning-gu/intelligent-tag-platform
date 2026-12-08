"""认证域核心包：密码哈希/校验、配置用户装载、登录校验与会话令牌。

分层红线：本包不得 import fastapi（设计文档 §9.4）——登录路由、会话
cookie 下发与 get_current_user 依赖在 api 层，本包只提供核心密码学、
配置用户装载（users.py）、凭据校验与令牌编解码，供 api 层复用。

数据层重构 Task 11（账号配置文件化）：create_user / get_user_by_username /
bootstrap_admin 的 DB 版本随 users 路由退役——账号来源是 users.load_users
（users_file yaml 或默认回落单 admin），换用户/改口令 = 改配置重启。
"""

from tagplatform.services.auth.password import (
    DUMMY_VERIFY_HASH,
    hash_password,
    verify_password,
)
from tagplatform.services.auth.service import (
    authenticate,
    find_user_by_username,
)
from tagplatform.services.auth.session import create_session_token, parse_session_token
from tagplatform.services.auth.users import AuthUser, load_users, stable_user_id

__all__ = [
    "hash_password",
    "verify_password",
    "DUMMY_VERIFY_HASH",
    "create_session_token",
    "parse_session_token",
    "authenticate",
    "find_user_by_username",
    "load_users",
    "AuthUser",
    "stable_user_id",
]
