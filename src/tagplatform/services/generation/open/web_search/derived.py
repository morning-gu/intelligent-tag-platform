from tagplatform.capabilities.prompts.open_generation import DERIVED_MEME_SEARCH_PROMPT, DERIVED_MEME_SEARCH_USER
from ..types import OpenCandidate, ASSET_MEME_DIR_PATH, ASSET_MEME_DIR_DESCRIPTION


def discover(session, dirs):
    rows = session.run("web_derived", DERIVED_MEME_SEARCH_PROMPT, DERIVED_MEME_SEARCH_USER)
    result = []
    for i, row in enumerate(rows):
        if row["dir"] != ASSET_MEME_DIR_PATH:
            session.audit.setdefault("invalid_routes", []).append(row)
            continue
        result.append(OpenCandidate(f"wd-{i}", row["tag"], row["desc"], None,
                                    ASSET_MEME_DIR_PATH, ASSET_MEME_DIR_DESCRIPTION,
                                    (), row["reason"], "web_derived", row["level"]))
    return result
