"""装配两级化测试（四层重构 Task 5）。

契约（brief 三测试 + 支撑钉死）：
- test_build_spec_pure_memory：build_spec 纯内存零 DB——装配第二级不得
  触碰 try_load_library / get_prompt（模板已随 context 快照携带）；
- test_load_assembly_context_has_no_session_param /
  test_load_uses_global_engine_for_library：load_assembly_context 是装配
  层唯一 DB 交互点，无 session 形参——try_load_library 零实参经全局
  绑定引擎（Task 4 起）；
- test_snapshot_isolation_after_db_change：context 装好后变更 DB 库行，
  context 与 build_spec 产出仍用旧库（评测快照语义的单元级验收；服务级
  验收见 test_closed_eval.py::test_run_uses_run_start_library_snapshot）；
- test_generation_and_eval_share_assembly：生成（services/generation/execute）
  与评测（closed_eval）import 的装配函数同源（零漂移的结构保证）；
- test_closed_mode_skips_template / test_policy_json_override /
  test_open_mode_skips_template：原 runner.assemble_spec 测试的两级化迁移
  + builds_prompt 规则钉死（closed Phase 5 起自拼声明翻 True——两级恒空
  prompt 文本）。
"""

import inspect

import tagplatform.services.generation.assemble as assemble_mod
from tagplatform.services.generation.assemble import (
    AssemblyContext,
    build_spec,
    load_assembly_context,
)


class _FakeProducer:
    """装配假体：协议声明成员齐备的模板型生产器（不走注册表）。"""

    mode = "closed"
    builds_prompt = False
    prompt_version = "1"


def test_build_spec_pure_memory(monkeypatch, content_fixture):
    """build_spec 纯内存：构造 AssemblyContext 假体后装配，零 DB 触碰。

    装配层仅有的两条 DB/常量读取路径（try_load_library / get_prompt）在
    assemble 模块命名空间被计数桩替换——build_spec 全程零命中，证明
    「干跑循环零 DB 装配」在结构上成立而非依赖调用纪律。
    """
    calls: list[str] = []
    monkeypatch.setattr(
        assemble_mod, "try_load_library",
        lambda session=None: calls.append("library") or None)
    monkeypatch.setattr(
        assemble_mod, "get_prompt",
        lambda mode: calls.append("prompt") or "本模板不该被读")

    context = AssemblyContext(library=object(), prompt_text="模板 {content}",
                              policy=assemble_mod.GenerationPolicy(),
                              producer=_FakeProducer())
    spec = build_spec(context, content=content_fixture, task_id="t1",
                      asset_id="a1", run_id="r1")

    assert calls == []  # 零 DB、零模板常量读取
    assert spec.task_id == "t1" and spec.asset_id == "a1" and spec.run_id == "r1"
    assert spec.content is content_fixture
    assert spec.policy is context.policy  # 策略随 context 携带
    assert spec.library is context.library  # 库视图随 context 携带
    assert spec.prompt_text == f"模板 {assemble_mod._render_content_text(content_fixture)}"


# ---- Task 4：load_assembly_context 去 session ----


def test_load_assembly_context_has_no_session_param():
    """装配函数无 session 形参（Task 4）：DB 交互经全局绑定引擎或显式
    库快照形参（Task 7 R1——`library` 缺省 None = 内部经绑定引擎加载）。"""
    params = inspect.signature(load_assembly_context).parameters
    assert "session" not in params
    assert list(params) == ["mode", "policy_json", "library"]
    assert params["library"].default is None


def test_load_explicit_library_skips_internal_load(monkeypatch):
    """R1：显式传 library（生成 run 的装配快照）时不再内部加载——
    核心循环零 DB 的结构保证；None 时照旧经全局绑定引擎。"""
    calls: list[tuple] = []
    monkeypatch.setattr(
        assemble_mod, "try_load_library",
        lambda *args: calls.append(args) or None)

    sentinel = object()
    context = load_assembly_context("closed", library=sentinel)
    assert calls == []  # 显式快照：内部加载不发生
    assert context.library is sentinel

    load_assembly_context("closed")
    assert calls == [()]  # 缺省路径：零实参全局引擎（原行为不变）


