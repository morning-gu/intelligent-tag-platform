# Review Detail Workspace Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build a database-backed review detail projection and an asset drill-down review workspace that keeps content context in the dataset.

**Architecture:** Replace `pre_asset_tag.evidence_json` with a versioned `detail_json` review projection. Generation producers populate projection fields, run import persists them, review APIs flatten them, and the frontend combines DB review rows with dataset scenes, characters, dialogues, and keyframes. Review Center remains the queue and links to `/review/assets/:assetId`.

**Tech Stack:** Python 3.12, SQLAlchemy, Alembic, Pydantic, FastAPI, React, TypeScript, Vitest, Testing Library, pytest.

**Spec:** `docs/superpowers/specs/2026-12-28-review-detail-workspace-design.md`

## Global Constraints

- Review queue runtime reads database only; it must not read run directories.
- Content, characters, dialogues, and keyframes come from the configured dataset root.
- Existing rows are not migrated; `detail_json = null` rows remain visible with fallback display.
- `relevance_score` remains fused score `Sf`; `confidence` remains final confidence.
- `asset_meme_tag` is temporary compatibility storage and is not redesigned.
- `metrics.evidence_coverage` denominator is all `pre_asset_tag` rows.
- New detail fields are optional by generation mode and are never fabricated.
- The repository may contain unrelated uncommitted changes. Do not revert or commit them; each task commits only its own listed files.
- Execute in a clean isolated worktree created from the current `main` commit that contains the spec. Do not implement in the dirty primary worktree.
- Backend tests run with `.venv\Scripts\python.exe -m pytest`.
- Frontend checks run from `frontend` with `npx tsc -b` and `npx oxlint`.

---

### Task 1: Detail Contract And Schema

**Files:**

- Create: `src/tagplatform/services/generation/review_detail.py`
- Create: `alembic/versions/v4_0006_review_detail.py`
- Modify: `src/tagplatform/capabilities/storage/models.py`
- Test: `tests/test_review_detail.py`
- Test: `tests/test_baseline_migration.py`

**Interfaces:**

- Produces: `ReviewDetail`, `ScoreDimensions`, `parse_review_detail(raw: str | None) -> ReviewDetail`.
- Later tasks rely on `PreAssetTag.detail_json`.
- Later builder functions return the same `ReviewDetail` shape.

- [ ] **Step 1: Write failing parser tests**

Create `tests/test_review_detail.py`:

```python
"""Review detail JSON contract tests."""

import json

from tagplatform.services.generation.review_detail import parse_review_detail


def test_parse_review_detail_populates_all_dimensions():
    raw = json.dumps({
        "version": 1,
        "evidence": [{
            "scene_id": "scene_005", "start_ms": 1, "end_ms": 2,
            "description": "证据", "url": None,
        }],
        "score_dimensions": {
            "semantic_similarity": {"score": 0.83},
            "content_relevance": {
                "score": 4, "normalized_score": 0.75, "reason": "相关",
            },
            "evidence_sufficiency": {
                "normalized_score": 0.875,
                "scores": {"desc": 5, "dialogue": 4},
                "reasons": {"desc": "描述", "dialogue": "台词"},
            },
            "semantic_quality": {"score": 4, "reason": "语义"},
            "tag_value": {
                "score": 3.8,
                "scores": {"presentation": 4, "search": 4},
                "reasons": {"presentation": "呈现", "search": "搜索"},
            },
        },
        "quality_decision": {"passed": True, "reason": "达标"},
    }, ensure_ascii=False)

    detail = parse_review_detail(raw)
    assert detail.version == 1
    assert detail.evidence[0].scene_id == "scene_005"
    assert detail.score_dimensions.semantic_similarity.score == 0.83
    assert detail.score_dimensions.content_relevance.score == 4
    assert detail.score_dimensions.evidence_sufficiency.scores == {
        "desc": 5, "dialogue": 4,
    }
    assert detail.quality_decision.passed is True


def test_parse_review_detail_empty_and_invalid_fallback():
    empty = parse_review_detail(None)
    assert empty.evidence == []
    assert empty.score_dimensions.semantic_similarity is None
    assert empty.quality_decision is None

    invalid = parse_review_detail("{not-json")
    assert invalid == empty


def test_parse_review_detail_rejects_wrong_version():
    try:
        parse_review_detail('{"version": 2}')
    except ValueError as exc:
        assert "detail version" in str(exc)
    else:
        raise AssertionError("expected ValueError")
```

In `tests/test_baseline_migration.py`, replace every `v4_0005` version assertion with:

```python
assert c.execute(sa.text(
    "select version_num from alembic_version")).scalar() == "v4_0006"
```

Immediately after the existing `pre_cols` assignment, add:

```python
assert "detail_json" in pre_cols
assert "evidence_json" not in pre_cols
```

- [ ] **Step 2: Run tests to verify failure**

```powershell
.venv\Scripts\python.exe -m pytest tests/test_review_detail.py tests/test_baseline_migration.py -q
```

Expected: import failure for `tagplatform.services.generation.review_detail`.

- [ ] **Step 3: Implement detail models and schema**

Create `src/tagplatform/services/generation/review_detail.py`:

```python
"""Versioned review detail projection stored in pre_asset_tag.detail_json."""

from __future__ import annotations

from pydantic import BaseModel, Field, ValidationError


class EvidenceDetail(BaseModel):
    scene_id: str
    start_ms: int
    end_ms: int
    description: str
    url: str | None = None


class SemanticSimilarityDetail(BaseModel):
    score: float


class ContentRelevanceDetail(BaseModel):
    score: int | None = None
    normalized_score: float | None = None
    reason: str | None = None


class EvidenceSufficiencyDetail(BaseModel):
    normalized_score: float | None = None
    scores: dict[str, int] = Field(default_factory=dict)
    reasons: dict[str, str] = Field(default_factory=dict)


class SemanticQualityDetail(BaseModel):
    score: int | None = None
    reason: str | None = None


class TagValueDetail(BaseModel):
    score: float | None = None
    scores: dict[str, int] = Field(default_factory=dict)
    reasons: dict[str, str] = Field(default_factory=dict)


class QualityDecision(BaseModel):
    passed: bool
    reason: str


class ScoreDimensions(BaseModel):
    semantic_similarity: SemanticSimilarityDetail | None = None
    content_relevance: ContentRelevanceDetail | None = None
    evidence_sufficiency: EvidenceSufficiencyDetail | None = None
    semantic_quality: SemanticQualityDetail | None = None
    tag_value: TagValueDetail | None = None


class ReviewDetail(BaseModel):
    version: int = 1
    evidence: list[EvidenceDetail] = Field(default_factory=list)
    score_dimensions: ScoreDimensions = Field(default_factory=ScoreDimensions)
    quality_decision: QualityDecision | None = None


def parse_review_detail(raw: str | None) -> ReviewDetail:
    if not raw:
        return ReviewDetail()
    try:
        detail = ReviewDetail.model_validate_json(raw)
    except ValidationError as exc:
        if any(error["loc"] == ("version",) for error in exc.errors()):
            raise ValueError("unsupported review detail version") from exc
        return ReviewDetail()
    if detail.version != 1:
        raise ValueError("unsupported review detail version")
    return detail
```

