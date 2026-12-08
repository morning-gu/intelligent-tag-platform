"""生成入库仓储测试：GenerationImportRepository.import_run（Task 6）。

覆盖契约（与旧 persist_tags 语义逐条对齐 + run 正典增量）：
- pending 行带 `asset_name` / `run_id`（run_id 取 meta.json），`task_id`
  为空——run 链路无任务行，旧列不落值（外键不放行）；
- 重跑同 asset×origin 清旧 pending 行、不叠行（值刷新、run_id 换新）；
- finalized（approved）行保留不动（不覆盖、不复活）；
- open 命中库内 → 自动 approved + 同步写 `asset_tag` 挂载
  （asset_tag.asset_id 已无 media_asset 外键，行可挂 run 侧资产 id）；
- open 相似并入 → 别名回写 `tag_define.aliases`（原 execute.py 的
  record_alias 循环迁入仓储）；
- closed 全量 pending（含库内命中），不自动通过、不写挂载；
- 一个 run 多资产：按 asset 分组逐组入库（asset_name 各随各行）；
- 坏 run 目录（无 meta / 无 results）→ 空导入不抛（T2 协议读侧容错）；
- TagLibraryRepository（同包实现）：merge_new_tag 承接
  record_tag_definition 语义（建行+幂等+来源留痕）、load_snapshot 读库、
  import_from_rows 包治理流水线（T9 去任务表：flush-only 事务契约、
  摘要直接返回、零任务/审计行）；append_tag_alias 自 ingest.record_alias
  迁入（别名追加幂等 + update 留痕）。
"""

import numpy as np
import pytest
from sqlalchemy.orm import sessionmaker

from tagplatform.capabilities.storage.models import (
    AssetTag,
    PreAssetTag,
    TagChangeLog,
    TagDefine,
)
from tagplatform.capabilities.storage.repositories import (
    SqlGenerationImportRepository,
    SqlTagLibraryRepository,
)
from tagplatform.services.generation.base import Evidence, ProducedTag
from tagplatform.services.generation.persist import PersistSummary
from tagplatform.services.generation.repository import GenerationImportRepository
from tagplatform.services.generation.results import produced_tag_to_dict
from tagplatform.services.runs import protocol
from tagplatform.services.tags.repository import TagLibraryRepository

from conftest import MOCK_EMBEDDER

RUN_ID = "run-20261208-060000-ab12"


def _ptag(tag_id=None, name="多线叙事", origin="generated", conf=0.9, *,
          dir_id="dir_theme", alias=None, target_type="content",
          target_id=None):
    return ProducedTag(
        origin=origin, tag_id=tag_id, tag_name=name,
        candidate_type=None, candidate_description="候选描述",
        relevance_score=0.9, confidence=conf,
        evidence=[Evidence("scene_001", 1000, 2000, "证据")],
        dir_id=dir_id, target_type=target_type, target_id=target_id,
        alias_name=alias,
    )


@pytest.fixture
def factory(session):
    """绑定 session 夹具同引擎的会话工厂（:memory: 同线程同连接，串行使用）。"""
    return sessionmaker(bind=session.get_bind(), expire_on_commit=False)


@pytest.fixture
def repo(factory):
    return SqlGenerationImportRepository(factory)


def _make_run(tmp_path, tags, *, run_id=RUN_ID, asset_id="tt001",
              asset_name="复仇者"):
    """tmp 下造一个 run 目录：meta.json + results.json（T2 协议原子写）。"""
    run_dir = tmp_path / run_id
    run_dir.mkdir(parents=True)
    protocol.write_meta(run_dir, {"run_id": run_id, "status": "succeeded"})
    protocol.write_results(
        run_dir,
        [produced_tag_to_dict(t, asset_id=asset_id, asset_name=asset_name)
         for t in tags])
    return run_dir


# ---------- import_run：行形态与分组 ----------