def test_load_uses_global_engine_for_library(monkeypatch):
    """装配层唯一 DB 交互点经全局绑定引擎：try_load_library 零实参调用。

    Task 4 去 session 形参后库加载不再透传调用方会话——engine 由
    capabilities.storage 全局绑定（conftest 的 tag_library 夹具即走该
    路径），生成（execute）与评测（closed/open/websearch）两侧共用。
    """
    calls: list[tuple] = []
    monkeypatch.setattr(
        assemble_mod, "try_load_library",
        lambda *args: calls.append(args) or None)

    context = load_assembly_context("closed")

    assert calls == [()]  # 零实参：不再存在 session 透传路径
    assert context.library is None  # 桩返回 None，装配照常走无库语义


def test_snapshot_isolation_after_db_change(content_fixture):
    """快照隔离（单元级）：context 装好后变更 DB 库行，装配产出不变。

    write_library 走真实 DB 路径（tag_catalog/tag_define 重灌）——装配
    结果持有的旧库对象与 build_spec 产出完全不受影响。
    """
    from tests.library_fixture import library_root, write_library

    context = load_assembly_context("closed")
    library_before = context.library
    assert library_before is not None
    spec_before = build_spec(context, content=content_fixture, task_id="t1",
                             asset_id="a1", run_id="r1")

    # 变更 DB 库行：默认库 → 单目录单标签的另一套库
    write_library(library_root(), dirs=[{
        "dir_id": "dir_alt", "parent_id": None, "level": 1,
        "dir_name": "变更后目录", "dir_type": "dir_static",
        "applicable_scope": "content", "description": "装配后变更",
        "aliases": [],
    }], tags=[{
        "tag_id": "tag_alt", "dir_id": "dir_alt", "tag_name": "新标签",
        "tag_type": "val_fixed", "description": "装配后变更的标签",
        "status": "active",
    }])

    assert context.library is library_before  # 装配结果不随 DB 变化
    spec_after = build_spec(context, content=content_fixture, task_id="t1",
                            asset_id="a1", run_id="r1")
    assert spec_after.library is library_before
    assert spec_after.library.tag("tag_alt") is None  # 新库行不在快照里
    assert spec_after.library.tag("tag_action") is not None  # 旧库照常可用
    assert spec_before.library is spec_after.library


def test_closed_mode_skips_template(content_fixture):
    """closed 模式（Phase 5 起 builds_prompt=True）：两级都是空 prompt 文本
    ——评分腿在 scorer.py 内按 system/user 消息结构自拼（五槽模板已随
    材料渲染方案 Task 6 退役删除），装配层不再渲染 closed 模板（原「模板
    渲染」测试的语义迁移；口径版本从 producer 协议声明派生，meta 的整数
    口径在消费方转 int）。"""
    context = load_assembly_context("closed")
    assert context.library is not None
    assert context.producer.builds_prompt is True
    assert context.prompt_text == ""
    spec = build_spec(context, content=content_fixture, task_id="t1",
                      asset_id="a1", run_id="r1")
    assert spec.prompt_text == ""
    assert int(context.producer.prompt_version) == 8


def test_policy_json_override(content_fixture):
    """非空 policy_json 在 load 级解析（默认 10 → 5），随 context 进 spec。"""
    context = load_assembly_context("closed", policy_json='{"max_tags": 5}')
    assert context.policy.max_tags == 5
    spec = build_spec(context, content=content_fixture, task_id="t1",
                      asset_id="a1", run_id="r1")
    assert spec.policy is context.policy and spec.policy.max_tags == 5


def test_open_mode_skips_template(content_fixture):
    """builds_prompt=True 的生产器（open）：两级都是空 prompt 文本。"""
    context = load_assembly_context("open")
    assert context.producer.builds_prompt is True
    assert context.prompt_text == ""
    spec = build_spec(context, content=content_fixture, task_id="t1",
                      asset_id="a1", run_id="r1")
    assert spec.prompt_text == ""
