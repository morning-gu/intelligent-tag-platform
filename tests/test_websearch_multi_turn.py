"""联网搜索多轮调用（function calling 智能体）的 prompt 组装、mock 分支与
producer 主流程测试。

多轮调用契约：

- build_websearch_agent_messages：单条 user 消息，首行 `## 联网搜索智能体`；
  含目录标签清单（TAG_LINE_TEMPLATE 行格式）与工具规则，**不含检索
  资料节**（资料由模型自主调工具逐轮带回）；
- MockLLM 多轮调用分支：无 role=tool 消息 → 返回 tool_calls（bocha_search，
  query=《片名》+目录名+获奖名单，raw 信封 finish_reason="tool_calls"）；
  有 role=tool 消息 → 按首条 user 的标签清单行确定性交稿（第一个标签必
  产出、理由引 [1]，泛化值写「第N届模拟{标签名}奖」）；
- WebSearchProducer 多轮调用主流程：agent 循环（assistant tool_calls 回填 →
  本地执行工具 → role=tool 回填，编号目录内全局递增跨轮续号）→ 交稿
  `parse_websearch_summary` → 解析失败带纠正提示重试一次 → 轮次达
  MAX_TOOL_ROUNDS 强制交稿；审计记 tool_rounds/queries/hits。

零网络红线：mock 模型 + 注入桩 transport，真实 httpx 不出网。
"""

import json
import re

import pytest
from conftest import MOCK_EMBEDDER, MOCK_LLM

from tagplatform.capabilities.llm.client import LLMResponse
from tagplatform.services.generation import GenerationPolicy, GenerationSpec
from tagplatform.services.generation.closed.parse import LLMParseError
from tagplatform.services.generation.websearch.parse import CAUSE_CITATION
from tagplatform.services.generation.websearch.prompts import (
    BOCHA_SEARCH_TOOL_SCHEMA,
    BAIDU_SEARCH_TOOL_SCHEMA,
    DOUBAN_AWARDS_TOOL_SCHEMA,
    MAX_TOOL_ROUNDS,
    WIKIPEDIA_SEARCH_TOOL_SCHEMA,
    WEBSEARCH_PARSE_RETRY_HINT,
    WEBSEARCH_FORCE_FINALIZE_HINT,
    WEBSEARCH_AGENT_MARKER,
    WEBSEARCH_NO_TOOLS_RETRY_HINT,
    build_websearch_agent_messages,
)
from tagplatform.services.generation.websearch.producer import (
    WebSearchProducer,
    prompt_version_for,
)
from tagplatform.services.generation.websearch.strategy import (
    effective_search_tools,
)
from tagplatform.services.generation.websearch.targets import (
    resolve_targets,
)
from tagplatform.services.tags.library import TagDef, try_load_library
from tagplatform.settings import Settings
from tests.test_websearch_fixed import (
    _AWARD_DESC,
    _SOURCE_DESC,
    _page,
    _seed_library,
)

# ---- prompt 组装 ----


def _agent_tags() -> tuple[TagDef, ...]:
    return (
        TagDef(tag_id="g1", dir_id="dir_award", tag_name="金鸡奖",
               tag_type="val_generalized",
               description="影片获得的金鸡奖各奖项全称"),
        TagDef(tag_id="s1", dir_id="dir_source", tag_name="小说改编",
               tag_type="val_fixed", description="改编自既有小说"),
    )


def test_agent_messages_shape():
    """初始消息：单条 user；首行是多轮调用标志节；标签清单按 TAG_LINE_TEMPLATE 行格式；含
    工具规则与轮次上限；**没有检索资料节**（资料由工具轮带回）。"""
    messages = build_websearch_agent_messages(
        "示例电影", dir_name="获奖情况/荣誉", description=_AWARD_DESC,
        tags=_agent_tags())
    assert len(messages) == 1 and messages[0]["role"] == "user"
    text = messages[0]["content"]
    assert text.splitlines()[0] == WEBSEARCH_AGENT_MARKER
    assert "## 目标目录\n获奖情况/荣誉" in text
    assert "- 标签：g1｜金鸡奖｜val_generalized｜影片获得的金鸡奖各奖项全称" in text
    assert "## 工具使用规则" in text
    assert str(MAX_TOOL_ROUNDS) in text
    assert "摘要被截断" in text and "定向再查" in text  # 枚举页截断指引（2026-12-23）
    assert "## 联网检索资料" not in text


def test_tool_schemas_align_with_execution_contract():
    """两个工具 schema：function 形态、query 必填、max_results 1-10。"""
    for schema in (BOCHA_SEARCH_TOOL_SCHEMA, BAIDU_SEARCH_TOOL_SCHEMA):
        fn = schema["function"]
        assert schema["type"] == "function"
        assert fn["parameters"]["required"] == ["query"]
        assert fn["parameters"]["properties"]["query"]["type"] == "string"
        assert fn["parameters"]["properties"]["max_results"]["maximum"] == 10
    assert BOCHA_SEARCH_TOOL_SCHEMA["function"]["name"] == "bocha_search"
    assert BAIDU_SEARCH_TOOL_SCHEMA["function"]["name"] == "baidu_search"


def test_douban_awards_schema_shape():
    """豆瓣获奖页工具 schema：function 形态、award 必填（无 max_results）。"""
    fn = DOUBAN_AWARDS_TOOL_SCHEMA["function"]
    assert DOUBAN_AWARDS_TOOL_SCHEMA["type"] == "function"
    assert fn["name"] == "douban_awards"
    assert fn["parameters"]["required"] == ["award"]
    assert fn["parameters"]["properties"]["award"]["type"] == "string"
    assert "max_results" not in fn["parameters"]["properties"]
    # 工具规则引导模型优先用豆瓣腿（2026-12-24）
    messages = build_websearch_agent_messages(
        "示例电影", dir_name="获奖情况/荣誉", description="", tags=_agent_tags())
    assert "douban_awards" in messages[0]["content"]


# ---- mock 分支 ----


def test_mock_first_round_returns_tool_calls():
    """多轮调用首轮（无 role=tool 消息）：返回 bocha_search 调用，raw 信封
    finish_reason="tool_calls"、message 带 tool_calls、content 空串。"""
    messages = build_websearch_agent_messages(
        "示例电影", dir_name="获奖情况/荣誉", description="", tags=_agent_tags())
    resp = MOCK_LLM.complete(messages, "run-x")
    assert resp.content == ""
    assert resp.tool_calls == [{
        "id": "mock-tool-1",
        "type": "function",
        "function": {
            "name": "bocha_search",
            "arguments": json.dumps(
                {"query": "《示例电影》获奖情况/荣誉获奖名单"},
                ensure_ascii=False),
        },
    }]
    envelope = resp.raw["choices"][0]
    assert envelope["finish_reason"] == "tool_calls"
    assert envelope["message"]["tool_calls"] == resp.tool_calls


def test_mock_finalize_after_tool_round():
    """多轮调用检索轮（有 role=tool 消息）：按标签清单行交稿——第一个标签必
    产出且理由引 [1]；无资料行（工具回执无命中）时空产出。"""
    messages = build_websearch_agent_messages(
        "示例电影", dir_name="获奖情况/荣誉", description="", tags=_agent_tags())
    messages.append({"role": "assistant", "content": "", "tool_calls": [
        {"id": "mock-tool-1", "type": "function", "function": {
            "name": "bocha_search", "arguments": "{}"}}]})
    messages.append({"role": "tool", "tool_call_id": "mock-tool-1",
                     "content": "- [1] 获奖名单｜第58届金鸡奖最佳影片（https://e.test/a）"})
    resp = MOCK_LLM.complete(messages, "run-x")
    assert resp.tool_calls is None
    out = json.loads(resp.content)
    assert out["tags"][0] == {"tag_id": "g1", "tag_name": out["tags"][0]["tag_name"],
                              "reason": "模拟依据[1]"}
    assert all(t["reason"] == "模拟依据[1]" for t in out["tags"])
    # 无命中回执 → 空产出
    messages[-1]["content"] = "（本次检索无新命中）"
    assert json.loads(MOCK_LLM.complete(messages, "run-x").content) == {"tags": []}