Create `alembic/versions/v4_0006_review_detail.py`:

```python
"""Replace pre_asset_tag evidence storage with the review detail projection."""

import sqlalchemy as sa
from alembic import op

revision = "v4_0006"
down_revision = "v4_0005"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("pre_asset_tag", sa.Column("detail_json", sa.Text(), nullable=True))
    op.drop_column("pre_asset_tag", "evidence_json")


def downgrade():
    op.add_column("pre_asset_tag", sa.Column("evidence_json", sa.Text(), nullable=True))
    op.drop_column("pre_asset_tag", "detail_json")
```

In `src/tagplatform/capabilities/storage/models.py`, replace:

```python
evidence_json: Mapped[str | None] = mapped_column(Text, nullable=True)
```

with:

```python
detail_json: Mapped[str | None] = mapped_column(Text, nullable=True)
```

- [ ] **Step 4: Run tests and migration check**

```powershell
.venv\Scripts\python.exe -m pytest tests/test_review_detail.py tests/test_baseline_migration.py -q
```

Expected: PASS.

- [ ] **Step 5: Commit**

```powershell
git add src/tagplatform/services/generation/review_detail.py alembic/versions/v4_0006_review_detail.py src/tagplatform/capabilities/storage/models.py tests/test_review_detail.py tests/test_baseline_migration.py
git commit -m "feat: add review detail contract"
```

---

### Task 2: ProducedTag Projection And JSON Round Trip

**Files:**

- Modify: `src/tagplatform/services/generation/base.py`
- Modify: `src/tagplatform/services/generation/results.py`
- Modify: `src/tagplatform/services/generation/review_detail.py`
- Test: `tests/test_results_io.py`
- Test: `tests/test_review_detail.py`

**Interfaces:**

- Consumes: `ReviewDetail` from Task 1.
- Produces: `ProducedTag` projection fields.
- Produces: `build_review_detail(tag: ProducedTag) -> ReviewDetail`.

- [ ] **Step 1: Write failing round-trip and builder tests**

Add to `tests/test_results_io.py`:

```python
def test_review_projection_round_trips():
    tag = _full_tag()
    tag.semantic_similarity_score = 0.83
    tag.content_relevance_score = 4
    tag.content_relevance_reason = "相关"
    tag.evidence_sufficiency_score = 0.875
    tag.evidence_reasons = {"desc": "描述", "dialogue": "台词"}
    tag.semantic_quality_score = 4
    tag.semantic_quality_reason = "语义"
    tag.tag_value_score = 3.8
    tag.tag_value_scores = {"presentation": 4, "search": 4}
    tag.tag_value_reasons = {"presentation": "呈现", "search": "搜索"}
    tag.quality_passed = True
    tag.quality_decision_reason = "达标"

    row = produced_tag_to_dict(tag, asset_id="tt001", asset_name="复仇者")
    _, _, restored = produced_tag_from_dict(row)
    assert restored == tag
```

Add to `tests/test_review_detail.py`:

```python
from tagplatform.services.generation.base import Evidence, ProducedTag
from tagplatform.services.generation.review_detail import build_review_detail


def test_build_review_detail_from_produced_tag():
    tag = ProducedTag(
        origin="catalog", tag_id="tag_action", tag_name="动作",
        candidate_type=None, candidate_description=None,
        relevance_score=0.88, confidence=0.92,
        evidence=[Evidence("scene_001", 1, 2, "证据")],
        semantic_similarity_score=0.83,
        content_relevance_score=4,
        content_relevance_reason="相关",
        evidence_sufficiency_score=0.875,
        evidence_scores={"desc": 5, "dialogue": 4},
        evidence_reasons={"desc": "描述", "dialogue": "台词"},
    )
    detail = build_review_detail(tag)
    assert detail.score_dimensions.semantic_similarity.score == 0.83
    assert detail.score_dimensions.content_relevance.normalized_score == 0.75
    assert detail.score_dimensions.evidence_sufficiency.scores == {
        "desc": 5, "dialogue": 4,
    }
    assert detail.quality_decision is None


def test_build_review_detail_uses_generation_reason_for_websearch():
    tag = ProducedTag(
        origin="generated", tag_id=None, tag_name="获奖信息",
        candidate_type=None, candidate_description="候选描述",
        relevance_score=None, confidence=None,
        evidence=[Evidence("scene_web", 0, 1, "来源证据",
                           url="https://example.com")],
        generation_reason="检索资料支持该获奖信息",
    )
    detail = build_review_detail(tag)
    assert detail.score_dimensions.content_relevance.reason == "检索资料支持该获奖信息"
    assert detail.score_dimensions.content_relevance.score is None
```

- [ ] **Step 2: Run tests to verify failure**

```powershell
.venv\Scripts\python.exe -m pytest tests/test_results_io.py tests/test_review_detail.py -q
```

Expected: unknown `ProducedTag` fields.

- [ ] **Step 3: Implement projection fields and serialization**

Add to `ProducedTag` in `base.py`:

```python
semantic_similarity_score: float | None = None
content_relevance_score: int | None = None
content_relevance_reason: str | None = None
evidence_sufficiency_score: float | None = None
evidence_reasons: dict[str, str] | None = None
semantic_quality_score: int | None = None
semantic_quality_reason: str | None = None
tag_value_score: float | None = None
tag_value_scores: dict[str, int] | None = None
tag_value_reasons: dict[str, str] | None = None
quality_passed: bool | None = None
quality_decision_reason: str | None = None
```

Add these keys to `produced_tag_to_dict` and matching reads in `produced_tag_from_dict`:

```python
"semantic_similarity_score": tag.semantic_similarity_score,
"content_relevance_score": tag.content_relevance_score,
"content_relevance_reason": tag.content_relevance_reason,
"evidence_sufficiency_score": tag.evidence_sufficiency_score,
"evidence_reasons": tag.evidence_reasons,
"semantic_quality_score": tag.semantic_quality_score,
"semantic_quality_reason": tag.semantic_quality_reason,
"tag_value_score": tag.tag_value_score,
"tag_value_scores": tag.tag_value_scores,
"tag_value_reasons": tag.tag_value_reasons,
"quality_passed": tag.quality_passed,
"quality_decision_reason": tag.quality_decision_reason,
```

Add to `review_detail.py`:

