from collections.abc import Callable, Sequence
from typing import TypeVar

from tagplatform.capabilities.prompts.open_review import OPEN_SCORING_PROMPT, OPEN_SCORING_RETRY_HINT
from .types import ScoringItem

T = TypeVar("T")
OPEN_SCORING_BATCH_SIZE = 20


def normalize_key(text: str) -> str:
    return "".join(ch for ch in text.casefold() if ch.isalnum()) or text.strip()


def batch_by_unique_tag(
    items: Sequence[T],
    tag_getter: Callable[[T], str],
    batch_size: int = 20,
) -> list[list[T]]:
    """将待评估标签分批：每批最多 batch_size 条，且批内 normalize_key(tag) 严格唯一。

    彻底消除向模型发送 t0 / candidate_id 等人为编号的需要，同时 100% 避免
    跨目录同名标签在同一批请求中产生回填歧义。
    """
    batches: list[list[T]] = []
    batch_keys: list[set[str]] = []
    for item in items:
        key = normalize_key(tag_getter(item))
        placed = False
        for batch, keys in zip(batches, batch_keys):
            if len(batch) < batch_size and key not in keys:
                batch.append(item)
                keys.add(key)
                placed = True
                break
        if not placed:
            batches.append([item])
            batch_keys.append({key})
    return batches


def build_open_scoring_messages(film_text: str, items: Sequence[ScoringItem], *,
                                frame_parts=None, retry=False) -> list[dict]:
    rows = ["## 待评估标签"]
    for item in items:
        rows.append(f"- 标签：{item.tag}")
        for field, value in (("通用释义", item.desc), ("取证层级", item.level),
                             ("目录路径", item.dir_path), ("目录定义", item.dir_description)):
            if value and value.strip():
                rows.append(f"  - {field}：{value.strip()}")
    if retry:
        rows.extend(["", OPEN_SCORING_RETRY_HINT])
    body = "\n".join(rows)
    if frame_parts:
        content = [{"type": "text", "text": film_text}] if film_text else []
        content.extend([*frame_parts, {"type": "text", "text": body}])
    else:
        content = "\n\n".join(filter(None, (film_text, body)))
    return [{"role": "system", "content": OPEN_SCORING_PROMPT}, {"role": "user", "content": content}]
