"""联网搜索 v7（function calling 智能体）的 prompt 组装、mock 分支与
producer 主流程测试。

v7 契约：

- build_websearch_agent_messages：单条 user 消息，首行 `## 联网搜索智能体`；
  含目录标签清单（V6_TAG_LINE_TEMPLATE 行格式）与工具规则，**不含检索
  资料节**（资料由模型自主调工具逐轮带回）；
- MockLLM v7 分支：无 role=tool 消息 → 返回 tool_calls（bocha_search，
  query=《片名》+目录名+获奖名单，raw 信封 finish_reason="tool_calls"）；
  有 role=tool 消息 → 按首条 user 的标签清单行确定性交稿（第一个标签必
  产出、理由引 [1]，泛化值写「第N届模拟{标签名}奖」）；
- WebSearchProducer v7 主流程：agent 循环（assistant tool_calls 回填 →
  本地执行工具 → role=tool 回填，编号目录内全局递增跨轮续号）→ 交稿
  `parse_websearch_summary` → 解析失败带纠正提示重试一次 → 轮次达
  MAX_TOOL_ROUNDS_V7 强制交稿；审计记 tool_rounds/queries/hits。

零网络红线：mock 模型 + 注入桩 transport，真实 httpx 不出网。
"""

import json

import pytest
from conftest import MOCK_EMBEDDER, MOCK_LLM

from tagplatform.capabilities.llm.client import LLMResponse
from tagplatform.services.generation import GenerationPolicy, GenerationSpec
from tagplatform.services.generation.closed.parse import LLMParseError
from tagplatform.services.generation.websearch.prompts import (
    BOCHA_SEARCH_TOOL_SCHEMA,
    BAIDU_SEARCH_TOOL_SCHEMA,
    MAX_TOOL_ROUNDS_V7,
    WEBSEARCH_SUMMARY_RETRY_HINT,
    WEBSEARCH_V7_FORCE_FINALIZE_HINT,
    WEBSEARCH_V7_MARKER,
    build_websearch_agent_messages,
)
from tagplatform.services.generation.websearch.producer import (
    WebSearchProducer,
    flow_prompt_version,
)
from tagplatform.services.tags.library import TagDef, try_load_library
from tagplatform.settings import Settings
from tests.test_generation_websearch import (
    _AWARD_DESC,
    _SOURCE_DESC,
    _page,
    _seed_library,
)

# ---- prompt 组装 ----


def _v7_tags() -> tuple[TagDef, ...]:
    return (
        TagDef(tag_id="g1", dir_id="dir_award", tag_name="金鸡奖",
               tag_type="val_generalized",
               description="影片获得的金鸡奖各奖项全称"),
        TagDef(tag_id="s1", dir_id="dir_source", tag_name="小说改编",
               tag_type="val_fixed", description="改编自既有小说"),
    )


def test_agent_messages_shape():
    """初始消息：单条 user；首行是 v7 标志节；标签清单按 v6 行格式；含
    工具规则与轮次上限；**没有检索资料节**（资料由工具轮带回）。"""
    messages = build_websearch_agent_messages(
        "示例电影", dir_name="获奖情况/荣誉", description=_AWARD_DESC,
        tags=_v7_tags())
    assert len(messages) == 1 and messages[0]["role"] == "user"
    text = messages[0]["content"]
    assert text.splitlines()[0] == WEBSEARCH_V7_MARKER
    assert "## 目标目录\n获奖情况/荣誉" in text
    assert "- 标签：g1｜金鸡奖｜val_generalized｜影片获得的金鸡奖各奖项全称" in text
    assert "## 工具使用规则" in text
    assert str(MAX_TOOL_ROUNDS_V7) in text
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


# ---- mock 分支 ----


