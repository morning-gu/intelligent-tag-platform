"""从理由文本中正则提取本轮可见的完整场景标识。"""

import re
from functools import lru_cache


@lru_cache(maxsize=64)
def _pattern(ids):
    tokens = "|".join(re.escape(s) for s in sorted(ids, key=lambda s: (-len(s), s)))
    return re.compile(rf"(?<![A-Za-z0-9_-])(?:{tokens})(?![A-Za-z0-9_-])")


def extract_scene_ids(known_ids, text) -> tuple[str, ...]:
    allowed = frozenset(filter(None, known_ids))
    if not allowed or not isinstance(text, str) or not text:
        return ()
    return tuple(dict.fromkeys(_pattern(allowed).findall(text)))


def select_open_scene_evidence(known_ids, relevance_reason):
    return extract_scene_ids(known_ids, relevance_reason)
