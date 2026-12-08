"""`/api/v1/auth` 路由：登录、登出与当前用户摘要。

薄路由层：凭据校验复用 tagplatform.services.auth（authenticate——空口令
守卫与时序抹平在其内，用户来源是启动时装载的配置用户，Task 11 配置化），
会话令牌经 auth.session 纯函数签发；本 router 不在 create_app 统一挂会话
保护——login 是"取会话"的入口必须开放，/me 经端点级 get_current_user
自行保护，logout 仅清 cookie（无 cookie 时幂等，无需认证）。

登录失败（用户不存在/密码错/空密码输入）统一 401 {"detail": "用户名或密码
错误"}——不区分具体原因（不泄漏账号存在性；守卫细节见 service.py）。

契约不变（前端登录页零改动）：login / me 仍返回 UserBrief{user_id,
username, role}；user_id 为配置用户的稳定派生 id（user_ + sha256(username)
前 8 hex，无 DB 主键后保持 user_ 前缀形状，见 users.stable_user_id）。
"""

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel

from tagplatform.api import get_settings_dep
from tagplatform.api.depends import (
    SESSION_COOKIE_NAME,
    get_auth_users,
    get_current_user,
)
from tagplatform.services.auth import authenticate
from tagplatform.services.auth.session import create_session_token
from tagplatform.services.auth.users import AuthUser, stable_user_id
from tagplatform.settings import Settings

router = APIRouter(prefix="/api/v1/auth")


class LoginRequest(BaseModel):
    """登录表单：用户名与明文密码（missing 字段由 FastAPI 校验 422）。"""

    username: str
    password: str


class UserBrief(BaseModel):
    """登录态用户摘要（login 响应与 /me 共用，绝不含 password_hash）。"""

    user_id: str
    username: str
    role: str


@router.post("/login", response_model=UserBrief)
def login(
    payload: LoginRequest,
    response: Response,
    users: list[AuthUser] = Depends(get_auth_users),
    settings: Settings = Depends(get_settings_dep),
) -> UserBrief:
    """登录：校验用户名密码，成功签发 HttpOnly 会话 cookie 并返回用户摘要。"""
    user = authenticate(users, payload.username, payload.password)
    if user is None:
        raise HTTPException(status_code=401, detail="用户名或密码错误")
    user_id = stable_user_id(user.username)
    token = create_session_token(user_id, user.role, settings.session_secret)
    # HttpOnly：脚本不可读（XSS 防护）；有效期内服务端校验（exp 在令牌内）；
    # samesite=lax 显式钉死（CSRF 防线，不依赖 starlette 缺省值）
    response.set_cookie(SESSION_COOKIE_NAME, token, httponly=True,
                        samesite="lax")
    return UserBrief(user_id=user_id, username=user.username, role=user.role)


@router.post("/logout")
def logout(response: Response) -> dict[str, bool]:
    """登出：清会话 cookie（幂等；令牌本身不维护服务端黑名单，登出即弃凭据）。"""
    response.delete_cookie(SESSION_COOKIE_NAME, samesite="lax")
    return {"ok": True}


@router.get("/me", response_model=UserBrief)
def me(user: AuthUser = Depends(get_current_user)) -> UserBrief:
    """当前登录用户摘要：未登录/会话过期 → 401（get_current_user）。"""
    return UserBrief(user_id=stable_user_id(user.username),
                     username=user.username, role=user.role)
