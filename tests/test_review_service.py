"""审核操作服务测试：pre_asset_tag 的 approve / reject / modify / merge。

覆盖契约（文档 §6.2）：
- approve/reject：状态直达终态，审核人/备注落在行内（reviewer_id /
  review_comment），不再写审核流水表；
- modify：payload 字段写回行内（名称/描述/目录），**改完直接 approved**
  （v2 语义：修改即“改后通过”，不重排）；
- merge：并入既有标签——tag_id 赋目标、候选字段清空、终态 approved；
- 前置：行不存在 ValueError("标签行不存在")；非 pending → ConflictError；
- 载荷：非法 action / modify 无可改字段 / merge 缺或坏目标 → ValueError；
  空串/纯空白 → ValueError("修改字段不能为空")；超 200 字符 → ValueError；
  strip 后落库；
- 落库撞部分唯一索引（merge 到同资产已挂标签 / modify 改名撞已有候选）
  → ConflictError("该资产已挂此标签")，回滚后行不变；
- 服务内 commit：审核后 rollback，行变更仍在。

merge 冲突口径（v4_0004 取消 ux_pre_tag_catalog 后）：同资产已挂标签改为
应用层前置检查（变更前零副作用）；同 tag_id 但候选名非空的泛化值行不算
"已挂"，merge 仍可进行（同一库内标签允许多个实际值）。

泛化值审核（v6，落库形态见 tests/test_persist.py）：tag_id 指向库内
val_generalized 标签、candidate_name 是实际值——通过/修改按实际值挂载
（不记别名）、modify 仅放行实际值字段且改后不得与同挂载点同 tag_id 的
另一行重复（应用层前置）、merge 不能并入泛化标签、改名刷新跳过泛化标签。
"""

import pytest

from tagplatform.capabilities.storage.models import (
    AssetTag,
    PreAssetTag,
    TagCatalog,
    TagDefine,
)
from tagplatform.services.tags.library import DIR_ASSET, DIR_ONLINE
from tagplatform.services.generation.review import (
    ConflictError,
    apply_review,
    refresh_mounted_tag_names,
)
from tests.library_fixture import add_dirs, add_tags


@pytest.fixture(autouse=True)
def _seed_parents(session):
    """库内标签来自 tests/conftest 的 JSON 标签库（tag_action / tag_drama…）。

    资产无 DB 行（0023 起 pre 行自描述资产）——本夹具只确保会话可用。
    """
    session.commit()


def _seed_row(session, origin="open", status="pending",
              tag_id=None, candidate_name="多线叙事") -> PreAssetTag:
    """播种一行 pre_asset_tag（tag_id 为空即库外新词）。"""
    row = PreAssetTag(
        asset_id="a1",
        target_type="content",
        target_id="a1",
        tag_id=tag_id,
        candidate_name=candidate_name if tag_id is None else None,
        candidate_description="候选描述" if tag_id is None else None,
        candidate_dir_id="dir_theme" if tag_id is None else None,
        origin=origin,
        relevance_score=None if tag_id is None else 0.9,
        confidence=0.8,
        evidence_json="[]",
        review_status=status,
    )
    session.add(row)
    session.commit()
    return row


# ---------- approve / reject ----------


def test_approve_sets_status_and_reviewer(session):
    row = _seed_row(session)
    returned = apply_review(session, row.id, "approve", "alice",
                            {"comment": "证据充分"})
    assert returned.review_status == "approved"
    assert returned.reviewer_id == "alice"
    assert returned.review_comment == "证据充分"
    assert returned.updated_at is not None

    row2 = _seed_row(session, candidate_name="无备注词")
    assert apply_review(session, row2.id, "approve", "alice", None).review_comment is None


def test_reject_sets_status_and_comment(session):
    from tagplatform.capabilities.storage.models import AssetTag

    row = _seed_row(session)
    returned = apply_review(session, row.id, "reject", "bob",
                            {"comment": "证据不足"})
    assert returned.review_status == "rejected"
    assert returned.reviewer_id == "bob"
    assert returned.review_comment == "证据不足"
    assert session.query(AssetTag).count() == 0