def test_import_closed_pending_rows_carry_asset_name_and_run_id(repo, session,
                                                                tmp_path):
    run_dir = _make_run(tmp_path, [_ptag()])
    summary = repo.import_run(run_dir, origin="closed")
    assert summary.inserted == 1 and summary.cleared == 0
    assert summary.auto_approved == 0 and summary.mounted == 0
    row = session.query(PreAssetTag).one()
    assert row.review_status == "pending"
    assert row.asset_name == "复仇者" and row.run_id == RUN_ID
    assert row.task_id is None          # run 链路无任务行
    assert row.candidate_name == "多线叙事" and row.candidate_dir_id == "dir_theme"
    assert session.query(AssetTag).count() == 0


def test_import_run_groups_by_asset(repo, session, tmp_path):
    """多资产 run：按 asset 分组逐组入库，asset_name 各随各行。"""
    run_dir = tmp_path / "run-multi"
    run_dir.mkdir()
    protocol.write_meta(run_dir, {"run_id": "run-multi"})
    protocol.write_results(run_dir, [
        produced_tag_to_dict(_ptag(name="多线叙事"), asset_id="tt001",
                             asset_name="片一"),
        produced_tag_to_dict(_ptag(name="新词乙"), asset_id="tt002",
                             asset_name="片二"),
    ])
    summary = repo.import_run(run_dir, origin="open")
    assert summary.inserted == 2
    by_asset = {r.asset_id: r for r in session.query(PreAssetTag)}
    assert set(by_asset) == {"tt001", "tt002"}
    assert by_asset["tt001"].candidate_name == "多线叙事"
    assert by_asset["tt002"].candidate_name == "新词乙"
    assert by_asset["tt001"].asset_name == "片一"
    assert by_asset["tt002"].asset_name == "片二"
    assert {r.run_id for r in by_asset.values()} == {"run-multi"}


# ---------- import_run：open 自动通过与挂载 ----------


def test_import_open_catalog_hit_auto_approves_and_mounts(repo, session,
                                                          tmp_path):
    run_dir = _make_run(tmp_path, [_ptag(tag_id="tag_action", name="动作",
                                         origin="catalog", dir_id="dir_genre")])
    summary = repo.import_run(run_dir, origin="open")
    assert summary.inserted == 1 and summary.auto_approved == 1
    assert summary.mounted == 1
    row = session.query(PreAssetTag).one()
    assert row.review_status == "approved" and row.reviewer_id == "system"
    assert row.run_id == RUN_ID and row.asset_name == "复仇者"
    mount = session.query(AssetTag).one()
    assert (mount.asset_id, mount.tag_id, mount.tag_name) == (
        "tt001", "tag_action", "动作")
    # asset_tag.asset_id 已无 media_asset 外键：tt001 无资产行也能挂载


def test_import_open_alias_written_back_to_tag_define(repo, session, tmp_path):
    """相似并入的别名回写 tag_define.aliases（原 execute.py 循环迁入仓储）。"""
    run_dir = _make_run(tmp_path, [_ptag(tag_id="tag_revenge", name="复仇",
                                         origin="catalog", dir_id="dir_theme",
                                         alias="报仇雪恨")])
    repo.import_run(run_dir, origin="open")
    define = session.get(TagDefine, "tag_revenge")
    assert "报仇雪恨" in (define.aliases or "")


def test_import_closed_all_pending(repo, session, tmp_path):
    """closed 全量 pending（含库内命中），不写正式挂载。"""
    run_dir = _make_run(tmp_path, [
        _ptag(tag_id="tag_action", name="动作", origin="catalog",
              dir_id="dir_genre"),
        _ptag(name="闭环新词"),
    ])
    summary = repo.import_run(run_dir, origin="closed")
    assert summary.inserted == 2
    assert summary.auto_approved == 0 and summary.mounted == 0
    assert {r.review_status for r in session.query(PreAssetTag)} == {"pending"}
    assert session.query(AssetTag).count() == 0