```python
def _normalized_relevance(score: int | None) -> float | None:
    return None if score is None else (score - 1) / 4


def build_review_detail(tag) -> ReviewDetail:
    dimensions = ScoreDimensions()
    if tag.semantic_similarity_score is not None:
        dimensions.semantic_similarity = SemanticSimilarityDetail(
            score=tag.semantic_similarity_score)
    if (tag.content_relevance_score is not None
            or tag.content_relevance_reason is not None
            or tag.generation_reason is not None):
        dimensions.content_relevance = ContentRelevanceDetail(
            score=tag.content_relevance_score,
            normalized_score=_normalized_relevance(tag.content_relevance_score),
            reason=tag.content_relevance_reason or tag.generation_reason,
        )
    if (tag.evidence_sufficiency_score is not None
            or tag.evidence_scores or tag.evidence_reasons):
        dimensions.evidence_sufficiency = EvidenceSufficiencyDetail(
            normalized_score=tag.evidence_sufficiency_score,
            scores=tag.evidence_scores or {},
            reasons=tag.evidence_reasons or {},
        )
    if (tag.semantic_quality_score is not None
            or tag.semantic_quality_reason is not None):
        dimensions.semantic_quality = SemanticQualityDetail(
            score=tag.semantic_quality_score,
            reason=tag.semantic_quality_reason,
        )
    if (tag.tag_value_score is not None or tag.tag_value_scores
            or tag.tag_value_reasons):
        dimensions.tag_value = TagValueDetail(
            score=tag.tag_value_score,
            scores=tag.tag_value_scores or {},
            reasons=tag.tag_value_reasons or {},
        )
    decision = None
    if tag.quality_passed is not None and tag.quality_decision_reason:
        decision = QualityDecision(passed=tag.quality_passed,
                                   reason=tag.quality_decision_reason)
    return ReviewDetail(
        evidence=[
            EvidenceDetail(
                scene_id=item.scene_id,
                start_ms=item.start_ms,
                end_ms=item.end_ms,
                description=item.description,
                url=item.url,
            )
            for item in tag.evidence
        ],
        score_dimensions=dimensions,
        quality_decision=decision,
    )
```

- [ ] **Step 4: Run tests**

```powershell
.venv\Scripts\python.exe -m pytest tests/test_results_io.py tests/test_review_detail.py -q
```

Expected: PASS.

- [ ] **Step 5: Commit**

```powershell
git add src/tagplatform/services/generation/base.py src/tagplatform/services/generation/results.py src/tagplatform/services/generation/review_detail.py tests/test_results_io.py tests/test_review_detail.py
git commit -m "feat: carry review projection through results"
```

---
### Task 3: Closed Producer Retains Score Reasons

**Files:**

- Modify: `src/tagplatform/services/generation/closed/rank_strategies.py`
- Modify: `src/tagplatform/services/generation/closed/producer.py`
- Test: `tests/test_closed_rank_strategies.py`
- Test: `tests/test_generation_closed.py`

**Interfaces:**

- Consumes: `ProducedTag` projection fields from Task 2.
- Produces: `RelevanceRanking.leg_reasons_by_key`.
- Produces: closed `ProducedTag` values for semantic similarity, relevance, evidence sufficiency, and evidence reasons.

- [ ] **Step 1: Write failing closed projection tests**

Add to `tests/test_closed_rank_strategies.py`:

```python
def test_rank_relevance_est_retains_evidence_reasons():
    candidates = [_cand("t1", 0.6)]
    by_id = {candidate.tag_id: candidate for candidate in candidates}
    cfg = ClosedRunConfig()
    stub = _FlakyLLM([
        _rel_body({"t1": 4}),
        _evi_body("t1", 5),
        _evi_body("t1", 4),
    ])
    ranking = rank_relevance_est(
        _spec(library=_eval_library()), stub, cfg, candidates, by_id)
    key = ("t1", "content", "")
    assert ranking.leg_reasons_by_key[key] == {
        "desc": "scene_001 争执展现冲突",
        "dialogue": "scene_001 争执展现冲突",
    }
```

Add to `tests/test_generation_closed.py`:

```python
def test_rows_to_produced_retains_review_projection():
    from types import SimpleNamespace

    from tagplatform.services.generation.closed.producer import _rows_to_produced
    from tagplatform.services.generation.closed.selection import SelectionRow
    from tagplatform.services.tags.mounting import Mount

    row = SelectionRow(
        sf=0.88, tag_id="t1", dir_id="dir_theme", applicability=4,
        evidence=[], mount=Mount("content", "a1"),
    )
    tags = _rows_to_produced(
        [row],
        by_id={"t1": SimpleNamespace(score=0.83)},
        verdict_by_key={("t1", "content", ""): {
            "tag_id": "t1", "score": 4, "reason": "相关",
        }},
        sevi_by_key={("t1", "content", ""): 0.875},
        leg_scores_by_key={("t1", "content", ""): {
            "desc": 5, "dialogue": 4,
        }},
        leg_reasons_by_key={("t1", "content", ""): {
            "desc": "描述证据", "dialogue": "台词证据",
        }},
    )
    tag = tags[0]
    assert tag.semantic_similarity_score == 0.83
    assert tag.content_relevance_score == 4
    assert tag.content_relevance_reason == "相关"
    assert tag.evidence_sufficiency_score == 0.875
    assert tag.evidence_reasons == {
        "desc": "描述证据", "dialogue": "台词证据",
    }
```

- [ ] **Step 2: Run tests to verify failure**

```powershell
.venv\Scripts\python.exe -m pytest tests/test_closed_rank_strategies.py tests/test_generation_closed.py -q
```

Expected: missing `leg_reasons_by_key` and unknown `_rows_to_produced` argument.

- [ ] **Step 3: Implement reason maps**

In `rank_strategies.py`, extend `RelevanceRanking`:

```python
leg_reasons_by_key: dict[tuple[str, str, str], dict[str, str]] = field(
    default_factory=dict)
```

Use full evidence verdicts rather than immediately reducing them to score maps:

```python
desc_verdicts = score_evidence(llm, spec, passing, "desc", cfg, trace)
dialogue_verdicts = score_evidence(llm, spec, passing, "dialogue", cfg, trace)
visual_verdicts = (
    score_evidence(llm, spec, passing, "visual", cfg, trace)
    if visual_on else []
)
desc_by_tag = {v["tag_id"]: v["score"] for v in desc_verdicts}
dialogue_by_tag = {v["tag_id"]: v["score"] for v in dialogue_verdicts}
visual_by_tag = {v["tag_id"]: v["score"] for v in visual_verdicts}
reasons = {
    "desc": {v["tag_id"]: v["reason"] for v in desc_verdicts},
    "dialogue": {v["tag_id"]: v["reason"] for v in dialogue_verdicts},
    "visual": {v["tag_id"]: v["reason"] for v in visual_verdicts},
}
```

For each selected key, add:

```python
leg_reasons_by_key[key] = {
    leg: reason_by_tag[tag_id]
    for leg, reason_by_tag in reasons.items()
    if leg in leg_scores
}
```

Apply the same pattern to the content, scene, and character scoring paths in `producer.py`.

Change `_rows_to_produced` to accept `leg_reasons_by_key` and populate:

```python
semantic_similarity_score=by_id[row.tag_id].score,
content_relevance_score=verdict["score"],
content_relevance_reason=verdict["reason"],
evidence_sufficiency_score=sevi_by_key[key],
evidence_reasons=leg_reasons_by_key.get(key),
```

- [ ] **Step 4: Run closed tests**

```powershell
.venv\Scripts\python.exe -m pytest tests/test_closed_rank_strategies.py tests/test_generation_closed.py tests/test_closed_scorer.py -q
```