# ---- producer 主流程（零网络：桩 transport + mock） ----


def _seed_agent_library() -> None:
    """多轮调用测试库：dir_award 两个泛化值标签 + dir_source 固定值标签。"""
    _seed_library(extra_tags=[
        {"tag_id": "tag_horse", "dir_id": "dir_award", "tag_name": "金马奖",
         "tag_type": "val_generalized",
         "description": "影片获得的金马奖各奖项全称（含届次、奖项名）",
         "status": "active"},
        {"tag_id": "tag_globe", "dir_id": "dir_award", "tag_name": "金球奖",
         "tag_type": "val_generalized",
         "description": "影片获得的金球奖各奖项全称（含届次、奖项名）",
         "status": "active"},
    ])


def _spec(content, policy=None):
    return GenerationSpec(
        task_id="t-ws-multi-turn", asset_id=content.asset.asset_id,
        content=content,
        policy=policy or GenerationPolicy(websearch_strategy="multi_turn"),
        prompt_text="", run_id="ws-multi-turn", library=try_load_library())


class _AgentLLM:
    """直调 MockLLM 的多轮调用智能体替身（zero_network=False 触发检索路径），
    记录每次收到的完整消息序列（断言回填形状）。"""

    model = "mock-1"
    zero_network = False

    def __init__(self):
        self.turns: list[list[dict]] = []

    def complete(self, messages, run_id, json_mode=True):
        self.turns.append([dict(m) for m in messages])
        return MOCK_LLM.complete(messages, run_id)


def _routing_transport(pages=(), references=(), calls=None):
    """博查/百度双协议桩：按 URL 路由（api.bocha.cn → webPages 形状；
    qianfan.baidubce.com → references 形状）。"""

    def transport(url, headers, body):
        calls.append({"url": url, "body": json.loads(body)})
        if "bocha.cn" in url:
            return 200, json.dumps({"code": 200, "data": {
                "webPages": {"value": list(pages)}}})
        return 200, json.dumps({"references": list(references)})

    return transport


def _produce_agent(content, transport, llm, policy=None, *, audit=None,
                settings=None):
    producer = WebSearchProducer(
        search_transport=transport,
        settings=settings or Settings(
            bocha_search_api_key="bocha-key", bocha_search_mode="web",
            baidu_search_api_key="baidu-key", _env_file=None))
    return producer.produce(_spec(content, policy=policy), llm,
                            MOCK_EMBEDDER, audit_out=audit)


def test_multi_turn_version_and_audit_meta(content_fixture):
    assert prompt_version_for(GenerationPolicy()) == "websearch-multi-turn"
    _seed_agent_library()
    calls: list[dict] = []
    pages = [_page("示例电影", "《示例电影》获第58届金马奖最佳影片。")]
    audit, llm = {}, _AgentLLM()
    out = _produce_agent(content_fixture, _routing_transport(pages, calls=calls),
                      llm, audit=audit)
    assert audit["strategy"] == "multi_turn"
    assert audit["tools"] == ["bocha", "douban"]
    assert audit["prompt_version"] == "websearch-multi-turn"
    assert out


def test_multi_turn_tool_loop_executes_and_backfills(content_fixture):
    """主流程：首轮 mock 发 bocha_search → producer 执行工具（桩命中）→
    role=tool 回填资料行 → 检索轮交稿。审计记 tool_rounds/queries/hits。"""
    _seed_agent_library()
    calls: list[dict] = []
    pages = [_page("示例电影", "《示例电影》获第58届金马奖最佳影片。")]
    audit, llm = {}, _AgentLLM()
    out = _produce_agent(content_fixture, _routing_transport(pages, calls=calls),
                      llm, audit=audit)

    # 每目录一次 bocha 检索（mock 首轮调用）
    bocha_calls = [c for c in calls if "bocha.cn" in c["url"]]
    assert len(bocha_calls) == 2  # dir_award + dir_source 各一轮
    assert all(c["body"]["query"] for c in bocha_calls)
    # 工具请求体：query 来自模型、max_results 显式补 6（博查体键名 count）、
    # 不带 mode（恒 web）
    first = bocha_calls[0]["body"]
    assert first["query"] == "《示例电影》获奖情况/荣誉获奖名单"
    assert first["count"] == 6

    # 消息序列：初始 user → assistant(tool_calls) → role=tool → 交稿
    award_turns = [t for t in llm.turns
                   if "获奖情况/荣誉" in t[0]["content"]]
    assert len(award_turns) == 2
    assert award_turns[0][0]["role"] == "user"
    second = award_turns[1]
    assert second[1]["role"] == "assistant" and second[1]["tool_calls"]
    assert second[2]["role"] == "tool" and second[2]["tool_call_id"]
    assert "- [1] " in second[2]["content"]

    # 审计：tool_rounds 记工具名/查询词/命中数；queries 从轮次聚合
    award = audit["directories"][0]
    assert award["tool_rounds"][0]["tool"] == "bocha_search"
    assert award["tool_rounds"][0]["query"] == "《示例电影》获奖情况/荣誉获奖名单"
    assert award["tool_rounds"][0]["hit_count"] == 1
    assert award["tool_round_count"] == 1
    assert award["queries"] == ["《示例电影》获奖情况/荣誉获奖名单"]
    assert audit["queries"] == [q for d in audit["directories"]
                                for q in d["queries"]]

    # 产出：全部 origin="catalog"（固定值+泛化值同一次归纳产出）
    assert out
    assert all(t.origin == "catalog" for t in out)
    assert all(t.tag_type in ("val_fixed", "val_generalized") for t in out)


def test_multi_turn_baidu_tool_executable(content_fixture):
    """供应商二选一：policy.search_tools=["baidu"] 时模型调
    baidu_search 走百度腿（references 形状归一）。"""
    _seed_agent_library()

    class _BaiduFirstLLM(_AgentLLM):
        def complete(self, messages, run_id, json_mode=True):
            if not any(m.get("role") == "tool" for m in messages):
                resp = LLMResponse(content="", usage={},
                                   raw={}, ok=True, tool_calls=[{
                                       "id": "t-baidu", "type": "function",
                                       "function": {"name": "baidu_search",
                                                    "arguments": json.dumps(
                                                        {"query": "《示例电影》金球奖获奖名单"},
                                                        ensure_ascii=False)}}])
                self.turns.append([dict(m) for m in messages])
                return resp
            return super().complete(messages, run_id)

    calls: list[dict] = []
    references = [{"title": "金球奖记录", "url": "https://b.test/x",
                   "content": "第80届金球奖最佳剧情片"}]
    audit, llm = {}, _BaiduFirstLLM()
    out = _produce_agent(content_fixture,
                      _routing_transport(references=references, calls=calls),
                      llm, policy=GenerationPolicy(dir_ids=["dir_award"],
                                                   search_tools=["baidu"]),
                      audit=audit)
    baidu_calls = [c for c in calls if "baidubce.com" in c["url"]]
    assert len(baidu_calls) == 1
    assert baidu_calls[0]["body"]["messages"][0]["content"] == "《示例电影》金球奖获奖名单"
    assert baidu_calls[0]["body"]["resource_type_filter"][0]["top_k"] == 6
    award = audit["directories"][0]
    assert award["tool_rounds"][0]["tool"] == "baidu_search"
    assert award["hits"][0]["url"] == "https://b.test/x"
    assert out


