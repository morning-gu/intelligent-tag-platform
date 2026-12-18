"""面向模型的统一生成协议。模型的额外字段不会写入领域记录。"""

import re
from dataclasses import dataclass

from tagplatform.capabilities.llm.response_json import payload

from .types import DirectoryItem


def clean(value):
    return value.strip() if isinstance(value, str) else ""


def _path(value):
    return re.sub(r"\s*/\s*", "/", clean(value).strip(" \t\n‘’“”\"'《》\u0060"))


def resolve_dir_path(raw_dir, batch_dirs) -> DirectoryItem | None:
    return {d.dir_path: d for d in batch_dirs}.get(_path(raw_dir))


@dataclass(frozen=True)
class Proposal:
    tag: str
    desc: str
    path: str
    scenes: tuple[str, ...]
    reason: str
    character: str = ""

    @classmethod
    def read(cls, row):
        if not isinstance(row, dict):
            return None
        tag = clean(row.get("tag"))
        if not 1 <= len(tag) <= 20:
            return None
        refs = row.get("scenes")
        ids = tuple(dict.fromkeys(filter(None, map(clean, refs)))) if isinstance(refs, list) else ()
        return cls(
            tag,
            clean(row.get("desc")),
            _path(row.get("dir")),
            ids,
            clean(row.get("reason")),
            clean(row.get("character")),
        )


def parse_unified_tags(raw):
    data = payload(raw)
    rows = data.get("tags") if isinstance(data, dict) else data
    if not isinstance(rows, list) or (rows and not any(isinstance(row, dict) for row in rows)):
        raise ValueError("生成结果须包含 tags 列表")
    return [item for row in rows if (item := Proposal.read(row)) is not None]