# ---------- modify ----------


def test_modify_fields_and_approves(session):
    """v2：修改即通过——字段写回、状态 approved、备注留痕。"""
    row = _seed_row(session)
    returned = apply_review(session, row.id, "modify", "alice", {
        "candidate_name": "多线叙事改", "candidate_description": "新描述",
        "comment": "措辞修正"})
    assert returned.candidate_name == "多线叙事改"
    assert returned.candidate_description == "新描述"
    assert returned.review_status == "approved"
    assert returned.review_comment == "措辞修正"


def test_modify_catalog_row_raises_value_error(session):
    """库内已有标签行（tag_id 非空）禁止审核修改，避免出现候选名与正式库名分裂。"""
    row = _seed_row(session, origin="closed", tag_id="tag_action")
    with pytest.raises(ValueError, match="库内已有标签不支持审核修改"):
        apply_review(session, row.id, "modify", "alice", {
            "tag_name": "动作改", "description": "新定义", "dir_id": "dir_theme"})
    fresh = session.get(PreAssetTag, row.id)
    assert fresh.review_status == "pending"
    assert fresh.tag_id == "tag_action"
    assert fresh.candidate_name is None


def test_modify_without_mappable_field_raises(session):
    row = _seed_row(session)
    for payload in (None, {}, {"comment": "仅备注"}, {"irrelevant": "x"}):
        with pytest.raises(ValueError):
            apply_review(session, row.id, "modify", "alice", payload)
    assert session.get(PreAssetTag, row.id).review_status == "pending"


def test_modify_blank_string_field_raises(session):
    row = _seed_row(session)
    for payload in ({"candidate_name": ""},
                    {"tag_name": "   "},
                    {"description": ""}):
        with pytest.raises(ValueError, match="修改字段不能为空"):
            apply_review(session, row.id, "modify", "alice", payload)
    assert session.get(PreAssetTag, row.id).candidate_name == "多线叙事"


def test_modify_overlong_string_field_raises(session):
    row = _seed_row(session)
    with pytest.raises(ValueError, match="candidate_name"):
        apply_review(session, row.id, "modify", "alice",
                     {"candidate_name": "长" * 201})
    returned = apply_review(session, row.id, "modify", "alice",
                            {"candidate_name": "名" * 200})
    assert returned.candidate_name == "名" * 200


def test_modify_strips_string_values(session):
    row = _seed_row(session)
    returned = apply_review(session, row.id, "modify", "alice",
                            {"tag_name": "  紧张感  "})
    assert returned.candidate_name == "紧张感"


# ---------- merge ----------


def test_merge_into_existing_tag(session):
    row = _seed_row(session)
    returned = apply_review(session, row.id, "merge", "alice",
                            {"merge_to_tag_id": "tag_drama", "comment": "并入目录"})
    assert returned.tag_id == "tag_drama"
    assert returned.candidate_name is None
    assert returned.candidate_description is None
    assert returned.review_status == "approved"
    assert returned.review_comment == "并入目录"


def test_merge_without_target_raises(session):
    row = _seed_row(session)
    for payload in (None, {"comment": "缺目标"}):
        with pytest.raises(ValueError):
            apply_review(session, row.id, "merge", "alice", payload)
    assert session.get(PreAssetTag, row.id).review_status == "pending"


def test_merge_unknown_target_raises(session):
    row = _seed_row(session)
    with pytest.raises(ValueError):
        apply_review(session, row.id, "merge", "alice",
                     {"merge_to_tag_id": "tag_none"})


