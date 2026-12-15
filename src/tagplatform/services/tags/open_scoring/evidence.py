"""合并结构化证据与理由引用。只匹配本轮可见的完整标识。"""

import re
from functools import lru_cache


@lru_cache(maxsize=64)
def _pattern(ids):
    tokens = "|".join(re.escape(s) for s in sorted(ids, key=lambda s: (-len(s), s)))
    return re.compile(rf"(?<![A-Za-z0-9_-])(?:{tokens})(?![A-Za-z0-9_-])")


def select_open_scene_evidence(known_ids, evidence_scene_ids, relevance_reason):
    allowed = frozenset(filter(None, known_ids))
    if not allowed:
        return ()
    ordered = dict.fromkeys(s for s in evidence_scene_ids if isinstance(s, str) and s in allowed)
    ordered.update(dict.fromkeys(_pattern(allowed).findall(relevance_reason)))
    return tuple(ordered)
