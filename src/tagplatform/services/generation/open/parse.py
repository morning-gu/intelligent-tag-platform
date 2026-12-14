"""生成响应的结构校验与请求内路由。"""
import json
import re
from .types import DirectoryItem


def payload(raw):
    start = re.search(r"[\[{]", raw)
    if not start:
        raise ValueError("响应缺少 JSON")
    return json.JSONDecoder().raw_decode(raw[start.start():])[0]


def clean(value):
    return value.strip() if isinstance(value, str) else ""


def path(value):
    return re.sub(r"\s*/\s*", "/", clean(value).strip(" \t\n‘’“”\"'《》`"))


def resolve_dir_path(raw_dir: str | None, batch_dirs) -> DirectoryItem | None:
    target = path(raw_dir)
    return next((d for d in batch_dirs if d.dir_path == target), None)


def parse_unified_tags(raw, *, derived=False):
    body = payload(raw)
    rows = body.get("tags") if isinstance(body, dict) else body
    if not isinstance(rows, list):
        raise ValueError("响应缺少 tags 数组")
    result = []
    for row in rows:
        if not isinstance(row, dict) or not 0 < len(tag := clean(row.get("tag"))) <= 20:
            continue
        scenes = row.get("scenes")
        ids = dict.fromkeys(clean(s) for s in scenes if clean(s)) if isinstance(scenes, list) else {}
        item = dict(tag=tag, desc=clean(row.get("desc")), dir=path(row.get("dir")),
                    scenes=tuple(ids), reason=clean(row.get("reason")))
        if derived:
            item["level"] = "scene" if row.get("level") == "scene" else "content"
        result.append(item)
    return result
