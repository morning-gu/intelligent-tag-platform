# Review Detail Workspace Design

Date: 2026-12-28

## Summary

Integrate the content review preview as an asset drill-down view from Review Center. Review data is read only from the database at runtime; scene, character, dialogue, and keyframe context is read from the configured dataset directory. Generation run directories remain the source only while importing a run into `pre_asset_tag`; after import, review does not depend on run disk state.

## Decisions

- Review Center remains the queue view at `/review`.
- The content review page becomes `/review/assets/:assetId`.
- `pre_asset_tag.evidence_json` is replaced by a versioned `detail_json` projection for review display.
- Existing rows are not migrated. Rows without `detail_json` remain visible and display fallback text.
- New runs must write complete detail data where their generation mode provides it.
- Content context continues to come from `GET /dataset/assets/{asset_id}`.
- A new keyframe endpoint serves one middle frame per scene from the dataset `frames/` directory.
- `relevance_score` remains the fused score `Sf`, and `confidence` remains the final confidence score. The new JSON dimensions are explanatory and do not change queue sorting or filtering semantics.
- `asset_meme_tag` is treated as a temporary compatibility table. This design only preserves its current write behavior; a later storage consolidation may replace it.
- `metrics.evidence_coverage` keeps the total `pre_asset_tag` row count as its denominator.

## Data Boundaries

| Data | Source | Runtime dependency |
| --- | --- | --- |
| Review queue and tag attributes | `pre_asset_tag`, `tag_catalog`, `tag_define` | Database only |
| Scene, character, dialogue context | `data/<asset_id>/content.json` | Dataset disk |
| Scene keyframe | `data/<asset_id>/frames/` | Dataset disk |
| Generation output | run `results.json` | Only during run import |

The content review page fetches:

```text
GET /api/v1/review/items?asset_id={assetId}
GET /api/v1/dataset/assets/{assetId}
GET /api/v1/dataset/assets/{assetId}/scenes/{sceneId}/keyframe
```

Review must not call `/generation/runs/{runId}/results` while rendering the queue or review workspace.

## Database Design

`pre_asset_tag` replaces `evidence_json` with:

```text
detail_json: Text | null
```

The schema migration performs the column replacement only. It does not transform old `evidence_json` values. Existing rows have `detail_json = null`.

### Detail Structure

```json
{
  "version": 1,
  "evidence": [
    {
      "scene_id": "scene_005",
      "start_ms": 1000,
      "end_ms": 2000,
      "description": "Evidence explanation",
      "url": null
    }
  ],
  "score_dimensions": {
    "semantic_similarity": {
      "score": 0.83
    },
    "content_relevance": {
      "score": 4,
      "normalized_score": 0.75,
      "reason": "Content relevance reason"
    },
    "evidence_sufficiency": {
      "normalized_score": 0.875,
      "scores": {
        "desc": 5,
        "dialogue": 4,
        "visual": 3
      },
      "reasons": {
        "desc": "Scene description evidence reason",
        "dialogue": "Dialogue evidence reason",
        "visual": "Keyframe evidence reason"
      }
    },
    "semantic_quality": {
      "score": 4,
      "reason": "Semantic quality reason"
    },
    "tag_value": {
      "score": 3.8,
      "scores": {
        "presentation": 4,
        "search": 4,
        "recommendation": 3
      },
      "reasons": {
        "presentation": "Presentation value reason",
        "search": "Search value reason",
        "recommendation": "Recommendation value reason"
      }
    }
  },
  "quality_decision": {
    "passed": true,
    "reason": "Quality decision reason"
  }
}
```

All score dimensions are optional and are filled according to generation mode:

| Dimension | Source mode | Meaning |
| --- | --- | --- |
| `semantic_similarity` | closed | Vector or recall similarity component |
| `content_relevance` | closed/open/websearch | Content relevance reason; score is included when the mode produces one |
| `evidence_sufficiency` | closed | Per-modality evidence scores and reasons |
| `semantic_quality` | open | Semantic accuracy score and reason |
| `tag_value` | open | Presentation/search/recommendation value |
| `quality_decision` | open | Programmatic pass/fail decision and reason |

