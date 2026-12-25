"""提示词清单。"""
from . import open_generation, open_review
from tagplatform.capabilities.prompts.templates import (
    CLOSED_ASSEMBLY_NOTE, CLOSED_CONFIDENCE_ASSETS_NOTE,
    CLOSED_CONFIDENCE_CCONS_NOTE,
    CLOSED_CONFIDENCE_CMOD_NOTE, CLOSED_CONFIDENCE_CVER_NOTE,
    CLOSED_VERIFICATION_PROMPT,
    DIRECT_CONTENT_HEADER, DIRECT_FORMAT, DIRECT_GOAL, DIRECT_PROMPT_VERSION,
    DIRECT_RETRY_HEAD, DIRECT_RETRY_TAIL, DIRECT_STAND, DIRECT_STAND_HEADER,
    LLM_RECALL_FORMAT, LLM_RECALL_RETRY_TAIL,
    RERANK_FORMAT, RERANK_GOAL, RERANK_LEAD_GATED, RERANK_LEAD_POOL,
    RERANK_RETRY_TAIL, RERANK_STAND_AUDIENCE, RERANK_TASK_AUDIENCE,
    RERANK_TASK_RELEVANCE,
    SCORER_FORMAT_SCENE_NO_REF, SCORER_FORMAT_SCENE_REF,
    SCORER_GOAL_EVIDENCE_CHARACTER, SCORER_GOAL_EVIDENCE_CONTENT,
    SCORER_GOAL_EVIDENCE_SCENE, SCORER_GOAL_RELEVANCE_CHARACTER,
    SCORER_GOAL_RELEVANCE_CONTENT, SCORER_GOAL_RELEVANCE_SCENE,
    SCORER_RETRY_HINT,
    SCORER_STAND_EVIDENCE, SCORER_STAND_RELEVANCE,
    SCORER_TEMPLATE_TEXT,
)


def list_prompt_registry() -> list[dict]:
    """返回三组只读清单（JSON 形状：module/title/items[name/text]）。

    组序 = closed → open → open_review。closed 组（Phase 5 Task 3 起）：
    SCORER_* v5 模板族 + DIRECT_* 整库直选对照臂常量（2026-12-20）+ 核验
    常量 + 组装说明——v4 双模板/双 retry hint 常量已随 legacy 臂退役删除
    （无 mode 模板）。
    """
    return [
        {
            "module": "closed",
            "title": "闭环生成",
            "items": [
                {"name": "SCORER_TEMPLATE_TEXT", "text": SCORER_TEMPLATE_TEXT},
                {"name": "SCORER_GOAL_RELEVANCE_CONTENT",
                 "text": SCORER_GOAL_RELEVANCE_CONTENT},
                {"name": "SCORER_GOAL_EVIDENCE_CONTENT",
                 "text": SCORER_GOAL_EVIDENCE_CONTENT},
                {"name": "SCORER_STAND_RELEVANCE", "text": SCORER_STAND_RELEVANCE},
                {"name": "SCORER_STAND_EVIDENCE", "text": SCORER_STAND_EVIDENCE},
                {"name": "SCORER_GOAL_RELEVANCE_SCENE",
                 "text": SCORER_GOAL_RELEVANCE_SCENE},
                {"name": "SCORER_GOAL_RELEVANCE_CHARACTER",
                 "text": SCORER_GOAL_RELEVANCE_CHARACTER},
                {"name": "SCORER_GOAL_EVIDENCE_SCENE",
                 "text": SCORER_GOAL_EVIDENCE_SCENE},
                {"name": "SCORER_GOAL_EVIDENCE_CHARACTER",
                 "text": SCORER_GOAL_EVIDENCE_CHARACTER},
                {"name": "SCORER_FORMAT_SCENE_REF",
                 "text": SCORER_FORMAT_SCENE_REF},
                {"name": "SCORER_FORMAT_SCENE_NO_REF",
                 "text": SCORER_FORMAT_SCENE_NO_REF},
                {"name": "SCORER_RETRY_HINT", "text": SCORER_RETRY_HINT},
                {"name": "DIRECT_GOAL", "text": DIRECT_GOAL},
                {"name": "DIRECT_STAND", "text": DIRECT_STAND},
                {"name": "DIRECT_FORMAT", "text": DIRECT_FORMAT},
                {"name": "DIRECT_STAND_HEADER", "text": DIRECT_STAND_HEADER},
                {"name": "DIRECT_CONTENT_HEADER",
                 "text": DIRECT_CONTENT_HEADER},
                {"name": "DIRECT_RETRY_HEAD", "text": DIRECT_RETRY_HEAD},
                {"name": "DIRECT_RETRY_TAIL", "text": DIRECT_RETRY_TAIL},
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
                {"name": "DIRECT_PROMPT_VERSION",
                 "text": DIRECT_PROMPT_VERSION},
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
