"""Prompt 模板契约与只读注册表测试。

覆盖：
- capabilities/prompts 本地模板设施：未知 mode 抛 ValueError（Phase 5
  Task 3 起 MODES 空置——closed 转自拼，无外部模板 mode）；
- prompt registry 完备性守门：registry 各组条目与对应常量模块公开 str 常量一致，
  closed 组组装说明（含置信度三环节携带资产标注）按特征串对齐 services/generation
  实际组装行为的守门（v5 口径，Phase 5 Task 3 重写）；
- GET /api/v1/prompts 与 GET /api/v1/prompts/registry 端点契约、mode 过滤与权限。
"""

import pytest

from tests.users_fixture import become_reviewer

from tagplatform.capabilities.prompts import (
    get_prompt,
    open_generation as generation_prompts,
    open_review as open_review_prompts,
    registry as registry_mod,
    templates as templates_prompts,
)
from tagplatform.capabilities.prompts.templates import (
    SCORER_FORMAT_SCENE_REF,
    SCORER_GOAL_EVIDENCE_CONTENT,
    SCORER_GOAL_RELEVANCE_CONTENT,
    SCORER_RETRY_HINT,
    SCORER_STAND_EVIDENCE,
    SCORER_STAND_RELEVANCE,
    SCORER_TEMPLATE_TEXT,
)


def _public_str_constants(module) -> set[str]:
    """模块级公开 str 常量名集合（dunder/下划线开头排除）。"""
    return {
        name
        for name, value in vars(module).items()
        if not name.startswith("_") and isinstance(value, str)
    }


def test_get_prompt_unknown_mode_raises_value_error():
    """未知 mode 显式失败（ValueError），不静默回退——mode 枚举空置
    （closed 转自拼）后一切 mode 都是未知 mode。"""
    with pytest.raises(ValueError):
        get_prompt("nope")
    with pytest.raises(ValueError):
        get_prompt("closed")  # closed 已无外部模板 mode


def test_prompts_mode_cleared_after_closed_self_assembly():
    """Phase 5 Task 3：closed 转 v5 自拼（builds_prompt=True）后 prompts
    包无外部模板 mode——MODES / REQUIRED_PLACEHOLDERS / 读取表同步空置
    （GET /api/v1/prompts 返回空列表的根因钉）。"""
    from tagplatform.capabilities import prompts as prompts_pkg

    assert prompts_pkg.MODES == ()
    assert prompts_pkg.REQUIRED_PLACEHOLDERS == {}
    assert prompts_pkg._MODE_TEMPLATES == {}
    assert "CLOSED_TEMPLATE_TEXT" not in dir(prompts_pkg)


def test_registry_covers_all_central_constants():
    """完备性守门：registry 各组条目名集合必须与对应常量模块公开 str 常量一致。"""
    expected = {
        "closed": _public_str_constants(templates_prompts),
        "open": _public_str_constants(generation_prompts),
        "open_review": _public_str_constants(open_review_prompts),
    }
    actual = {
        g["module"]: {i["name"] for i in g["items"]}
        for g in registry_mod.list_prompt_registry()
    }
    assert set(actual) == set(expected)
    for module in expected:
        assert actual[module] == expected[module], (
            f"registry '{module}' 组与常量模块不同步："
            f"缺 {sorted(expected[module] - actual[module])} /"
            f" 多 {sorted(actual[module] - expected[module])}"
        )


def test_registry_endpoint_contract(client):
    resp = client.get("/api/v1/prompts/registry")
    assert resp.status_code == 200
    groups = resp.json()
    assert {g["module"] for g in groups} == {"closed", "open", "open_review"}
    for group in groups:
        assert group["title"]
        assert group["items"]
        for item in group["items"]:
            assert item["name"]
            assert item["text"].strip()


def test_prompts_endpoint_contract_filter_and_non_admin_read(client):
    """GET /api/v1/prompts：closed 转自拼（builds_prompt=True）后无外部
    模板 mode——清单恒空（mode 过滤照常精确匹配，返回空列表），reviewer
    登录可读。"""
    resp = client.get("/api/v1/prompts")
    assert resp.status_code == 200
    assert resp.json() == []
    assert client.get("/api/v1/prompts", params={"mode": "closed"}).json() == []
    assert client.get("/api/v1/prompts", params={"mode": "hybrid"}).json() == []

    become_reviewer(client)
    reviewer_resp = client.get("/api/v1/prompts")
    assert reviewer_resp.status_code == 200
    assert reviewer_resp.json() == []