def test_merge_onto_mounted_tag_conflict(session):
    """同资产已挂该标签 → 应用层前置检查（v4_0004 取消 ux_pre_tag_catalog）
    → ConflictError（API 409）。"""
    _seed_row(session, origin="closed", tag_id="tag_action")  # a1 已挂 tag_action
    row = _seed_row(session)  # 库外新词
    with pytest.raises(ConflictError, match="该资产已挂此标签"):
        apply_review(session, row.id, "merge", "alice",
                     {"merge_to_tag_id": "tag_action"})
    fresh = session.get(PreAssetTag, row.id)
    assert fresh.review_status == "pending" and fresh.tag_id is None
    assert fresh.candidate_name == "多线叙事"


def test_merge_onto_tag_with_generalized_value_rows_allowed(session):
    """同 tag_id 但候选名非空的泛化值行不算"已挂"：merge 照常并入。"""
    session.add(PreAssetTag(asset_id="a1", target_type="content", target_id="a1",
                            tag_id="tag_action", candidate_name="成龙式功夫片",
                            origin="websearch", review_status="pending"))
    row = _seed_row(session)
    returned = apply_review(session, row.id, "merge", "alice",
                            {"merge_to_tag_id": "tag_action"})
    assert returned.tag_id == "tag_action" and returned.candidate_name is None
    assert returned.review_status == "approved"


def test_modify_onto_existing_candidate_name_conflict(session):
    """改名撞同资产已有候选 → 撞 ux_pre_tag_candidate → ConflictError。"""
    _seed_row(session, candidate_name="已有候选")
    row = _seed_row(session, candidate_name="待改行")
    with pytest.raises(ConflictError, match="该资产已挂此标签"):
        apply_review(session, row.id, "modify", "alice",
                     {"candidate_name": "已有候选"})
    fresh = session.get(PreAssetTag, row.id)
    assert fresh.candidate_name == "待改行" and fresh.review_status == "pending"


# ---------- 前置与冲突 ----------


def test_missing_row_raises_value_error(session):
    with pytest.raises(ValueError, match="标签行不存在"):
        apply_review(session, 999, "approve", "alice", None)


def test_conflict_when_not_pending(session):
    row = _seed_row(session)
    row.review_status = "approved"
    session.commit()
    with pytest.raises(ConflictError, match="该标签已被处理"):
        apply_review(session, row.id, "approve", "alice", None)


def test_unknown_action_raises(session):
    row = _seed_row(session)
    with pytest.raises(ValueError):
        apply_review(session, row.id, "alien", "alice", None)


def test_service_commits_immediately(session):
    row = _seed_row(session)
    apply_review(session, row.id, "approve", "alice", {"comment": "ok"})
    session.rollback()  # 撤销一切未提交变更
    fresh = session.get(PreAssetTag, row.id)
    assert fresh.review_status == "approved" and fresh.review_comment == "ok"


# ---------- 入库（写 tag_define） ----------


def test_approve_new_word_writes_tag_define(session):
    """通过一条新词 → 真的插进 tag_define（active 落库）。

    变更日志留痕断言已随变更日志表删除（Task 14——audit 行为随表退役，
    入库动作本身语义不变）。
    """
    from tagplatform.capabilities.storage.models import TagDefine

    row = _seed_row(session, candidate_name="时间循环")
    apply_review(session, row.id, "approve", "alice", {"comment": "新增"})
    created = (session.query(TagDefine)
               .filter_by(dir_id="dir_theme", tag_name="时间循环").one())
    assert created.status == "active"
    assert created.tag_id is not None


def test_approve_new_word_writes_tag_define_embedding(session):
    """审核通过新词且传入 embedder → 同步写入统一口径的 tag_define.embedding。"""
    import numpy as np
    from conftest import MOCK_EMBEDDER
    from tagplatform.capabilities.storage.models import TagDefine
    from tagplatform.capabilities.vectors import decode_vector

    row = _seed_row(session, candidate_name="时间循环")
    apply_review(session, row.id, "approve", "alice", None, embedder=MOCK_EMBEDDER)
    created = (session.query(TagDefine)
               .filter_by(dir_id="dir_theme", tag_name="时间循环").one())
    assert created.embedding is not None
    expected = MOCK_EMBEDDER.embed(["时间循环。候选描述"], role="passage")[0]
    assert np.allclose(decode_vector(created.embedding), expected)


