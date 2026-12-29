"""生成策略（目录范围 / 单目录上限）在两条链路上的行为。

覆盖契约：
- dir_ids 限定召回范围：范围外目录的标签不参与对齐，也不产生新词；
- max_tags_per_dir：同一目录超限的候选丢弃；
- max_tags：开放侧内容级 Top-N（拍板 1/8）——全局 content 上限 =
  max_tags、每目录 = ceil(max_tags/参与目录数)，且只绑 content 级挂载
  （scene/character 配额维持常量，拍板 8）；未设回落现状 10/2；
- closed 模式遵守 dir_ids：候选只来自范围内目录。
"""

import json
from types import SimpleNamespace

import pytest
from conftest import MOCK_EMBEDDER, MOCK_LLM

from tagplatform.services.generation import GenerationPolicy, GenerationSpec
from tagplatform.services.generation.closed.producer import ClosedTagProducer
from tagplatform.services.generation.open.mount import mount
from tagplatform.services.generation.open.pipeline import derive_open_caps
from tagplatform.services.generation.open.producer import OpenTagProducer
from tagplatform.services.generation.open.types import (
    AlignmentResult,
    OpenCandidate,
    PipelineAudit,
)
from tagplatform.services.tags.library import try_load_library
from tagplatform.services.tags.open_scoring import Target
from tests.library_fixture import add_dirs, add_tags


def _spec(content, run_id, policy, library=None):
    return GenerationSpec(
        task_id=f"t-{run_id}", asset_id=content.asset.asset_id,
        content=content, policy=policy, prompt_text="", run_id=run_id,
        library=library or try_load_library())


def test_open_dir_scope_limits_new_tag_dirs(content_fixture, tmp_path):
    """dir_ids 只留 dir_theme：新词全部归到该目录、挂 content。"""
    spec = _spec(content_fixture, "p1",
                 GenerationPolicy(min_confidence=0.5, dir_ids=["dir_theme"]))
    out = OpenTagProducer().produce(spec, MOCK_LLM, MOCK_EMBEDDER, report_dir=tmp_path)
    assert out
    assert {t.dir_id for t in out} == {"dir_theme"}
    assert {t.target_type for t in out} == {"content"}


def test_open_dir_scope_ignores_character_dirs(content_fixture, tmp_path):
    """范围只剩角色目录，开放生成跳过。"""
    spec = _spec(content_fixture, "p1b",
                 GenerationPolicy(min_confidence=0.5, dir_ids=["dir_char"]))
    assert OpenTagProducer().produce(spec, MOCK_LLM, MOCK_EMBEDDER, report_dir=tmp_path) == []


def _with_scenes(content, count):
    original = content.content.scenes[0]
    scenes = [
        original if idx == 1 else original.model_copy(update={"scene_id": f"scene_{idx:03d}"})
        for idx in range(1, count + 1)
    ]
    return content.model_copy(update={"content": content.content.model_copy(
        update={"scenes": scenes})})


def _with_two_scenes(content):
    return _with_scenes(content, 2)


def test_open_max_tags_per_dir_caps_output(content_fixture, tmp_path):
    add_tags([{"tag_id": "tag_extra", "dir_id": "dir_theme",
               "tag_name": "多线叙事", "tag_type": "val_fixed",
               "description": "多线叙事", "status": "active"}])
    spec = _spec(_with_scenes(content_fixture, 3), "p3",
                 GenerationPolicy(max_tags_per_dir=1, dir_ids=["dir_theme"]))
    out = OpenTagProducer().produce(spec, MOCK_LLM, MOCK_EMBEDDER, report_dir=tmp_path)
    audit = json.loads((tmp_path / f"{spec.asset_id}.json").read_text(encoding="utf8"))
    pairs = audit["library"]["align"]
    assert {m["band"] for m in pairs} == {"new", "duplicate"}
    assert [t.dir_id for t in out] == ["dir_theme"]
    assert audit["accepted"][0]["candidate_id"] == min(
        pairs, key=lambda m: m["similarity"])["candidate_id"]
    assert len(audit["library"]["truncated"]) == 3


