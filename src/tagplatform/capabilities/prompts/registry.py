"""提示词清单。"""
from . import open_generation, open_review
from tagplatform.capabilities.prompts.templates import (
    CLOSED_ASSEMBLY_NOTE, CLOSED_CONFIDENCE_ASSETS_NOTE,
    CLOSED_CONFIDENCE_CCONS_NOTE,
    CLOSED_CONFIDENCE_CMOD_NOTE, CLOSED_CONFIDENCE_CVER_NOTE,
    CLOSED_VERIFICATION_PROMPT,
    DIRECT_CONTENT_HEADER, DIRECT_GOAL, DIRECT_RETRY_HEAD, DIRECT_STAND,
    DIRECT_STAND_EMO_SYNONYM, DIRECT_STAND_HEADER,
    LLM_RECALL_FORMAT, LLM_RECALL_RETRY_TAIL,
    RERANK_FORMAT, RERANK_GOAL, RERANK_LEAD_GATED, RERANK_LEAD_POOL,
    RERANK_RETRY_TAIL, RERANK_STAND_AUDIENCE, RERANK_TASK_AUDIENCE,
    RERANK_TASK_RELEVANCE,
    SCORER_FORMAT_SCENE_NO_REF, SCORER_FORMAT_SCENE_REF,
    SCORER_RETRY_HINT,
    SCORER_ROLE_CHARACTER_EVIDENCE_DESC,
    SCORER_ROLE_CHARACTER_EVIDENCE_DIALOGUE,
    SCORER_ROLE_CHARACTER_RELEVANCE,
    SCORER_ROLE_CONTENT_EVIDENCE_DESC,
    SCORER_ROLE_CONTENT_EVIDENCE_DIALOGUE,
    SCORER_ROLE_CONTENT_EVIDENCE_VISUAL,
    SCORER_ROLE_CONTENT_RELEVANCE,
    SCORER_ROLE_SCENE_EVIDENCE_DESC,
    SCORER_ROLE_SCENE_EVIDENCE_DIALOGUE,
    SCORER_ROLE_SCENE_EVIDENCE_VISUAL,
    SCORER_ROLE_SCENE_RELEVANCE,
    SCORER_STAND_EVIDENCE, SCORER_STAND_GENRE_REFINE,
    SCORER_STAND_RELEVANCE,
    SCORER_STAND_RELEVANCE_CHARACTER, SCORER_STAND_RELEVANCE_SCENE,
)


