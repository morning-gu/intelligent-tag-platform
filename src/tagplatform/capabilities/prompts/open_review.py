"""开放评测整片盲评提示词（与 Judge 共用统一条目表请求模板与判决输出协议）。

复判 Task 3：评审提示词与生产 judge 收敛到 `capabilities/prompts/_evaluation.py`
的同一份 VERDICT_TEMPLATE（统一 header「## 标签质量评估」+ 影片内容 +
待评估条目表 + 统一评分标准 + v2 输出规范），REVIEW_PROMPT 即该模板对象本身
（A/B 干净对照）；旧「## 开放评测补充规则」节与协议附注退役——统一 header
起始串保留为 mock 分流标志。改 rubric 或输出协议措辞应 bump
REVIEW_PROMPT_VERSION。

分层红线：本模块纯常量，不得 import fastapi / sqlalchemy /
tagplatform.services。
"""

from tagplatform.capabilities.prompts._evaluation import (
    VERDICT_RETRY_HINT as _VERDICT_RETRY_HINT,
    VERDICT_TEMPLATE as _VERDICT_TEMPLATE,
)

REVIEW_PROMPT_VERSION = "open-review-v15"

REVIEW_PROMPT = _VERDICT_TEMPLATE

REVIEW_RETRY_HINT = _VERDICT_RETRY_HINT
