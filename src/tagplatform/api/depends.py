"""API 层认证依赖：会话解析（get_current_user）与管理员门槛（require_admin）。

属 api 层（可 import fastapi）；令牌编解码在 auth/session.py（纯函数层），
用户来源是启动时装载的配置用户（services/auth/users.py 的 load_users，
数据层重构 Task 11 配置化——挂 app.state.users，见 create_app）。本模块
负责"cookie → 配置用户"的装配与两级权限门槛：
- get_current_user：无 cookie / 签名无效 / 已过期 / 账号已不在当前配置
  统一 401（不向请求方区分原因——避免向未登录方泄漏令牌细节）；角色以
  当前配置现值为准（令牌载荷仅承载身份，不承载授权——改配置重启后无需
  重登录即按新角色生效；账号被移除则存量令牌立即失效）。
- require_admin：非 admin 角色 403（未登录仍由内层 get_current_user 401）。
"""

from fastapi import Depends, HTTPException, Request

from tagplatform.services.auth.session import parse_session_token
from tagplatform.services.auth.users import AuthUser, stable_user_id

# 会话 cookie 名（登录下发、依赖解析、登出清除共用同一常量）
SESSION_COOKIE_NAME = "tagplatform_session"


def get_auth_users(request: Request) -> list[AuthUser]:
    """配置用户依赖：返回 app 启动时经 load_users 装载的用户列表。"""
    return request.app.state.users


def get_current_user(request: Request,
                     users: list[AuthUser] = Depends(get_auth_users)) -> AuthUser:
    """会话依赖：cookie 令牌解析 → 按载荷 user_id 在配置用户中回查；任何
    失败 401。"""
    token = request.cookies.get(SESSION_COOKIE_NAME)
    payload = (parse_session_token(token, request.app.state.settings.session_secret)
               if token else None)
    user_id = payload.get("user_id") if payload else None
    user = (next((u for u in users if stable_user_id(u.username) == user_id), None)
            if isinstance(user_id, str) else None)
    if user is None:
        raise HTTPException(status_code=401, detail="未登录或会话已过期")
    return user


def require_admin(user: AuthUser = Depends(get_current_user)) -> AuthUser:
    """管理员门槛依赖：非 admin 角色 403（未登录由内层 401，先行短路）。"""
    if user.role != "admin":
        raise HTTPException(status_code=403, detail="需要管理员权限")
    return user
