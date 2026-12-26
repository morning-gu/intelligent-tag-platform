"""相似影片筛选和历史标签作为参考的实验契约。"""
import json
import sys
from pathlib import Path
from unittest.mock import Mock

import numpy as np
import pytest

from tagplatform.services.eval.film_references import (
    collect_film_references, rank_reference_movies, select_reference_neighbors,
    split_reference_movies,
)
from tagplatform.services.generation.open.types import FilmReference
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


def test_collect_gt_uses_strict_threshold_and_only_deduplicates_ids(tmp_path,content_fixture):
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
    reader = Mock()
    reader.load.return_value = content_fixture
    result = collect_film_references(matches,reader,gt,library)
    assert [r.asset_id for r in result["test"]] == ["first","second","third"]
    assert result["test"][1].tags_by_dir == {"mood":("悬疑","疑惧")}
    assert not result["empty"]
    with pytest.raises(ValueError,match="留出影片"):
        collect_film_references({"test":[("test",1.0)]},reader,gt,library)


def test_open_eval_only_passes_reference_tags_to_the_matching_film_request(tmp_path, content_fixture):
    from tagplatform.capabilities.embed.embedding import MockEmbedder
    from tagplatform.capabilities.llm.mock import MockLLMClient
    from tagplatform.services.eval.open_service import OpenEvalService
    from tagplatform.services.tags.library import DIR_DYNAMIC, Directory
    from tagplatform.settings import Settings

    class RecordingModel(MockLLMClient):
        def __init__(self):
            super().__init__()
            self.requests = {}

        def complete(self, messages, run_id, json_mode=True):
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
        film_references={"first": (FilmReference("src","参考","梗概",0.9,{"theme": ("相似片标签",)}),)},
    )
    assert service.get(run_id).status == "succeeded"
    assert any(":judge" in call for call in model.requests)
    assert [call for call, text in model.requests.items() if "相似片标签" in text] == [
        f"{run_id}:first:retry0:attempt0:stage2:1:0",
    ]


@pytest.mark.parametrize("use_config", [False, True])
def test_reference_cli_preserves_task_scope_and_options(tmp_path, monkeypatch, use_config,content_fixture):
    path=tmp_path/"data/source/content.json"
    path.parent.mkdir(parents=True)
    path.write_text(content_fixture.model_dump_json(),encoding="utf8")
    from scripts import eval_open_film_references as cli
    from tagplatform.services.eval.open_service import DEFAULT_CONCURRENCY
    from tagplatform.services.tags.library_xlsx import library_from_xlsx
    from tagplatform.settings import Settings

    similarities = tmp_path / "similarity.json"
    similarities.write_text(json.dumps({
        "dataset_root": str(tmp_path), "holdout_ids": ["target"], "reference_ids": ["source"],
        "rankings": {"target": [["source", 0.95]]},
    }), encoding="utf-8")
    workbook = Path("docs/tags/movietags-content.xlsx").read_bytes()
    # 临时文件名是 eval_open_film_references 的固定契约（similarities 的
    # dataset_root + "movietags-qr1.xlsx"），不随源文件改名
    (tmp_path / "movietags-qr1.xlsx").write_bytes(workbook)
    baseline = library_from_xlsx(workbook)
    theme, mood = baseline.open_generation_dirs(None)[:2]
    first_tag = baseline.tags_in_dirs([theme.dir_id])[0]
    second_tag = baseline.tags_in_dirs([mood.dir_id])[0]
    (tmp_path / "gt").mkdir()
    (tmp_path / "gt" / "qr1-scores.csv").write_text(
        f"movieId,tagId,relevance\nsource,{first_tag.tag_id},1\nsource,{second_tag.tag_id},1\n",
        encoding="utf-8")
    settings = Settings(output_root=str(tmp_path), use_mock_llm=True, use_mock_embedder=True)
    monkeypatch.setattr(cli, "get_settings", lambda: settings)
    service = Mock()
    service.start.return_value = "test-run"
    monkeypatch.setattr(cli, "OpenEvalService", lambda *_: service)
    run_dir = Path(settings.open_eval_output_root) / "test-run"
    run_dir.mkdir(parents=True)
    (run_dir / "meta.json").write_text('{"status":"succeeded"}', encoding="utf-8")
    argv = ["eval_open_film_references.py", "run", "--similarities", str(similarities),
            "--min-similarity", "0.7"]
    if use_config:
        config = tmp_path / "baseline.json"
        config.write_text(json.dumps({
            "movies": {"mode": "all"},
            "policy": {"dir_ids": [theme.dir_id], "min_confidence": 0.85},
            "modalities": ["dialogue"], "generation_batch": {"scenes": 2, "directories": 3},
            "concurrency": 2, "web_memes_enabled": True, "web_memes_provider": "bocha",
        }), encoding="utf-8")
        argv.extend(["--run-config", str(config)])
    monkeypatch.setattr(sys, "argv", argv)
    assert cli.main() == 0
    args, kwargs = service.start.call_args
    assert args == ({"mode": "custom", "ids": ["target"]},)
    expected_references = {theme.dir_id: (first_tag.tag_name,)}
    if not use_config:
        expected_references[mood.dir_id] = (second_tag.tag_name,)
    assert kwargs["film_references"]["target"][0].tags_by_dir == expected_references
    policy = kwargs["policy"]
    assert policy.dir_ids == ([theme.dir_id] if use_config else [])
    assert policy.min_confidence == (0.85 if use_config else 0.7)
    assert policy.web_memes_enabled is (True if use_config else None)
    assert policy.web_memes_provider == ("bocha" if use_config else None)
    assert kwargs["modalities"] == (["dialogue"] if use_config else None)
    from tagplatform.schemas.generation import OpenGenerationBatch
    assert kwargs["generation_batch"] == (OpenGenerationBatch(2, 3, 1) if use_config else None)
    assert kwargs["concurrency"] == (2 if use_config else DEFAULT_CONCURRENCY)