def test_approve_new_word_in_static_dir_raises(session):
    """静态目录的取值是固定的，审核通过也不能往里塞新标签。"""
    row = _seed_row(session, candidate_name="静态目录新词")
    row.candidate_dir_id = "dir_genre"          # dir_static
    session.commit()
    with pytest.raises(ValueError, match="静态目录"):
        apply_review(session, row.id, "approve", "alice", None)


@pytest.mark.parametrize(("target_dir", "action"), [
    ("dir_kw_asset", "approve"),
    ("dir_kw_online", "approve"),
    ("dir_theme", "modify"),
])
def test_open_new_word_cannot_be_approved_into_ineligible_dirs(session, target_dir, action):
    """审核通过时不能写入来源目录（asset/online），改挂时不能选动态父目录。"""
    from tagplatform.capabilities.storage.models import TagDefine

    add_dirs([
        {"dir_id": "dir_kw_asset", "level": 1, "dir_name": "搜索关键词", "dir_type": DIR_ASSET},
        {"dir_id": "dir_kw_online", "level": 1, "dir_name": "获奖荣誉", "dir_type": DIR_ONLINE},
        {"dir_id": "dir_child", "parent_id": "dir_theme", "level": 3,
         "dir_name": "主题子目录", "dir_type": "dir_dynamic"},
    ])
    add_tags([
        {"tag_id": "tag_kw_asset", "dir_id": "dir_kw_asset", "tag_name": "出品方"},
        {"tag_id": "tag_child_seed", "dir_id": "dir_child", "tag_name": "成长困境"},
    ])
    row = _seed_row(session, candidate_name="待审核新词")
    if action == "approve":
        row.candidate_dir_id = target_dir
        payload = None
    else:
        row.candidate_dir_id = "dir_child"
        payload = {"candidate_dir_id": target_dir}
    session.commit()
    original_dir = row.candidate_dir_id
    with pytest.raises(ValueError, match="已有具体标签定义的动态叶子目录"):
        apply_review(session, row.id, action, "alice", payload)
    session.refresh(row)
    assert row.review_status == "pending"
    assert row.candidate_dir_id == original_dir
    assert session.query(TagDefine).filter_by(tag_name="待审核新词").count() == 0


def test_approve_new_word_scope_mismatch_raises(session):
    """挂载粒度必须落在目录的 applicable_scope 里（dir_scene 只能挂 scene）。"""
    row = _seed_row(session, candidate_name="粒度不符新词")
    row.candidate_dir_id = "dir_scene"          # dir_dynamic，scope=scene
    row.target_type = "content"
    session.commit()
    with pytest.raises(ValueError, match="挂载粒度"):
        apply_review(session, row.id, "approve", "alice", None)


def test_merge_scope_mismatch_raises_and_matching_scope_succeeds(session):
    """merge 目标标签所属目录的挂载粒度必须与候选行一致。"""
    from tagplatform.capabilities.storage.models import AssetTag

    row = _seed_row(session, candidate_name="场景反转新词")
    row.target_type = "scene"
    row.target_id = "s1"
    row.candidate_dir_id = "dir_scene"
    session.commit()
    # 合并到全片级目录标签「复仇」应拒绝
    with pytest.raises(ValueError, match="挂载粒度"):
        apply_review(session, row.id, "merge", "alice", {"merge_to_tag_id": "tag_revenge"})
    fresh = session.get(PreAssetTag, row.id)
    assert fresh.review_status == "pending" and fresh.tag_id is None
    assert session.query(AssetTag).count() == 0

    # 合并到场景级目录标签「剧情反转」应通过并挂载到 scene/s1
    merged = apply_review(session, row.id, "merge", "alice", {"merge_to_tag_id": "tag_twist"})
    assert merged.review_status == "approved" and merged.tag_id == "tag_twist"
    mount = session.query(AssetTag).one()
    assert (mount.target_type, mount.target_id, mount.tag_id) == ("scene", "s1", "tag_twist")