For memes, `tag_value.scores` contains only `presentation` and `search`. Missing dimensions remain absent or `null`; the UI displays "not produced" or "not applicable" instead of fabricating values.

### Existing Columns

`relevance_score` and `confidence` remain database columns:

- `relevance_score` is the existing fused score `Sf`.
- `confidence` is the existing final confidence score.

They remain available for SQL sorting and filtering. `detail_json` is an audit/display projection, not a replacement for sortable fields.

## Generation Contract

`ProducedTag` gains the review projection fields needed to build `detail_json`:

```text
semantic_similarity_score
content_relevance_score
content_relevance_reason
evidence_reasons
evidence_sufficiency_score
semantic_quality_score
semantic_quality_reason
tag_value_score
tag_value_scores
tag_value_reasons
quality_passed
quality_decision_reason
```

`results.json` preserves these fields. Run import reconstructs `ProducedTag` and `persist_tags` serializes the projection into `detail_json`.

### Closed Mapping

- `semantic_similarity.score` comes from the candidate semantic similarity score.
- `content_relevance.score` is the relevance LLM's 1-5 score.
- `content_relevance.normalized_score` is `(score - 1) / 4`.
- `content_relevance.reason` is the relevance verdict reason.
- `evidence_sufficiency.scores` preserves `desc`, `dialogue`, and optional `visual` leg scores.
- `evidence_sufficiency.reasons` preserves each evidence leg's model reason.
- `evidence_sufficiency.normalized_score` uses the existing `fuse_sevi` normalization.
`ProducedTag.evidence_sufficiency_score` stores that normalized value separately from `confidence`, because closed confidence post-processing may overwrite the producer's original confidence value.
- `evidence` is the existing evidence list.

The closed producer currently discards evidence-leg reasons after scoring. It must retain them in `ProducedTag.evidence_reasons`.

### Open Mapping

The latest production open Judge splits quality scoring into semantic, value, and relevance steps. Its `JudgeVerdict` already provides:

```text
relevance
relevance_reason
semantics
semantics_reason
value
value_scores
value_reasons
score_pass
score_reason
confidence
evidence_scene_ids
```

Open mounting maps these fields as follows:

- `content_relevance.score/reason` from `relevance/relevance_reason`.
- `content_relevance.normalized_score` from `(relevance - 1) / 4`.
- `semantic_quality.score/reason` from `semantics/semantics_reason`.
- `tag_value.score/scores/reasons` from `value/value_scores/value_reasons`.
- `quality_decision.passed/reason` from `score_pass/score_reason`.
- `evidence` from `evidence_scene_ids` and scene time ranges.

Open mounting currently does not pass these reasons into `ProducedTag`; this must be added so new open runs are complete in the database.

### Websearch Mapping

Websearch rows fill the fields their producer actually provides:

- `evidence` from search evidence links.
- `content_relevance.reason` from `generation_reason` when available.
- Other score dimensions remain absent unless a future websearch scoring path produces them.

## Review API

`ReviewItemOut` flattens the parsed detail projection. It does not expose raw `detail_json` to the frontend.

New response fields:

```text
evidence
semantic_similarity_score
content_relevance_score
content_relevance_normalized_score
content_relevance_reason
evidence_sufficiency_score
evidence_scores
evidence_reasons
semantic_quality_score
semantic_quality_reason
tag_value_score
tag_value_scores
tag_value_reasons
quality_passed
quality_decision_reason
description
```

`description` continues to resolve as:

```text
candidate_description ?? tag_define.description
```

Rows without `detail_json` return empty evidence and `null` explanatory fields. The UI shows "historical data not retained" for those rows.

## Content And Keyframes

The existing dataset asset endpoint continues to provide `ContentJSON`. The frontend adds the `dialogues` type to `DatasetScene`; the backend already returns it.