def test_online_film_reference_retrieval_and_timing(tmp_path, content_fixture):
    import numpy as np

    from tagplatform.capabilities.llm.mock import MockLLMClient
    from tagplatform.services.generation.base import GenerationPolicy, GenerationSpec
    from tagplatform.services.generation.open import pipeline
    from tagplatform.services.generation.open.film_references import (
        FilmReferenceEntry,
        build_reference_pool,
    )
    from tagplatform.services.tags.library import DIR_DYNAMIC, Directory, TagDef, TagLibrary
    from tagplatform.settings import Settings

    film = content_fixture
    film.content.summary = "太空失重绝境求生"
    film.content.scenes.append(film.content.scenes[0].model_copy(update={"scene_id": "scene_002"}))

    vectors = {
        "太空失重绝境求生": [1.0, 0.0],
        "火星宇航员求生": [0.95, 0.31],
        "古装宫廷喜剧": [0.0, 1.0],
    }
    embed_calls: list[list[str]] = []

    class RecordingEmbedder:
        name = "test-embed"
        dim = 2

        def embed(self, texts, role="query"):
            embed_calls.append(list(texts))
            return np.asarray([vectors.get(t, [0.5, 0.5]) for t in texts], dtype=np.float32)

    embedder = RecordingEmbedder()
    persisted: dict[str, bytes] = {}
    entries = [
        FilmReferenceEntry("ref_mars", "火星救援", "火星宇航员求生", {"d1": ("硬科幻",)}),
        FilmReferenceEntry("ref_comedy", "宫廷喜剧", "古装宫廷喜剧", {"d1": ("古装",)}),
        FilmReferenceEntry("target", "自身影片", "太空失重绝境求生", {"d1": ("自引禁用",)}),
    ]
    pool1 = build_reference_pool(entries, embedder, on_computed=persisted.update)
    assert len(embed_calls) == 1 and set(persisted) == {"ref_mars", "ref_comedy", "target"}

    # 二次构建命中预存向量，不再触发 embed
    embed_calls.clear()
    pool2 = build_reference_pool(entries, embedder, cached_vectors=persisted)
    assert embed_calls == [] and len(pool2.entries) == len(pool1.entries)

    # 预存向量维度与当前嵌入器不符时自动补算（同 library_index）
    from tagplatform.capabilities.vectors import encode_vector

    stale_cache = dict(persisted)
    stale_cache["ref_mars"] = encode_vector(np.array([1.0, 0.0, 0.0], dtype=np.float32))
    recomputed: dict[str, bytes] = {}
    build_reference_pool(
        entries, embedder, cached_vectors=stale_cache, on_computed=recomputed.update
    )
    assert embed_calls == [["火星宇航员求生"]] and list(recomputed) == ["ref_mars"]
    embed_calls.clear()

    cold = RecordingEmbedder()
    cold.dim = None
    old = {key: stale_cache["ref_mars"] for key in persisted}
    refreshed = build_reference_pool(entries, cold, cached_vectors=old, on_computed=old.update)
    assert refreshed.vectors.shape == (3, 2) and old == persisted
    embed_calls.clear()

    lib = TagLibrary(
        [Directory("d1", "题材", DIR_DYNAMIC)],
        [TagDef("t1", "d1", "科幻")],
    )
    spec = GenerationSpec(
        "task",
        "target",
        film,
        GenerationPolicy(film_references_enabled=True),
        "",
        "run",
        library=lib,
        reference_pool=pool2,
    )
    cfg = Settings(
        use_mock_llm=True,
        open_library_enabled=False,
        mtg_modalities="script",
        open_film_references_min_similarity=0.5,
        open_film_references_top_k=3,
    )
    pipeline.run_open_generation(spec, MockLLMClient(), embedder, settings=cfg, report_dir=tmp_path)
    assert not spec.film_references
    assert embed_calls[0] == ["太空失重绝境求生"]
    audit = json.loads((tmp_path / "target.json").read_text(encoding="utf-8"))
    assert "film_references" in audit["timing"]["stages_ms"]
    assert audit["params"]["film_references_enabled"] is True
    assert audit["params"]["film_references_count"] == 1
    refs = audit["stage2"]["film_references"]
    assert [r["asset_id"] for r in refs] == ["ref_mars"]
    assert refs[0]["tags_by_dir"] == {"d1": ["硬科幻"]}