def test_multi_turn_multi_provider_tool_loop(content_fixture):
    """多选口径端到端：policy.search_tools 列表逐家下发，模型可调
    列表里任意一家的工具（本用例调 wikipedia_search 走维基腿）；
    未勾 douban → 工具表无 douban_awards；audit 留痕 tools 列表。"""
    _seed_agent_library()

    class _WikiFirstLLM(_AgentLLM):
        def complete(self, messages, run_id, json_mode=True):
            if not any(m.get("role") == "tool" for m in messages):
                resp = LLMResponse(content="", usage={},
                                   raw={}, ok=True, tool_calls=[{
                                       "id": "t-wiki", "type": "function",
                                       "function": {"name": "wikipedia_search",
                                                    "arguments": json.dumps(
                                                        {"query": "《示例电影》改编来源"},
                                                        ensure_ascii=False)}}])
                self.turns.append([dict(m) for m in messages])
                return resp
            return super().complete(messages, run_id)

    def wiki_transport(url, headers, body):
        calls.append({"url": url, "body": dict(
            p.split("=", 1) for p in body.decode("utf-8").split("&")
            if "=" in p)})
        page = {"index": 1, "title": "示例电影", "snippet": "改编自同名小说。",
                "fullurl": "https://zh.wikipedia.org/wiki/示例电影",
                "timestamp": "2026-12-01T00:00:00Z", "wordcount": 100,
                "pageid": 42}
        return 200, json.dumps({"query": {"pages": [page]}})

    calls: list[dict] = []
    audit, llm = {}, _WikiFirstLLM()
    out = _produce_agent(
        content_fixture, wiki_transport, llm,
        policy=GenerationPolicy(dir_ids=["dir_award"],
                                search_tools=["bocha", "wikipedia"]),
        audit=audit)
    # 维基腿命中（form-encoded 参数透传：gsrsearch 为 percent-encode 值）
    assert len(calls) == 1
    import urllib.parse as _up
    assert _up.unquote_plus(calls[0]["body"]["gsrsearch"]) == "《示例电影》改编来源"
    # 未勾 douban → 工具表无 douban_awards（审计轮次只记 wikipedia_search）
    award = audit["directories"][0]
    assert award["tool_rounds"][0]["tool"] == "wikipedia_search"
    assert award["tool_rounds"][0]["hit_count"] == 1
    # audit 留痕：tools 列表（勾选口径）
    assert audit["tools"] == ["bocha", "wikipedia"]
    assert audit["strategy"] == "multi_turn"
    assert out


def test_multi_turn_force_finalize_at_round_cap(content_fixture):
    """轮次上限：连续工具调用到 MAX_TOOL_ROUNDS 轮后强制交稿。"""
    _seed_agent_library()

    class _AlwaysToolLLM(_AgentLLM):
        def complete(self, messages, run_id, json_mode=True):
            self.turns.append([dict(m) for m in messages])
            if "不要再调用任何工具" not in str(messages[-1].get("content")):
                return LLMResponse(content="", usage={}, raw={}, ok=True,
                                   tool_calls=[{
                                       "id": f"t-{len(self.turns)}",
                                       "type": "function",
                                       "function": {
                                           "name": "bocha_search",
                                           "arguments": json.dumps(
                                               {"query": "再搜一轮"},
                                               ensure_ascii=False)}}])
            return MOCK_LLM.complete(messages, run_id)

    calls: list[dict] = []
    pages = [_page("示例电影", "《示例电影》获第58届金马奖最佳影片。")]
    audit, llm = {}, _AlwaysToolLLM()
    out = _produce_agent(content_fixture,
                      _routing_transport(pages, calls=calls), llm,
                      policy=GenerationPolicy(dir_ids=["dir_award"]),
                      audit=audit)
    award = audit["directories"][0]
    assert award["tool_round_count"] == MAX_TOOL_ROUNDS
    assert award["forced_finalize"] is True
    # 强制交稿提示以独立 user 消息追加（消息尾）
    assert llm.turns[-1][-1]["content"] == WEBSEARCH_FORCE_FINALIZE_HINT
    assert llm.turns[-1][-1]["role"] == "user"
    assert out  # 桩有命中 → mock 交稿产出


def test_multi_turn_parse_retry_with_hint(content_fixture):
    """交稿解析失败 → 带纠正提示（独立 user 消息）重试一次。"""
    _seed_agent_library()

    class _BadFinalLLM(_AgentLLM):
        def __init__(self):
            super().__init__()
            self.final_count = 0

        def complete(self, messages, run_id, json_mode=True):
            has_tool = any(m.get("role") == "tool" for m in messages)
            if has_tool and "上一次输出无法解析" not in \
                    str(messages[-1].get("content")):
                self.final_count += 1
                if self.final_count == 1:
                    # 首次交稿：坏输出（触发重试）
                    self.turns.append([dict(m) for m in messages])
                    return LLMResponse(content="抱歉，我不会输出 JSON",
                                       usage={}, raw={}, ok=True)
            return super().complete(messages, run_id)

    calls: list[dict] = []
    pages = [_page("示例电影", "《示例电影》获第58届金马奖最佳影片。")]
    audit, llm = {}, _BadFinalLLM()
    out = _produce_agent(content_fixture,
                      _routing_transport(pages, calls=calls), llm,
                      policy=GenerationPolicy(dir_ids=["dir_award"]),
                      audit=audit)
    award = audit["directories"][0]
    assert award["parse_retried"] is True
    # 重试消息尾 = 纠正提示
    retry_turn = llm.turns[-1]
    assert retry_turn[-1]["role"] == "user"
    assert retry_turn[-1]["content"] == WEBSEARCH_PARSE_RETRY_HINT
    assert out  # 重试走 mock 交稿 → 有产出


def test_multi_turn_citation_retry_recovers_dropped_row(content_fixture):
    """引用补救：交稿格式合法但有「未引用有效资料」被过滤的行 → 追加
    针对性提示重交一次，补写 [n] 的新行并入产出（首轮 kept 沿用去重
    状态），审计记 citation_retried/citation_retry_recovered。"""
    _seed_agent_library()

    class _NoCiteFinalLLM(_AgentLLM):
        def __init__(self):
            super().__init__()
            self.final_count = 0

        def complete(self, messages, run_id):
            has_tool = any(m.get("role") == "tool" for m in messages)
            if has_tool:
                self.final_count += 1
                self.turns.append([dict(m) for m in messages])
                if self.final_count == 1:
                    # 首次交稿：tag_novel 理由无 [n]（触发引用补救）
                    return LLMResponse(content=json.dumps({"tags": [
                        {"tag_id": "tag_novel", "tag_name": "小说改编",
                         "reason": "资料说改编自小说"}]},
                        ensure_ascii=False), usage={}, raw={}, ok=True)
                if "reason 未引用有效资料编号" in str(
                        messages[-1].get("content")):
                    # 引用补救轮：补写 [1] 的同款行
                    return LLMResponse(content=json.dumps({"tags": [
                        {"tag_id": "tag_novel", "tag_name": "小说改编",
                         "reason": "资料说改编自小说 [1]"}]},
                        ensure_ascii=False), usage={}, raw={}, ok=True)
            return super().complete(messages, run_id)

    calls: list[dict] = []
    pages = [_page("示例电影", "改编自同名小说。")]
    audit, llm = {}, _NoCiteFinalLLM()
    out = _produce_agent(content_fixture,
                      _routing_transport(pages, calls=calls), llm,
                      policy=GenerationPolicy(dir_ids=["dir_source"]),
                      audit=audit)
    source = audit["directories"][0]
    assert source["citation_retried"] is True
    assert source["citation_retry_recovered"] == 1
    # 补救提示出现在消息尾（前面回填首次交稿原文）
    retry_turn = llm.turns[-1]
    assert retry_turn[-1]["role"] == "user"
    assert "reason 未引用有效资料编号" in retry_turn[-1]["content"]
    # 产出里有补写引用后的 tag_novel（首轮被滤、补救轮产出）
    assert any(t.tag_id == "tag_novel" for t in out)
    # dropped 审计：首轮引用被滤 + 补救轮无被滤（去重/引用都过）
    causes = [d["cause"] for d in source["dropped"]]
    assert causes.count("未引用有效资料") == 1


def test_multi_turn_citation_retry_not_triggered_without_citation_drops(
        content_fixture):
    """交稿全部行通过校验（无 CAUSE_CITATION）→ 不触发引用补救。"""
    _seed_agent_library()

    class _CountingLLM(_AgentLLM):
        def __init__(self):
            super().__init__()
            self.final_count = 0

        def complete(self, messages, run_id):
            if any(m.get("role") == "tool" for m in messages):
                self.final_count += 1
            return super().complete(messages, run_id)

    calls: list[dict] = []
    pages = [_page("示例电影", "《示例电影》获第58届金马奖最佳影片。")]
    audit, llm = {}, _CountingLLM()
    _produce_agent(content_fixture,
                _routing_transport(pages, calls=calls), llm,
                policy=GenerationPolicy(dir_ids=["dir_award"]),
                audit=audit)
    assert "citation_retried" not in audit["directories"][0]
    assert llm.final_count == 1  # 只有首次交稿，无补救调用


