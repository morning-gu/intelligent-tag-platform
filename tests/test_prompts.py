"""Prompt 模板契约与只读注册表测试。

覆盖：
- capabilities/prompts 本地模板设施：未知 mode 抛 ValueError（Phase 5
  Task 3 起 MODES 空置——closed 转自拼，无外部模板 mode）；
- prompt registry 完备性守门：registry 各组条目与对应常量模块公开 str 常量一致，
  closed 组组装说明（含置信度三环节携带资产标注）按特征串对齐 services/generation
  实际组装行为的守门（v5 口径，Phase 5 Task 3 重写）；
- closed scorer 模板常量文案钉死：v5 五槽族 + 材料渲染方案各腿 system 常量族
  （SCORER_ROLE_* 角色段 + SCORER_STAND_RELEVANCE_SCENE/CHARACTER 视角化
  评分标准，spec §9.4 逐字漂移锁，Task 4）；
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
    SCORER_ROLE_CHARACTER_EVIDENCE_DESC,
    SCORER_ROLE_CHARACTER_EVIDENCE_DIALOGUE,
    SCORER_ROLE_CHARACTER_RELEVANCE,
    SCORER_ROLE_CONTENT_EVIDENCE_DESC,
    SCORER_ROLE_CONTENT_EVIDENCE_DIALOGUE,
    SCORER_ROLE_CONTENT_EVIDENCE_VISUAL,
    SCORER_ROLE_CONTENT_RELEVANCE,
    SCORER_ROLE_SCENE_EVIDENCE_DESC,
    SCORER_ROLE_SCENE_EVIDENCE_DIALOGUE,
    SCORER_ROLE_SCENE_EVIDENCE_VISUAL,
    SCORER_ROLE_SCENE_RELEVANCE,
    SCORER_STAND_EVIDENCE,
    SCORER_STAND_RELEVANCE,
    SCORER_STAND_RELEVANCE_CHARACTER,
    SCORER_STAND_RELEVANCE_SCENE,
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
    （过渡期钉五段式模板常量本身——材料渲染方案 Task 5 起 scorer 消息
    结构已切 system/user，模板退役删除在 Task 6）。"""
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


# —— scorer 各腿 system 常量族（材料渲染方案 Task 4，spec §9.4 逐字）——


def test_scorer_role_constants_are_verbatim():
    # 11 条角色段逐字锁（spec §9.4）；证据段含「仅根据」子句（mock 判别依据）
    assert SCORER_ROLE_CONTENT_RELEVANCE == (
        "你是影视内容标签评审员。判断候选标签是否适用于整部作品，从全片视角"
        "评估标签与内容的相关程度。")
    for const in (SCORER_ROLE_CONTENT_EVIDENCE_DESC,
                  SCORER_ROLE_SCENE_EVIDENCE_DIALOGUE,
                  SCORER_ROLE_CHARACTER_EVIDENCE_DESC):
        assert "仅根据" in const and "证据充分程度" in const
    for const in (SCORER_ROLE_CONTENT_RELEVANCE, SCORER_ROLE_SCENE_RELEVANCE,
                  SCORER_ROLE_CHARACTER_RELEVANCE):
        assert "仅根据" not in const


def test_scorer_stand_perspective_variants():
    assert SCORER_STAND_RELEVANCE.startswith("评分标准（1-5）：")   # 节头统一
    assert SCORER_STAND_EVIDENCE.startswith("评分标准（1-5）：")
    assert "标签与当前场景完全不相关" in SCORER_STAND_RELEVANCE_SCENE
    assert "标签与目标角色完全不相关" in SCORER_STAND_RELEVANCE_CHARACTER
    # v7 药方句红线：bullets 与输出要求常量逐字不动
    assert "1 = 标签与内容完全不相关" in SCORER_STAND_RELEVANCE
    assert "1 = 该模态无支持或反驳该标签的证据" in SCORER_STAND_EVIDENCE


