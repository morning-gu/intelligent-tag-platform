"""认证配置化（数据层重构 Task 11）测试共用辅助。

users 建号 API 与 DB 账号服务已退役：需要「reviewer 登录态」的用例改为
直接替换 app 启动装载的配置用户列表（app.state.users）——「换用户 = 改
配置后重启」在测试内的等价物。真实 yaml 装载路径由 test_auth_password /
test_auth_api 专职覆盖，这里只造角色门槛用的登录态。
"""

from tagplatform.services.auth.password import hash_password
from tagplatform.services.auth.users import AuthUser


def become_reviewer(client, username: str = "bob", password: str = "pw-bob-1"):
    """把 client 的 app 用户配置换成单 reviewer 并完成登录。

    返回登录响应（内部已断言 200——登录失败即测试失败，调用方无需兜断言）。
    """
    client.app.state.users = [
        AuthUser(username=username, password_hash=hash_password(password),
                 role="reviewer")]
    client.post("/api/v1/auth/logout")
    login = client.post("/api/v1/auth/login",
                        json={"username": username, "password": password})
    assert login.status_code == 200, f"become_reviewer 登录失败：{login.text}"
    return login