Expected: PASS.

- [ ] **Step 5: Commit**

```powershell
git add src/tagplatform/services/generation/closed/rank_strategies.py src/tagplatform/services/generation/closed/producer.py tests/test_closed_rank_strategies.py tests/test_generation_closed.py
git commit -m "feat: retain closed review reasons"
```

---

### Task 4: Open Mount Retains Judge Projection

**Files:**

- Modify: `src/tagplatform/services/generation/open/mount.py`
- Modify: `src/tagplatform/services/generation/review_detail.py`
- Test: `tests/test_review_detail.py`
- Test: `tests/test_open_pipeline.py`

**Interfaces:**

- Consumes: `JudgeVerdict` fields from the latest open scoring code.
- Produces: open `ProducedTag` quality and relevance projection fields.
- Produces: `open_review_projection(...) -> dict[str, object]`.

- [ ] **Step 1: Write failing open projection tests**

Add to `tests/test_review_detail.py`:

```python
def test_open_review_projection_maps_judge_verdict():
    from tagplatform.services.generation.review_detail import open_review_projection

    projection = open_review_projection(
        relevance=4,
        relevance_reason="相关",
        semantics=4,
        semantics_reason="语义",
        value=3.8,
        value_scores={"presentation": 4, "search": 4},
        value_reasons={"presentation": "呈现", "search": "搜索"},
        score_pass=True,
        score_reason="达标",
    )
    assert projection == {
        "content_relevance_score": 4,
        "content_relevance_reason": "相关",
        "semantic_quality_score": 4,
        "semantic_quality_reason": "语义",
        "tag_value_score": 3.8,
        "tag_value_scores": {"presentation": 4, "search": 4},
        "tag_value_reasons": {"presentation": "呈现", "search": "搜索"},
        "quality_passed": True,
        "quality_decision_reason": "达标",
    }
```

Add to `tests/test_open_pipeline.py`:

```python
def test_open_mount_passes_review_projection_to_produced_tag(content_fixture):
    spec = make_spec(content_fixture)
    common = [candidate("a", "新词", "stage1")]
    verdict = SimpleNamespace(
        relevance=4,
        relevance_reason="相关",
        semantics=4,
        semantics_reason="语义",
        value=3.8,
        value_scores={"presentation": 4, "search": 4},
        value_reasons={"presentation": "呈现", "search": "搜索"},
        score_pass=True,
        score_reason="达标",
        confidence=0.9,
        evidence_scene_ids=("scene_001",),
    )
    audit = PipelineAudit("a", "t", "m", "j", library=dict(size=0, truncated=[]))
    tag, = mount(spec, common, [], {"a": verdict}, {}, audit)
    assert tag.content_relevance_score == 4
    assert tag.content_relevance_reason == "相关"
    assert tag.semantic_quality_score == 4
    assert tag.semantic_quality_reason == "语义"
    assert tag.tag_value_score == 3.8
    assert tag.quality_passed is True
    assert tag.quality_decision_reason == "达标"
```

- [ ] **Step 2: Run tests to verify failure**

```powershell
.venv\Scripts\python.exe -m pytest tests/test_review_detail.py tests/test_open_pipeline.py -q
```

Expected: missing `open_review_projection` and unset `ProducedTag` fields.

- [ ] **Step 3: Implement open mapping**

Add to `review_detail.py`:

```python
def open_review_projection(*, relevance, relevance_reason, semantics,
                           semantics_reason, value, value_scores,
                           value_reasons, score_pass, score_reason):
    return {
        "content_relevance_score": relevance,
        "content_relevance_reason": relevance_reason,
        "semantic_quality_score": semantics,
        "semantic_quality_reason": semantics_reason,
        "tag_value_score": value,
        "tag_value_scores": value_scores,
        "tag_value_reasons": value_reasons,
        "quality_passed": score_pass,
        "quality_decision_reason": score_reason,
    }
```

In `open/mount.py`, when constructing `ProducedTag`, add:

```python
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
```

- [ ] **Step 4: Run open tests**

```powershell
.venv\Scripts\python.exe -m pytest tests/test_open_pipeline.py tests/test_open_scoring.py tests/test_review_detail.py -q
```

Expected: PASS.

- [ ] **Step 5: Commit**

```powershell
git add src/tagplatform/services/generation/open/mount.py src/tagplatform/services/generation/review_detail.py tests/test_review_detail.py tests/test_open_pipeline.py
git commit -m "feat: retain open judge projection"
```

---

### Task 5: Persist Detail JSON

**Files:**

- Modify: `src/tagplatform/services/generation/persist.py`
- Test: `tests/test_persist.py`

**Interfaces:**

- Consumes: `build_review_detail(tag: ProducedTag) -> ReviewDetail`.
- Produces: `PreAssetTag.detail_json`.

- [ ] **Step 1: Write failing persistence test**

Replace the evidence JSON test in `tests/test_persist.py`:

```python
def test_persist_writes_detail_json_and_timestamps(session):
    tag = _ptag("tag_action", "动作")
    tag.semantic_similarity_score = 0.83
    tag.content_relevance_score = 4
    tag.content_relevance_reason = "相关"
    tag.evidence_sufficiency_score = 0.875
    tag.evidence_scores = {"desc": 5, "dialogue": 4}
    tag.evidence_reasons = {"desc": "描述", "dialogue": "台词"}
    persist_tags(session, "a1", [tag], "closed")
    row = session.query(PreAssetTag).one()
    detail = json.loads(row.detail_json)
    assert detail["version"] == 1
    assert detail["evidence"] == [
        {"scene_id": "scene_001", "start_ms": 1000, "end_ms": 2000,
         "description": "证据", "url": None},
    ]
    assert detail["score_dimensions"]["semantic_similarity"]["score"] == 0.83
    assert detail["score_dimensions"]["content_relevance"]["score"] == 4
    assert detail["score_dimensions"]["evidence_sufficiency"]["scores"] == {
        "desc": 5, "dialogue": 4,
    }
    assert row.created_at is not None and row.updated_at is not None
```

- [ ] **Step 2: Run test to verify failure**

```powershell
.venv\Scripts\python.exe -m pytest tests/test_persist.py -q
```

Expected: persistence still references `evidence_json`.

- [ ] **Step 3: Implement detail persistence**

In `persist.py`, import:

```python
from tagplatform.services.generation.review_detail import build_review_detail
```

Replace `_evidence_json` with:

```python
def _detail_json(tag: ProducedTag) -> str:
    return build_review_detail(tag).model_dump_json(exclude_none=True)
```

Replace row assignment:

```python
evidence_json=_evidence_json(tag),
```

with:

```python
detail_json=_detail_json(tag),
```

- [ ] **Step 4: Run persistence tests**

```powershell
.venv\Scripts\python.exe -m pytest tests/test_persist.py -q
```

Expected: PASS.

- [ ] **Step 5: Commit**

```powershell
git add src/tagplatform/services/generation/persist.py tests/test_persist.py
git commit -m "feat: persist review detail projection"
```

---

### Task 6: Review API Flattens Detail

**Files:**

