"""工具共用的同步 HTTP POST 传输。"""
from collections.abc import Callable

# url、请求头和请求体字节 -> HTTP 状态码和响应文本
HttpTransport = Callable[[str, dict[str, str], bytes], tuple[int, str]]


def build_http_transport(
    *, proxy: str, verify_ssl: bool, timeout: float,
) -> HttpTransport:
    import httpx2

    def transport(url: str, headers: dict[str, str], body: bytes) -> tuple[int, str]:
        with httpx2.Client(proxy=proxy or None, verify=verify_ssl, timeout=timeout) as client:
            response = client.post(url, content=body, headers=headers)
            return response.status_code, response.text

    return transport
