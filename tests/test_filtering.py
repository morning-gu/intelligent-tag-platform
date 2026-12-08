"""过滤责任链测试：注册表顺序、占位环节透传、自定义环节丢弃与执行
序列集成（TaskExecutor 四步序的核心循环段）。

覆盖契约：
- 默认链初始态 list_filters() == ["quality", "fence"]（顺序即执行序，
  质量评估在前、信息围栏在后）；
- name 重复注册抛 ValueError；空链原样透传（run_filter_chain 不改动）；
- 两占位环节原样透传：条数不变、dropped 恒 0、note 标明未评估/未围栏；
- 自定义环节丢弃后 run 只落通过行、run 仍 succeeded（"过滤掉不算失败"）；
  环节抛错 → 资产级失败（run failed + error 透出原因 + 零入库）。
"""

import json
from pathlib import Path

import pytest
from conftest import MOCK_EMBEDDER, MOCK_LLM

from tagplatform.capabilities.storage.models import PreAssetTag
from tagplatform.services.generation import ProducedTag
from tagplatform.services.generation.filtering import (
    FilterContext,
    FilterOutcome,
    register_filter,
    run_filter_chain,
)
from tagplatform.services.generation.filtering.base import _CHAIN
from tagplatform.schemas import parse_content
from tagplatform.services.runs.protocol import read_meta
from tagplatform.settings import Settings
from tagplatform.tasks import GenerationRunParams, TaskExecutor

_CONTENT_DATA = json.loads(
    (Path(__file__).parent / "fixtures" / "content_movie.json").read_text(
        encoding="utf-8")
)
_CONTENT_JSON = json.dumps(_CONTENT_DATA, ensure_ascii=False)
_CONTENT = parse_content(json.loads(_CONTENT_JSON))


def _tag(name: str, tag_id: str | None = "tag_x") -> ProducedTag:
    """构造一枚最小 ProducedTag（closed 形状：tag_id 非空）。"""
    return ProducedTag(
        origin="closed", tag_id=tag_id, tag_name=name,
        candidate_type=None, candidate_description=None,
        relevance_score=0.9, confidence=0.9, evidence=[],
    )


def _ctx(task_id: str = "task_f") -> FilterContext:
    return FilterContext(task_id=task_id, asset_id="movie_001", mode="closed",
                         content=_CONTENT)


@pytest.fixture()
def restore_chain():
    """快照模块级责任链并在测试后还原，避免测试污染全局状态。"""
    saved = list(_CHAIN)
    yield
    _CHAIN.clear()
    _CHAIN.extend(saved)


# ---- 注册表与空链 ----


def test_duplicate_name_raises(restore_chain):
    class _Dup:
        name = "quality"

        def filter(self, tags, context, session):
            return FilterOutcome(tags=list(tags))

    with pytest.raises(ValueError, match="已注册"):
        register_filter(_Dup())


def test_empty_chain_passes_through(restore_chain):
    _CHAIN.clear()
    tags = [_tag("甲"), _tag("乙", tag_id="tag_y")]
    kept, reports = run_filter_chain(tags, _ctx(), None)
    assert kept == tags
    assert reports == []


# ---- 自定义环节：丢弃 / 抛错 ----


class _DropAll:
    """丢弃全部候选的测试环节。"""

    name = "test_drop_all"

    def filter(self, tags, context, session):
        return FilterOutcome(tags=[], note="test: 全丢弃")


class _DropNamed:
    """按标签名丢弃的测试环节（验证链式串接）。"""

    name = "test_drop_named"

    def filter(self, tags, context, session):
        return FilterOutcome(
            tags=[t for t in tags if t.tag_name != "甲"], note="test: 去甲")


def test_custom_filter_drops(restore_chain):
    register_filter(_DropNamed())
    tags = [_tag("甲"), _tag("乙", tag_id="tag_y")]
    kept, reports = run_filter_chain(tags, _ctx(), None)
    assert [t.tag_name for t in kept] == ["乙"]
    dropped = {r.name: r.dropped for r in reports}
    assert dropped["test_drop_named"] == 1
    assert dropped["quality"] == 0 and dropped["fence"] == 0


def test_exception_propagates(restore_chain):
    class _Boom:
        name = "test_boom"

        def filter(self, tags, context, session):
            raise RuntimeError("环节崩溃")

    register_filter(_Boom())
    with pytest.raises(RuntimeError, match="环节崩溃"):
        run_filter_chain([_tag("甲")], _ctx(), None)


# ---- 执行序列集成（TaskExecutor 四步序的核心循环段） ----


def _submit_closed_run(session, tmp_path) -> tuple:
    """在 session 的库上跑一个 closed run（workers=0 同步），返回
    (run_dir, meta)——库种子沿用 test_task_runner 的 30 枚口径。"""
    from tagplatform.capabilities.storage import make_session_factory
    from tests.test_task_runner import _new_run_dir, _seed_catalog, _write_dataset

    _seed_catalog(session)
    engine = session.get_bind()
    factory = make_session_factory(engine)
    output_root = tmp_path / "outputs"
    dataset_root = _write_dataset(tmp_path / "dataset")
    executor = TaskExecutor(factory, MOCK_LLM, MOCK_EMBEDDER, 0,
                            settings=Settings(output_root=str(output_root)))
    run_dir = _new_run_dir(output_root)
    executor.submit_run(run_dir, GenerationRunParams(
        dataset_root=dataset_root, asset_ids=["movie_001"], mode="closed",
        policy=None))
    return run_dir, read_meta(run_dir)


def test_runner_drops_before_persist(session, tmp_path, restore_chain):
    """全丢弃环节生效：run succeeded（过滤掉不算失败）但零 pre 行。"""
    register_filter(_DropAll())
    _run_dir, meta = _submit_closed_run(session, tmp_path)
    assert meta["status"] == "succeeded" and meta["error"] is None
    assert session.query(PreAssetTag).count() == 0


def test_runner_filter_error_fails_run(session, tmp_path, restore_chain):
    """环节抛错：资产级失败——run failed + error 透出原因 + 零入库。"""

    class _Boom:
        name = "test_boom_runner"

        def filter(self, tags, context, session):
            raise RuntimeError("围栏服务不可用")

    register_filter(_Boom())
    _run_dir, meta = _submit_closed_run(session, tmp_path)
    assert meta["status"] == "failed"
    assert "围栏服务不可用" in meta["error"]
    assert meta["failed"] == 1
    assert session.query(PreAssetTag).count() == 0
