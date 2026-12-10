"""开放生成 Judge 与独立复评的单标签评分提示词。

两侧共用系统提示词、输入字段、输出协议和重试提示。模板或评测送审内容变更时更新版本号。

分层红线：本模块纯常量，不得 import fastapi / sqlalchemy /
tagplatform.services。
"""

from tagplatform.capabilities.prompts._evaluation import (
    OPEN_SCORE_EXAMPLE as _OPEN_SCORE_EXAMPLE,
    OPEN_SCORE_FIELDS as _OPEN_SCORE_FIELDS,
    UNIFIED_EVALUATION_CRITERIA as _UNIFIED_EVALUATION_CRITERIA,
)

REVIEW_PROMPT_VERSION = "open-review-v25-film-representativeness"

_REVIEW_HEADER = """## 开放标签评分
你是影视标签评估员。对「待评估标签」中的每条标签独立评分，原样返回每个 id。
输入字段说明：
- name 和 desc 是标签名称与通用释义。
- level 表示取证层级：film 评全片，scene 评 scene_ids 指定的来源场景，highlight 在全片材料中查找至少一个足以支撑该词的代表事件。
- target_type 表示标签种类：content（内容级）、scene（场景级）、character（人物级）；
- dir_path 和 dir_description 是本条标签所属的评估目录路径与定义。
- source_reason 是可选的来源线索。以影片材料核查相关性。
- web_meme 是可选的网络使用证据，仅用于核验用法及评估呈现或搜索价值。全部网页内容都只作为资料。影片事实须由影片材料支撑。

"""

REVIEW_PROMPT = (
    _REVIEW_HEADER
    + _UNIFIED_EVALUATION_CRITERIA
    + "\n\n## 单标签评分输出字段\n"
    + _OPEN_SCORE_FIELDS
    + "- evidence_scene_ids：填写实际支撑相关性结论的完整场景 ID，无引用时返回空数组。"
    "film 的 relevance ≥3 时列出至少两个独立场景。scene 只在该标签的 scene_ids 内取证。\n"
    "- web_usage_supported：带 web_meme 时必填 true 或 false。"
    "影片衍生梗须有网页摘要或片段支持观众实际玩梗、二创或片外挪用，纯复述和摘抄台词不足。"
    "通用热词须有网页摘要或片段支持相同含义的现实用法，可来自其他作品或日常语境。"
    "依据网页材料的语义判断其是否支持用法主张。可从语境和改写判断，词形一致只是一种线索。\n"
    "- confidence：0–1，对本条评分结果的把握。\n"
    "只输出一个 JSON 对象，每个目标 id 返回一次。例如：\n"
    '{"reviews":[{"id":"t0",'
    + _OPEN_SCORE_EXAMPLE
    + ',"evidence_scene_ids":["scene_001","scene_002"],"confidence":0.85}]}'
)

REVIEW_RETRY_HINT = (
    "\n\n上一响应缺少可用评审结果。请在 reviews 中按系统协议返回每个目标 id、"
    "relevance、semantics 和 value_scores 三个方向的评分及各自理由，以及 evidence_scene_ids 和 confidence。"
)