def test_mock_first_round_returns_tool_calls():
    """v7 首轮（无 role=tool 消息）：返回 bocha_search 调用，raw 信封
    finish_reason="tool_calls"、message 带 tool_calls、content 空串。"""
    messages = build_websearch_agent_messages(
        "示例电影", dir_name="获奖情况/荣誉", description="", tags=_v7_tags())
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
    """v7 检索轮（有 role=tool 消息）：按标签清单行交稿——第一个标签必
    产出且理由引 [1]；无资料行（工具回执无命中）时空产出。"""
    messages = build_websearch_agent_messages(
        "示例电影", dir_name="获奖情况/荣誉", description="", tags=_v7_tags())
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


def _seed_library_v7() -> None:
    """v7 测试库：dir_award 两个泛化值标签 + dir_source 固定值标签。"""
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
        task_id="t-ws-v7", asset_id=content.asset.asset_id,
        content=content, policy=policy or GenerationPolicy(websearch_flow="v7"),
        prompt_text="", run_id="ws-v7", library=try_load_library())


class _AgentLLM:
    """直调 MockLLM 的 v7 智能体替身（zero_network=False 触发检索路径），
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


def _produce_v7(content, transport, llm, policy=None, *, audit=None,
                settings=None):
    producer = WebSearchProducer(
        search_transport=transport,
        settings=settings or Settings(
            bocha_search_api_key="bocha-key", bocha_search_mode="web",
            baidu_search_api_key="baidu-key", _env_file=None))
    return producer.produce(_spec(content, policy=policy), llm,
                            MOCK_EMBEDDER, audit_out=audit)


def test_v7_flow_version_and_audit_meta(content_fixture):
    assert flow_prompt_version(GenerationPolicy(websearch_flow="v7")) == "websearch-v7"
    _seed_library_v7()
    calls: list[dict] = []
    pages = [_page("示例电影", "《示例电影》获第58届金马奖最佳影片。")]
    audit, llm = {}, _AgentLLM()
    out = _produce_v7(content_fixture, _routing_transport(pages, calls=calls),
                      llm, audit=audit)
    assert audit["flow"] == "v7" and audit["prompt_version"] == "websearch-v7"
    assert out


def test_v7_tool_loop_executes_and_backfills(content_fixture):
    """主流程：首轮 mock 发 bocha_search → producer 执行工具（桩命中）→
    role=tool 回填资料行 → 检索轮交稿。审计记 tool_rounds/queries/hits。"""
    _seed_library_v7()
    calls: list[dict] = []
    pages = [_page("示例电影", "《示例电影》获第58届金马奖最佳影片。")]
    audit, llm = {}, _AgentLLM()
    out = _produce_v7(content_fixture, _routing_transport(pages, calls=calls),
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


def test_v7_baidu_tool_executable(content_fixture):
    """供应商二选一：policy.search_provider="baidu" 时模型调
    baidu_search 走百度腿（references 形状归一）。"""
    _seed_library_v7()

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
    out = _produce_v7(content_fixture,
                      _routing_transport(references=references, calls=calls),
                      llm, policy=GenerationPolicy(dir_ids=["dir_award"],
                                                   websearch_flow="v7",
                                                   search_provider="baidu"),
                      audit=audit)
    baidu_calls = [c for c in calls if "baidubce.com" in c["url"]]
    assert len(baidu_calls) == 1
    assert baidu_calls[0]["body"]["messages"][0]["content"] == "《示例电影》金球奖获奖名单"
    assert baidu_calls[0]["body"]["resource_type_filter"][0]["top_k"] == 6
    award = audit["directories"][0]
    assert award["tool_rounds"][0]["tool"] == "baidu_search"
    assert award["hits"][0]["url"] == "https://b.test/x"
    assert out


def test_v7_force_finalize_at_round_cap(content_fixture):
    """轮次上限：连续 5 轮工具调用后强制交稿（forced_finalize 留痕）。"""
    _seed_library_v7()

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
    out = _produce_v7(content_fixture,
                      _routing_transport(pages, calls=calls), llm,
                      policy=GenerationPolicy(dir_ids=["dir_award"], websearch_flow="v7"),
                      audit=audit)
    award = audit["directories"][0]
    assert award["tool_round_count"] == MAX_TOOL_ROUNDS_V7
    assert award["forced_finalize"] is True
    # 强制交稿提示以独立 user 消息追加（消息尾）
    assert llm.turns[-1][-1]["content"] == WEBSEARCH_V7_FORCE_FINALIZE_HINT
    assert llm.turns[-1][-1]["role"] == "user"
    assert out  # 桩有命中 → mock 交稿产出


def test_v7_parse_retry_with_hint(content_fixture):
    """交稿解析失败 → 带纠正提示（独立 user 消息）重试一次。"""
    _seed_library_v7()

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
    out = _produce_v7(content_fixture,
                      _routing_transport(pages, calls=calls), llm,
                      policy=GenerationPolicy(dir_ids=["dir_award"], websearch_flow="v7"),
                      audit=audit)
    award = audit["directories"][0]
    assert award["parse_retried"] is True
    # 重试消息尾 = 纠正提示
    retry_turn = llm.turns[-1]
    assert retry_turn[-1]["role"] == "user"
    assert retry_turn[-1]["content"] == WEBSEARCH_SUMMARY_RETRY_HINT
    assert out  # 重试走 mock 交稿 → 有产出


def test_v7_parse_failure_skips_directory(content_fixture):
    """两次交稿都解析失败 → LLMParseError 由 per_dir 兜底降级为该目录零
    产出（dir_error 留痕），不牵连其他目录。"""
    _seed_library_v7()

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
    out = _produce_v7(content_fixture,
                      _routing_transport(pages, calls=calls), llm,
                      audit=audit)
    assert audit["directories"][0]["dir_error"].startswith(
        "联网搜索 v7 交稿重试后仍解析失败")
    assert audit["directories"][1]["dir_error"] == ""
    assert out and all(t.dir_id == "dir_source" for t in out)


def test_v7_zero_network_skips_before_any_llm_call(content_fixture):
    """零网络客户端：目录在循环之前就跳过（不调模型、不发检索）。"""
    _seed_library_v7()

    class _ZeroNetLLM:
        model = "mock-1"
        zero_network = True
        turns: list = []

        def complete(self, messages, run_id, json_mode=True):
            _ZeroNetLLM.turns.append(messages)
            return MOCK_LLM.complete(messages, run_id)

    calls: list[dict] = []
    audit, llm = {}, _ZeroNetLLM()
    out = _produce_v7(content_fixture, _routing_transport(calls=calls), llm,
                      audit=audit)
    assert out == [] and calls == [] and llm.turns == []
    assert all(d["skipped_reason"] == "零网络客户端跳过检索"
               for d in audit["directories"])


def test_v7_no_tools_configured_skips(content_fixture):
    """选中供应商 key 缺失 → 无可用工具，目录跳过（skipped_reason 带
    供应商口径留痕；不静默回退另一家——即使另一家 key 在也不注册）。"""
    _seed_library_v7()
    calls: list[dict] = []
    audit: dict = {}
    out = _produce_v7(content_fixture, _routing_transport(calls=calls),
                      _AgentLLM(), audit=audit,
                      settings=Settings(bocha_search_api_key="",
                                        baidu_search_api_key="",
                                        bocha_search_mode="web", _env_file=None))
    assert out == [] and calls == []
    assert all("搜索工具未配置" in d["skipped_reason"]
               for d in audit["directories"])

    # 选中 baidu 但 baidu key 缺失（bocha key 在）→ 同样跳过，不回退 bocha
    calls, audit, llm = [], {}, _AgentLLM()
    out = _produce_v7(content_fixture, _routing_transport(calls=calls), llm,
                      policy=GenerationPolicy(dir_ids=["dir_award"],
                                              websearch_flow="v7",
                                              search_provider="baidu"),
                      audit=audit,
                      settings=Settings(bocha_search_api_key="bocha-key",
                                        baidu_search_api_key="",
                                        bocha_search_mode="web", _env_file=None))
    assert out == [] and calls == []
    assert all("搜索工具未配置" in d["skipped_reason"]
               for d in audit["directories"])
    assert "baidu" in audit["directories"][0]["skipped_reason"]


def test_v7_dir_without_tags_skipped(content_fixture):
    """目录无标签：直接跳过（不调模型、不发检索）。"""
    _seed_library(award=True, source=False)  # dir_award online 且无标签
    calls: list[dict] = []
    audit, llm = {}, _AgentLLM()
    out = _produce_v7(content_fixture, _routing_transport(calls=calls), llm,
                      audit=audit)
    assert out == [] and calls == [] and llm.turns == []
    assert audit["directories"][0]["skipped_reason"] == "目录下没有标签"


def test_v7_cross_round_hit_numbering(content_fixture):
    """跨轮续号：第二轮新命中的资料行编号接续第一轮（全局递增）。"""
    _seed_library_v7()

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
    out = _produce_v7(content_fixture, routing, llm,
                      policy=GenerationPolicy(dir_ids=["dir_award"], websearch_flow="v7"),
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


def test_v7_dedup_across_rounds(content_fixture):
    """同 url 命中跨轮去重：第二轮（同工具、不同查询词）重复命中不重复
    进资料池（v7 只注册单供应商工具，跨轮去重以同工具为前提）。"""
    _seed_library_v7()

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
    out = _produce_v7(content_fixture, routing, llm,
                      policy=GenerationPolicy(dir_ids=["dir_award"], websearch_flow="v7"),
                      audit=audit)
    award = audit["directories"][0]
    assert [h["url"] for h in award["hits"]] == ["https://e.test/only"]
    assert award["tool_round_count"] == 2  # 两次调用都留审计
    assert award["tool_rounds"][1]["new_hit_count"] == 0
    assert out


def test_v7_tool_error_feedback_not_fatal(content_fixture):
    """工具执行失败（如 query 为空）：错误回执进 role=tool，模型可继续/
    交稿——目录不因单次工具失败而失败。"""
    _seed_library_v7()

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
    out = _produce_v7(content_fixture, routing, llm,
                      policy=GenerationPolicy(dir_ids=["dir_award"], websearch_flow="v7"),
                      audit=audit)
    # 错误回执进 role=tool（无网络请求发出）
    assert calls == []
    award = audit["directories"][0]
    assert award["tool_rounds"][0]["error"] == "query 为空"
    assert award["dir_error"] == ""  # 单次工具失败不致命
    # mock 收到错误回执（无资料行）→ 空产出，目录零产出但不失败
    assert out == []


def test_v7_unknown_tool_feedback(content_fixture):
    """模型调未注册的工具名 → 回执列出可用工具；不抛异常。"""
    _seed_library_v7()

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
    out = _produce_v7(content_fixture, _routing_transport(calls=calls), llm,
                      policy=GenerationPolicy(dir_ids=["dir_award"], websearch_flow="v7"),
                      audit=audit)
    assert calls == []
    award = audit["directories"][0]
    assert award["tool_rounds"][0]["error"] == "工具未注册"
    tool_reply = next(m for m in llm.turns[1] if m.get("role") == "tool")
    assert "bocha_search" in tool_reply["content"]
    assert out == []


def test_v7_client_swaps_to_function_calling_client():
    """v7 换装：镜像主 LLM 参数 + **选中供应商单个**工具 schema +
    tool_choice="auto" + 不设 max_tokens + inflight_sem 继承（llm 须为
    真实 OpenAIClient——生产链 produce 收到的恒是 make_llm_client 产物，
    其余替身原样复用）。"""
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
    swapped = WebSearchProducer()._client(settings, llm, flow="v7",
                                          provider="bocha")
    assert isinstance(swapped, OpenAIClient)
    assert swapped is not llm
    assert swapped.model == "Qwen3.8-27B"
    assert swapped.temperature == 0.2
    assert swapped.tools == [BOCHA_SEARCH_TOOL_SCHEMA]
    assert swapped.tool_choice == "auto"
    assert swapped.max_tokens is None
    assert swapped.inflight_sem is inflight
    assert swapped.extra_body == {"chat_template_kwargs": {"enable_thinking": False}}
    # 选中 baidu → 单发 baidu schema（不双开）
    swapped_baidu = WebSearchProducer()._client(settings, llm, flow="v7",
                                                provider="baidu")
    assert swapped_baidu.tools == [BAIDU_SEARCH_TOOL_SCHEMA]
    # 供应商无 v7 schema（wikipedia）→ 原样复用（不下发工具）
    assert WebSearchProducer()._client(
        settings, llm, flow="v7", provider="wikipedia") is llm
    # 非 OpenAIClient 替身（自带 v7 工具循环语义）→ 原样复用
    plain = SimpleNamespace(model="stub")
    assert WebSearchProducer()._client(settings, plain, flow="v7") is plain


def test_v7_client_reuses_llm_for_mock_and_zero_network():
    """use_mock_llm / 零网络桩 → 原样复用（v7 的 mock 路径走 MockLLMClient）。"""
    from types import SimpleNamespace

    producer = WebSearchProducer()
    mock_llm = SimpleNamespace()
    assert producer._client(
        Settings(use_mock_llm=True, bocha_search_api_key="k",
                 _env_file=None), mock_llm, flow="v7") is mock_llm
    zero_net = SimpleNamespace(zero_network=True)
    assert producer._client(
        Settings(bocha_search_api_key="k", _env_file=None),
        zero_net, flow="v7") is zero_net


def test_v7_tools_single_provider_registration():
    """工具表二选一：`_v7_tools` 只注册 policy.search_provider 选中的一家
    （bocha 选中时 bocha key 缺失 → 空表，即使 baidu key 在也不回退；
    baidu 同理；wikipedia 无 v7 工具 → 空表）。"""
    producer = WebSearchProducer()
    both_keys = Settings(bocha_search_api_key="bocha-key",
                         bocha_search_mode="web",
                         baidu_search_api_key="baidu-key", _env_file=None)
    # bocha 选中 → 只注册 bocha_search
    assert list(producer._v7_tools(both_keys, "bocha")) == ["bocha_search"]
    # baidu 选中 → 只注册 baidu_search
    assert list(producer._v7_tools(both_keys, "baidu")) == ["baidu_search"]
    # 选中家 key 缺失 → 空表（另一家 key 在也不回退）
    assert producer._v7_tools(
        Settings(bocha_search_api_key="", baidu_search_api_key="baidu-key",
                 _env_file=None), "bocha") == {}
    assert producer._v7_tools(
        Settings(bocha_search_api_key="bocha-key", baidu_search_api_key="",
                 bocha_search_mode="web", _env_file=None), "baidu") == {}
    # wikipedia 在 v7 无 function 工具 → 空表
    assert producer._v7_tools(both_keys, "wikipedia") == {}


def test_v7_site_include_defaults(content_fixture):
    """站点限定：settings.search_include_sites 存在时工具参数补 include
    （博查竖线串）/sites（百度列表）。"""
    _seed_library_v7()
    calls: list[dict] = []
    pages = [_page("示例电影", "《示例电影》获第58届金马奖最佳影片。")]
    audit, llm = {}, _AgentLLM()
    _produce_v7(content_fixture, _routing_transport(pages, calls=calls), llm,
                policy=GenerationPolicy(dir_ids=["dir_award"], websearch_flow="v7"), audit=audit,
                settings=Settings(
                    bocha_search_api_key="bocha-key", bocha_search_mode="web",
                    baidu_search_api_key="baidu-key",
                    search_include_sites="1905.com|mtime.com", _env_file=None))
    bocha = [c for c in calls if "bocha.cn" in c["url"]][0]
    assert bocha["body"]["include"] == "1905.com|mtime.com"