def test_registry_closed_assembly_notes(client):
    """组装说明常量（置信度配套展示）：closed 组 5 条说明逐一按特征串
    钉死——说明文案与 services/generation 的实际组装行为对齐的守门
    （v5 口径，Phase 5 Task 3 重写：五槽自拼 / 证据腿重评 / v5 词表
    Cmod 占位）。"""
    groups = {g["module"]: g for g in client.get("/api/v1/prompts/registry").json()}
    items = {i["name"]: i["text"] for i in groups["closed"]["items"]}
    # v5 组装：五槽模板 + input 槽（原始资产插入位置）+ 候选块 + 关键帧
    assert "原始资产插入位置" in items["CLOSED_ASSEMBLY_NOTE"]
    assert "SCORER_TEMPLATE_TEXT" in items["CLOSED_ASSEMBLY_NOTE"]
    assert "render_multi_dir_candidate_block" in items["CLOSED_ASSEMBLY_NOTE"]
    assert "relevance_material" in items["CLOSED_ASSEMBLY_NOTE"]
    assert "关键帧" in items["CLOSED_ASSEMBLY_NOTE"]
    # 置信度三环节携带资产总标注：Ccons 证据腿重评、Cver 自拼、Cmod 纯本地
    assert "携带资产" in items["CLOSED_CONFIDENCE_ASSETS_NOTE"]
    assert "关键帧" in items["CLOSED_CONFIDENCE_ASSETS_NOTE"]
    assert "_render_content_text" in items["CLOSED_CONFIDENCE_ASSETS_NOTE"]
    assert "不调用 LLM" in items["CLOSED_CONFIDENCE_ASSETS_NOTE"]
    # Ccons：v5 证据腿重评（desc/dialogue(/visual) 各 2 轮 + fuse_sevi）
    assert "证据腿" in items["CLOSED_CONFIDENCE_CCONS_NOTE"]
    assert "fuse_sevi" in items["CLOSED_CONFIDENCE_CCONS_NOTE"]
    assert "重复调用 2 次" in items["CLOSED_CONFIDENCE_CCONS_NOTE"]
    assert "CLOSED_VERIFICATION_PROMPT" in items["CLOSED_CONFIDENCE_CVER_NOTE"]
    assert "_render_content_text" in items["CLOSED_CONFIDENCE_CVER_NOTE"]
    assert "不复用生成契约正文" in items["CLOSED_CONFIDENCE_CVER_NOTE"]
    assert "标签描述、别名与打分理由" in items["CLOSED_CONFIDENCE_CVER_NOTE"]
    assert "关键帧" in items["CLOSED_CONFIDENCE_CVER_NOTE"]
    assert "不调用 LLM" in items["CLOSED_CONFIDENCE_CMOD_NOTE"]
    assert "0.5 占位" in items["CLOSED_CONFIDENCE_CMOD_NOTE"]


# —— closed scorer v5 统一模板常量组（spec §3/§4.3，文案逐字）——


def test_scorer_template_slots():
    """五段式骨架：5 个占位符齐备且 format 后全部消费，五节头逐字在位
    （Task 5 MockLLM 以「# 评分标准」+「# 标签列表」判别 v5 prompt——
    互斥锚，v4 模板无此节头）。"""
    text = SCORER_TEMPLATE_TEXT.format(goal="G", stand="S", tags="T",
                                       input="I", format="F")
    for section in ("# 目标", "# 评分标准", "# 标签列表", "# 输入数据", "# 输出要求"):
        assert section in text
    for slot in ("goal", "stand", "tags", "input", "format"):
        assert "{" + slot + "}" not in text  # 全部占位符已消费


def test_scorer_evidence_goal_has_modality_slot():
    """内容级证据 goal 含 {modality_name} 占位符（腿名注入，合法占位符
    而非字面花括号——{content} 先例）。"""
    assert "{modality_name}" in SCORER_GOAL_EVIDENCE_CONTENT


def test_scorer_copy_pins():
    """文案钉死：全量打分句（format 与 retry hint 各一份）、两份评分
    标准 1 分档锚句、内容级相关性 goal 的全片视角。"""
    assert "不得跳过" in SCORER_FORMAT_SCENE_REF and "不得跳过" in SCORER_RETRY_HINT
    assert "1 = 标签与内容完全不相关" in SCORER_STAND_RELEVANCE
    assert "1 = 该模态无支持或反驳该标签的证据" in SCORER_STAND_EVIDENCE
    assert "全片视角" in SCORER_GOAL_RELEVANCE_CONTENT


def test_scorer_v7_prompt_medicine_pins():
    # v7 三句药方（2026-12-16 c8f7 真跑实证的合规三缺陷定向纠正）
    from tagplatform.capabilities.prompts.templates import (
        SCORER_FORMAT_SCENE_REF, SCORER_RETRY_HINT)
    assert "恰好出现一次" in SCORER_FORMAT_SCENE_REF
    assert "输出前自查" in SCORER_FORMAT_SCENE_REF
    assert "scene_010，不是 scene_10" in SCORER_FORMAT_SCENE_REF
    assert "全片性特征" in SCORER_FORMAT_SCENE_REF  # 氛围类也须引场景
    assert "恰好出现" in SCORER_RETRY_HINT
    assert "尚未输出的必须补齐" in SCORER_RETRY_HINT
    assert "scene_010，不是 scene_10" in SCORER_RETRY_HINT