- Modify: `src/tagplatform/orchestration/review.py`
- Modify: `src/tagplatform/orchestration/_shared.py`
- Test: `tests/test_api_review.py`

**Interfaces:**

- Consumes: `parse_review_detail(raw: str | None) -> ReviewDetail`.
- Produces flattened fields on `ReviewItemOut`.
- Produces `description` on `ReviewItemOut`.

- [ ] **Step 1: Write failing API tests**

Update `REVIEW_ITEM_KEYS` in `tests/test_api_review.py`:

```python
REVIEW_ITEM_KEYS = {
    "candidate_sources", "id", "asset_id", "asset_title", "tag_id", "tag_name",
    "origin", "mode", "tag_type", "confidence", "relevance", "review_status",
    "target_type", "target_id", "target_name", "dir_id", "dir_name", "dir_path",
    "evidence", "reviewer_id", "review_comment", "description",
    "semantic_similarity_score", "content_relevance_score",
    "content_relevance_normalized_score", "content_relevance_reason",
    "evidence_sufficiency_score", "evidence_scores", "evidence_reasons",
    "semantic_quality_score", "semantic_quality_reason", "tag_value_score",
    "tag_value_scores", "tag_value_reasons", "quality_passed",
    "quality_decision_reason",
}
```

Add a detail seed:

```python
DETAIL_JSON = json.dumps({
    "version": 1,
    "evidence": [{
        "scene_id": "s1", "start_ms": 0, "end_ms": 100,
        "description": "证据", "url": None,
    }],
    "score_dimensions": {
        "semantic_similarity": {"score": 0.83},
        "content_relevance": {
            "score": 4, "normalized_score": 0.75, "reason": "相关",
        },
        "evidence_sufficiency": {
            "normalized_score": 0.875,
            "scores": {"desc": 5, "dialogue": 4},
            "reasons": {"desc": "描述", "dialogue": "台词"},
        },
    },
}, ensure_ascii=False)
```

Assert:

```python
assert item["description"] == "候选描述"
assert item["semantic_similarity_score"] == 0.83
assert item["content_relevance_score"] == 4
assert item["content_relevance_normalized_score"] == 0.75
assert item["evidence_sufficiency_score"] == 0.875
assert item["evidence_scores"] == {"desc": 5, "dialogue": 4}
assert item["evidence_reasons"] == {"desc": "描述", "dialogue": "台词"}
```

Add a null-detail row and assert all new explanatory fields are `null`, `evidence == []`, and the row remains visible.

- [ ] **Step 2: Run API tests to verify failure**

```powershell
.venv\Scripts\python.exe -m pytest tests/test_api_review.py -q
```

Expected: response shape mismatch and `PreAssetTag.evidence_json` references fail.

- [ ] **Step 3: Implement flattened output**

In `_shared.py`, replace `_parse_evidence(row.evidence_json)` with:

```python
parse_review_detail(row.detail_json).evidence
```

Resolve `description` with the existing candidate-description and library-definition logic.

In `review.py`, import `parse_review_detail` and add fields to `ReviewItemOut`:

```python
description: str | None = None
semantic_similarity_score: float | None = None
content_relevance_score: int | None = None
content_relevance_normalized_score: float | None = None
content_relevance_reason: str | None = None
evidence_sufficiency_score: float | None = None
evidence_scores: dict[str, int] | None = None
evidence_reasons: dict[str, str] | None = None
semantic_quality_score: int | None = None
semantic_quality_reason: str | None = None
tag_value_score: float | None = None
tag_value_scores: dict[str, int] | None = None
tag_value_reasons: dict[str, str] | None = None
quality_passed: bool | None = None
quality_decision_reason: str | None = None
```

For each row:

```python
detail = parse_review_detail(row.detail_json)
dimensions = detail.score_dimensions
```

Populate each flattened field from `dimensions`, using `None` for absent dimensions.

- [ ] **Step 4: Run review API tests**

```powershell
.venv\Scripts\python.exe -m pytest tests/test_api_review.py -q
```

Expected: PASS.

- [ ] **Step 5: Commit**

```powershell
git add src/tagplatform/orchestration/review.py src/tagplatform/orchestration/_shared.py tests/test_api_review.py
git commit -m "feat: flatten review detail api"
```

---

## File Structure

Backend:

- `src/tagplatform/services/generation/review_detail.py`: Pydantic detail contract, parser, and builders.
- `src/tagplatform/services/generation/base.py`: `ProducedTag` projection fields.
- `src/tagplatform/services/generation/results.py`: `results.json` round trip.
- `src/tagplatform/services/generation/closed/producer.py`, `closed/rank_strategies.py`: closed projection capture.
- `src/tagplatform/services/generation/open/mount.py`: open Judge projection capture.
- `src/tagplatform/services/generation/persist.py`: `detail_json` persistence.
- `src/tagplatform/capabilities/storage/models.py`: `PreAssetTag.detail_json`.
- `alembic/versions/v4_0006_review_detail.py`: column replacement.
- `src/tagplatform/orchestration/review.py`: flattened review API.
- `src/tagplatform/orchestration/_shared.py`: shared row output parsing.
- `src/tagplatform/services/eval/metrics.py`: evidence coverage.
- `src/tagplatform/services/generation/review/service.py`: temporary meme compatibility.
- `src/tagplatform/orchestration/content.py`, `src/tagplatform/api/routers/dataset.py`: keyframe endpoint.

Frontend:

- `frontend/src/api/review.ts`: flattened `ReviewItem` contract.
- `frontend/src/api/dataset.ts`: scene dialogues and keyframe URL helper.
- `frontend/src/pages/review/ContentReviewWorkspace.tsx`: data-driven workspace.
- `frontend/src/pages/review/ContentReviewWorkspace.css`: workspace styles.
- `frontend/src/pages/review/useContentReviewWorkspace.ts`: fetching, mapping, filtering, and review actions.
- `frontend/src/pages/review/ReviewCenter.tsx`: drill-down entry.
- `frontend/src/App.tsx`: route.

---

### Task 7: Metrics And Meme Compatibility

**Files:**

- Modify: `src/tagplatform/services/eval/metrics.py`
- Modify: `src/tagplatform/services/generation/review/service.py`
- Test: `tests/test_metrics.py`
- Test: `tests/test_review_service.py`

**Interfaces:**

- Consumes: `parse_review_detail`.
- Produces: evidence coverage from `detail_json`.
- Produces: meme approval evidence from `detail.evidence`.

- [ ] **Step 1: Write failing tests**

In `tests/test_metrics.py`, seed one row with detail evidence, one with empty detail, and one with null detail. Assert coverage is `1 / 3`.

In `tests/test_review_service.py`, extend the meme approval test:

```python
row.detail_json = json.dumps({
    "version": 1,
    "evidence": [{
        "scene_id": "s1", "start_ms": 0, "end_ms": 100,
        "description": "梗出处", "url": None,
    }],
}, ensure_ascii=False)
apply_review(session, row.id, "approve", "admin")
meme = session.query(AssetMemeTag).one()
assert json.loads(meme.evidence_json) == [{
    "scene_id": "s1", "start_ms": 0, "end_ms": 100,
    "description": "梗出处", "url": None,
}]
```