def test_multi_turn_parse_failure_skips_directory(content_fixture):
    """两次交稿都解析失败 → LLMParseError 由 per_dir 兜底降级为该目录零
    产出（dir_error 留痕），不牵连其他目录。"""
    _seed_agent_library()

    class _AlwaysBadFinalLLM(_AgentLLM):
        def complete(self, messages, run_id, json_mode=True):
            first = str(messages[0].get("content") or "")
            if "\n获奖情况/荣誉\n" in first and \
                    any(m.get("role") == "tool" for m in messages):
                return LLMResponse(content="依然不是 JSON", usage={},
                                   raw={}, ok=True)
            return super().complete(messages, run_id)

    calls: list[dict] = []
    pages = [_page("示例电影", "《示例电影》获第58届金马奖最佳影片。")]
    audit, llm = {}, _AlwaysBadFinalLLM()
    out = _produce_agent(content_fixture,
                      _routing_transport(pages, calls=calls), llm,
                      audit=audit)
    assert audit["directories"][0]["dir_error"].startswith(
        "联网搜索多轮调用交稿重试后仍解析失败")
    assert audit["directories"][1]["dir_error"] == ""
    assert out and all(t.dir_id == "dir_source" for t in out)


def test_multi_turn_zero_network_skips_before_any_llm_call(content_fixture):
    """零网络客户端：目录在循环之前就跳过（不调模型、不发检索）。"""
    _seed_agent_library()

    class _ZeroNetLLM:
        model = "mock-1"
        zero_network = True
        turns: list = []

        def complete(self, messages, run_id, json_mode=True):
            _ZeroNetLLM.turns.append(messages)
            return MOCK_LLM.complete(messages, run_id)

    calls: list[dict] = []
    audit, llm = {}, _ZeroNetLLM()
    out = _produce_agent(content_fixture, _routing_transport(calls=calls), llm,
                      audit=audit)
    assert out == [] and calls == [] and llm.turns == []
    assert all(d["skipped_reason"] == "零网络客户端跳过检索"
               for d in audit["directories"])


def test_multi_turn_no_tools_configured_skips(content_fixture):
    """选中供应商 key 缺失 → 无可用工具，目录跳过（skipped_reason 带
    供应商口径留痕；不静默回退另一家——即使另一家 key 在也不注册）。
    豆瓣腿随开关关闭（该测试只验证搜索供应商口径）。"""
    _seed_agent_library()
    calls: list[dict] = []
    audit: dict = {}
    out = _produce_agent(content_fixture, _routing_transport(calls=calls),
                      _AgentLLM(), audit=audit,
                      settings=Settings(bocha_search_api_key="",
                                        baidu_search_api_key="",
                                        bocha_search_mode="web",
                                        douban_awards_enabled=False,
                                        _env_file=None))
    assert out == [] and calls == []
    assert all("搜索工具未配置" in d["skipped_reason"]
               for d in audit["directories"])

    # 选中 baidu 但 baidu key 缺失（bocha key 在）→ 同样跳过，不回退 bocha
    calls, audit, llm = [], {}, _AgentLLM()
    out = _produce_agent(content_fixture, _routing_transport(calls=calls), llm,
                      policy=GenerationPolicy(dir_ids=["dir_award"],
                                              search_tools=["baidu"]),
                      audit=audit,
                      settings=Settings(bocha_search_api_key="bocha-key",
                                        baidu_search_api_key="",
                                        bocha_search_mode="web",
                                        douban_awards_enabled=False,
                                        _env_file=None))
    assert out == [] and calls == []
    assert all("搜索工具未配置" in d["skipped_reason"]
               for d in audit["directories"])
    assert "baidu" in audit["directories"][0]["skipped_reason"]


def test_multi_turn_dir_without_tags_skipped(content_fixture):
    """目录无标签：直接跳过（不调模型、不发检索）。"""
    _seed_library(award=True, source=False)  # dir_award online 且无标签
    calls: list[dict] = []
    audit, llm = {}, _AgentLLM()
    out = _produce_agent(content_fixture, _routing_transport(calls=calls), llm,
                      audit=audit)
    assert out == [] and calls == [] and llm.turns == []
    assert audit["directories"][0]["skipped_reason"] == "目录下没有标签"


def test_multi_turn_each_tag_evidence_is_only_its_cited_hits(content_fixture):
    _seed_agent_library()
    pages = [_page("示例电影", "获奖资料", "https://example.test/a"),
             _page("示例电影", "来源资料", "https://example.test/b")]
    out = _produce_agent(content_fixture, _routing_transport(pages, calls=[]),
                      _AgentLLM(), audit={})
    assert out
    for tag in out:
        urls = [e.url for e in tag.evidence]
        cited = {int(n) for n in re.findall(r"\[(\d+)\]", tag.generation_reason)}
        assert urls == [pages[i - 1]["url"] for i in sorted(cited)]


def test_multi_turn_dropped_tags_recorded_in_audit(content_fixture):
    _seed_agent_library()

    class _UncitedFinalizeLLM(_AgentLLM):
        def complete(self, messages, run_id, json_mode=True):
            if any(m.get("role") == "tool" for m in messages):
                content = json.dumps({"tags": [{
                    "tag_id": "tag_horse", "tag_name": "第58届金马奖最佳影片",
                    "reason": "资料在手但忘了写引用"}]}, ensure_ascii=False)
                return LLMResponse(content=content, usage={}, raw={}, ok=True)
            return super().complete(messages, run_id)

    audit: dict = {}
    pages = [_page("示例电影", "《示例电影》获奖记录。")]
    out = _produce_agent(content_fixture, _routing_transport(pages, calls=[]),
                      _UncitedFinalizeLLM(), audit=audit)
    assert out == []
    award = audit["directories"][0]
    assert [(d["tag_id"], d["cause"]) for d in award["dropped"]] == [
        ("tag_horse", CAUSE_CITATION)] * 2  # 首次交稿与引用补救各一条
    assert award["citation_retried"] is True


def test_multi_turn_policy_dir_ids_limits_targets(content_fixture):
    _seed_agent_library()
    audit = {}
    pages = [_page("示例电影", "《示例电影》翻拍自既有剧本。")]
    out = _produce_agent(content_fixture, _routing_transport(pages, calls=[]),
                      _AgentLLM(), GenerationPolicy(dir_ids=["dir_content"]),
                      audit=audit)
    assert [d["dir_id"] for d in audit["directories"]] == ["dir_source"]
    assert audit["target_dir_count"] == 1
    assert out and all(t.dir_id == "dir_source" for t in out)


def test_multi_turn_cross_round_hit_numbering(content_fixture):
    """跨轮续号：第二轮新命中的资料行编号接续第一轮（全局递增）。"""
    _seed_agent_library()

    class _TwoRoundLLM(_AgentLLM):
        def complete(self, messages, run_id, json_mode=True):
            self.turns.append([dict(m) for m in messages])
            tool_count = sum(1 for m in messages if m.get("role") == "tool")
            if tool_count == 1 and len(messages) < 5:
                # 第一轮回执后：再发一次工具调用（不同查询词）
                return LLMResponse(content="", usage={}, raw={}, ok=True,
                                   tool_calls=[{
                                       "id": "t-2", "type": "function",
                                       "function": {
                                           "name": "bocha_search",
                                           "arguments": json.dumps(
                                               {"query": "第二轮检索词"},
                                               ensure_ascii=False)}}])
            return super().complete(messages, run_id)

    def routing(url, headers, body):
        query = json.loads(body)["query"]
        if "第二轮" in query:
            page = _page("示例电影", "第二份资料", url="https://e.test/b")
        else:
            page = _page("示例电影", "第一份资料", url="https://e.test/a")
        return 200, json.dumps({"code": 200, "data": {"webPages": {
            "value": [page]}}})

    audit, llm = {}, _TwoRoundLLM()
    out = _produce_agent(content_fixture, routing, llm,
                      policy=GenerationPolicy(dir_ids=["dir_award"]),
                      audit=audit)
    # 第二轮回填的 role=tool 消息：新命中编号 [2]（接续第一轮的 [1]）
    finalize_turn = llm.turns[-1]
    tool_messages = [m for m in finalize_turn if m.get("role") == "tool"]
    assert "- [1] " in tool_messages[0]["content"]
    assert "- [2] " in tool_messages[1]["content"]
    award = audit["directories"][0]
    assert [h["url"] for h in award["hits"]] == [
        "https://e.test/a", "https://e.test/b"]
    assert out