def test_derive_open_caps():
    defaults = dict(default_cap=15, default_per_dir=3)
    assert derive_open_caps(None, None, 5, **defaults) == (15, 3)
    assert derive_open_caps(5, None, 5, **defaults) == (5, 1)
    assert derive_open_caps(None, 1, 5, **defaults) == (15, 1)
    """拍板 1/8 + Review Focus 2：ceil 派生、显式 per_dir 优先、除零守卫、未设回落。"""
    assert derive_open_caps(5, None, 3) == (5, 2)      # ceil(5/3)=2
    assert derive_open_caps(4, None, 3) == (4, 2)      # ceil(4/3)=2
    assert derive_open_caps(4, 3, 3) == (4, 3)         # 显式 per_dir 优先
    assert derive_open_caps(None, None, 3) == (10, 2)  # 未设回落现状
    assert derive_open_caps(5, None, 0) == (5, 2)      # dirs 空 → 守卫回落
    # 显式 10（恰等旧默认）参与 ceil 派生，不被当作未设（哨兵改型另一面）
    assert derive_open_caps(10, None, 3) == (10, 4)    # ceil(10/3)=4 ≠ 回落 2


def _with_three_content_dirs():
    """默认库只有 dir_theme 一个开放 content 目录：补两个动态叶子凑 3 个参与目录。"""
    add_dirs([
        {"dir_id": "dir_extra1", "parent_id": None, "level": 1,
         "dir_name": "补充题材一", "dir_type": "dir_dynamic",
         "applicable_scope": "content", "description": "补充一", "aliases": []},
        {"dir_id": "dir_extra2", "parent_id": None, "level": 1,
         "dir_name": "补充题材二", "dir_type": "dir_dynamic",
         "applicable_scope": "content", "description": "补充二", "aliases": []},
    ])
    # 开放生成目标必须是"已有具体标签定义"的动态叶子目录
    add_tags([
        {"tag_id": "tag_e1", "dir_id": "dir_extra1", "tag_name": "补充题材一标签",
         "tag_type": "val_fixed", "description": "补充一标签", "status": "active"},
        {"tag_id": "tag_e2", "dir_id": "dir_extra2", "tag_name": "补充题材二标签",
         "tag_type": "val_fixed", "description": "补充二标签", "status": "active"},
    ])


def test_open_max_tags_content_cap_and_per_dir_derivation(content_fixture, tmp_path):
    """拍板 1/8：max_tags 贯通开放管线，3 个参与目录派生每目录配额。

    mount 收到 4 条候选（HDBSCAN 留下的 3 条一阶段代表 + 1 条二阶段，全部落在 dir_theme）：
    - max_tags=9 → 每目录 ceil(9/3)=3（默认 2）：放行 3 条、截断 1 条——派生放宽可见；
    - max_tags=2 → 每目录 ceil(2/3)=1：只放行 1 条、其余 3 条「单目录配额已满」
      ——派生收紧可见；
    - max_tags=10（恰等旧默认）→ 每目录 ceil(10/3)=4 ≠ 未设回落 2：
      显式 10 不被当作未设（哨兵改型另一面），dir_theme 4 条候选全放行、truncated 清零。
    """
    _with_three_content_dirs()

    def _run(run_id, max_tags):
        spec = _spec(_with_two_scenes(content_fixture), run_id,
                     GenerationPolicy(min_confidence=0.5, max_tags=max_tags))
        out = OpenTagProducer().produce(spec, MOCK_LLM, MOCK_EMBEDDER, report_dir=tmp_path)
        audit = json.loads((tmp_path / f"{spec.asset_id}.json").read_text(encoding="utf8"))
        return out, audit

    out_loose, audit_loose = _run("p6", 9)
    assert [t.dir_id for t in out_loose] == ["dir_theme"] * 3
    assert {t.target_type for t in out_loose} == {"content"}
    assert audit_loose["params"]["max_content_tags"] == 9
    assert audit_loose["params"]["max_content_tags_per_dir"] == 3  # ceil(9/3)，取代默认 2
    assert len(audit_loose["library"]["truncated"]) == 1

    out_tight, audit_tight = _run("p7", 2)
    assert len(out_tight) == 1
    assert [t.dir_id for t in out_tight] == ["dir_theme"]
    assert audit_tight["params"]["max_content_tags"] == 2
    assert audit_tight["params"]["max_content_tags_per_dir"] == 1  # ceil(2/3)=1
    mount_drops = [d["why"] for d in audit_tight["dropped"] if d["stage"] == "mount"]
    assert mount_drops == ["单目录配额已满"] * 3

    out_ten, audit_ten = _run("p7c", 10)
    assert len(out_ten) == 4
    assert {t.dir_id for t in out_ten} == {"dir_theme"}
    assert audit_ten["params"]["max_content_tags"] == 10
    assert audit_ten["params"]["max_content_tags_per_dir"] == 4  # ceil(10/3)，非回落 2
    assert audit_ten["library"]["truncated"] == []