- [ ] **Step 2: Run tests to verify failure**

```powershell
.venv\Scripts\python.exe -m pytest tests/test_metrics.py tests/test_review_service.py -q
```

Expected: metrics references `evidence_json`; meme service references `row.evidence_json`.

- [ ] **Step 3: Implement compatibility**

In `metrics.py`, replace the SQL evidence count with Python parsing:

```python
detail_values = [row[0] for row in session.query(PreAssetTag.detail_json)]
covered_tags = sum(
    len(parse_review_detail(value).evidence) > 0
    for value in detail_values
)
```

Keep `total_pre` as the denominator.

In `review/service.py`, replace:

```python
evidence_json=row.evidence_json
```

with:

```python
evidence_json=(
    None if row.detail_json is None
    else json.dumps(
        [evidence.model_dump()
         for evidence in parse_review_detail(row.detail_json).evidence],
        ensure_ascii=False,
    )
)
```

- [ ] **Step 4: Run tests**

```powershell
.venv\Scripts\python.exe -m pytest tests/test_metrics.py tests/test_review_service.py -q
```

Expected: PASS.

- [ ] **Step 5: Commit**

```powershell
git add src/tagplatform/services/eval/metrics.py src/tagplatform/services/generation/review/service.py tests/test_metrics.py tests/test_review_service.py
git commit -m "feat: adapt metrics and memes to review detail"
```

---

### Task 8: Scene Keyframe Endpoint

**Files:**

- Modify: `src/tagplatform/orchestration/content.py`
- Modify: `src/tagplatform/api/routers/dataset.py`
- Test: `tests/test_api_dataset.py`

**Interfaces:**

- Consumes: `DatasetRootState`, `DatasetReader.asset_dir`, `read_scene_frames`.
- Produces: `GET /api/v1/dataset/assets/{asset_id}/scenes/{scene_id}/keyframe`.

- [ ] **Step 1: Write failing endpoint tests**

Add to `tests/test_api_dataset.py`:

```python
def test_scene_keyframe_returns_middle_frame(client, dataset_root):
    frames = Path(dataset_root) / "data" / "tt0000001" / "frames"
    frames.mkdir(parents=True)
    (frames / "scene_001_1.jpg").write_bytes(b"one")
    (frames / "scene_001_2.jpg").write_bytes(b"two")
    (frames / "scene_001_3.jpg").write_bytes(b"three")

    resp = client.get(
        "/api/v1/dataset/assets/tt0000001/scenes/scene_001/keyframe")
    assert resp.status_code == 200
    assert resp.content == b"two"
    assert resp.headers["content-type"].startswith("image/")


def test_scene_keyframe_missing_and_invalid(client):
    assert client.get(
        "/api/v1/dataset/assets/tt0000001/scenes/scene_999/keyframe"
    ).status_code == 404
    assert client.get(
        "/api/v1/dataset/assets/..%2F..%2Fetc/scenes/scene_001/keyframe"
    ).status_code == 404
```

- [ ] **Step 2: Run tests to verify failure**

```powershell
.venv\Scripts\python.exe -m pytest tests/test_api_dataset.py -q
```

Expected: 404 before route exists.

- [ ] **Step 3: Implement keyframe resolution**

In `orchestration/content.py`, add:

```python
def get_scene_keyframe(state: DatasetRootState, asset_id: str,
                       scene_id: str) -> Path:
    reader = DatasetReader(state.effective_root)
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", asset_id):
        raise HTTPException(status_code=404, detail="资产不存在")
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", scene_id):
        raise HTTPException(status_code=404, detail="场景不存在")
    frames = read_scene_frames(reader.asset_dir(asset_id),
                                allow_short_name=True).get(scene_id)
    if not frames:
        raise HTTPException(status_code=404, detail="场景关键帧不存在")
    return frames[len(frames) // 2]
```

In `dataset.py`, add:

```python
@router.get("/assets/{asset_id}/scenes/{scene_id}/keyframe")
def get_scene_keyframe(
    asset_id: str,
    scene_id: str,
    state: DatasetRootState = Depends(get_dataset_root_state),
) -> FileResponse:
    return FileResponse(
        content_orch.get_scene_keyframe(state, asset_id, scene_id),
        headers={"Cache-Control": "private, max-age=3600"},
    )
```

- [ ] **Step 4: Run dataset tests**

```powershell
.venv\Scripts\python.exe -m pytest tests/test_api_dataset.py -q
```

Expected: PASS.

- [ ] **Step 5: Commit**

```powershell
git add src/tagplatform/orchestration/content.py src/tagplatform/api/routers/dataset.py tests/test_api_dataset.py
git commit -m "feat: serve scene keyframes"
```

---

### Task 9: Frontend API Contracts

**Files:**

- Modify: `frontend/src/api/review.ts`
- Modify: `frontend/src/api/dataset.ts`
- Test: `frontend/src/api/review.test.ts`

**Interfaces:**

- Produces: flattened `ReviewItem` fields.
- Produces: `DatasetScene.dialogues`.
- Produces: `sceneKeyframeUrl(assetId: string, sceneId: string): string`.

- [ ] **Step 1: Write failing type/API tests**

Add to `frontend/src/api/review.test.ts`:

```ts
it('ReviewItem includes flattened review detail fields', () => {
  expectTypeOf<ReviewItem>().toHaveProperty('semantic_similarity_score')
  expectTypeOf<ReviewItem>().toHaveProperty('content_relevance_reason')
  expectTypeOf<ReviewItem>().toHaveProperty('evidence_sufficiency_score')
  expectTypeOf<ReviewItem>().toHaveProperty('semantic_quality_score')
  expectTypeOf<ReviewItem>().toHaveProperty('tag_value_scores')
  expectTypeOf<ReviewItem>().toHaveProperty('quality_decision_reason')
})
```

Add to a dataset API test:

```ts
it('sceneKeyframeUrl builds the dataset endpoint', () => {
  expect(sceneKeyframeUrl('tt000006', 'scene_001')).toBe(
    '/api/v1/dataset/assets/tt000006/scenes/scene_001/keyframe',
  )
})
```

- [ ] **Step 2: Run tests to verify failure**

```powershell
cd frontend
npx vitest run src/api/review.test.ts
```

Expected: missing properties and export.

- [ ] **Step 3: Implement frontend types**

In `review.ts`, extend `ReviewItem`:

```ts
description?: string | null
semantic_similarity_score?: number | null
content_relevance_score?: number | null
content_relevance_normalized_score?: number | null
content_relevance_reason?: string | null
evidence_sufficiency_score?: number | null
evidence_scores?: Record<string, number> | null
evidence_reasons?: Record<string, string> | null
semantic_quality_score?: number | null
semantic_quality_reason?: string | null
tag_value_score?: number | null
tag_value_scores?: Record<string, number> | null
tag_value_reasons?: Record<string, string> | null
quality_passed?: boolean | null
quality_decision_reason?: string | null
```