def test_merge_appends_alias_to_tag_define(session):
    """相似并入 → 原候选名写进目标标签的 aliases。"""
    from tagplatform.capabilities.storage.models import TagDefine

    row = _seed_row(session, candidate_name="报仇")
    apply_review(session, row.id, "merge", "alice",
                 {"merge_to_tag_id": "tag_revenge"})
    target = session.get(TagDefine, "tag_revenge")
    assert "报仇" in (target.aliases or "")
    # 并入是幂等的：同一别名不会重复追加
    assert target.aliases.count("报仇") == 1


# ---------- 正式挂载（写 asset_tag） ----------
#
# 事故背景：`asset_tag` 是"审核通过后的正式挂载表"，资产详情/标签库的挂载
# 都读它。这段写在合并 main 时整块丢了，于是审核一直在通过、`asset_tag`
# 却永远是 0 行——界面上看着正常（详情页读的是 pre_asset_tag），但正式挂载
# 关系一条都没有。下面三条钉住写入、幂等与冗余名刷新。


def test_approve_new_word_mounts_asset_tag(session):
    """新词通过 → 除 tag_define 外还要写一行 asset_tag 挂载。"""
    from tagplatform.capabilities.storage.models import AssetTag, TagDefine

    row = _seed_row(session, candidate_name="时间循环")
    apply_review(session, row.id, "approve", "alice", None)
    created = (session.query(TagDefine)
               .filter_by(dir_id="dir_theme", tag_name="时间循环").one())
    mount = session.query(AssetTag).one()
    assert (mount.asset_id, mount.target_type, mount.target_id) == ("a1", "content", "a1")
    assert mount.tag_id == created.tag_id
    assert mount.tag_name == "时间循环"          # 冗余拷贝取 define 现值
    assert mount.created_at is not None


def test_approve_catalog_row_mounts_and_records_alias(session):
    """命中库内标签的候选（judge 判重替换/人工改成库内名）：
    原候选名落成别名，同时写正式挂载行。"""
    from tagplatform.capabilities.storage.models import AssetTag, TagDefine

    row = _seed_row(session, origin="closed", tag_id="tag_revenge")
    row.candidate_alias = "报仇雪恨"
    session.commit()
    apply_review(session, row.id, "approve", "alice", None)
    target = session.get(TagDefine, "tag_revenge")
    assert "报仇雪恨" in (target.aliases or "")
    mount = session.query(AssetTag).one()
    assert mount.tag_id == "tag_revenge"
    assert mount.tag_name == target.tag_name


def test_mount_is_idempotent(session):
    """同一资产同一标签重复挂载不会多插行（重复审核/同片多候选）。"""
    from tagplatform.services.generation.review.service import _mount_asset_tag
    from tagplatform.capabilities.storage.models import AssetTag

    row = _seed_row(session)
    from datetime import datetime, timezone
    now = datetime.now(timezone.utc)
    assert _mount_asset_tag(session, row, tag_id="tag_revenge",
                            tag_name="复仇", now=now) is True
    session.commit()
    assert _mount_asset_tag(session, row, tag_id="tag_revenge",
                            tag_name="复仇", now=now) is False
    assert session.query(AssetTag).count() == 1


def test_refresh_mounted_tag_names_syncs_redundant_copy(session):
    """定义侧改名后，挂载行的 tag_name 冗余拷贝要被刷新（doc §6.3）。"""
    from tagplatform.capabilities.storage.models import AssetTag, TagDefine
    from tagplatform.services.generation.review import refresh_mounted_tag_names

    row = _seed_row(session)
    apply_review(session, row.id, "approve", "alice", None)
    define = session.get(TagDefine, session.query(AssetTag).one().tag_id)
    define.tag_name = "时间循环（正式名）"
    session.commit()

    assert refresh_mounted_tag_names(session, define.tag_id) == 1
    assert session.query(AssetTag).one().tag_name == "时间循环（正式名）"


