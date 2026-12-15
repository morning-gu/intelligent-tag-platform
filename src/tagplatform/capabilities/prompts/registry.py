"""提示词清单。"""
from . import open_generation, open_review
from tagplatform.capabilities.prompts.templates import (
    CLOSED_ASSEMBLY_NOTE, CLOSED_CONFIDENCE_ASSETS_NOTE,
    CLOSED_CONFIDENCE_CCONS_NOTE,
    CLOSED_CONFIDENCE_CMOD_NOTE, CLOSED_CONFIDENCE_CVER_NOTE,
    CLOSED_RETRY_HINT, CLOSED_RETRY_HINT_NO_FRAME,
    CLOSED_TEMPLATE_NO_FRAME_TEXT, CLOSED_TEMPLATE_TEXT,
    CLOSED_VERIFICATION_PROMPT,
    SCORER_FORMAT_SCENE_REF, SCORER_GOAL_EVIDENCE_CONTENT,
    SCORER_GOAL_RELEVANCE_CONTENT, SCORER_RETRY_HINT,
    SCORER_STAND_EVIDENCE, SCORER_STAND_RELEVANCE,
    SCORER_TEMPLATE_TEXT,
)


def list_prompt_registry() -> list[dict]:
    """返回三组只读清单（JSON 形状：module/title/items[name/text]）。

    组序 = closed → open → open_review。
    """
    return [
        {
            "module": "closed",
            "title": "闭环生成",
            "items": [
                {"name": "CLOSED_TEMPLATE_TEXT", "text": CLOSED_TEMPLATE_TEXT},
                {"name": "CLOSED_TEMPLATE_NO_FRAME_TEXT",
                 "text": CLOSED_TEMPLATE_NO_FRAME_TEXT},
                {"name": "CLOSED_RETRY_HINT", "text": CLOSED_RETRY_HINT},
                {"name": "CLOSED_RETRY_HINT_NO_FRAME",
                 "text": CLOSED_RETRY_HINT_NO_FRAME},
                {"name": "SCORER_TEMPLATE_TEXT", "text": SCORER_TEMPLATE_TEXT},
                {"name": "SCORER_GOAL_RELEVANCE_CONTENT",
                 "text": SCORER_GOAL_RELEVANCE_CONTENT},
                {"name": "SCORER_GOAL_EVIDENCE_CONTENT",
                 "text": SCORER_GOAL_EVIDENCE_CONTENT},
                {"name": "SCORER_STAND_RELEVANCE", "text": SCORER_STAND_RELEVANCE},
                {"name": "SCORER_STAND_EVIDENCE", "text": SCORER_STAND_EVIDENCE},
                {"name": "SCORER_FORMAT_SCENE_REF",
                 "text": SCORER_FORMAT_SCENE_REF},
                {"name": "SCORER_RETRY_HINT", "text": SCORER_RETRY_HINT},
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