def list_prompt_registry() -> list[dict]:
    """返回三组只读清单（JSON 形状：module/title/items[name/text]）。

    组序 = closed → open → open_review。closed 组：SCORER_* system 常量
    族（材料渲染方案 2026-12-31——各评分腿 system 三段的角色/评分标准/
    输出要求常量与 SCORER_RETRY_HINT；v5 五槽模板 SCORER_TEMPLATE_TEXT
    与 6 个 SCORER_GOAL_* 已随 Task 6 退役删除）+ DIRECT_* 整库直选对照
    臂常量（2026-12-20，现 llm_recall/rank_strategies 消费）+ 核验常量 +
    组装说明——v4 双模板/双 retry hint 常量已随 legacy 臂退役删除（无
    mode 模板）。
    """
    return [
        {
            "module": "closed",
            "title": "闭环生成",
            "items": [
                {"name": "SCORER_STAND_RELEVANCE", "text": SCORER_STAND_RELEVANCE},
                {"name": "SCORER_STAND_GENRE_REFINE",
                 "text": SCORER_STAND_GENRE_REFINE},
                {"name": "SCORER_STAND_EVIDENCE", "text": SCORER_STAND_EVIDENCE},
                {"name": "SCORER_ROLE_CONTENT_RELEVANCE",
                 "text": SCORER_ROLE_CONTENT_RELEVANCE},
                {"name": "SCORER_ROLE_CONTENT_EVIDENCE_DESC",
                 "text": SCORER_ROLE_CONTENT_EVIDENCE_DESC},
                {"name": "SCORER_ROLE_CONTENT_EVIDENCE_DIALOGUE",
                 "text": SCORER_ROLE_CONTENT_EVIDENCE_DIALOGUE},
                {"name": "SCORER_ROLE_CONTENT_EVIDENCE_VISUAL",
                 "text": SCORER_ROLE_CONTENT_EVIDENCE_VISUAL},
                {"name": "SCORER_ROLE_SCENE_RELEVANCE",
                 "text": SCORER_ROLE_SCENE_RELEVANCE},
                {"name": "SCORER_ROLE_SCENE_EVIDENCE_DESC",
                 "text": SCORER_ROLE_SCENE_EVIDENCE_DESC},
                {"name": "SCORER_ROLE_SCENE_EVIDENCE_DIALOGUE",
                 "text": SCORER_ROLE_SCENE_EVIDENCE_DIALOGUE},
                {"name": "SCORER_ROLE_SCENE_EVIDENCE_VISUAL",
                 "text": SCORER_ROLE_SCENE_EVIDENCE_VISUAL},
                {"name": "SCORER_ROLE_CHARACTER_RELEVANCE",
                 "text": SCORER_ROLE_CHARACTER_RELEVANCE},
                {"name": "SCORER_ROLE_CHARACTER_EVIDENCE_DESC",
                 "text": SCORER_ROLE_CHARACTER_EVIDENCE_DESC},
                {"name": "SCORER_ROLE_CHARACTER_EVIDENCE_DIALOGUE",
                 "text": SCORER_ROLE_CHARACTER_EVIDENCE_DIALOGUE},
                {"name": "SCORER_STAND_RELEVANCE_SCENE",
                 "text": SCORER_STAND_RELEVANCE_SCENE},
                {"name": "SCORER_STAND_RELEVANCE_CHARACTER",
                 "text": SCORER_STAND_RELEVANCE_CHARACTER},
                {"name": "SCORER_FORMAT_SCENE_REF",
                 "text": SCORER_FORMAT_SCENE_REF},
                {"name": "SCORER_FORMAT_SCENE_NO_REF",
                 "text": SCORER_FORMAT_SCENE_NO_REF},
                {"name": "SCORER_RETRY_HINT", "text": SCORER_RETRY_HINT},
                {"name": "DIRECT_GOAL", "text": DIRECT_GOAL},
                {"name": "DIRECT_STAND", "text": DIRECT_STAND},
                {"name": "DIRECT_STAND_EMO_SYNONYM",
                 "text": DIRECT_STAND_EMO_SYNONYM},
                {"name": "DIRECT_STAND_HEADER", "text": DIRECT_STAND_HEADER},
                {"name": "DIRECT_CONTENT_HEADER",
                 "text": DIRECT_CONTENT_HEADER},
                {"name": "DIRECT_RETRY_HEAD", "text": DIRECT_RETRY_HEAD},
                {"name": "LLM_RECALL_FORMAT", "text": LLM_RECALL_FORMAT},
                {"name": "LLM_RECALL_RETRY_TAIL",
                 "text": LLM_RECALL_RETRY_TAIL},
                {"name": "RERANK_GOAL", "text": RERANK_GOAL},
                {"name": "RERANK_LEAD_GATED", "text": RERANK_LEAD_GATED},
                {"name": "RERANK_LEAD_POOL", "text": RERANK_LEAD_POOL},
                {"name": "RERANK_TASK_RELEVANCE",
                 "text": RERANK_TASK_RELEVANCE},
                {"name": "RERANK_TASK_AUDIENCE", "text": RERANK_TASK_AUDIENCE},
                {"name": "RERANK_STAND_AUDIENCE",
                 "text": RERANK_STAND_AUDIENCE},
                {"name": "RERANK_FORMAT", "text": RERANK_FORMAT},
                {"name": "RERANK_RETRY_TAIL", "text": RERANK_RETRY_TAIL},
                {"name": "CLOSED_VERIFICATION_PROMPT",
                 "text": CLOSED_VERIFICATION_PROMPT},
                {"name": "CLOSED_ASSEMBLY_NOTE", "text": CLOSED_ASSEMBLY_NOTE},
                {"name": "CLOSED_CONFIDENCE_ASSETS_NOTE",
                 "text": CLOSED_CONFIDENCE_ASSETS_NOTE},
                {"name": "CLOSED_CONFIDENCE_CCONS_NOTE",
                 "text": CLOSED_CONFIDENCE_CCONS_NOTE},
                {"name": "CLOSED_CONFIDENCE_CVER_NOTE",
                 "text": CLOSED_CONFIDENCE_CVER_NOTE},
                {"name": "CLOSED_CONFIDENCE_CMOD_NOTE",
                 "text": CLOSED_CONFIDENCE_CMOD_NOTE},
            ],
        },
        {
            "module": "open",
            "title": "开放生成",
            "items": _items(open_generation),
        },
        {
            "module": "open_review",
            "title": "生产 Judge 与独立评审",
            "items": _items(open_review),
        },
    ]


def _items(module):
    return [{"name": name, "text": text} for name, text in vars(module).items()
            if name.isupper() and isinstance(text, str)]