def test_multi_turn_dedup_across_rounds(content_fixture):
    """同 url 命中跨轮去重：第二轮（同工具、不同查询词）重复命中不重复
    进资料池（多轮调用只注册单供应商工具，跨轮去重以同工具为前提）。"""
    _seed_agent_library()

    class _RepeatQueryLLM(_AgentLLM):
        def complete(self, messages, run_id, json_mode=True):
            self.turns.append([dict(m) for m in messages])
            if not any(m.get("role") == "tool" for m in messages):
                return LLMResponse(content="", usage={}, raw={}, ok=True,
                                   tool_calls=[{
                                       "id": "t-1", "type": "function",
                                       "function": {
                                           "name": "bocha_search",
                                           "arguments": json.dumps(
                                               {"query": "第一次"},
                                               ensure_ascii=False)}}])
            if sum(1 for m in messages if m.get("role") == "tool") == 1:
                return LLMResponse(content="", usage={}, raw={}, ok=True,
                                   tool_calls=[{
                                       "id": "t-2", "type": "function",
                                       "function": {
                                           "name": "bocha_search",
                                           "arguments": json.dumps(
                                               {"query": "第二次"},
                                               ensure_ascii=False)}}])
            return super().complete(messages, run_id)

    def routing(url, headers, body):
        # 两轮都返回同一条资料（同 url 同标题）
        return 200, json.dumps({"code": 200, "data": {"webPages": {
            "value": [_page("示例电影", "唯一资料",
                            url="https://e.test/only")]}}})

    audit, llm = {}, _RepeatQueryLLM()
    out = _produce_agent(content_fixture, routing, llm,
                      policy=GenerationPolicy(dir_ids=["dir_award"]),
                      audit=audit)
    award = audit["directories"][0]
    assert [h["url"] for h in award["hits"]] == ["https://e.test/only"]
    assert award["tool_round_count"] == 2  # 两次调用都留审计
    assert award["tool_rounds"][1]["new_hit_count"] == 0
    assert out


def test_multi_turn_tool_error_feedback_not_fatal(content_fixture):
    """工具执行失败（如 query 为空）：错误回执进 role=tool，模型可继续/
    交稿——目录不因单次工具失败而失败。"""
    _seed_agent_library()

    class _BadArgsLLM(_AgentLLM):
        def complete(self, messages, run_id, json_mode=True):
            self.turns.append([dict(m) for m in messages])
            if not any(m.get("role") == "tool" for m in messages):
                return LLMResponse(content="", usage={}, raw={}, ok=True,
                                   tool_calls=[{
                                       "id": "t-bad", "type": "function",
                                       "function": {
                                           "name": "bocha_search",
                                           "arguments": json.dumps(
                                               {"query": " "},
                                               ensure_ascii=False)}}])
            return super().complete(messages, run_id)

    calls: list[dict] = []
    pages = [_page("示例电影", "《示例电影》获第58届金马奖最佳影片。")]

    def routing(url, headers, body):
        calls.append({"url": url, "body": json.loads(body)})
        return 200, json.dumps({"code": 200, "data": {"webPages": {
            "value": pages}}})

    audit, llm = {}, _BadArgsLLM()
    out = _produce_agent(content_fixture, routing, llm,
                      policy=GenerationPolicy(dir_ids=["dir_award"]),
                      audit=audit)
    # 错误回执进 role=tool（无网络请求发出）
    assert calls == []
    award = audit["directories"][0]
    assert award["tool_rounds"][0]["error"] == "query 为空"
    assert award["dir_error"] == ""  # 单次工具失败不致命
    # mock 收到错误回执（无资料行）→ 空产出，目录零产出但不失败
    assert out == []


def test_multi_turn_unknown_tool_feedback(content_fixture):
    """模型调未注册的工具名 → 回执列出可用工具；不抛异常。"""
    _seed_agent_library()

    class _UnknownToolLLM(_AgentLLM):
        def complete(self, messages, run_id, json_mode=True):
            self.turns.append([dict(m) for m in messages])
            if not any(m.get("role") == "tool" for m in messages):
                return LLMResponse(content="", usage={}, raw={}, ok=True,
                                   tool_calls=[{
                                       "id": "t-x", "type": "function",
                                       "function": {
                                           "name": "web_search_x",
                                           "arguments": json.dumps(
                                               {"query": "x"},
                                               ensure_ascii=False)}}])
            return super().complete(messages, run_id)

    calls: list[dict] = []
    audit, llm = {}, _UnknownToolLLM()
    out = _produce_agent(content_fixture, _routing_transport(calls=calls), llm,
                      policy=GenerationPolicy(dir_ids=["dir_award"]),
                      audit=audit)
    assert calls == []
    award = audit["directories"][0]
    assert award["tool_rounds"][0]["error"] == "工具未注册"
    tool_reply = next(m for m in llm.turns[1] if m.get("role") == "tool")
    assert "bocha_search" in tool_reply["content"]
    assert out == []


