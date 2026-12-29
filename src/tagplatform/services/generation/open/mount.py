"""将通过判定的候选投影为最终挂载，按实际挂载对象统计配额，独立梗不参与通用配额。

通用配额按粒度分键（拍板 8）：content 挂载吃 pipeline 派生的 Top-N 上限
（policy.max_tags 的 content_cap 与 ceil 派生 per_dir）；scene/character
挂载维持现状常量——每挂载点 10、每目录 2（显式 max_tags_per_dir 仍对全级生效）。
"""

from collections import Counter

from tagplatform.services.generation.base import Evidence, ProducedTag
from tagplatform.services.generation.review_detail import open_review_projection
from tagplatform.services.tags.open_scoring import normalize_key

from .types import ASSET_MEME_DIR_PATH

_MAX_CONTENT_TAGS = 10
_MAX_CONTENT_TAGS_PER_DIR = 2


def mount(spec, common, private, verdicts, matches, audit, *, content_cap=None, per_dir=None):
    scenes = {s.scene_id: s for s in spec.content.content.scenes}
    character_names = {
        c.character_id: (c.name or "").strip()
        for c in spec.content.content.characters
        if isinstance(c.character_id, str) and c.character_id.strip() and (c.name or "").strip()
    }
    # 流水线传入已解析的全片配额，其他挂载层级沿用各自上限。
    content_cap = content_cap if content_cap is not None else _MAX_CONTENT_TAGS
    per_dir = per_dir or spec.policy.max_tags_per_dir or _MAX_CONTENT_TAGS_PER_DIR
    # 拍板 8：Top-N 的 ceil 派生 per_dir 只绑 content 级挂载；scene/character
    # 维持现状常量（每挂载点 10、每目录 2），仅显式 max_tags_per_dir 对全级
    # 生效——派生值不外溢进非 content 挂载（与 content_cap 分键同款）。
    noncontent_per_dir = spec.policy.max_tags_per_dir or _MAX_CONTENT_TAGS_PER_DIR
    target_counts = Counter()
    dir_counts = Counter()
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
        if c.is_derived_meme:
            level = c.level
            target = v.evidence_scene_ids[0] if level == "scene" else spec.asset_id
        else:
            dir_scope = spec.library.scope_of(directory) if spec.library and directory else c.target.scope
            if dir_scope != c.target.scope:
                raise ValueError(
                    f"候选 {cid} 目标范围 {c.target.scope} 与目录适用范围 {dir_scope} 不一致"
                )
            level = c.target.scope
            target = c.target.id
        mount_target = (level, target)
        key = (c.is_derived_meme, level, target, normalize_key(name))
        tag_key = (level, target, tag_id) if tag_id else None

        def drop(why, kept=None, kept_tag=None):
            audit.dropped.append(
                dict(
                    candidate_id=cid, tag=c.tag, source=c.source, stage="mount", why=why, kept=kept,
                    kept_tag=kept_tag,
                )
            )

        if c.is_derived_meme and name in names:
            drop("与最终通用标签完全同名", names[name], name)
            return
        existing = positions.get(key) or (ids.get(tag_key) if tag_key else None)
        if existing:
            _, record = existing
            record["members"].append(cid)
            drop("同一挂载点已有本次产出的相同标签", record["candidate_id"], record["tag"])
            return
        if not c.is_derived_meme:
            counts_toward_quota = not hit or spec.policy.catalog_hits_consume_quota
            if counts_toward_quota:
                # 拍板 8：配额按粒度分键——Top-N（content_cap 与 ceil 派生
                # per_dir）只绑 content 级挂载；scene/character 挂载维持每
                # 挂载点常量 10、每目录常量 2，max_tags 派生值不外溢。
                cap = content_cap if level == "content" else _MAX_CONTENT_TAGS
                level_per_dir = per_dir if level == "content" else noncontent_per_dir
                if target_counts[mount_target] >= cap or dir_counts[mount_target, directory] >= level_per_dir:
                    audit.library["truncated"].append(cid)
                    drop("通用配额已满" if target_counts[mount_target] >= cap else "单目录配额已满")
                    return
                target_counts[mount_target] += 1
                dir_counts[mount_target, directory] += 1
            names.setdefault(name, cid)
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
        target_name = character_names.get(target) if level == "character" else None
        tag = ProducedTag(
            origin="catalog" if hit else "generated",
            tag_id=tag_id,
            tag_name=name,
            candidate_type=None,
            candidate_description=None if hit else desc or None,
            relevance_score=match.similarity if match and audit.library["size"] else None,
            confidence=v.confidence,
            **open_review_projection(
                relevance=v.relevance,
                relevance_reason=v.relevance_reason,
                semantics=v.semantics,
                semantics_reason=v.semantics_reason,
                value=v.value,
                value_scores=v.value_scores,
                value_reasons=v.value_reasons,
                score_pass=v.score_pass,
                score_reason=v.score_reason,
            ),
            evidence=evidence,
            level=level,
            target_type=level,
            target_id=target,
            target_name=target_name,
            dir_id=directory,
            alias_name=c.tag if hit and c.tag != name else None,
            candidate_sources=[c.source],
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
            **({"target_name": target_name} if target_name else {}),
            description=desc,
            evidence=list(v.evidence_scene_ids),
            candidate_sources=tag.candidate_sources,
        )
        positions[key] = (tag, record)
        if tag_key:
            ids[tag_key] = (tag, record)
        audit.accepted.append(record)
        output.append(tag)

    def common_rank(c):
        verdict = verdicts[c.candidate_id]
        return (
            -verdict.value,
            -verdict.semantics,
            -verdict.relevance,
            matches[c.candidate_id].similarity,
        )

    for c in sorted(common, key=common_rank):
        emit(c)
    for c in sorted(
        private,
        key=lambda c: (-verdicts[c.candidate_id].value, -verdicts[c.candidate_id].relevance),
    ):
        emit(c)
    return output