# ---------- import_run：重跑幂等 ----------


def test_import_rerun_clears_pending(repo, session, tmp_path):
    first = _make_run(tmp_path, [_ptag(conf=0.95)])
    repo.import_run(first, origin="open")
    second = _make_run(tmp_path, [_ptag(conf=0.5)],
                       run_id="run-20261208-070000-cd34")
    summary = repo.import_run(second, origin="open")
    assert summary.cleared == 1 and summary.inserted == 1
    row = session.query(PreAssetTag).one()
    assert row.confidence == 0.5
    assert row.run_id == "run-20261208-070000-cd34"


def test_import_rerun_keeps_finalized(repo, session, tmp_path):
    first = _make_run(tmp_path, [_ptag(conf=0.95)])
    repo.import_run(first, origin="closed")
    session.query(PreAssetTag).one().review_status = "approved"
    session.commit()
    second = _make_run(tmp_path, [_ptag(conf=0.5)],
                       run_id="run-20261208-070000-cd34")
    summary = repo.import_run(second, origin="closed")
    assert summary.cleared == 0 and summary.skipped_finalized == 1
    row = session.query(PreAssetTag).one()
    assert row.confidence == 0.95 and row.review_status == "approved"
    assert row.run_id == RUN_ID          # 定稿行不被重跑覆盖


# ---------- import_run：容错与协议 ----------


def test_import_empty_run_dir_is_noop(repo, session, tmp_path):
    """无 meta / 无 results 的 run 目录 → 空导入（T2 读侧容错），不抛。"""
    empty = tmp_path / "run-empty"
    empty.mkdir()
    summary = repo.import_run(empty, origin="closed")
    assert summary == PersistSummary(cleared=0, inserted=0,
                                     skipped_finalized=0)
    assert session.query(PreAssetTag).count() == 0


def test_import_unknown_origin_raises(repo, tmp_path):
    run_dir = _make_run(tmp_path, [_ptag()])
    with pytest.raises(ValueError):
        repo.import_run(run_dir, origin="alien")


def test_generation_repo_conforms_to_protocol(repo):
    assert isinstance(repo, GenerationImportRepository)


# ---------- TagLibraryRepository（同包实现的轻量验收） ----------


def test_tag_library_repo_conforms_to_protocol(session):
    repo = SqlTagLibraryRepository(session)
    assert isinstance(repo, TagLibraryRepository)


def test_tag_library_load_snapshot_reads_tables(session):
    repo = SqlTagLibraryRepository(session)
    library = repo.load_snapshot()
    assert library.tag("tag_action") is not None
    assert library.directory("dir_theme") is not None


def test_import_from_rows_runs_governance_pipeline(session):
    """import_from_rows 包 run_governance：行落双表、返回治理结果。

    事务语义钉死（T9 治理去任务表后收敛）：run_governance 不再内部
    commit——传 Session 构造的实现只 flush，提交归调用方（与
    merge_new_tag 的 flush-only 同契约）；调用返回时会话仍在事务中，
    调用方 commit 后写入持久。
    """
    from tagplatform.capabilities.storage.models import TagCatalog, TagImportTask
    from tagplatform.services.tags.governance.models import TagRow

    repo = SqlTagLibraryRepository(session, embedder=MOCK_EMBEDDER)
    result = repo.import_from_rows([
        TagRow(None, "内容", "val_fixed", "", None, [], None, None),
        TagRow(None, "反转", "val_fixed", "情节反转", "内容", [], None, None),
    ])
    assert result.issues == [] and len(result.inserted) == 1
    # 摘要纯计算随结果返回（原任务行 result_summary 的 JSON 形态）
    assert result.summary["total"] == 1 and result.summary["inserted"] == 1
    # 仓储只 flush 不 commit：调用方事务未被提交（会话仍在事务中）
    assert session.in_transaction()
    assert {d.dir_name for d in session.query(TagCatalog).all()} >= {"内容"}
    assert (session.query(TagDefine).filter_by(tag_name="反转").count() == 1)
    # 去任务表（T9）：导入不落 tag_import_task 行（表此时尚在 models）
    assert session.query(TagImportTask).count() == 0
    # 调用方提交后写入持久（rollback 不丢）
    session.commit()
    session.rollback()
    assert session.query(TagDefine).filter_by(tag_name="反转").count() == 1