def test_scorer_role_and_stand_constants_spec_pins():
    """spec §9.4 全量逐字钉死（11 角色段 + 2 视角化评分标准）——漂移锁：
    任一字符改动（含标点/空格）即红。"""
    assert SCORER_ROLE_CONTENT_EVIDENCE_DESC == (
        "你是影视内容证据评审员。仅根据全部场景的场景描述、氛围和地点，"
        "检索支持或反驳候选标签的证据，并评估证据充分程度。"
        "不要把台词或关键帧当作本腿证据。")
    assert SCORER_ROLE_CONTENT_EVIDENCE_DIALOGUE == (
        "你是影视内容证据评审员。仅根据全部场景的台词，检索支持或反驳"
        "候选标签的证据，并评估证据充分程度。"
        "不要把场景描述或关键帧当作本腿证据。")
    assert SCORER_ROLE_CONTENT_EVIDENCE_VISUAL == (
        "你是影视内容证据评审员。仅根据关键帧中的视觉信息，检索支持或"
        "反驳候选标签的证据，并评估证据充分程度。"
        "场景文本只用于定位 scene_id 和理解上下文，"
        "不能替代关键帧作为视觉证据。")
    assert SCORER_ROLE_SCENE_RELEVANCE == (
        "你是影视场景标签评审员。判断候选标签是否适用于当前场景，"
        "基于当前场景的内容评估标签与该场景的相关程度。")
    assert SCORER_ROLE_SCENE_EVIDENCE_DESC == (
        "你是影视场景证据评审员。仅根据当前场景的场景描述、氛围、地点、"
        "背景音乐和音频事件，检索支持或反驳候选标签的证据，"
        "并评估证据充分程度。不要把台词或关键帧当作本腿证据。")
    assert SCORER_ROLE_SCENE_EVIDENCE_DIALOGUE == (
        "你是影视场景证据评审员。仅根据当前场景的台词，检索支持或反驳"
        "候选标签的证据，并评估证据充分程度。"
        "不要把场景描述或关键帧当作本腿证据。")
    assert SCORER_ROLE_SCENE_EVIDENCE_VISUAL == (
        "你是影视场景证据评审员。仅根据当前场景的关键帧，检索支持或反驳"
        "候选标签的证据，并评估证据充分程度。"
        "场景文本只用于理解上下文，不能替代关键帧作为视觉证据。")
    assert SCORER_ROLE_CHARACTER_RELEVANCE == (
        "你是影视角色标签评审员。判断候选标签是否适用于目标角色，"
        "基于该角色的出场、行为、选择、互动和台词，"
        "评估标签与该角色的相关程度。")
    assert SCORER_ROLE_CHARACTER_EVIDENCE_DESC == (
        "你是影视角色证据评审员。仅根据目标角色出场场景的场景描述、氛围、"
        "地点和目标角色情绪，检索支持或反驳候选标签的证据，"
        "并评估证据充分程度。不要把台词或关键帧当作本腿证据。")
    assert SCORER_ROLE_CHARACTER_EVIDENCE_DIALOGUE == (
        "你是影视角色证据评审员。仅根据目标角色出场场景的全部台词，"
        "检索支持或反驳候选标签的证据，并评估证据充分程度。"
        "台词包括目标角色与其他角色的互动，不要只看目标角色自己的发言。")
    assert SCORER_STAND_RELEVANCE_SCENE == "\n".join([
        "评分标准（1-5）：",
        "- 1 = 标签与当前场景完全不相关：标签描述的特征在场景中不存在",
        "- 2 = 存在弱关联：场景中有与标签相关的对象或话题，但核心特征缺乏明确依据",
        "- 3 = 部分符合：标签的核心概念有明确依据，但非该场景的主要特征",
        "- 4 = 高度符合：标签是该场景的主要特征，具有明显的场景支撑",
        "- 5 = 完全符合：标签是该场景的核心特征，构成场景的主要内容或关键看点",
    ])
    assert SCORER_STAND_RELEVANCE_CHARACTER == "\n".join([
        "评分标准（1-5）：",
        "- 1 = 标签与目标角色完全不相关：标签描述的特征在角色表现中不存在",
        "- 2 = 存在弱关联：角色表现中有与标签相关的迹象，但核心特征缺乏明确依据",
        "- 3 = 部分符合：标签的核心概念有明确依据，但非该角色的主要特征",
        "- 4 = 高度符合：标签是该角色的主要特征，具有明显的行为或台词支撑",
        "- 5 = 完全符合：标签是该角色的核心特征，贯穿多处表现并构成人物关键辨识点",
    ])