def test_open_max_tags_caps_content_output(content_fixture, tmp_path):
    """拍板 1：max_tags=1、单参与目录 → content 全局上限生效：只挂 1 条，
    超限候选以「通用配额已满」截断（cap 先于每目录配额命中）。"""
    spec = _spec(_with_scenes(content_fixture, 3), "p7b",
                 GenerationPolicy(min_confidence=0.5, max_tags=1, dir_ids=["dir_theme"]))
    out = OpenTagProducer().produce(spec, MOCK_LLM, MOCK_EMBEDDER, report_dir=tmp_path)
    audit = json.loads((tmp_path / f"{spec.asset_id}.json").read_text(encoding="utf8"))
    assert len(out) == 1
    assert {t.target_type for t in out} == {"content"}
    assert audit["params"]["max_content_tags"] == 1
    assert audit["params"]["max_content_tags_per_dir"] == 1  # ceil(1/1)
    mount_drops = [d["why"] for d in audit["dropped"] if d["stage"] == "mount"]
    assert mount_drops == ["通用配额已满"] * 3


def test_open_max_tags_unset_unchanged(content_fixture, tmp_path):
    """兼容红线：max_tags 未设（默认构造与显式 None 等价）→ 全局 10 / 每目录 2
    现行为逐字节不变。"""
    def _run(run_id, policy):
        spec = _spec(_with_two_scenes(content_fixture), run_id, policy)
        out = OpenTagProducer().produce(spec, MOCK_LLM, MOCK_EMBEDDER, report_dir=tmp_path)
        audit = json.loads((tmp_path / f"{spec.asset_id}.json").read_text(encoding="utf8"))
        return out, audit

    out_default, audit_default = _run(
        "p8", GenerationPolicy(min_confidence=0.5, dir_ids=["dir_theme"]))
    out_none, audit_none = _run(
        "p9", GenerationPolicy(min_confidence=0.5, dir_ids=["dir_theme"], max_tags=None))

    rows = lambda out: [(t.tag_name, t.level, t.dir_id, t.target_id, t.origin) for t in out]
    assert rows(out_default) == rows(out_none)
    assert rows(out_default) == [("多线叙事", "content", "dir_theme",
                                  content_fixture.asset.asset_id, "generated")]
    for audit in (audit_default, audit_none):
        assert audit["params"]["max_content_tags"] == 10
        assert audit["params"]["max_content_tags_per_dir"] == 2
        assert audit["library"]["truncated"] == []