def test_alembic_v4_0003_asset_summary_embedding(tmp_path, monkeypatch):
    import sqlite3

    from alembic import command
    from alembic.config import Config

    db_path = tmp_path / "mig.db"
    monkeypatch.setenv("TAGPLT_DATABASE_URL", "")
    monkeypatch.setenv("TAGPLT_DATABASE_PATH", str(db_path))
    from tagplatform.settings import get_settings

    get_settings.cache_clear()
    try:
        cfg = Config("alembic.ini")
        command.upgrade(cfg, "v4_0002")
        with sqlite3.connect(db_path) as conn:
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            assert "asset_summary_embedding" not in tables
        command.upgrade(cfg, "head")
        with sqlite3.connect(db_path) as conn:
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            assert "asset_summary_embedding" in tables
            cols = {r[1] for r in conn.execute("PRAGMA table_info(asset_summary_embedding)")}
            assert cols == {"asset_id", "embedding", "updated_at"}
        command.downgrade(cfg, "v4_0002")
        with sqlite3.connect(db_path) as conn:
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            assert "asset_summary_embedding" not in tables
        command.upgrade(cfg, "head")
    finally:
        get_settings.cache_clear()


def test_open_eval_online_film_references_same_and_cross_dataset(tmp_path, content_fixture):
    import numpy as np

    from tagplatform.capabilities.llm.mock import MockLLMClient
    from tagplatform.services.eval.open_service import OpenEvalService
    from tagplatform.services.generation.base import GenerationPolicy
    from tagplatform.services.tags.library import DIR_DYNAMIC, Directory, TagDef, TagLibrary
    from tagplatform.settings import Settings

    def write_movie(root: Path, asset_id: str, title: str, summary: str):
        film = content_fixture.model_copy(deep=True)
        film.asset.asset_id = asset_id
        film.asset.title = title
        film.content.summary = summary
        if len(film.content.scenes) < 2:
            film.content.scenes.append(film.content.scenes[0].model_copy(update={"scene_id": "scene_002"}))
        path = root / "data" / asset_id / "content.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(film.model_dump_json(), encoding="utf-8")

    ds_main = tmp_path / "ds_main"
    ds_other = tmp_path / "ds_other"
    write_movie(ds_main, "tt1", "地心引力", "太空失重求生")
    write_movie(ds_main, "tt2", "留出片二", "太空失重求生")
    write_movie(ds_main, "tt3", "同库参考片", "太空轨道求生")
    (ds_main / "gt").mkdir(parents=True)
    (ds_main / "gt" / "scores.csv").write_text(
        "movieId,tagId,relevance\ntt1,tag1,1\ntt2,tag2,1\ntt3,tag3,1\n",
        encoding="utf-8",
    )

    write_movie(ds_other, "ext1", "外部参考片", "太空轨道求生")
    (ds_other / "gt").mkdir(parents=True)
    (ds_other / "gt" / "scores.csv").write_text(
        "movieId,tagId,relevance\next1,tag4,1\n",
        encoding="utf-8",
    )

    class FixedEmbedder:
        name = "fixed-test"
        dim = 2

        def embed(self, texts, role="query"):
            return np.asarray([[1.0, 0.0] for _ in texts], dtype=np.float32)

    lib = TagLibrary(
        [Directory("d1", "题材", DIR_DYNAMIC)],
        [
            TagDef("tag1", "d1", "留出一词"),
            TagDef("tag2", "d1", "留出二词"),
            TagDef("tag3", "d1", "同库参考词"),
            TagDef("tag4", "d1", "外部参考词"),
        ],
    )
    cfg = Settings(
        output_root=str(tmp_path / "out"),
        use_mock_llm=True,
        open_library_enabled=False,
        mtg_modalities="script",
        open_film_references_min_similarity=0.5,
    )
    svc = OpenEvalService(MockLLMClient(), FixedEmbedder(), cfg)

    from tagplatform.services.eval.open_service import EvalValidationError

    (tmp_path / "empty" / "data").mkdir(parents=True)
    with pytest.raises(EvalValidationError, match="标签相关性文件"):
        svc.start(
            {"mode": "all"}, dataset_root=str(ds_main), library=lib,
            policy=GenerationPolicy(film_references_enabled=True,
                                    film_references_dataset_root=str(tmp_path / "empty")),
        )

    # 1) 同数据集：自动排除本次留出的 tt1、tt2，仅参考 tt3
    run_same = svc.start(
        {"mode": "custom", "ids": ["tt1", "tt2"]},
        dataset_root=str(ds_main),
        library=lib,
        policy=GenerationPolicy(film_references_enabled=True),
        wait=True,
    )
    audit_same = json.loads(
        (Path(cfg.open_eval_output_root) / run_same / "audit" / "tt1.json").read_text(encoding="utf-8")
    )
    assert "film_references" in audit_same["timing"]["stages_ms"]
    assert [r["asset_id"] for r in audit_same["stage2"]["film_references"]] == ["tt3"]
    # 开放评测仅走进程内缓存，不向数据集目录写 .cache 文件
    assert not (ds_main / ".cache").exists()

    # 2) 跨数据集：指定 ds_other 作为参考池，使用 ext1
    run_cross = svc.start(
        {"mode": "custom", "ids": ["tt1"]},
        dataset_root=str(ds_main),
        library=lib,
        policy=GenerationPolicy(
            film_references_enabled=True, film_references_dataset_root=str(ds_other)
        ),
        wait=True,
    )
    audit_cross = json.loads(
        (Path(cfg.open_eval_output_root) / run_cross / "audit" / "tt1.json").read_text(encoding="utf-8")
    )
    assert "film_references" in audit_cross["timing"]["stages_ms"]
    assert [r["asset_id"] for r in audit_cross["stage2"]["film_references"]] == ["ext1"]


