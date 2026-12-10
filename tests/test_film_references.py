"""相似影片筛选和历史标签作为参考的实验契约。"""
import numpy as np
import pytest

from tagplatform.services.eval.film_references import (
    collect_film_reference_tags, rank_reference_movies, select_reference_neighbors,
    split_reference_movies,
)
from tagplatform.services.tags.library import TagDef, TagLibrary


def test_split_and_rank_use_only_full_film_summaries(content_fixture):
    holdout, pool = split_reference_movies(
        ["h", "g", "a", "b"], ["h"], holdout_count=2, seed=42)
    assert holdout == ["g", "h"]
    assert pool == ["a", "b"]

    class Reader:
        def load(self, asset_id):
            body = content_fixture.content.model_copy(update={"summary": asset_id + " 的全片梗概"})
            return content_fixture.model_copy(update={"content": body})

    class Embedder:
        vectors = {"h": [1, 0], "g": [0, 1], "a": [1, 0], "b": [0, 1]}

        def embed(self, texts, *, role):
            assert role == "passage"
            assert all(text.endswith(" 的全片梗概") for text in texts)
            return np.array([self.vectors[text.split()[0]] for text in texts], dtype=np.float32)

    rankings = rank_reference_movies(Reader(), holdout, pool, Embedder())
    assert rankings == {"g": [("b", 1.0), ("a", 0.0)], "h": [("a", 1.0), ("b", 0.0)]}
    assert select_reference_neighbors(rankings, min_similarity=0.0, top_k=2) == {
        "g": [("b", 1.0)], "h": [("a", 1.0)],
    }
    assert select_reference_neighbors(rankings, min_similarity=-0.5, top_k=1) == {
        "g": [("b", 1.0)], "h": [("a", 1.0)],
    }


def test_collect_gt_uses_strict_threshold_and_only_deduplicates_ids(tmp_path):
    gt = tmp_path / "qr1-scores.csv"
    gt.write_text(
        "movieId,tagId,relevance\n"
        "test,leaked,1\n"
        "first,1,0.99\nfirst,2,0.97\nfirst,3,0.96\nfirst,4,0.90\n"
        "second,1,0.98\nsecond,5,0.81\nsecond,excluded,0.8\n"
        "third,6,0.99\n",
        encoding="utf-8-sig",
    )
    library = TagLibrary([], [
        TagDef("1", "mood", "悬疑"), TagDef("2", "mood", "悬疑氛围"),
        TagDef("3", "mood", "紧张"), TagDef("4", "mood", "压迫"),
        TagDef("5", "mood", "疑惧"), TagDef("6", "theme", "阴谋"),
    ])
    matches = {"test": [("first", 0.89), ("second", 0.87), ("third", 0.86)], "empty": []}
    assert collect_film_reference_tags(matches, gt, library) == {
        "test": {"mood": ("悬疑", "悬疑氛围", "紧张", "压迫", "疑惧"), "theme": ("阴谋",)},
        "empty": {},
    }
    with pytest.raises(ValueError, match="留出影片"):
        collect_film_reference_tags({"test": [("test", 1.0)]}, gt, library)


def test_open_eval_only_passes_reference_tags_to_the_matching_film_request(tmp_path, content_fixture):
    import json

    from tagplatform.capabilities.embed.embedding import MockEmbedder
    from tagplatform.capabilities.llm.mock import MockLLMClient
    from tagplatform.services.eval.open_service import OpenEvalService
    from tagplatform.services.tags.library import DIR_DYNAMIC, Directory
    from tagplatform.settings import Settings

    class RecordingModel(MockLLMClient):
        def __init__(self):
            super().__init__()
            self.requests = {}

        def complete(self, messages, run_id):
            self.requests[run_id] = json.dumps(messages, ensure_ascii=False)
            return super().complete(messages, run_id)

    model = RecordingModel()
    root = tmp_path / "dataset"
    for asset_id in ("first", "second"):
        template = content_fixture.content.scenes[0]
        content = content_fixture.model_copy(update={
            "content": content_fixture.content.model_copy(update={
                "scenes": [template, template.model_copy(update={"scene_id": "scene_002"})],
            }),
        })
        path = root / "data" / asset_id / "content.json"
        path.parent.mkdir(parents=True)
        path.write_text(content.model_dump_json(), encoding="utf-8")
    library = TagLibrary(
        [Directory("theme", "叙事主题", dir_type=DIR_DYNAMIC)],
        [TagDef("t1", "theme", "身份变化")],
    )
    settings = Settings(use_mock_llm=True, mtg_modalities="script", output_root=str(tmp_path))
    service = OpenEvalService(model, MockEmbedder(), settings)
    run_id = service.start(
        {"mode": "custom", "ids": ["first", "second"]}, dataset_root=str(root),
        library=library, concurrency=1, wait=True,
        film_reference_tags={"first": {"theme": ("相似片标签",)}},
    )
    assert service.get(run_id).status == "succeeded"
    assert any(":judge" in call for call in model.requests)
    assert [call for call, text in model.requests.items() if "相似片标签" in text] == [
        f"{run_id}:first:film-dir-001",
    ]
