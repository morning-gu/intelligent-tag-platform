"""一次请求的名称空间。调用者用内部身份管理恢复和回填。"""

from collections.abc import Callable, Sequence
from typing import TypeVar

from tagplatform.capabilities.prompts.open_review import (
    OPEN_CHARACTER_QUALITY_SCORING_PROMPT,
    OPEN_CHARACTER_SCORING_PROMPT,
    OPEN_CHARACTER_SCORING_RETRY_HINT,
    OPEN_INDEPENDENT_REVIEW_INSTRUCTION,
    OPEN_MEME_QUALITY_SCORING_PROMPT,
    OPEN_QUALITY_SCORING_PROMPT,
    OPEN_QUALITY_SCORING_RETRY_HINT,
    OPEN_SCENE_QUALITY_SCORING_PROMPT,
    OPEN_SCENE_SCORING_PROMPT,
    OPEN_SCENE_SCORING_RETRY_HINT,
    OPEN_SCORING_PROMPT,
    OPEN_SCORING_RETRY_HINT,
)
from tagplatform.services.content.rendering import messages

from .types import ScoringItem

T = TypeVar("T")
OPEN_SCORING_BATCH_SIZE = 20


def normalize_key(text: str) -> str:
    return "".join(filter(str.isalnum, text.casefold())) or text.strip()


def batch_by_unique_tag(
    items: Sequence[T], tag_getter: Callable[[T], str], batch_size=OPEN_SCORING_BATCH_SIZE
):
    if batch_size < 1:
        raise ValueError("批大小必须大于零")
    partitions = []
    for item in items:
        key = normalize_key(tag_getter(item))
        for part in partitions:
            if key not in part and len(part) < batch_size:
                part[key] = item
                break
        else:
            partitions.append({key: item})
    return [list(part.values()) for part in partitions]


def _quality_label(index: int, item: ScoringItem):
    yield f"- 候选编号：{index}"
    for key, value in zip(
        ("标签", "通用释义", "目录路径", "目录定义"),
        (item.tag, item.desc, item.dir_path, item.dir_description),
        strict=True,
    ):
        if value and value.strip():
            yield f"  - {key}：{value.strip()}"


_QUALITY_PROMPTS = {
    "meme": OPEN_MEME_QUALITY_SCORING_PROMPT,
    "content": OPEN_QUALITY_SCORING_PROMPT,
    "scene": OPEN_SCENE_QUALITY_SCORING_PROMPT,
    "character": OPEN_CHARACTER_QUALITY_SCORING_PROMPT,
}


def build_open_quality_scoring_messages(items, *, scope="content", retry=False):
    blocks = ["\n".join(_quality_label(index, item)) for index, item in enumerate(items, 1)]
    block = "\n".join(["## 待评估标签", *blocks])
    if retry:
        hint = (
            "只重评本批编号，每条返回 id、semantics、presentation、search、confidence，格式同上。"
            if scope == "meme" else OPEN_QUALITY_SCORING_RETRY_HINT
        )
        block += "\n\n" + hint
    prompt = _QUALITY_PROMPTS.get(scope, OPEN_QUALITY_SCORING_PROMPT)
    return messages(prompt, block)


def _label(item: ScoringItem):
    yield f"- 标签：{item.tag}"
    for key, value in zip(
        ("通用释义", "取证层级"),
        (item.desc, item.level),
        strict=True,
    ):
        if value and value.strip():
            yield f"  - {key}：{value.strip()}"


def _scene_label(index: int, item: ScoringItem):
    yield f"- 候选编号：{index}"
    for key, value in zip(
        ("标签", "对应场景", "通用释义"),
        (item.tag, item.target.id, item.desc),
        strict=True,
    ):
        if value and value.strip():
            yield f"  - {key}：{value.strip()}"


def _relevance_block(lines, *, review, retry_hint):
    sections = [OPEN_INDEPENDENT_REVIEW_INSTRUCTION] if review else []
    sections.append("## 待评估标签\n" + lines)
    if retry_hint:
        sections.append(retry_hint)
    return "\n\n".join(sections)


def build_open_scoring_messages(film_text, items, *, frame_parts=None, retry=False, review=False):
    block = _relevance_block(
        "\n".join(line for item in items for line in _label(item)),
        review=review,
        retry_hint=OPEN_SCORING_RETRY_HINT if retry else None,
    )
    if not frame_parts:
        return messages(OPEN_SCORING_PROMPT, "\n\n".join(filter(None, (film_text, block))))
    parts = [dict(type="text", text=film_text)] if film_text else []
    return messages(OPEN_SCORING_PROMPT, [*parts, *frame_parts, dict(type="text", text=block)])


def build_open_scene_scoring_messages(material_text, items, *, frame_parts=None, retry=False, review=False):
    blocks = ["\n".join(_scene_label(index, item)) for index, item in enumerate(items, 1)]
    block = _relevance_block(
        "\n\n".join(blocks),
        review=review,
        retry_hint=OPEN_SCENE_SCORING_RETRY_HINT if retry else None,
    )
    if not frame_parts:
        return messages(
            OPEN_SCENE_SCORING_PROMPT, "\n\n".join(filter(None, (material_text, block)))
        )
    parts = [dict(type="text", text=material_text)] if material_text else []
    return messages(
        OPEN_SCENE_SCORING_PROMPT, [*parts, *frame_parts, dict(type="text", text=block)]
    )


def _character_label(index: int, char_name: str, item: ScoringItem):
    yield f"- 候选编号：{index}"
    yield f"  - 目标角色：{char_name}"
    for key, value in zip(
        ("标签", "通用释义"),
        (item.tag, item.desc),
        strict=True,
    ):
        if value and value.strip():
            yield f"  - {key}：{value.strip()}"


def build_open_character_scoring_messages(
    material_text, items, char_name_by_id, *, frame_parts=None, retry=False, review=False
):
    blocks = [
        "\n".join(_character_label(index, char_name_by_id[item.target.id], item))
        for index, item in enumerate(items, 1)
    ]
    block = _relevance_block(
        "\n".join(blocks),
        review=review,
        retry_hint=OPEN_CHARACTER_SCORING_RETRY_HINT if retry else None,
    )
    if not frame_parts:
        return messages(
            OPEN_CHARACTER_SCORING_PROMPT, "\n\n".join(filter(None, (material_text, block)))
        )
    parts = [dict(type="text", text=material_text)] if material_text else []
    return messages(
        OPEN_CHARACTER_SCORING_PROMPT, [*parts, *frame_parts, dict(type="text", text=block)]
    )