In `dataset.ts`, add:

```ts
export interface DatasetDialogue {
  dialogue_id?: string | null
  speaker: string
  speaker_id?: string | null
  speaker_name?: string | null
  text: string
  start_ms: number
  end_ms: number
}

export interface DatasetScene {
  // existing fields remain unchanged
  dialogues?: DatasetDialogue[]
}

export function sceneKeyframeUrl(assetId: string, sceneId: string): string {
  return `/api/v1/dataset/assets/${encodeURIComponent(assetId)}/scenes/${encodeURIComponent(sceneId)}/keyframe`
}
```

- [ ] **Step 4: Run API and type checks**

```powershell
cd frontend
npx vitest run src/api/review.test.ts
npx tsc -b
```

Expected: PASS.

- [ ] **Step 5: Commit**

```powershell
git add frontend/src/api/review.ts frontend/src/api/dataset.ts frontend/src/api/review.test.ts
git commit -m "feat: add review detail frontend contract"
```

---

### Task 10: Data-Driven Review Workspace

**Files:**

- Create: `frontend/src/pages/review/ContentReviewWorkspace.tsx`
- Create: `frontend/src/pages/review/ContentReviewWorkspace.css`
- Create: `frontend/src/pages/review/useContentReviewWorkspace.ts`
- Test: `frontend/src/pages/review/ContentReviewWorkspace.test.tsx`

**Interfaces:**

- Consumes: `ReviewItem`, `DatasetContent`, `sceneKeyframeUrl`, `reviewAssetTag`.
- Produces: `ContentReviewWorkspace()`, which reads `assetId` from `useParams()`.
- Produces hook state:

```ts
interface ContentReviewDataState {
  loading: boolean
  error: string | null
  content: DatasetContent | null
  items: ReviewItem[]
}
```

- [ ] **Step 1: Write failing workspace tests**

Create `ContentReviewWorkspace.test.tsx` with mocked APIs. Cover:

Use this complete fixture shape:

```ts
const ITEMS: ReviewItem[] = [
  {
    id: 1,
    asset_id: 'tt000006',
    asset_title: '年会不能停',
    tag_id: 'tag-work',
    tag_name: '职场',
    origin: 'closed',
    mode: 'closed',
    tag_type: 'val_fixed',
    confidence: 0.82,
    relevance: 0.88,
    review_status: 'pending',
    target_type: 'content',
    target_id: 'tt000006',
    dir_id: 'dir-work',
    dir_name: '题材',
    dir_path: '题材',
    evidence: [],
    reviewer_id: null,
    review_comment: null,
    description: '职场题材',
    content_relevance_reason: '相关',
  },
  {
    id: 2,
    asset_id: 'tt000006',
    asset_title: '年会不能停',
    tag_id: 'tag-meeting',
    tag_name: '会议室交锋',
    origin: 'closed',
    mode: 'closed',
    tag_type: 'val_fixed',
    confidence: 0.75,
    relevance: 0.8,
    review_status: 'pending',
    target_type: 'scene',
    target_id: 'scene_002',
    dir_id: 'dir-scene',
    dir_name: '名场面',
    dir_path: '名场面',
    evidence: [],
    reviewer_id: null,
    review_comment: null,
    description: '会议室交锋',
  },
]

const CONTENT: DatasetContent = {
  schema_version: '1.0',
  asset: {
    asset_id: 'tt000006',
    asset_type: 'movie',
    title: '年会不能停',
    duration_ms: 1000,
    video_uri: null,
    parent_id: null,
    language: 'zh-CN',
  },
  content: {
    summary: '职场年会故事',
    scenes: [
      {
        scene_id: 'scene_002',
        start_ms: 0,
        end_ms: 100,
        description: '会议室中发生冲突',
        dialogues: [
          {
            dialogue_id: 'd1',
            speaker: 'character_0001',
            speaker_id: 'character_0001',
            speaker_name: '胡建林',
            text: '这不是我的调令',
            start_ms: 0,
            end_ms: 50,
          },
        ],
      },
    ],
    characters: [
      {
        character_id: 'character_0001',
        name: '胡建林',
        aliases: [],
        description: '标准件厂员工',
      },
    ],
  },
  metadata: {
    source: 'test',
    model_version: null,
    recognition_status: 'ready',
  },
}

function mockWorkspaceApis(items: ReviewItem[] = ITEMS) {
  mockedApiFetch.mockImplementation(async (path: string) => {
    if (path.startsWith('/api/v1/review/items')) {
      return { items, total: items.length, page: 1 }
    }
    if (path === '/api/v1/dataset/assets/tt000006') return CONTENT
    throw new Error(`unexpected request: ${path}`)
  })
}
```

```ts
it('loads review rows and dataset content separately', async () => {
  render(
    <MemoryRouter initialEntries={['/review/assets/tt000006']}>
      <Routes>
        <Route path="/review/assets/:assetId" element={<ContentReviewWorkspace />} />
      </Routes>
    </MemoryRouter>,
  )
  expect(await screen.findByText('年会不能停')).toBeInTheDocument()
  expect(screen.getByText('职场')).toBeInTheDocument()
  expect(apiFetch).toHaveBeenCalledWith('/api/v1/review/items?asset_id=tt000006&page_size=500')
  expect(apiFetch).toHaveBeenCalledWith('/api/v1/dataset/assets/tt000006')
})

it('scene view filters tags by target scene', async () => {
  render(
    <MemoryRouter initialEntries={['/review/assets/tt000006']}>
      <Routes>
        <Route path="/review/assets/:assetId" element={<ContentReviewWorkspace />} />
      </Routes>
    </MemoryRouter>,
  )
  await screen.findByText('职场')
  fireEvent.click(screen.getByRole('button', { name: /场景视图/ }))
  fireEvent.click(screen.getByText('scene_002'))
  expect(screen.queryByText('职场')).not.toBeInTheDocument()
  expect(screen.getByText('会议室交锋')).toBeInTheDocument()
})

it('shows historical fallback for null detail fields', async () => {
  render(
    <MemoryRouter initialEntries={['/review/assets/tt000006']}>
      <Routes>
        <Route path="/review/assets/:assetId" element={<ContentReviewWorkspace />} />
      </Routes>
    </MemoryRouter>,
  )
  expect(await screen.findByText('历史数据未留痕')).toBeInTheDocument()
})
```

- [ ] **Step 2: Run tests to verify failure**

```powershell
cd frontend
npx vitest run src/pages/review/ContentReviewWorkspace.test.tsx
```

Expected: component does not exist.

- [ ] **Step 3: Implement hook and workspace**

Create `useContentReviewWorkspace.ts`:

```ts
export function useContentReviewWorkspace(assetId: string) {
  const [state, setState] = useState<ContentReviewDataState>({
    loading: true,
    error: null,
    content: null,
    items: [],
  })

  const load = useCallback(async () => {
    setState((current) => ({ ...current, loading: true }))
    try {
      const [review, content] = await Promise.all([
        fetchReviewItems({ asset_id: assetId, page_size: 500 }),
        getAsset(assetId),
      ])
      setState({
        loading: false,
        error: null,
        content,
        items: review.items,
      })
    } catch (err) {
      setState({
        loading: false,
        error: err instanceof Error ? err.message : '内容评审数据加载失败',
        content: null,
        items: [],
      })
    }
  }, [assetId])

  useEffect(() => {
    void load()
  }, [load])

  return { ...state, reload: load }
}
```