def test_multi_turn_client_swaps_to_function_calling_client():
    """多轮调用换装：镜像主 LLM 参数 + 有效工具集的工具 schema +
    tool_choice="auto" + 不设 max_tokens + inflight_sem 继承（llm 须为
    真实 OpenAIClient——生产链 produce 收到的恒是 make_llm_client 产物，
    其余替身原样复用）。豆瓣获奖页 schema 按工具集勾选+开关双门控。"""
    from types import SimpleNamespace

    from tagplatform.capabilities.llm import OpenAIClient

    settings = Settings(
        bocha_search_api_key="bocha-key", bocha_search_mode="web",
        baidu_search_api_key="baidu-key",
        llm_model="Qwen3.8-27B", llm_temperature=0.2,
        llm_extra_body={"chat_template_kwargs": {"enable_thinking": False}},
        _env_file=None)
    inflight = __import__("threading").BoundedSemaphore(4)
    llm = OpenAIClient(model="shared", inflight_sem=inflight)
    swapped = WebSearchProducer()._client(settings, llm, "multi_turn",
                                          ("bocha", "douban"))
    assert isinstance(swapped, OpenAIClient)
    assert swapped is not llm
    assert swapped.model == "Qwen3.8-27B"
    assert swapped.temperature == 0.2
    assert swapped.tools == [BOCHA_SEARCH_TOOL_SCHEMA,
                             DOUBAN_AWARDS_TOOL_SCHEMA]
    assert swapped.tool_choice == "auto"
    assert swapped.max_tokens is None
    assert swapped.inflight_sem is inflight
    assert swapped.extra_body == {"chat_template_kwargs": {"enable_thinking": False}}
    # 工具集 baidu+douban → baidu schema + 豆瓣腿
    swapped_baidu = WebSearchProducer()._client(settings, llm, "multi_turn",
                                                ("baidu", "douban"))
    assert swapped_baidu.tools == [BAIDU_SEARCH_TOOL_SCHEMA,
                                    DOUBAN_AWARDS_TOOL_SCHEMA]
    # 豆瓣腿关闭（工具集不含 douban）→ 仅搜索 schema
    no_douban = WebSearchProducer()._client(
        Settings(bocha_search_api_key="bocha-key",
                 bocha_search_mode="web", douban_awards_enabled=False,
                 _env_file=None), llm, "multi_turn", ("bocha",))
    assert no_douban.tools == [BOCHA_SEARCH_TOOL_SCHEMA]
    # wikipedia 有独立 schema → 下发 wikipedia schema
    wiki = WebSearchProducer()._client(settings, llm, "multi_turn",
                                        ("wikipedia", "douban"))
    assert wiki is not llm
    assert wiki.tools == [WIKIPEDIA_SEARCH_TOOL_SCHEMA,
                          DOUBAN_AWARDS_TOOL_SCHEMA]
    # 非 bocha key 缺失时仍下发（bocha key 缺失 → wikipedia 仍下发）
    no_bocha_key = Settings(
        bocha_search_api_key="", bocha_search_mode="web",
        baidu_search_api_key="baidu-key",
        douban_awards_enabled=False, _env_file=None)
    mixed = WebSearchProducer()._client(
        no_bocha_key, llm, "multi_turn", ("bocha", "wikipedia"))
    assert mixed is not llm
    assert mixed.tools == [WIKIPEDIA_SEARCH_TOOL_SCHEMA]
    # 三工具并列：bocha+baidu+wikipedia schema 并列下发（未勾 douban → 不带豆瓣）
    multi = WebSearchProducer()._client(
        settings, llm, "multi_turn",
        ("bocha", "baidu", "wikipedia"))
    assert multi is not llm
    assert multi.tools == [BOCHA_SEARCH_TOOL_SCHEMA,
                           BAIDU_SEARCH_TOOL_SCHEMA,
                           WIKIPEDIA_SEARCH_TOOL_SCHEMA]
    # 勾了 douban（开关开）→ 豆瓣 schema 追加
    multi_douban = WebSearchProducer()._client(
        settings, llm, "multi_turn", ("bocha", "douban"))
    assert multi_douban.tools == [BOCHA_SEARCH_TOOL_SCHEMA,
                                  DOUBAN_AWARDS_TOOL_SCHEMA]
    # 勾了 douban 但开关关 → 硬禁用（豆瓣 schema 不下发）
    multi_douban_off = WebSearchProducer()._client(
        Settings(bocha_search_api_key="bocha-key", bocha_search_mode="web",
                 douban_awards_enabled=False, _env_file=None),
        llm, "multi_turn", ("bocha", "douban"))
    assert multi_douban_off.tools == [BOCHA_SEARCH_TOOL_SCHEMA]
    # 全无可用 schema（key 全缺失且豆瓣关）→ 原样复用（不下发工具）
    empty = WebSearchProducer()._client(
        Settings(bocha_search_api_key="", baidu_search_api_key="",
                 douban_awards_enabled=False, _env_file=None),
        llm, "multi_turn", ("bocha", "baidu"))
    assert empty is llm
    # 非 OpenAIClient 替身（自带多轮调用工具循环语义）→ 原样复用
    plain = SimpleNamespace(model="stub")
    assert WebSearchProducer()._client(settings, plain, "multi_turn",
                                       ("bocha", "douban")) is plain


def test_multi_turn_client_reuses_llm_for_mock_and_zero_network():
    """use_mock_llm / 零网络桩 → 原样复用（多轮调用的 mock 路径走 MockLLMClient）。"""
    from types import SimpleNamespace

    producer = WebSearchProducer()
    mock_llm = SimpleNamespace()
    assert producer._client(
        Settings(use_mock_llm=True, bocha_search_api_key="k",
                 _env_file=None), mock_llm, "multi_turn",
        ("bocha", "douban")) is mock_llm
    zero_net = SimpleNamespace(zero_network=True)
    assert producer._client(
        Settings(bocha_search_api_key="k", _env_file=None),
        zero_net, "multi_turn", ("bocha", "douban")) is zero_net


def test_multi_turn_tools_tool_set_registration():
    """工具表按有效工具集注册：`_multi_turn_tools` 只注册工具集里的工具（bocha
    选中时 bocha key 缺失 → 搜索腿空，即使 baidu key 在也不回退）。
    wikipedia 免密钥 → 有 wikipedia 工具（mediawiki）。豆瓣按勾选+开关双门控。"""
    producer = WebSearchProducer()
    both_keys = Settings(bocha_search_api_key="bocha-key",
                         bocha_search_mode="web",
                         baidu_search_api_key="baidu-key", _env_file=None)
    # bocha+douban → bocha_search + douban_awards
    assert list(producer._multi_turn_tools(both_keys, ("bocha", "douban"))) == [
        "bocha_search", "douban_awards"]
    # baidu+douban → baidu_search + douban_awards
    assert list(producer._multi_turn_tools(both_keys, ("baidu", "douban"))) == [
        "baidu_search", "douban_awards"]
    # 选中家 key 缺失 → 只剩豆瓣腿（另一家 key 在也不回退）
    no_bocha = producer._multi_turn_tools(
        Settings(bocha_search_api_key="", baidu_search_api_key="baidu-key",
                 _env_file=None), ("bocha", "douban"))
    assert list(no_bocha) == ["douban_awards"]
    no_baidu = producer._multi_turn_tools(
        Settings(bocha_search_api_key="bocha-key", baidu_search_api_key="",
                 bocha_search_mode="web", _env_file=None), ("baidu", "douban"))
    assert list(no_baidu) == ["douban_awards"]
    # 豆瓣腿关闭（开关关）→ 仅搜索工具
    assert list(producer._multi_turn_tools(
        Settings(bocha_search_api_key="bocha-key",
                 baidu_search_api_key="", bocha_search_mode="web",
                 douban_awards_enabled=False,
                 _env_file=None), ("bocha", "douban"))) == ["bocha_search"]
    # wikipedia 免密钥 → wikipedia_search + douban_awards
    wiki_tools = producer._multi_turn_tools(both_keys, ("wikipedia", "douban"))
    assert list(wiki_tools) == ["wikipedia_search", "douban_awards"]
    assert wiki_tools["wikipedia_search"].name == "mediawiki_search"


def test_multi_turn_default_tools_skip_douban_when_disabled():
    """多轮调用默认工具集（bocha+douban）在豆瓣开关关闭时只注册 bocha。"""
    settings = Settings(bocha_search_api_key="bocha-key", _env_file=None,
                        douban_awards_enabled=False)
    producer = WebSearchProducer(settings=settings)
    tools = producer._multi_turn_tools(settings, effective_search_tools("multi_turn", None))
    assert set(tools) == {"bocha_search"}


def test_multi_turn_unknown_strategy_raises(content_fixture):
    """策略不在词表 → produce 入口抛 ValueError（未知的联网搜索策略）。"""
    _seed_agent_library()
    with pytest.raises(ValueError, match="未知的联网搜索策略"):
        _produce_agent(content_fixture, _routing_transport(calls=[]), _AgentLLM(),
                    GenerationPolicy(websearch_strategy="agent"))


def test_multi_turn_tools_multi_tool_registration():
    """多工具并列：工具集逐家注册（bocha+baidu+wikipedia），
    豆瓣按勾选+开关双门控——未勾选不注册；
    单家 key 缺失只影响该家（其余家照常注册）。"""
    producer = WebSearchProducer()
    both_keys = Settings(bocha_search_api_key="bocha-key",
                         bocha_search_mode="web",
                         baidu_search_api_key="baidu-key",
                         _env_file=None)
    # bocha+baidu+wikipedia 三工具 → 三家并列，未勾 douban → 不带豆瓣
    tools = producer._multi_turn_tools(both_keys, ("bocha", "baidu", "wikipedia"))
    assert list(tools) == ["bocha_search", "baidu_search", "wikipedia_search"]
    # 勾 douban（开关默认开）→ douban_awards 注册
    tools_douban = producer._multi_turn_tools(both_keys, ("bocha", "douban"))
    assert list(tools_douban) == ["bocha_search", "douban_awards"]
    # 勾 douban 但开关关 → 硬禁用
    tools_douban_off = producer._multi_turn_tools(
        Settings(bocha_search_api_key="bocha-key", bocha_search_mode="web",
                 douban_awards_enabled=False, _env_file=None),
        ("bocha", "douban"))
    assert list(tools_douban_off) == ["bocha_search"]
    # 单家 key 缺失 → 该家跳过、其余家照常
    tools_partial = producer._multi_turn_tools(
        Settings(bocha_search_api_key="", bocha_search_mode="web",
                 baidu_search_api_key="baidu-key", _env_file=None),
        ("bocha", "baidu", "wikipedia"))
    assert list(tools_partial) == ["baidu_search", "wikipedia_search"]
    # 未知工具 → 留痕不注册（ValueError 被捕获）
    tools_unknown = producer._multi_turn_tools(both_keys, ("xprovider",))
    assert list(tools_unknown) == []
    # 纯 wikipedia → 只有 wikipedia_search
    tools_wiki_only = producer._multi_turn_tools(both_keys, ("wikipedia",))
    assert list(tools_wiki_only) == ["wikipedia_search"]


