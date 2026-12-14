from tagplatform.capabilities.prompts.open_generation import (
    GENERIC_MEME_SEARCH_PROMPT, GENERIC_MEME_SEARCH_USER, GENERIC_MEME_BIND_PROMPT,
)
from tagplatform.services.content.rendering import messages
from tagplatform.services.tags.open_scoring import normalize_key
from ..types import OpenCandidate
from ..parse import parse_unified_tags, resolve_dir_path
from ..render import render_directories


def discover(session, dirs):
    rows = session.run("web_generic", GENERIC_MEME_SEARCH_PROMPT, GENERIC_MEME_SEARCH_USER)
    drafts = {}
    for i, row in enumerate(rows):
        drafts.setdefault(normalize_key(row["tag"]), (f"wg-{i}", row))
    session.audit.update(bound=0, unbound=[], binding_calls=[])
    if not drafts:
        return []
    lines = [render_directories(dirs), "", "## 候选通用热梗"]
    for _, row in drafts.values():
        lines.append("- " + row["tag"])
        for k, label in (("desc", "释义"), ("reason", "理由")):
            if row[k]:
                lines.append(f"  - {label}：{row[k]}")
    request = messages(GENERIC_MEME_BIND_PROMPT, "\n".join(lines))
    raw = session.ask("web_bind", request)
    session.audit["binding_calls"].append(dict(messages=request, raw=raw))
    result = []
    for row in parse_unified_tags(raw):
        d = resolve_dir_path(row["dir"], dirs)
        key = normalize_key(row["tag"])
        if not d or key not in drafts:
            session.audit.setdefault("invalid_routes", []).append(row)
            continue
        cid, original = drafts.pop(key)
        result.append(OpenCandidate(cid, original["tag"], row["desc"], d.dir_id, d.dir_path,
                                    d.description, (), row["reason"], "web_generic"))
    session.audit.update(bound=len(result), unbound=[r["tag"] for _, r in drafts.values()])
    return result