Implement the three views from the current preview layout, but replace static imports with hook values. Filter tags with:

```ts
const filteredTags = items.filter((item) => {
  if (item.target_type !== targetType) return false
  if (targetType === 'scene') return item.target_id === selectedSceneId
  if (targetType === 'character') return item.target_id === selectedCharacterId
  return true
})
```

Use:

```ts
const keyframe = sceneKeyframeUrl(assetId, scene.scene_id)
```

Review actions call:

```ts
await reviewAssetTag(item.id, action)
await reload()
```

- [ ] **Step 4: Run workspace tests**

```powershell
cd frontend
npx vitest run src/pages/review/ContentReviewWorkspace.test.tsx
```

Expected: PASS.

- [ ] **Step 5: Commit**

```powershell
git add frontend/src/pages/review/ContentReviewWorkspace.tsx frontend/src/pages/review/ContentReviewWorkspace.css frontend/src/pages/review/useContentReviewWorkspace.ts frontend/src/pages/review/ContentReviewWorkspace.test.tsx
git commit -m "feat: build content review workspace"
```

---

### Task 11: Route And Review Center Entry

**Files:**

- Modify: `frontend/src/App.tsx`
- Modify: `frontend/src/pages/review/ReviewCenter.tsx`
- Test: `frontend/src/App.test.tsx`
- Test: `frontend/src/pages/review/ReviewCenter.test.tsx`

**Interfaces:**

- Consumes: `ContentReviewWorkspace`.
- Produces route `/review/assets/:assetId`.
- Produces Review Center row action "内容评审".

- [ ] **Step 1: Write failing route tests**

In `App.test.tsx`, add a route rendering case that mocks the workspace and verifies `/review/assets/tt000006` renders it.

In `ReviewCenter.test.tsx`, add:

```ts
it('links a review row to the content review workspace', async () => {
  render(
    <MemoryRouter initialEntries={['/review']}>
      <Routes>
        <Route path="/review" element={<ReviewCenter />} />
        <Route
          path="/review/assets/:assetId"
          element={<div>workspace-a1</div>}
        />
      </Routes>
    </MemoryRouter>,
  )
  await screen.findByText('犯罪')
  fireEvent.click(within(cardOf('犯罪')).getByRole('link', { name: /内容评审/ }))
  expect(await screen.findByText('workspace-a1')).toBeInTheDocument()
})
```

- [ ] **Step 2: Run tests to verify failure**

```powershell
cd frontend
npx vitest run src/App.test.tsx src/pages/review/ReviewCenter.test.tsx
```

Expected: no route/link.

- [ ] **Step 3: Implement route and entry**

In `App.tsx`:

```tsx
import ContentReviewWorkspace from './pages/review/ContentReviewWorkspace'

<Route
  path="review/assets/:assetId"
  element={<ContentReviewWorkspace />}
/>
```

In `ReviewCenter.tsx`, add a link in the row actions:

```tsx
<Link to={`/review/assets/${item.asset_id}`} aria-label={`内容评审 ${item.tag_name}`}>
  内容评审
</Link>
```

If a compact icon-only presentation is preferred, use the existing icon component and keep the `aria-label` exactly as above.

- [ ] **Step 4: Run frontend tests**

```powershell
cd frontend
npx vitest run src/App.test.tsx src/pages/review/ReviewCenter.test.tsx
npx tsc -b
npx oxlint src/App.tsx src/pages/review/ReviewCenter.tsx
```

Expected: PASS.

- [ ] **Step 5: Commit**

```powershell
git add frontend/src/App.tsx frontend/src/pages/review/ReviewCenter.tsx frontend/src/App.test.tsx frontend/src/pages/review/ReviewCenter.test.tsx
git commit -m "feat: add content review drilldown"
```

---

### Task 12: Cleanup And End-To-End Verification

**Files:**

- Delete if present: `frontend/src/pages/review/ContentReviewPreview.tsx`
- Delete if present: `frontend/src/pages/review/ContentReviewPreview.data.ts`
- Delete if present: `frontend/src/pages/review/ContentReviewPreview.css`
- Delete if present: `frontend/public/preview/keyframes/`
- Modify: `frontend/src/App.tsx`

**Interfaces:**

- Consumes the completed workspace route.
- Produces a production-ready integration without demo data.

- [ ] **Step 1: Check demo references**

Run:

```powershell
rg -n "ContentReviewPreview|review-preview|/preview/keyframes" frontend/src frontend/public
```

Expected in the dirty primary worktree: matches. Expected in the clean isolated implementation worktree: no matches, because the demo files are untracked and absent there. After cleanup in either worktree: no matches.

- [ ] **Step 2: Remove demo-only route and files**

Remove:

```text
frontend/src/pages/review/ContentReviewPreview.tsx
frontend/src/pages/review/ContentReviewPreview.data.ts
frontend/src/pages/review/ContentReviewPreview.css
frontend/public/preview/keyframes/
```

Remove the `/review-preview` route and unused import from `App.tsx` if they exist. In the isolated worktree they should not exist.

- [ ] **Step 3: Run full verification**

Backend:

```powershell
.venv\Scripts\python.exe -m pytest -q
```

Frontend:

```powershell
cd frontend
npx tsc -b
npx oxlint
npx vitest run
```

Manual browser verification with the configured dataset:

```text
/review
/review/assets/tt000006
```

Check:

- Whole-film, scene, and character views load.
- Scene descriptions and dialogues are visible.
- Character dialogues are visible.
- Keyframes render from the API.
- Right panel filters by current target.
- Review actions update and handle 409.
- No layout overlap or blank keyframes.

- [ ] **Step 4: Commit only tracked cleanup changes**

```powershell
git add frontend/src/App.tsx frontend/src/pages/review/ContentReviewPreview.tsx frontend/src/pages/review/ContentReviewPreview.data.ts frontend/src/pages/review/ContentReviewPreview.css frontend/public/preview
git commit -m "chore: remove review preview demo data"
```

If the isolated worktree has no tracked demo files and `App.tsx` needs no change, do not create an empty commit. The completed verification is the deliverable.

---

## Verification Checklist

- [ ] Review API response has all flattened detail fields.
- [ ] Null detail rows remain visible.
- [ ] New closed runs retain closed score reasons.
- [ ] New open runs retain semantic quality, tag value, relevance, and decision.
- [ ] `persist_tags` writes `detail_json`.
- [ ] Review runtime does not access generation run directories.
- [ ] Metrics coverage denominator is all pre rows.
- [ ] Meme approval copies evidence from detail.
- [ ] Keyframe endpoint returns one middle frame and rejects traversal.
- [ ] Frontend compiles and tests pass.
- [ ] Review Center links to the workspace.
- [ ] Demo static data is removed.

