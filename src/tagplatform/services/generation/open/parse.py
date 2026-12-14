"""面向模型的统一生成协议。模型的额外字段不会写入领域记录。"""

import json
import re
from dataclasses import dataclass

from .types import DirectoryItem


def clean(value):
    return value.strip() if isinstance(value, str) else ""


def payload(raw):
    decoder = json.JSONDecoder()
    for match in re.finditer(r"[\[{]", raw):
        try:
            obj, _ = decoder.raw_decode(raw, match.start())
        except ValueError:
            continue
        if isinstance(obj, (list, dict)):
            return obj
    raise ValueError("响应缺少完整 JSON 对象")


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
            tag, clean(row.get("desc")), _path(row.get("dir")), ids, clean(row.get("reason"))
        )


def parse_unified_tags(raw):
    data = payload(raw)
    rows = data.get("tags") if isinstance(data, dict) else data
    if not isinstance(rows, list):
        raise ValueError("生成结果须包含 tags 列表")
    return [item for row in rows if (item := Proposal.read(row)) is not None]