New endpoint:

```text
GET /api/v1/dataset/assets/{assetId}/scenes/{sceneId}/keyframe
```

Behavior:

- Resolve the asset directory from the current dataset root.
- Read frames using the existing scene-frame reader.
- Select the middle frame for the scene.
- Return `FileResponse`.
- Return 404 when the asset or scene has no frame.
- Validate asset and scene identifiers and guard against path traversal.
- Use an image cache header where practical.

The demo-only copied files under `frontend/public/preview/keyframes/` are removed once the endpoint is integrated.

## Review Center Integration

Routes:

```text
/review                     # existing dense queue
/review/assets/:assetId     # content review workspace
```

Review Center keeps its filters, pagination, batch operations, modify, and merge flows. Each review row or movie group provides an entry to the asset workspace.

The current preview component is refactored into a data-driven `ContentReviewWorkspace`:

- Tags come from `/review/items`.
- Content comes from `/dataset/assets/:assetId`.
- Keyframes come from the new endpoint.
- Whole-film, scene, and character views filter tags by `target_type` and `target_id`.
- The compact review card shows tag name, directory, description, generation reason, evidence score, confidence, and actions.
- The tag list row shows tag name, directory, task type, and confidence.
- Approve, reject, modify, and merge call the existing review APIs.
- A 409 conflict refreshes the list and shows that another reviewer already handled the row.
- Modify and merge validation are shared with Review Center rather than duplicated.

## Temporary Meme Compatibility

`asset_meme_tag` remains unchanged in this design.

When an independent meme row is approved, review service extracts `detail.evidence` and writes that evidence array into the existing `asset_meme_tag.evidence_json` column. No `detail_json` column is added to `asset_meme_tag`.

A future storage consolidation may merge meme storage with the main tag model; that is outside this design.

## Metrics

`metrics.evidence_coverage` changes its source column but not its denominator:

```text
count(rows with non-empty detail_json.evidence) / count(all pre_asset_tag rows)
```

Historical rows without `detail_json` remain in the denominator and are not counted as covered.

Because `detail_json` is JSON text, the implementation may parse rows in Python or use a dialect-compatible JSON expression. The metric must not read run directories.

## Migration And Rollout

1. Add the schema migration that replaces `evidence_json` with `detail_json`.
2. Extend `ProducedTag`, `results.json`, closed producer, and open mount mappings.
3. Update `persist_tags` to write `detail_json`.
4. Update review parsing and API output.
5. Update meme approval compatibility and metrics.
6. Add the keyframe endpoint.
7. Refactor the preview page into the data-driven workspace and add the route.
8. Add the Review Center drill-down entry.
9. Run backend and frontend regression tests.

No historical detail backfill is performed.

## Testing

Backend:

- `ProducedTag -> results.json -> detail_json` round trip.
- New closed runs retain semantic similarity, relevance, evidence scores, and evidence reasons.
- New open runs retain semantic quality, tag value, relevance, and quality decision.
- Existing rows without `detail_json` return null explanatory fields and remain visible.
- Review list does not access run directories.
- Meme approval copies `detail.evidence` to `asset_meme_tag.evidence_json`.
- Evidence coverage uses the new source and total-row denominator.
- Keyframe endpoint selects the middle frame, returns 404 without frames, and rejects traversal.

Frontend:

- TypeScript build passes.
- `ReviewItem` matches the flattened API contract.
- Whole-film, scene, and character filtering is correct.
- Scene descriptions and dialogues render from dataset content.
- Character dialogues are derived from scene dialogues.
- Review actions and 409 conflict handling work.
- Layout has no overlaps, blank keyframes, or uncontrolled content growth.

## Non-Goals

- No historical run backfill.
- No full run audit snapshot in `pre_asset_tag`.
- No replacement for `relevance_score` or `confidence` sorting semantics.
- No redesign of `asset_meme_tag`.
- No player integration.