def test_refresh_unknown_tag_raises(session):
    from tagplatform.services.generation.review import refresh_mounted_tag_names

    with pytest.raises(ValueError, match="标签定义不存在"):
        refresh_mounted_tag_names(session, "tag_ghost")


# ---------- 泛化值（v6）：val_generalized 标签行的审核 ----------
#
# 落库形态见 tests/test_persist.py（Task 4）：tag_id 指向库内泛化标签、
# candidate_name 是实际值。现有 `_seed_row` 服务固定值形态（带 tag_id 时
# 置空候选名），泛化值行必须带实际值，故单独出这两个 helper。


def _seed_generalized_define(session, tag_id="tag_award"):
    """写一个 val_generalized 标签定义进库（目录 + 定义两行，满足外键）。

    审核服务经 `_library_or_raise` 从 DB 读标签库，标签要被认得必须真落
    `tag_catalog` / `tag_define` 两行。
    """
    session.add(TagCatalog(dir_id="dir_award", dir_name="获奖荣誉",
                           dir_type="dir_online", description="联网检索的奖项荣誉",
                           applicable_scope="content"))
    session.add(TagDefine(tag_id=tag_id, tag_name="获奖荣誉",
                          tag_type="val_generalized",
                          description="泛化值标签：一届颁奖礼可产出多个奖项",
                          dir_id="dir_award"))
    session.commit()


def _seed_generalized_row(session, value: str, **kwargs) -> PreAssetTag:
    """播种一行泛化值待审行：tag_id=tag_award、candidate_name=实际值。"""
    row = PreAssetTag(
        asset_id="a1",
        target_type="content",
        target_id="a1",
        tag_id=kwargs.pop("tag_id", "tag_award"),
        candidate_name=value,
        candidate_description=None,
        candidate_dir_id=None,
        origin=kwargs.pop("origin", "websearch"),
        relevance_score=None,
        confidence=1.0,
        evidence_json="[]",
        review_status="pending",
        **kwargs,
    )
    session.add(row)
    session.commit()
    return row


def test_approve_generalized_mounts_candidate_name_as_value(session):
    _seed_generalized_define(session)
    row = _seed_generalized_row(session, "第33届中国电影金鸡奖最佳故事片奖")
    apply_review(session, row.id, "approve", "alice", None)
    mounted = session.query(AssetTag).all()
    assert [(m.tag_id, m.tag_name) for m in mounted] == [("tag_award", "第33届中国电影金鸡奖最佳故事片奖")]


def test_approve_generalized_two_values_both_mounted(session):
    _seed_generalized_define(session)
    first = _seed_generalized_row(session, "第33届金鸡奖最佳影片")
    second = _seed_generalized_row(session, "第33届金鸡奖最佳导演")
    apply_review(session, first.id, "approve", "alice", None)
    apply_review(session, second.id, "approve", "alice", None)
    assert len(session.query(AssetTag).all()) == 2


def test_modify_allowed_for_generalized_value_only(session):
    _seed_generalized_define(session)
    row = _seed_generalized_row(session, "第33届金鸡奖最佳故事片")
    apply_review(session, row.id, "modify", "alice", {"candidate_name": "第33届中国电影金鸡奖最佳故事片奖"})
    fresh = session.get(PreAssetTag, row.id)
    assert fresh.candidate_name == "第33届中国电影金鸡奖最佳故事片奖"
    assert fresh.review_status == "approved"
    other = _seed_generalized_row(session, "另一个奖")
    with pytest.raises(ValueError):
        apply_review(session, other.id, "modify", "alice", {"candidate_dir_id": "dir_x"})


