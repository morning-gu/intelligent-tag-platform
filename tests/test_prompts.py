"""Prompt 模板契约与只读注册表测试。

覆盖：
- capabilities/prompts 本地模板常量：未知 mode 抛 ValueError，必需占位符齐备，
  format 占位符严格遵守白名单；
- prompt registry 完备性守门：registry 各组条目与对应常量模块公开 str 常量一致，
  closed 组组装说明（含置信度三环节携带资产标注）按特征串对齐 services/generation
  实际组装行为的守门；
- GET /api/v1/prompts 与 GET /api/v1/prompts/registry 端点契约、mode 过滤与权限。
"""

import json
import string

import pytest

from tagplatform.capabilities.prompts import (
    ALLOWED_FIELDS,
    REQUIRED_PLACEHOLDERS,
    _evaluation as evaluation_prompts,
    assets as assets_prompts,
    get_prompt,
    mtg as mtg_prompts,
    open_review as open_review_prompts,
    registry as registry_mod,
    templates as templates_prompts,
)


def _public_str_constants(module) -> set[str]:
    """模块级公开 str 常量名集合（dunder/下划线开头排除）。"""
    return {
        name
        for name, value in vars(module).items()
        if not name.startswith("_") and isinstance(value, str)
    }


def test_get_prompt_unknown_mode_raises_value_error():
    """未知 mode 显式失败（ValueError），不静默回退。"""
    with pytest.raises(ValueError):
        get_prompt("nope")


@pytest.mark.parametrize("mode", ["closed"])
def test_template_constant_placeholders_and_syntax(mode):
    """模板含必需占位符，且 format 解析出的字段严格限于白名单。"""
    text = get_prompt(mode)
    assert text.strip() == text and text
    for placeholder in REQUIRED_PLACEHOLDERS[mode]:
        assert placeholder in text
    fields = [field for _, field, _, _ in string.Formatter().parse(text)]
    for field in fields:
        assert field is None or field in ALLOWED_FIELDS, field


