from tagplatform.capabilities.prompts.open_generation import (
    GENERIC_MEME_BIND_PROMPT,
    GENERIC_MEME_SEARCH_PROMPT,
    GENERIC_MEME_SEARCH_USER,
)
from tagplatform.services.content.rendering import messages
from tagplatform.services.tags.open_scoring import Target, normalize_key

from ..parse import parse_unified_tags, resolve_dir_path
from ..render import render_directories
from ..types import OpenCandidate


def _binding_request(dirs, drafts):
    items = [render_directories(dirs), "", "## 候选通用热梗"]
    for draft in drafts:
        item = draft.proposal
        items.extend([f"- {item.tag}", f"  - 释义：{item.desc}", f"  - 理由：{item.reason}"])
    return messages(GENERIC_MEME_BIND_PROMPT, "\n".join(items))


async def discover(session, dirs):
    queue = {}
    for draft in await session.run("web_generic", GENERIC_MEME_SEARCH_PROMPT, GENERIC_MEME_SEARCH_USER):
        queue.setdefault(normalize_key(draft.proposal.tag), draft)
    audit = session.audit
    audit.update(binding_calls=[], bound=0, unbound=[])
    if not queue:
        return []
    request = _binding_request(dirs, queue.values())
    raw = await session.ask("web_bind", request)
    audit["binding_calls"].append(dict(raw=raw, messages=request))
    candidates = []
    for proposal in parse_unified_tags(raw):
        key = normalize_key(proposal.tag)
        d = resolve_dir_path(proposal.path, dirs)
        if d is None or d.scope not in {"content", "scene"} or key not in queue:
            audit.setdefault("invalid_routes", []).append(
                dict(tag=proposal.tag, path=proposal.path)
            )
            continue
        draft = queue.pop(key)
        candidates.append(
            OpenCandidate(
                draft.candidate_id,
                draft.proposal.tag,
                proposal.desc or draft.proposal.desc,
                d.dir_id,
                d.dir_path,
                d.description,
                (),
                proposal.reason or draft.proposal.reason,
                "web_generic",
                d.scope,
                Target("content", session.spec.asset_id),
            )
        )
    audit.update(bound=len(candidates), unbound=[v.proposal.tag for v in queue.values()])
    return candidates
