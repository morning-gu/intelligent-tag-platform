"""将通过判定的候选投影为最终挂载，独立梗不参与通用配额。"""

from collections import Counter

from tagplatform.services.generation.base import Evidence, ProducedTag
from tagplatform.services.tags.open_scoring import normalize_key

from .types import ASSET_MEME_DIR_PATH

_MAX_CONTENT_TAGS = 10
_MAX_CONTENT_TAGS_PER_DIR = 2


def mount(spec, common, private, verdicts, matches, sources, audit):
    scenes = {s.scene_id: s for s in spec.content.content.scenes}
    per_dir = spec.policy.max_tags_per_dir or _MAX_CONTENT_TAGS_PER_DIR
    counts = Counter()
    output = []
    names = {}
    positions = {}
    ids = {}

    def emit(c):
        cid = c.candidate_id
        v = verdicts[cid]
        match = matches.get(cid)
        hit = match and match.replace
        tag_id = match.tag_id if hit else None
        name = match.name if hit else c.tag
        directory = match.dir_id if hit else c.dir_id
        level = c.level if c.is_derived_meme else "content"
        target = v.evidence_scene_ids[0] if level == "scene" else spec.asset_id
        key = (c.is_derived_meme, level, target, normalize_key(name))

        def drop(why, kept=None):
            audit.dropped.append(
                dict(
                    candidate_id=cid, tag=c.tag, source=c.source, stage="mount", why=why, kept=kept
                )
            )

        if c.is_derived_meme and name in names:
            drop("与最终通用标签完全同名", names[name])
            return
        existing = positions.get(key) or ids.get(tag_id)
        if existing:
            prev, record = existing
            prev.candidate_sources = list(dict.fromkeys(prev.candidate_sources + sources[cid]))
            record["candidate_sources"] = prev.candidate_sources
            record["members"].append(cid)
            drop("同一挂载点已有本次产出的相同标签", record["candidate_id"])
            return
        if not c.is_derived_meme:
            if len(output) >= _MAX_CONTENT_TAGS or counts[directory] >= per_dir:
                audit.library["truncated"].append(cid)
                drop("通用配额已满" if len(output) >= _MAX_CONTENT_TAGS else "单目录配额已满")
                return
            counts[directory] += 1
            names[name] = cid
        evidence = []
        for sid in v.evidence_scene_ids:
            scene = scenes[sid]
            span = scene.time_range
            evidence.append(
                Evidence(
                    sid,
                    span.start_ms if span else 0,
                    span.end_ms if span else 0,
                    scene.description or v.relevance_reason,
                )
            )
        desc = spec.library.tag(tag_id).description if hit else c.desc
        tag = ProducedTag(
            origin="catalog" if hit else "generated",
            tag_id=tag_id,
            tag_name=name,
            candidate_type=None,
            candidate_description=None if hit else desc or None,
            relevance_score=match.similarity if match and audit.library["size"] else None,
            confidence=v.confidence,
            evidence=evidence,
            level=level,
            target_type=level,
            target_id=target,
            dir_id=directory,
            alias_name=c.tag if hit and c.tag != name else None,
            candidate_sources=sources[cid],
        )
        record = dict(
            candidate_id=cid,
            members=[cid],
            tag=name,
            tag_id=tag_id,
            candidate=c.tag,
            origin=tag.origin,
            dir_id=directory,
            dir_path=ASSET_MEME_DIR_PATH
            if c.is_derived_meme
            else audit.directory_paths.get(directory, c.dir_path),
            target_type=level,
            target_id=target,
            description=desc,
            evidence=list(v.evidence_scene_ids),
            candidate_sources=tag.candidate_sources,
        )
        positions[key] = (tag, record)
        if tag_id:
            ids[tag_id] = (tag, record)
        audit.accepted.append(record)
        output.append(tag)

    for c in sorted(
        common, key=lambda c: (-verdicts[c.candidate_id].value, matches[c.candidate_id].similarity)
    ):
        emit(c)
    for c in sorted(
        private,
        key=lambda c: (-verdicts[c.candidate_id].value, -verdicts[c.candidate_id].relevance),
    ):
        emit(c)
    return output
