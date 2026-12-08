"""登录校验（配置用户，数据层重构 Task 11：账号配置文件化）。

分层红线：本模块不得 import fastapi（设计文档 §9.4）——登录路由在 api 层
（Task 2）。authenticate 对启动时装载的配置用户（users.load_users 产物，
挂 app.state.users）做用户名/口令校验：命中返回 AuthUser，任何失败（用户
不存在 / 口令错 / 空口令输入）返回 None——不区分原因（不向请求方泄漏
账号存在性）。

时序守卫（沿用 B1/B2 契约）：
- 空口令输入先于 verify 拦下（此路径无 verify、与用户存在性无关）；
- 用户不存在路径对固定 dummy 串（DUMMY_VERIFY_HASH）执行一次真实代价
  的校验，抹平"用户存在但口令错（真 verify）vs 用户不存在（零 verify）"
  的响应时序差——账号存在性探测侧信道消除。
"""

from tagplatform.services.auth.password import DUMMY_VERIFY_HASH, verify_password
from tagplatform.services.auth.users import AuthUser


def find_user_by_username(users: list[AuthUser], username: str) -> AuthUser | None:
    """配置用户按用户名精确查找；不存在返回 None。"""
    return next((u for u in users if u.username == username), None)


def authenticate(users: list[AuthUser], username: str,
                 password: str) -> AuthUser | None:
    """校验登录凭据；成功返回对应 AuthUser，失败返回 None（不区分原因）。"""
    if not password:
        # 空口令输入先行拦下（B1 遗留守卫）：无 verify、与用户存在性无关
        return None
    user = find_user_by_username(users, username)
    if user is None:
        # 时序抹平：用户不存在也对固定 dummy 串做一次真实代价的校验
        verify_password(password, DUMMY_VERIFY_HASH)
        return None
    if not verify_password(password, user.password_hash):
        return None
    return user
