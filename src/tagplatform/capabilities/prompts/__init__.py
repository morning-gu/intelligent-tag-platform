"""Prompt 本地化设施：模板常量读取与渲染（纯读、无 DB、无状态）。

四层重构 Task 3 起 prompt 不再外置 DB（prompt_template 表不在 v4_0001
基线——旧链 0018 曾 drop 该表，DB 版本机制随之删除）：文案是开发者
资产，git 即版本机制。本包是纯读设施——get_prompt 返回本地常量（未知
mode 抛 ValueError，调用方显式失败），render_prompt 是纯文本渲染函数
（str.format 语义）；占位符白名单由 ALLOWED_FIELDS 导出。

Phase 5 Task 3（2026-12-16）起 MODES 为空元组：closed 转自拼
（ClosedTagProducer.builds_prompt=True，评分腿在 closed/scorer.py 内按
system/user 消息结构自拼——材料渲染方案 Task 6 后五槽模板已退役删除，
不消费外部模板），open/websearch 亦均
自拼——本包不再注册任何 mode 模板，GET /api/v1/prompts 因此返回空
列表（预期行为；全量文案清单走 /api/v1/prompts/registry）。get_prompt
（未知 mode ValueError）、render_prompt（通用渲染分支，模板型生产器
经 assemble 消费）、ALLOWED_FIELDS 保留——读取表清空但读取/渲染设施
不变。
"""

__all__ = [
    "ALLOWED_FIELDS",
    "MODES",
    "REQUIRED_PLACEHOLDERS",
    "get_prompt",
    "render_prompt",
]

# 支持的模板 mode：closed 转自拼（builds_prompt=True）后无外部模板
# mode——空元组（open 由内置 mtg 流水线自拼 prompt，websearch 同自拼）。
MODES: tuple[str, ...] = ()

# 各 mode 模板必须包含的占位符（mode 集随 MODES 清空——2026-12-16）。
REQUIRED_PLACEHOLDERS: dict[str, tuple[str, ...]] = {}

# 占位符白名单：render_prompt 只以 content 一个关键字实参调用（通用
# 渲染分支，assemble.build_spec），模板里任何其他字段（如含 {"tag_id":
# ...} 的 JSON 输出示例、空的 {}）都属非法文案。字面花括号用 {{ }}
# 双写转义。mode 模板清空后白名单随渲染设施保留。
ALLOWED_FIELDS: frozenset[str] = frozenset({"content"})

# mode → 模板常量（本地化的读取表；新增 mode = 加常量 + 更新契约映射）
_MODE_TEMPLATES: dict[str, str] = {}
assert set(_MODE_TEMPLATES) == set(MODES)  # 读取表与 mode 枚举不漂移


def get_prompt(mode: str) -> str:
    """返回指定 mode 的本地模板文本常量；未知 mode 抛 ValueError。

    无 DB 无状态：返回值即 templates.py 常量本体（git 即版本）。缺模板
    属代码错误（常量缺失应有测试拦截），运行时显式失败、不静默回退。
    """
    if mode not in _MODE_TEMPLATES:
        raise ValueError(f"未知 mode：{mode}")
    return _MODE_TEMPLATES[mode]


def render_prompt(template_text: str, **fields: str) -> str:
    """以 fields 填充模板占位符（str.format 语义；纯函数）。

    缺少某个占位符的实参时 KeyError 自然抛出；多余实参被忽略。
    """
    return template_text.format(**fields)