def test_registry_covers_all_central_constants():
    """完备性守门：registry 各组条目名集合必须与对应常量模块公开 str 常量一致。"""
    expected = {
        "closed": _public_str_constants(templates_prompts),
        "mtg": _public_str_constants(mtg_prompts),
        "assets": _public_str_constants(assets_prompts),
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


def test_open_review_prompt_v15_converges_to_shared_verdict_template():
    """open-review-v15：评审提示词与 judge 收敛到共享 VERDICT_TEMPLATE（同一对象）。

    统一 header 起始串「## 标签质量评估」是 mock 分流标志，不得改名；
    「## 开放评测补充规则」节随 v15 退役（统一模板自带条目表节与输出规范）。
    """
    prompt = open_review_prompts.REVIEW_PROMPT
    assert open_review_prompts.REVIEW_PROMPT_VERSION == "open-review-v15"
    assert prompt is evaluation_prompts.VERDICT_TEMPLATE
    assert open_review_prompts.REVIEW_RETRY_HINT == evaluation_prompts.VERDICT_RETRY_HINT
    assert prompt.startswith("## 标签质量评估")
    assert "## 待评估条目" in prompt
    assert evaluation_prompts.VERDICT_OUTPUT_SPEC in prompt
    assert evaluation_prompts.UNIFIED_EVALUATION_CRITERIA in prompt
    assert "## 开放评测补充规则" not in prompt
    assert "只对「待评估标签」" not in prompt
    # v2 共享块进入评审提示词：只含三维分值字段（quote/scenes/confidence 退役，解析端容忍旧形状）
    assert "每条判决只含这些字段" in prompt
    assert "relevance 达到 3 或 4 分时" not in prompt
    for banned in ("pass", "该片其他标签", "独立保留", "总评"):
        assert banned not in prompt


def test_judge_template_converges_to_shared_verdict_template():
    """judge 模板退役为共享 VERDICT_TEMPLATE 的兼容壳：registry 完备性钉公开
    常量名集合，名字保留、内容即统一条目表请求模板（A/B 同串对照）。

    旧审核 header/候选行节随统一 builder 退役；mock 分流统一靠请求首消息
    startswith「## 标签质量评估」。"""
    template = mtg_prompts.JUDGE_TEMPLATE
    assert template is evaluation_prompts.VERDICT_TEMPLATE
    assert mtg_prompts.JUDGE_RETRY_HINT == evaluation_prompts.VERDICT_RETRY_HINT
    assert "value_scores" not in template
    assert '"id":"c000001"' in template
    assert '"tag":"候选标签原文"' not in template
    # 旧标志串退役：judge 请求头即统一 header，条目表节为 mock 解析锚
    assert "## 审核任务" not in template
    assert "## 候选标签" not in template
    assert "## 待评估条目" in template
    assert template.startswith("## 标签质量评估")


def test_render_verdict_request_embeds_entries_criteria_and_spec():
    """统一 builder：单条 user 消息 = header + 影片内容 + 条目表 JSON + criteria
    全文 + v2 输出规范全文；占位符用 replace 填充（共享块含字面 JSON 花括号），
    条目 JSON 以 ensure_ascii=False 原文内嵌、无残留占位符。"""
    from tagplatform.services.generation.open.mtg.prompts import render_verdict_request

    entries = [{"id": "c1", "name": "冷峻压抑", "desc": "通用释义",
                "level": "film", "target_type": "content",
                "dir_path": "内容类标签/情感氛围", "dir_description": "描述情感基调",
                "scene_ids": ["scene_001"]}]
    messages = render_verdict_request("影片材料正文", entries)
    assert len(messages) == 1
    assert messages[0]["role"] == "user"
    text = messages[0]["content"]
    assert text.startswith("## 标签质量评估")
    assert "## 影片内容\n影片材料正文" in text
    assert "## 待评估条目\n" + json.dumps(entries, ensure_ascii=False) in text
    assert evaluation_prompts.UNIFIED_EVALUATION_CRITERIA in text
    assert evaluation_prompts.VERDICT_OUTPUT_SPEC in text
    assert "{content}" not in text and "{entries}" not in text


def test_both_templates_embed_unified_criteria():
    """三维标准唯一权威源：两模板都内嵌同一份 UNIFIED_EVALUATION_CRITERIA 全文。"""
    criteria = evaluation_prompts.UNIFIED_EVALUATION_CRITERIA
    assert criteria in mtg_prompts.JUDGE_TEMPLATE
    assert criteria in open_review_prompts.REVIEW_PROMPT


def test_registry_endpoint_contract(client):
    resp = client.get("/api/v1/prompts/registry")
    assert resp.status_code == 200
    groups = resp.json()
    assert {g["module"] for g in groups} == {"closed", "mtg", "assets", "open_review"}
    for group in groups:
        assert group["title"]
        assert group["items"]
        for item in group["items"]:
            assert item["name"]
            assert item["text"].strip()


def test_prompts_endpoint_contract_filter_and_non_admin_read(client):
    """GET /api/v1/prompts：只读结构、mode 精确过滤，reviewer 登录可读。"""
    resp = client.get("/api/v1/prompts")
    assert resp.status_code == 200
    rows = resp.json()
    assert [r["mode"] for r in rows] == ["closed"]
    assert set(rows[0].keys()) == {
        "mode", "template_text", "allowed_fields", "required_placeholders",
    }
    assert rows[0]["template_text"] == get_prompt("closed")

    assert [r["mode"] for r in client.get("/api/v1/prompts", params={"mode": "closed"}).json()] == ["closed"]
    assert client.get("/api/v1/prompts", params={"mode": "hybrid"}).json() == []

    assert client.post("/api/v1/users", json={
        "username": "bob", "password": "pw-bob-1", "role": "reviewer",
    }).status_code == 200
    client.post("/api/v1/auth/logout")
    client.post("/api/v1/auth/login", json={"username": "bob", "password": "pw-bob-1"})
    reviewer_resp = client.get("/api/v1/prompts")
    assert reviewer_resp.status_code == 200
    assert [r["mode"] for r in reviewer_resp.json()] == ["closed"]


def test_registry_closed_assembly_notes(client):
    """组装说明常量（置信度配套展示）：closed 组 5 条说明逐一按特征串
    钉死——说明文案与 services/generation 的实际组装行为对齐的守门。"""
    groups = {g["module"]: g for g in client.get("/api/v1/prompts/registry").json()}
    items = {i["name"]: i["text"] for i in groups["closed"]["items"]}
    assert "原始资产插入位置" in items["CLOSED_ASSEMBLY_NOTE"]
    assert "{content}" in items["CLOSED_ASSEMBLY_NOTE"]              # 插入位置标记
    assert "关键帧" in items["CLOSED_ASSEMBLY_NOTE"]
    # 置信度三环节携带资产总标注：Ccons/Cver 带资产 + 帧、Cmod 纯本地
    assert "携带资产" in items["CLOSED_CONFIDENCE_ASSETS_NOTE"]
    assert "{content}" in items["CLOSED_CONFIDENCE_ASSETS_NOTE"]     # 插入位置标记
    assert "关键帧" in items["CLOSED_CONFIDENCE_ASSETS_NOTE"]
    assert "spec.prompt_text" in items["CLOSED_CONFIDENCE_ASSETS_NOTE"]
    assert "_render_content_text" in items["CLOSED_CONFIDENCE_ASSETS_NOTE"]
    assert "不调用 LLM" in items["CLOSED_CONFIDENCE_ASSETS_NOTE"]
    assert "spec.prompt_text" in items["CLOSED_CONFIDENCE_CCONS_NOTE"]
    assert "重复调用 2 次" in items["CLOSED_CONFIDENCE_CCONS_NOTE"]
    assert "CLOSED_VERIFICATION_PROMPT" in items["CLOSED_CONFIDENCE_CVER_NOTE"]
    assert "_render_content_text" in items["CLOSED_CONFIDENCE_CVER_NOTE"]
    assert "不复用生成契约正文" in items["CLOSED_CONFIDENCE_CVER_NOTE"]
    assert "标签描述与别名" in items["CLOSED_CONFIDENCE_CVER_NOTE"]
    assert "关键帧" in items["CLOSED_CONFIDENCE_CVER_NOTE"]
    assert "不调用 LLM" in items["CLOSED_CONFIDENCE_CMOD_NOTE"]
    assert "0.5 占位" in items["CLOSED_CONFIDENCE_CMOD_NOTE"]