def test_multi_turn_site_include_defaults(content_fixture):
    """站点限定：settings.search_include_sites 存在时工具参数补 include
    （博查竖线串）/sites（百度列表）。"""
    _seed_agent_library()
    calls: list[dict] = []
    pages = [_page("示例电影", "《示例电影》获第58届金马奖最佳影片。")]
    audit, llm = {}, _AgentLLM()
    _produce_agent(content_fixture, _routing_transport(pages, calls=calls), llm,
                policy=GenerationPolicy(dir_ids=["dir_award"]), audit=audit,
                settings=Settings(
                    bocha_search_api_key="bocha-key", bocha_search_mode="web",
                    baidu_search_api_key="baidu-key",
                    search_include_sites="1905.com|mtime.com", _env_file=None))
    bocha = [c for c in calls if "bocha.cn" in c["url"]][0]
    assert bocha["body"]["include"] == "1905.com|mtime.com"


# ---- 豆瓣获奖页直查腿（2026-12-24：金球/电影节枚举页摘要覆盖缺口）----


def _douban_page() -> str:
    """豆瓣 awards 页桩（金球三节 + li/dt/dd 条目，按真实页面形状）。

    条目正文拼起来超 800 字符——真实 GG 电影节节 448-517 字符、
    venice 其它奖项节 815-1471 字符，整页常超 800；这里用长片名撑出
    800+ 的整页正文，验证豆瓣腿不受搜索摘要 800 截断。
    """
    filler = "某影片很长很长的中文片名与英文名对照" * 10  # ~300 字/条
    rows = "".join(
        f"<li><dt>提名奖{i}</dt><dd>{filler}{i}</dd></li>" for i in range(5))
    return (
        "<html><body>"
        "<h4>电影类</h4>"
        "<ul>"
        "<li><dt>最佳剧情片</dt><dd>《爱》（第2</dd></li>"
        "<li><dt>剧情片最佳男主角</dt><dd>摩根·弗里曼《逍遥法外》</dd></li>"
        "<li><dt>剧情片最佳女主角</dt><dd>梅丽尔·斯特里普《苏菲的选择》</dd></li>"
        "</ul>"
        "<h4>电视类</h4>"
        "<ul><li><dt>最佳剧情类剧集</dt><dd>《adena》</li></ul>"
        "<h4>其它奖项</h4>"
        f"<ul>{rows}</ul>"
        "</body></html>"
    )


class _DoubanFirstLLM(_AgentLLM):
    """首轮发 douban_awards 调用的替身（模拟模型按规则 b) 的行为）。"""

    def __init__(self, arguments_key: str = "award"):
        super().__init__()
        self._arguments_key = arguments_key

    def complete(self, messages, run_id):
        if not any(m.get("role") == "tool" for m in messages):
            resp = LLMResponse(content="", usage={}, raw={}, ok=True,
                               tool_calls=[{
                                   "id": "t-douban", "type": "function",
                                   "function": {
                                       "name": "douban_awards",
                                       "arguments": json.dumps(
                                           {self._arguments_key: "第40届金球奖"},
                                           ensure_ascii=False)}}])
            self.turns.append([dict(m) for m in messages])
            return resp
        return super().complete(messages, run_id)


def test_multi_turn_douban_awards_fetch_error_feedback(content_fixture, monkeypatch):
    """豆瓣腿抓取失败：ok=False 错误回执进 role=tool（文案指向改用搜索
    工具），目录不失败——模型可按错误回执换 bocha_search 继续。"""
    _seed_agent_library()
    from tagplatform.capabilities.tools import douban_awards as mod

    monkeypatch.setattr(mod, "_cached_fetch", lambda slug, n: None)
    calls: list[dict] = []
    pages = [_page("示例电影", "《示例电影》获第58届金马奖最佳影片。")]
    audit, llm = {}, _DoubanFirstLLM()
    out = _produce_agent(content_fixture,
                      _routing_transport(pages, calls=calls), llm,
                      policy=GenerationPolicy(dir_ids=["dir_award"]),
                      audit=audit)
    award = audit["directories"][0]
    douban_rounds = [r for r in award["tool_rounds"]
                     if r["tool"] == "douban_awards"]
    assert len(douban_rounds) == 1
    assert douban_rounds[0]["query"] == "第40届金球奖"
    # 抓取失败 → 错误回执，hit_count=0，目录不失败
    assert douban_rounds[0]["hit_count"] == 0
    assert "豆瓣获奖页抓取失败" in douban_rounds[0]["error"]
    tool_reply = next(m for m in llm.turns[1] if m.get("role") == "tool")
    assert "获奖名单查询失败" in tool_reply["content"]
    assert award["dir_error"] == ""


def test_multi_turn_douban_awards_fetch_injected(content_fixture, monkeypatch):
    """豆瓣腿命中路径：注入 fetch 桩 → 整页枚举进资料池（绕 800 截断）、
    资料行编号 [1] 回填、审计 hits 带豆瓣源。"""
    _seed_agent_library()
    from tagplatform.capabilities.tools import douban_awards as mod

    monkeypatch.setattr(mod, "_cached_fetch", lambda slug, n: _douban_page())
    calls: list[dict] = []
    audit, llm = {}, _DoubanFirstLLM()
    out = _produce_agent(content_fixture,
                      _routing_transport(calls=calls), llm,
                      policy=GenerationPolicy(dir_ids=["dir_award"]),
                      audit=audit)
    award = audit["directories"][0]
    douban_rounds = [r for r in award["tool_rounds"]
                     if r["tool"] == "douban_awards"]
    assert len(douban_rounds) == 1 and douban_rounds[0]["hit_count"] == 1
    # 命中正文 = 整页枚举（含全部三个分节条目，未截断到 800）
    hit = award["hits"][0]
    assert hit["title"] == "豆瓣第40届金球奖获奖名单"
    assert "最佳剧情片：《爱》（第2" in hit["text"]
    assert "剧情片最佳男主角：摩根·弗里曼" in hit["text"]
    assert "提名奖4" in hit["text"]
    assert len(hit["text"]) > 800  # 绕开搜索摘要口径的截断
    # 资料行编号 [1] 回填
    finalize_turn = llm.turns[-1]
    tool_reply = next(m for m in finalize_turn if m.get("role") == "tool")
    assert "- [1] 豆瓣第40届金球奖获奖名单" in tool_reply["content"]
    # queries 审计聚合 award 值
    assert award["queries"] == ["第40届金球奖"]
    assert out


def test_multi_turn_douban_awards_query_key_tolerated(content_fixture, monkeypatch):
    """模型把 douban_awards 参数名写成 query（搜索腿同形键名笔误，
    run-ee71 实测过）：producer 容错取值，照常执行不浪费轮次。"""
    _seed_agent_library()
    from tagplatform.capabilities.tools import douban_awards as mod

    monkeypatch.setattr(mod, "_cached_fetch", lambda slug, n: _douban_page())
    calls: list[dict] = []
    audit, llm = {}, _DoubanFirstLLM(arguments_key="query")
    out = _produce_agent(content_fixture,
                      _routing_transport(calls=calls), llm,
                      policy=GenerationPolicy(dir_ids=["dir_award"]),
                      audit=audit)
    award = audit["directories"][0]
    douban_rounds = [r for r in award["tool_rounds"]
                     if r["tool"] == "douban_awards"]
    assert len(douban_rounds) == 1 and douban_rounds[0]["hit_count"] == 1
    assert douban_rounds[0]["query"] == "第40届金球奖"
    assert douban_rounds[0]["error"] == ""
    assert out