def test_merge_new_tag_creates_row_idempotently_with_source(session):
    repo = SqlTagLibraryRepository(session, embedder=MOCK_EMBEDDER)
    tag_id = repo.merge_new_tag(
        dir_id="dir_theme", tag_name="时间循环",
        description="时间线重复推进", aliases=["循环叙事"],
        source={"reviewer": "alice", "pre_asset_tag_id": 42})
    first = session.get(TagDefine, tag_id)
    assert first is not None and first.tag_name == "时间循环"
    assert "循环叙事" in (first.aliases or "")
    assert first.embedding is not None

    # 同目录同名幂等：返回既有 tag_id，不重复建行
    again = repo.merge_new_tag(dir_id="dir_theme", tag_name="时间循环")
    assert again == tag_id
    assert (session.query(TagDefine)
            .filter_by(dir_id="dir_theme", tag_name="时间循环").count() == 1)

    # 来源留痕进变更日志（operator 取 source.reviewer）
    log = (session.query(TagChangeLog)
           .filter_by(tag_id=tag_id, action="create").one())
    assert log.operator == "alice"
    assert '"pre_asset_tag_id": 42' in (log.after_json or "")


def test_merge_new_tag_persists_embedding_with_unified_text(session):
    """新词入库同步按「标签名。描述」（role=passage）写 embedding。

    自 tests/test_library.py 的 record_tag_definition 用例随 ingest DB 写
    函数清理迁入（Task 9）：统一嵌入文本口径在仓储路径继续钉死。
    """
    from tagplatform.capabilities.vectors import decode_vector

    repo = SqlTagLibraryRepository(session, embedder=MOCK_EMBEDDER)
    tag_id = repo.merge_new_tag(dir_id="dir_theme", tag_name="时间循环",
                                description="同一段时间反复重来")
    session.commit()
    row = session.get(TagDefine, tag_id)
    assert row is not None and row.embedding is not None
    expected = MOCK_EMBEDDER.embed(
        ["时间循环。同一段时间反复重来"], role="passage")[0]
    assert np.allclose(decode_vector(row.embedding), expected)


def test_append_tag_alias_appends_and_dedupes(session):
    """别名追加（自 ingest.record_alias 迁入，Task 9）：幂等、记 update 日志。

    消费方：审核合并（review service）与生成入库的别名回写
    （repositories.generation._record_aliases）。
    """
    from tagplatform.capabilities.storage.repositories import append_tag_alias

    assert append_tag_alias(session, tag_id="tag_revenge",
                            alias="报仇") is True
    assert append_tag_alias(session, tag_id="tag_revenge",
                            alias="报仇") is False
    session.commit()
    row = session.get(TagDefine, "tag_revenge")
    assert "报仇" in (row.aliases or "")
    log = (session.query(TagChangeLog)
           .filter_by(tag_id="tag_revenge", action="update").one())
    assert "报仇" in (log.after_json or "")
    with pytest.raises(ValueError, match="标签不存在"):
        append_tag_alias(session, tag_id="tag_nope", alias="x")


def test_merge_new_tag_rejects_blank_name_and_unknown_dir(session):
    repo = SqlTagLibraryRepository(session)
    with pytest.raises(ValueError, match="标签名不能为空"):
        repo.merge_new_tag(dir_id="dir_theme", tag_name="   ")
    with pytest.raises(ValueError, match="目录不存在"):
        repo.merge_new_tag(dir_id="dir_nope", tag_name="新词")