def test_production_open_run_uses_db_asset_tags_and_persists_summary_embeddings(
    tmp_path, content_fixture
):
    import numpy as np
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from tagplatform.capabilities.llm.mock import MockLLMClient
    from tagplatform.capabilities.storage.models import (
        AssetMemeTag,
        AssetSummaryEmbedding,
        AssetTag,
        Base,
        TagCatalog,
        TagDefine,
    )
    from tagplatform.services.generation.base import GenerationPolicy
    from tagplatform.services.runs.protocol import create_run_dir, write_meta
    from tagplatform.settings import Settings
    from tagplatform.tasks.runner import GenerationRunParams, TaskExecutor

    engine = create_engine(f"sqlite:///{tmp_path / 'prod.db'}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)

    def write_movie(root: Path, asset_id: str, title: str, summary: str):
        film = content_fixture.model_copy(deep=True)
        film.asset.asset_id = asset_id
        film.asset.title = title
        film.content.summary = summary
        if len(film.content.scenes) < 2:
            film.content.scenes.append(film.content.scenes[0].model_copy(update={"scene_id": "scene_002"}))
        path = root / "data" / asset_id / "content.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(film.model_dump_json(), encoding="utf-8")

    ds = tmp_path / "ds"
    write_movie(ds, "old_film", "已入库老片", "太空轨道生存挑战")
    write_movie(ds, "new_film", "待打标新片", "太空失重生存挑战")

    with factory() as s:
        s.add(TagCatalog(dir_id="d1", dir_name="题材", dir_type="dir_dynamic", applicable_scope="content", description=""))
        s.add(TagDefine(tag_id="t1", dir_id="d1", tag_name="硬科幻", tag_type="val_fixed", description="", status="active"))
        for tag_id, name, status in [("t2", "旧词", "deprecated"), ("t3", "填写示例", "active")]:
            s.add(TagDefine(tag_id=tag_id, dir_id="d1", tag_name=name, tag_type="val_fixed",
                            description="", status=status))
        for tag_id in ("t1", "t2", "t3"):
            s.add(AssetTag(asset_id="old_film", target_type="content", target_id="old_film",
                           tag_id=tag_id, tag_name="历史快照" + tag_id))
        # 独立热梗绝不能进入相似影片参考
        s.add(AssetMemeTag(asset_id="old_film", target_type="content", target_id="old_film", tag_name="独立梗", description=""))
        s.commit()

    class FixedEmbedder:
        name = "prod-embed"
        dim = 2

        def embed(self, texts, role="query"):
            return np.asarray([[1.0, 0.0] for _ in texts], dtype=np.float32)

    cfg = Settings(
        output_root=str(tmp_path / "out"),
        use_mock_llm=True,
        open_library_enabled=False,
        mtg_modalities="script",
        open_film_references_min_similarity=0.5,
    )
    executor = TaskExecutor(factory, MockLLMClient(), FixedEmbedder(), workers=0, settings=cfg)
    run_id, run_dir = create_run_dir(Path(cfg.generation_output_root))
    write_meta(run_dir, {"run_id": run_id, "status": "running", "mode": "open"})
    executor.submit_run(
        run_dir,
        GenerationRunParams(
            dataset_root=str(ds),
            asset_ids=["new_film"],
            mode="open",
            policy=GenerationPolicy(film_references_enabled=True),
        ),
    )

    audit = json.loads((run_dir / "audit" / "new_film.json").read_text(encoding="utf-8"))
    assert "film_references" in audit["timing"]["stages_ms"]
    refs = audit["stage2"]["film_references"]
    assert [r["asset_id"] for r in refs] == ["old_film"]
    assert refs[0]["tags_by_dir"] == {"d1": ["硬科幻"]}

    # 确认老片梗概向量已落库持久化（仅存向量字节，与 tag_define.embedding 同口径）
    from tagplatform.capabilities.vectors import decode_vector

    with factory() as s:
        saved = s.get(AssetSummaryEmbedding, "old_film")
        assert saved is not None
        assert decode_vector(saved.embedding).shape == (2,)