def test_multi_turn_douban_awards_disabled_by_settings(content_fixture):
    """豆瓣腿关闭（douban_awards_enabled=False）：模型调 douban_awards
    → 「工具未注册」回执（错误列出可用工具），目录不失败。"""
    _seed_agent_library()
    calls: list[dict] = []
    audit, llm = {}, _DoubanFirstLLM()
    out = _produce_agent(content_fixture, _routing_transport(calls=calls), llm,
                      policy=GenerationPolicy(dir_ids=["dir_award"]),
                      audit=audit,
                      settings=Settings(
                          bocha_search_api_key="bocha-key",
                          bocha_search_mode="web",
                          baidu_search_api_key="baidu-key",
                          douban_awards_enabled=False, _env_file=None))
    award = audit["directories"][0]
    douban_rounds = [r for r in award["tool_rounds"]
                     if r["tool"] == "douban_awards"]
    assert len(douban_rounds) == 1
    assert douban_rounds[0]["error"] == "工具未注册"
    tool_reply = next(m for m in llm.turns[1] if m.get("role") == "tool")
    assert "bocha_search" in tool_reply["content"]
    assert award["dir_error"] == ""


# ---- 交稿阶段工具剥离（指令遵循修复，2026-12-25）----


class _FinalizeTransport:
    """记录型 LLM transport 桩：按请求 extra_body 是否带 tools 分流——

    - 带 tools（智能体循环轮）：返回 bocha_search 工具调用（驱动主循环
      走一轮后由剥离交稿接手）；
    - 无 tools（剥离后的交稿轮）：返回合法交稿 JSON（第一个标签引 [1]）。
    """

    def __init__(self, tags_by_id):
        self.seen: list[dict] = []
        self._tags_by_id = tags_by_id

    def __call__(self, model, messages, temperature, response_format,
                 extra_body, max_tokens=None, include_usage=None):
        self.seen.append({
            "response_format": response_format, "extra_body": extra_body,
            "messages": [dict(m) for m in messages]})
        if extra_body and "tools" in extra_body:
            return {"choices": [{"message": {
                "content": "",
                "tool_calls": [{
                    "id": "t-1", "type": "function",
                    "function": {"name": "bocha_search",
                                 "arguments": json.dumps(
                                     {"query": "《示例电影》金马奖获奖名单"},
                                     ensure_ascii=False)}}]}}],
                "usage": {}}
        initial = str(messages[0]["content"])
        match = re.search(r"- 标签：`([^`]+)`", initial)
        first_tag = match.group(1) if match else "tag_horse"
        tag = self._tags_by_id.get(first_tag)
        rows = []
        if tag:
            # 泛化值不能写标签名本身（解析侧 CAUSE_NAME 会滤），仿 mock 写
            # 「第N届…奖」的实际值
            name = (f"第58届{tag.tag_name}最佳影片"
                    if tag.tag_type == "val_generalized" else tag.tag_name)
            rows.append({"tag_id": tag.tag_id, "tag_name": name,
                         "reason": "模拟依据[1]"})
        return {"choices": [{"message": {
            "content": json.dumps({"tags": rows}, ensure_ascii=False)}}],
            "usage": {}}


def _produce_agent_real_client(content, llm_transport, *, audit=None,
                             transport_override=None):
    """真实 OpenAIClient 驱动多轮调用：use_mock_llm=True 让 _client 原样返回
    注入假 transport 的真实客户端——strip_tools kwarg 真实流转到
    transport 桩（零网络红线：全程注入，不出网）。"""
    from tagplatform.capabilities.llm.client import OpenAIClient

    settings = Settings(
        use_mock_llm=True,
        bocha_search_api_key="bocha-key", bocha_search_mode="web",
        baidu_search_api_key="baidu-key", _env_file=None)
    producer = WebSearchProducer(
        search_transport=transport_override or _routing_transport(
            pages=[_page("示例电影", "《示例电影》获第58届金马奖最佳影片。")],
            calls=[]), settings=settings)
    llm = OpenAIClient(
        model="Qwen3.8-27B", transport=llm_transport, request_interval=0,
        tools=[BOCHA_SEARCH_TOOL_SCHEMA, DOUBAN_AWARDS_TOOL_SCHEMA],
        tool_choice="auto")
    return producer.produce(
        GenerationSpec(
            task_id="t-ws-multi-turn-strip", asset_id=content.asset.asset_id,
            content=content,
            policy=GenerationPolicy(dir_ids=["dir_award"]),
            prompt_text="", run_id="ws-multi-turn-strip",
            library=try_load_library()),
        llm, MOCK_EMBEDDER, audit_out=audit)


def test_multi_turn_finalize_strips_tools_from_request(content_fixture):
    """交稿剥离主链路：真实 OpenAIClient 下，循环轮请求带 tools/
    tool_choice 且无 response_format（FC 语义），交稿轮请求不带 tools、
    response_format=json_object——json 语法强制输出物理阻断工具调用；
    审计留痕 finalize_tools_stripped。"""
    _seed_agent_library()
    targets = resolve_targets(try_load_library(), ["dir_award"])
    tags_by_id = {t.tag_id: t for t in targets[0].all_tags}
    audit: dict = {}
    transport = _FinalizeTransport(tags_by_id)
    out = _produce_agent_real_client(content_fixture, transport, audit=audit)
    award = audit["directories"][0]
    assert award["dir_error"] == ""
    # 桩循环轮恒返工具调用 → 跑满上限强制交稿（同时覆盖 forced 路径）
    assert award["tool_round_count"] == MAX_TOOL_ROUNDS
    assert award["forced_finalize"] is True
    assert award["finalize_tools_stripped"] is True
    seen = transport.seen
    assert len(seen) == MAX_TOOL_ROUNDS + 1  # 8 次循环轮 + 1 次剥离交稿
    agent_req, final_req = seen[0], seen[-1]
    assert "tools" in agent_req["extra_body"]
    assert agent_req["extra_body"]["tool_choice"] == "auto"
    assert agent_req["response_format"] is None
    assert final_req["extra_body"] is None or \
        "tools" not in (final_req["extra_body"] or {})
    assert final_req["response_format"] == {"type": "json_object"}
    assert out  # 桩交稿产出


def test_multi_turn_finalize_tool_calls_retry_with_dedicated_hint(content_fixture):
    """交稿轮仍返回工具调用（修复目标缺陷现场）：记审计
    post_finalize_tool_calls，attempt 1 分流到专用提示（讲明工具已禁用，
    区别于普通解析失败的通用提示）后重新交稿成功。"""
    _seed_agent_library()
    targets = resolve_targets(try_load_library(), ["dir_award"])
    tags_by_id = {t.tag_id: t for t in targets[0].all_tags}
    base = _FinalizeTransport(tags_by_id)
    # 首次剥离交稿仍回工具调用（模拟 json 语法约束失效的顽固缺陷），
    # 重试轮走专用提示后正常交稿
    stubbed = {"fired": False}

    def wrapped(model, messages, temperature, response_format, extra_body,
                max_tokens=None, include_usage=None):
        if extra_body and "tools" in extra_body:
            return base(model, messages, temperature, response_format,
                        extra_body, max_tokens, include_usage)
        if not stubbed["fired"]:
            stubbed["fired"] = True
            return {"choices": [{"message": {
                "content": "",
                "tool_calls": [{
                    "id": "t-stub", "type": "function",
                    "function": {"name": "bocha_search",
                                 "arguments": json.dumps(
                                     {"query": "再搜"}, ensure_ascii=False)}}]}}],
                "usage": {}}
        return base(model, messages, temperature, response_format,
                    extra_body, max_tokens, include_usage)

    audit: dict = {}
    out = _produce_agent_real_client(content_fixture, wrapped, audit=audit)
    award = audit["directories"][0]
    assert award["post_finalize_tool_calls"] == 1
    assert award["parse_retried"] is True
    # 重试请求的消息尾是专用提示（讲明工具已禁用）
    retry_msgs = base.seen[-1]["messages"]
    assert any(m.get("role") == "user"
               and m.get("content") == WEBSEARCH_NO_TOOLS_RETRY_HINT
               for m in retry_msgs)
    assert out