def test_modify_generalized_value_conflict_raises(session):
    """改后的实际值与同影片同挂载点同 tag_id 的另一行重复 → ConflictError。"""
    _seed_generalized_define(session)
    _seed_generalized_row(session, "第33届金鸡奖最佳导演")
    row = _seed_generalized_row(session, "第33届金鸡奖最佳影片")
    with pytest.raises(ConflictError, match="该资产已挂此标签"):
        apply_review(session, row.id, "modify", "alice",
                     {"candidate_name": "第33届金鸡奖最佳导演"})
    fresh = session.get(PreAssetTag, row.id)
    assert fresh.review_status == "pending"
    assert fresh.candidate_name == "第33届金鸡奖最佳影片"


def test_modify_generalized_value_ignores_rejected_row(session):
    """已拒行的实际值不再占位（F1）：同值挂过又被拒后，modify 另一行到
    该值不再误报「该资产已挂此标签」——值从未挂载，与通过路径（无此
    预检）口径对称。唯一性前置只罩 pending/approved 行。"""
    _seed_generalized_define(session)
    rejected = _seed_generalized_row(session, "第33届金鸡奖最佳导演")
    apply_review(session, rejected.id, "reject", "alice", None)
    row = _seed_generalized_row(session, "第33届金鸡奖最佳影片")
    apply_review(session, row.id, "modify", "alice",
                 {"candidate_name": "第33届金鸡奖最佳导演"})
    fresh = session.get(PreAssetTag, row.id)
    assert fresh.candidate_name == "第33届金鸡奖最佳导演"
    assert fresh.review_status == "approved"


def test_approve_generalized_without_value_raises(session):
    """泛化值行缺实际值（persist 侧已兜底，审核侧防御）→ ValueError 且行保持 pending。"""
    _seed_generalized_define(session)
    row = _seed_generalized_row(session, "   ")
    with pytest.raises(ValueError, match="泛化标签缺少实际值"):
        apply_review(session, row.id, "approve", "alice", None)
    assert session.get(PreAssetTag, row.id).review_status == "pending"


def test_merge_into_generalized_tag_rejected(session):
    _seed_generalized_define(session)
    row = _seed_row(session)
    with pytest.raises(ValueError, match="泛化标签不能作为并入目标"):
        apply_review(session, row.id, "merge", "alice", {"merge_to_tag_id": "tag_award"})


def test_refresh_mounted_tag_names_skips_generalized(session):
    _seed_generalized_define(session)
    session.add(AssetTag(asset_id="a1", target_type="content", target_id="a1", tag_id="tag_award",
                         tag_name="第33届金鸡奖最佳影片"))
    session.commit()
    assert refresh_mounted_tag_names(session, "tag_award") == 0
    # 跳过 = 不动挂载行：实际值不是定义名的冗余拷贝，刷新会把它抹掉
    mount = session.query(AssetTag).one()
    assert mount.tag_name == "第33届金鸡奖最佳影片"
def test_character_review_allows_character_dir_and_rejects_cross_scope(session):
    from tagplatform.capabilities.storage.models import AssetTag

    row = PreAssetTag(
        asset_id="a1",
        target_type="character",
        target_id="c1",
        tag_id=None,
        candidate_name="细致严谨",
        candidate_description="反复核实",
        candidate_dir_id="dir_char",
        origin="open",
        confidence=0.85,
        evidence_json="[]",
        review_status="pending",
    )
    session.add(row)
    session.commit()

    # 禁止将角色候选改挂到全片目录或并入全片标签
    with pytest.raises(ValueError, match="挂载粒度"):
        apply_review(session, row.id, "modify", "alice", {"dir_id": "dir_theme"})
    with pytest.raises(ValueError, match="挂载粒度"):
        apply_review(session, row.id, "merge", "alice", {"merge_to_tag_id": "tag_revenge"})

    apply_review(session, row.id, "approve", "alice", None)
    mount = session.query(AssetTag).filter_by(asset_id="a1", target_type="character", target_id="c1").one()
    assert mount.tag_name == "细致严谨"
