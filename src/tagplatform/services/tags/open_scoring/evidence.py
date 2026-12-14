import re

def select_open_scene_evidence(known_ids, evidence_scene_ids, relevance_reason):
    allowed = {sid for sid in known_ids if sid}
    cited = [sid for sid in evidence_scene_ids if sid in allowed]
    if allowed:
        alternatives = "|".join(map(re.escape, sorted(allowed, key=len, reverse=True)))
        pattern = rf"(?<![A-Za-z0-9_-])(?:{alternatives})(?![A-Za-z0-9_-])"
        cited.extend(re.findall(pattern, relevance_reason))
    return tuple(dict.fromkeys(cited))