def test_open_max_tags_quota_keyed_by_level(content_fixture):
    """拍板 8：mount 配额按粒度分键——content 挂载吃派生 Top-N cap 与 ceil
    派生 per_dir；scene/character 挂载维持现状常量（每挂载点 10、每目录 2）：
    content 配额打满后场景/角色照常挂出，且场景目录第 3 条被「每目录 2」
    截断——ceil 派生 per_dir（此处 3）不外溢进非 content 挂载（外溢则 3 条
    全留）。2 个参与 content 目录 → derive(5, None, 2) = (5, ceil(5/2)=3)。"""
    add_dirs([
        {"dir_id": "dir_extra1", "parent_id": None, "level": 1,
         "dir_name": "补充题材一", "dir_type": "dir_dynamic",
         "applicable_scope": "content", "description": "补充一", "aliases": []},
    ])
    add_tags([{"tag_id": "tag_e1", "dir_id": "dir_extra1", "tag_name": "补充题材一标签",
               "tag_type": "val_fixed", "description": "补充一标签", "status": "active"}])
    spec = _spec(content_fixture, "p10", GenerationPolicy())
    asset = spec.asset_id
    scene_id = spec.content.content.scenes[0].scene_id

    def cand(cid, name, dir_id, level, target, value):
        return OpenCandidate(
            cid, name, "词义", dir_id, "路径", "定义", (scene_id,), "理由",
            "stage1", level, target)

    common = [
        cand("c1", "全片甲", "dir_theme", "content", Target("content", asset), 9.0),
        cand("c2", "全片乙", "dir_theme", "content", Target("content", asset), 8.9),
        cand("c3", "全片丙", "dir_theme", "content", Target("content", asset), 8.8),
        # dir_theme 每目录配额 3：c4 超限截断
        cand("c4", "全片丁", "dir_theme", "content", Target("content", asset), 8.7),
        cand("c5", "全片戊", "dir_extra1", "content", Target("content", asset), 8.6),
        # 第 5 条 content 挂载打满全局 cap=5：c7 以「通用配额已满」截断
        cand("c6", "全片己", "dir_extra1", "content", Target("content", asset), 8.5),
        cand("c7", "全片庚", "dir_theme", "content", Target("content", asset), 8.4),
        # content cap 已满，scene / character 挂载不受其影响（每挂载点 10）
        cand("s1", "场景一", "dir_scene", "scene", Target("scene", scene_id), 1.0),
        cand("s2", "场景二", "dir_scene", "scene", Target("scene", scene_id), 0.9),
        # 场景每目录配额维持常量 2：s3 截断（ceil 派生 per_dir=3 不外溢）
        cand("s3", "场景三", "dir_scene", "scene", Target("scene", scene_id), 0.85),
        cand("h1", "角色一", "dir_char", "character", Target("character", "c1"), 0.8),
    ]
    verdicts = {
        c.candidate_id: SimpleNamespace(
            value=verdict_value, relevance=5, evidence_scene_ids=c.scenes,
            confidence=0.9, relevance_reason="依据", semantics=5,
            semantics_reason="语义成立", value_scores={},
            value_reasons={}, score_pass=True, score_reason="评分通过")
        for c, verdict_value in zip(
            common, [9.0, 8.9, 8.8, 8.7, 8.6, 8.5, 8.4, 1.0, 0.9, 0.85, 0.8])
    }
    matches = {c.candidate_id: AlignmentResult("new", 0.0) for c in common}
    audit = PipelineAudit(asset, "t", "m", "j", library=dict(size=0, truncated=[]))

    content_cap, per_dir = derive_open_caps(5, None, 2)
    assert (content_cap, per_dir) == (5, 3)
    output = mount(spec, common, [], verdicts, matches, audit,
                   content_cap=content_cap, per_dir=per_dir)

    assert [(t.target_type, t.dir_id, t.tag_name) for t in output] == [
        ("content", "dir_theme", "全片甲"),
        ("content", "dir_theme", "全片乙"),
        ("content", "dir_theme", "全片丙"),
        ("content", "dir_extra1", "全片戊"),
        ("content", "dir_extra1", "全片己"),
        ("scene", "dir_scene", "场景一"),
        ("scene", "dir_scene", "场景二"),
        ("character", "dir_char", "角色一"),
    ]
    assert audit.library["truncated"] == ["c4", "c7", "s3"]
    mount_drops = {d["candidate_id"]: d["why"] for d in audit.dropped if d["stage"] == "mount"}
    assert mount_drops == {
        "c4": "单目录配额已满", "c7": "通用配额已满", "s3": "单目录配额已满"}


def test_closed_respects_dir_scope(session, content_fixture):
    """closed 候选只从 dir_ids 范围内召回：范围内没有标签 → 显式失败。"""
    from tests.library_fixture import add_dirs

    add_dirs([{"dir_id": "dir_empty", "parent_id": None, "level": 1,
               "dir_name": "空目录", "dir_type": "dir_dynamic",
               "applicable_scope": "content", "description": "", "aliases": []}])
    spec = _spec(content_fixture, "p5", GenerationPolicy(dir_ids=["dir_empty"]))
    with pytest.raises(ValueError, match="候选标签为空"):
        ClosedTagProducer().produce(spec, MOCK_LLM, MOCK_EMBEDDER)
