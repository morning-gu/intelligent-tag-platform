from tagplatform.capabilities.prompts.open_generation import (
    DERIVED_MEME_SEARCH_PROMPT,
    DERIVED_MEME_SEARCH_USER,
)
from tagplatform.services.tags.open_scoring import Target

from ..types import ASSET_MEME_DIR_DESCRIPTION, ASSET_MEME_DIR_PATH, OpenCandidate


async def discover(session, dirs):
    result = []
    target = Target("content", session.spec.asset_id)
    for draft in await session.run("web_derived", DERIVED_MEME_SEARCH_PROMPT, DERIVED_MEME_SEARCH_USER):
        proposal = draft.proposal
        # 目录由程序指定。兼容旧响应中的显式目录，仍拒绝指向其他目录的结果。
        if not proposal.path or proposal.path == ASSET_MEME_DIR_PATH:
            result.append(
                OpenCandidate(
                    draft.candidate_id,
                    proposal.tag,
                    proposal.desc,
                    None,
                    ASSET_MEME_DIR_PATH,
                    ASSET_MEME_DIR_DESCRIPTION,
                    (),
                    proposal.reason,
                    "web_derived",
                    draft.level,
                    target,
                )
            )
        else:
            session.audit.setdefault("invalid_routes", []).append(draft.candidate_id)
    return result
