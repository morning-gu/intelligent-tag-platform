"""联网搜索统一入口（capabilities/tools/search.py）测试。

覆盖契约：
- `build_web_search_tool(settings, provider)`：bocha / baidu / wikipedia
  分发到对应工具，未知 provider 抛 ValueError（列可用供应商，不静默
  降级）；密钥/代理/超时从 Settings 透传；不再有 load_dotenv 副作用；
- 聚合口径（bocha / baidu）：工具内部主供应商 + 维基百科双发（共用
  同一 transport），维基条目前置，主失败即整次失败（维基不救场），
  主成功维基失败不拖垮主结果；
- `web_search(tool, query)`：各家的 items 归一为 `SearchHit`（博查
  name/summary、百度 title/content + markdown_content 兜底、维基百科
  title/content），空正文丢弃、按 url 去重、正文 800 字截断、source
  缺省 "web"；工具失败返回 ([], error) 而不抛。

零网络红线：全程注入 transport（或假工具），httpx2 不得进入 sys.modules。
"""
import json
import sys

import pytest

from tagplatform.capabilities.tools import (
    DEFAULT_MAX_RESULTS,
    SEARCH_PROVIDERS,
    SearchHit,
    ToolResult,
    build_web_search_tool,
    web_search,
)
from tagplatform.settings import Settings

_ENV = Settings(baidu_search_api_key="baidu-key", bocha_search_api_key="bocha-key",
                http_proxy="http://proxy:8080", http_verify_ssl=False,
                http_timeout=21.0)


def _routing_transport(pages=(), references=(), wiki_pages=(),
                      wiki_status=200, primary_status=200):
    """按 URL 路由的双协议桩：博查/百度收 JSON body，维基收 form-encoded。

    聚合工具共用同一 transport 双发，桩必须按请求的 URL 区分响应形状：
    api.bocha.cn / qianfan.baidubce.com → 各家 JSON；zh.wikipedia.org →
    MediaWiki JSON。body 按协议解码记录（维基是字节串的表单体）。
    """
    calls = []

    def transport(url, headers, body):
        if isinstance(body, bytes):
            text = body.decode("utf-8")
        else:
            text = body if isinstance(body, str) else ""
        if "wikipedia.org" in url:
            calls.append({"url": url, "headers": headers, "body": text})
            if wiki_status != 200:
                return wiki_status, json.dumps({"error": {"info": "wiki down"}})
            return 200, json.dumps({"query": {"pages": list(wiki_pages)}})
        calls.append({"url": url, "headers": headers,
                      "body": json.loads(text)})
        if "bocha.cn" in url:
            if primary_status != 200:
                return primary_status, json.dumps(
                    {"code": primary_status, "msg": "primary down"})
            return 200, json.dumps(
                {"code": 200, "data": {"webPages": {"value": list(pages)}}})
        if primary_status != 200:
            return primary_status, json.dumps({"message": "primary down"})
        return 200, json.dumps({"references": list(references)})

    transport.calls = calls
    return transport


def _bocha_transport(pages):
    """博查响应：{"code": 200, "data": {"webPages": {"value": [...]}}}。

    博查原始条目字段是 name / url / summary / snippet（见 _normalize_page）。
    聚合后博查入口共用该桩也会收到维基 form-encoded 请求：按 URL 路由
    （维基请求返回空 pages，聚合条目只剩博查——与聚合前的可观察行为一致）。
    """
    calls = []

    def transport(url, headers, body):
        if "wikipedia.org" in url:
            calls.append({"url": url, "headers": headers,
                          "body": body.decode("utf-8")})
            return 200, json.dumps({"query": {"pages": []}})
        calls.append({"url": url, "headers": headers, "body": json.loads(body)})
        return 200, json.dumps({"code": 200, "data": {"webPages": {"value": pages}}})

    transport.calls = calls
    return transport


def _baidu_transport(references):
    """百度响应：{"references": [...]}。

    聚合后百度入口共用该桩也会收到维基 form-encoded 请求：按 URL 路由
    （维基请求返回空 pages，聚合条目只剩百度——与聚合前的可观察行为一致）。
    """
    calls = []

    def transport(url, headers, body):
        if "wikipedia.org" in url:
            calls.append({"url": url, "headers": headers,
                          "body": body.decode("utf-8")})
            return 200, json.dumps({"query": {"pages": []}})
        calls.append({"url": url, "headers": headers, "body": json.loads(body)})
        return 200, json.dumps({"references": references})

    transport.calls = calls
    return transport


def _failing_transport(status=500, payload=None):
    def transport(url, headers, body):
        return status, json.dumps(payload or {"code": 216003, "message": "Invalid token"})

    return transport


def _mediawiki_transport(pages):
    """维基百科响应：{"query": {"pages": [...（index 标序）]}}。

    真实 API 的 pages 数组不保证按相关性排，此处打乱构造，顺带验证
    入口对 index 排序的透传（工具内已排好）。
    """
    calls = []

    def transport(url, headers, body):
        calls.append({"url": url, "headers": headers, "body": body.decode("utf-8")})
        return 200, json.dumps({"query": {"pages": pages}})

    transport.calls = calls
    return transport


def _wiki_page(title, snippet, url=None):
    """MediaWiki 条目（generator=search 返回的 page 形状）。"""
    return {"index": 1, "title": title, "fullurl": url or f"https://zh.wikipedia.org/wiki/{title}",
            "snippet": snippet}


class _FakeTool:
    """最小 Tool 实现：直接吐出指定 items，用于测归一逻辑的边角。

    真实工具的归一化入口会先把畸形条目判成"网页数据无效"整体失败，
    所以"跳过非对象条目"这类防御只能在工具一层之外验证。
    """

    name = "fake_search"

    def __init__(self, items):
        self._items = items

    def execute(self, params):
        return ToolResult(tool=self.name, ok=True, items=self._items)


# ---------- 供应商分发 ----------

def test_search_providers_contract():
    """供应商词表即前端下拉顺序，bocha 在前。"""
    assert SEARCH_PROVIDERS == ("bocha", "baidu", "wikipedia")
    assert DEFAULT_MAX_RESULTS == 10


def test_build_unknown_provider_raises_with_available_names():
    with pytest.raises(ValueError) as excinfo:
        build_web_search_tool(_ENV, "bing")
    message = str(excinfo.value)
    assert "bing" in message
    assert "bocha" in message and "baidu" in message and "wikipedia" in message


def test_build_bocha_tool_dispatches_with_settings():
    """bocha 分发为聚合工具：primary=博查、wikipedia=维基，网络配置同源。"""
    tool = build_web_search_tool(_ENV, "bocha", transport=_bocha_transport([]))
    assert tool.name == "bocha_search"
    assert tool.primary.api_key == "bocha-key"
    for sub in (tool.primary, tool.wikipedia):
        assert sub.proxy == "http://proxy:8080"
        assert sub.verify_ssl is False
        assert sub.timeout == 21.0


def test_build_baidu_tool_dispatches_with_settings():
    """baidu 分发为聚合工具：primary=百度、wikipedia=维基，网络配置同源。"""
    tool = build_web_search_tool(_ENV, "baidu", transport=_baidu_transport([]))
    assert tool.name == "baidu_search"
    assert tool.primary.api_key == "baidu-key"
    for sub in (tool.primary, tool.wikipedia):
        assert sub.proxy == "http://proxy:8080"
        assert sub.verify_ssl is False
        assert sub.timeout == 21.0


def test_build_wikipedia_tool_dispatches_with_settings():
    """维基百科免密钥：只透传网络配置，不读任何 key 字段。"""
    tool = build_web_search_tool(_ENV, "wikipedia", transport=_mediawiki_transport([]))
    assert tool.name == "mediawiki_search"
    assert tool.proxy == "http://proxy:8080"
    assert tool.verify_ssl is False
    assert tool.timeout == 21.0


def test_build_wikipedia_tool_works_without_api_keys():
    bare = Settings(baidu_search_api_key="", bocha_search_api_key="")
    tool = build_web_search_tool(bare, "wikipedia", transport=_mediawiki_transport([]))
    assert tool.execute({"query": "q"}).ok


def test_build_tool_does_not_load_dotenv(monkeypatch):
    """新入口不复制工厂里的 load_dotenv 副作用（密钥只来自 Settings）。"""
    import dotenv

    def boom(*args, **kwargs):
        raise AssertionError("build_web_search_tool 不应调用 load_dotenv")

    monkeypatch.setattr(dotenv, "load_dotenv", boom)
    build_web_search_tool(_ENV, "baidu", transport=_baidu_transport([]))
    build_web_search_tool(_ENV, "bocha", transport=_bocha_transport([]))


def test_build_bocha_tool_inherits_ai_mode_from_settings():
    """聚合入口透传 settings.bocha_search_mode 到博查 primary（web 缺省不变）。"""
    tool = build_web_search_tool(_ENV, "bocha", transport=_routing_transport())
    assert tool.primary.default_mode == "web"
    ai_env = Settings(baidu_search_api_key="baidu-key", bocha_search_api_key="bocha-key",
                      bocha_search_mode="ai")
    ai_tool = build_web_search_tool(ai_env, "bocha", transport=_routing_transport())
    assert ai_tool.primary.default_mode == "ai"


def test_build_bocha_tool_translates_both_to_web():
    """mode="both"（双发缺省）在聚合入口翻译成 web：主腿按 Web Search 跑，
    AI 腿由 websearch producer 每目录直建工具单独发起（不进聚合）。"""
    both_env = Settings(baidu_search_api_key="baidu-key", bocha_search_api_key="bocha-key",
                        bocha_search_mode="both")
    tool = build_web_search_tool(both_env, "bocha", transport=_routing_transport())
    assert tool.primary.default_mode == "web"


# ---------- 聚合口径（bocha / baidu = 主供应商 + 维基百科双发） ----------

def test_aggregate_bocha_dual_dispatch_prepends_wikipedia():
    """bocha 聚合：同一次 web_search 双发（主先维基后），维基条目前置。"""
    transport = _routing_transport(
        pages=[{"name": "《寄生虫》戛纳", "url": "https://b.example/1",
                "summary": "第72届戛纳金棕榈奖"}],
        wiki_pages=[_wiki_page("寄生虫 (电影)", "韩国导演奉俊昊作品")])
    tool = build_web_search_tool(_ENV, "bocha", transport=transport)
    hits, error = web_search(tool, "《寄生虫》获奖")
    assert error == ""
    assert [h.url for h in hits] == [
        "https://zh.wikipedia.org/wiki/寄生虫 (电影)",
        "https://b.example/1",
    ]
    assert hits[0].source == "wikipedia"
    assert hits[1].source == "bocha"
    # 双发顺序：主供应商在前（raw 的组装顺序），维基随后
    hosts = [call["url"].split("/w/")[0].split("/v1/")[0] for call in transport.calls]
    assert hosts == ["https://api.bocha.cn", "https://zh.wikipedia.org"]


def test_aggregate_baidu_dual_dispatch_prepends_wikipedia():
    """baidu 聚合：维基条目前置在百度结果之前。"""
    transport = _routing_transport(
        references=[{"title": "《夺冠》金鸡奖", "url": "https://a.example/1",
                     "content": "第33届金鸡奖最佳故事片"}],
        wiki_pages=[_wiki_page("夺冠 (电影)", "中国体育题材电影")])
    tool = build_web_search_tool(_ENV, "baidu", transport=transport)
    hits, error = web_search(tool, "《夺冠》获奖")
    assert error == ""
    assert [h.source for h in hits] == ["wikipedia", "baidu"]


def test_aggregate_primary_failure_fails_entire_search():
    """主供应商失败 → 整次失败（维基成功不救场，维基结果丢弃）。"""
    transport = _routing_transport(
        pages=[{"name": "x", "url": "https://b/1", "summary": "s"}],
        wiki_pages=[_wiki_page("维基条目", "维基摘要")],
        primary_status=500)
    tool = build_web_search_tool(_ENV, "bocha", transport=transport)
    hits, error = web_search(tool, "q")
    assert hits == []
    assert "primary down" in error


def test_aggregate_wikipedia_failure_keeps_primary_results():
    """主成功、维基失败 → ok，items 只含主结果（维基缺失不拖垮主结果）。"""
    transport = _routing_transport(
        pages=[{"name": "《寄生虫》戛纳", "url": "https://b.example/1",
                "summary": "第72届戛纳金棕榈奖"}],
        wiki_pages=[_wiki_page("维基条目", "维基摘要")],
        wiki_status=500)
    tool = build_web_search_tool(_ENV, "bocha", transport=transport)
    hits, error = web_search(tool, "《寄生虫》获奖")
    assert error == ""
    assert [h.source for h in hits] == ["bocha"]


def test_aggregate_dedupes_cross_provider_by_url():
    """跨家同 url 去重（维基在前 → 留维基条目，丢弃主供应商副本）。"""
    shared = "https://zh.wikipedia.org/wiki/教父"
    transport = _routing_transport(
        pages=[{"name": "教父", "url": shared, "summary": "主供应商副本"}],
        wiki_pages=[{"index": 1, "title": "教父", "fullurl": shared,
                     "snippet": "维基条目正文"}])
    tool = build_web_search_tool(_ENV, "bocha", transport=transport)
    hits, error = web_search(tool, "教父")
    assert error == ""
    assert len(hits) == 1
    assert hits[0].source == "wikipedia"
    assert hits[0].text == "维基条目正文"


def test_aggregate_max_results_applies_per_provider():
    """max_results 双发同值：各家各自上限，合计可达 2×（编排层截断兜底）。"""
    transport = _routing_transport(pages=[{"name": "t", "url": "https://b/1",
                                           "summary": "s"}],
                                   wiki_pages=[_wiki_page("维基", "摘要")])
    tool = build_web_search_tool(_ENV, "bocha", transport=transport)
    web_search(tool, "q", max_results=6)
    bocha_call = next(c for c in transport.calls if "bocha.cn" in c["url"])
    wiki_call = next(c for c in transport.calls if "wikipedia.org" in c["url"])
    assert bocha_call["body"]["count"] == 6
    assert "gsrlimit=6" in wiki_call["body"]


def test_aggregate_cleans_site_prefix_for_wikipedia_only():
    """检索词的 site: 前缀：博查原样透传（不认该语法、无害），维基清洗。"""
    transport = _routing_transport(pages=[], wiki_pages=[])
    tool = build_web_search_tool(_ENV, "bocha", transport=transport)
    web_search(tool, "site:baike.baidu.com《教父》获奖记录",
               include="baike.baidu.com")
    bocha_call = next(c for c in transport.calls if "bocha.cn" in c["url"])
    wiki_call = next(c for c in transport.calls if "wikipedia.org" in c["url"])
    assert bocha_call["body"]["query"] == "site:baike.baidu.com《教父》获奖记录"
    assert bocha_call["body"]["include"] == "baike.baidu.com"
    assert "site%3A" not in wiki_call["body"]
    assert "sites" not in wiki_call["body"]  # 维基无站点限定语义，不透传


def test_aggregate_raw_preserves_both_providers():
    """聚合 raw 保留两家原始响应（primary / wikipedia 键，调试用）。"""
    transport = _routing_transport(
        pages=[{"name": "t", "url": "https://b/1", "summary": "s"}],
        wiki_pages=[_wiki_page("维基条目", "摘要")])
    tool = build_web_search_tool(_ENV, "bocha", transport=transport)
    result = tool.execute({"query": "q"})
    assert result.ok
    assert set(result.raw) == {"primary", "wikipedia"}


def test_wikipedia_provider_is_not_aggregated():
    """wikipedia 纯供应商直通：不叠聚合（单发、单次调用）。"""
    from tagplatform.capabilities.tools.mediawiki_search import MediaWikiSearchTool
    transport = _routing_transport(wiki_pages=[_wiki_page("维基条目", "摘要")])
    tool = build_web_search_tool(_ENV, "wikipedia", transport=transport)
    assert isinstance(tool, MediaWikiSearchTool)
    hits, error = web_search(tool, "q")
    assert error == "" and len(hits) == 1
    assert len(transport.calls) == 1  # 单发，无双跳请求


# ---------- 结果归一（真实响应形状） ----------

def test_web_search_normalizes_baidu_items():
    references = [
        {"title": "《夺冠》获金鸡奖", "url": "https://a.example/1",
         "content": "第33届中国电影金鸡奖最佳故事片奖", "source": "baidu"},
        {"title": "《寄生虫》", "url": "https://a.example/2",
         "snippet": "", "markdown_content": "第92届奥斯卡金像奖最佳影片"},
    ]
    tool = build_web_search_tool(_ENV, "baidu", transport=_baidu_transport(references))
    hits, error = web_search(tool, "《夺冠》获奖")
    assert error == ""
    assert [h.url for h in hits] == ["https://a.example/1", "https://a.example/2"]
    # content 优先；content 与 snippet 都空时回落 markdown_content
    assert hits[0].text == "第33届中国电影金鸡奖最佳故事片奖"
    assert hits[1].text == "第92届奥斯卡金像奖最佳影片"
    assert all(isinstance(h, SearchHit) for h in hits)


def test_web_search_baidu_tool_source_is_baidu():
    """百度工具自己写死 source="baidu"（统一入口不改写）。"""
    tool = build_web_search_tool(
        _ENV, "baidu",
        transport=_baidu_transport([{"title": "t", "url": "https://d/1", "content": "正文"}]))
    hits, _ = web_search(tool, "q")
    assert hits[0].source == "baidu"


def test_web_search_normalizes_bocha_items():
    """博查条目字段是 name / summary；空正文（summary 与 snippet 皆空）丢弃。"""
    pages = [
        {"name": "《寄生虫》获奖记录", "url": "https://b.example/1",
         "summary": "第72届戛纳电影节金棕榈奖"},
        {"name": "无正文条目", "url": "https://b.example/2", "snippet": "   "},
    ]
    tool = build_web_search_tool(_ENV, "bocha", transport=_bocha_transport(pages))
    hits, error = web_search(tool, "《寄生虫》获奖")
    assert error == ""
    assert len(hits) == 1
    assert hits[0].title == "《寄生虫》获奖记录"
    assert hits[0].text == "第72届戛纳电影节金棕榈奖"
    assert hits[0].source == "bocha"


def test_web_search_bocha_falls_back_to_snippet():
    tool = build_web_search_tool(
        _ENV, "bocha",
        transport=_bocha_transport([{"name": "t", "url": "https://b/1",
                                     "snippet": "只有摘要字段"}]))
    hits, _ = web_search(tool, "q")
    assert hits[0].text == "只有摘要字段"


def test_web_search_normalizes_wikipedia_items():
    """维基百科原始条目字段是 title / snippet / fullurl；工具归一为
    content / url，source 固定 "wikipedia"，条目按 index 恢复相关性序。"""
    pages = [
        {"index": 2, "title": "教父 (电影)",
         "fullurl": "https://zh.wikipedia.org/wiki/教父_(电影)",
         "snippet": "《教父》获第45届奥斯卡最佳影片"},
        {"index": 1, "title": "教父获奖记录",
         "fullurl": "https://zh.wikipedia.org/wiki/教父获奖记录",
         "snippet": "教父获三项奥斯卡奖"},
        {"index": 3, "title": "无正文条目",
         "fullurl": "https://zh.wikipedia.org/wiki/空",
         "snippet": "   "},
    ]
    tool = build_web_search_tool(_ENV, "wikipedia", transport=_mediawiki_transport(pages))
    hits, error = web_search(tool, "《教父》获奖")
    assert error == ""
    assert [h.url for h in hits] == [
        "https://zh.wikipedia.org/wiki/教父获奖记录",
        "https://zh.wikipedia.org/wiki/教父_(电影)",
    ]
    assert hits[0].title == "教父获奖记录"
    assert hits[0].text == "教父获三项奥斯卡奖"
    assert all(h.source == "wikipedia" for h in hits)


def test_web_search_wikipedia_cleans_site_prefix_from_producer_query():
    """生产检索词带 site: 前缀（为支持该语法的供应商保留）：维基百科
    工具负责清洗（实测 srsearch 带 site: 零命中），入口无须感知。"""
    transport = _mediawiki_transport([])
    tool = build_web_search_tool(_ENV, "wikipedia", transport=transport)
    hits, error = web_search(
        tool, "site:baike.baidu.com《教父》获奖记录", include="baike.baidu.com")
    assert error == "" and hits == []
    body = transport.calls[0]["body"]
    assert "site%3A" not in body
    assert "gsrsearch=site" not in body
    assert "%E3%80%8A%E6%95%99%E7%88%B6%E3%80%8B" in body  # 《教父》 保留


# ---------- 结果归一（归一层的边角，用假工具） ----------

def test_web_search_defaults_source_to_web():
    tool = _FakeTool([{"title": "t", "url": "https://c/1", "content": "正文"}])
    hits, _ = web_search(tool, "q")
    assert hits[0].source == "web"


def test_web_search_dedupes_by_url_and_skips_non_dict():
    tool = _FakeTool([
        {"title": "A", "url": "https://dup/1", "content": "第一次"},
        {"title": "A 副本", "url": "https://dup/1", "content": "第二次"},
        "不是对象",
        None,
        {"title": "B", "url": "https://dup/2", "content": "另一条"},
    ])
    hits, _ = web_search(tool, "q")
    assert [h.url for h in hits] == ["https://dup/1", "https://dup/2"]
    assert hits[0].text == "第一次"  # 先到者胜


def test_web_search_dedupes_by_title_and_text_when_url_missing():
    tool = _FakeTool([
        {"title": "同名", "content": "同一段正文"},
        {"title": "同名", "content": "同一段正文"},
    ])
    hits, _ = web_search(tool, "q")
    assert len(hits) == 1 and hits[0].url == ""


def test_web_search_skips_blank_and_non_string_text():
    tool = _FakeTool([
        {"title": "空", "url": "https://e/1", "content": "   "},
        {"title": "非字符串", "url": "https://e/2", "content": {"x": 1}},
        {"title": "好", "url": "https://e/3", "content": "正文"},
    ])
    hits, _ = web_search(tool, "q")
    assert [h.url for h in hits] == ["https://e/3"]


def test_web_search_truncates_text_to_800_chars():
    tool = _FakeTool([{"title": "t", "url": "https://long/1", "content": "奖" * 1000}])
    hits, _ = web_search(tool, "q")
    assert len(hits[0].text) == 800


def test_web_search_handles_none_items():
    tool = _FakeTool(None)
    hits, error = web_search(tool, "q")
    assert hits == [] and error == ""


# ---------- 参数与失败语义 ----------

def test_web_search_passes_query_and_max_results_to_tool():
    transport = _bocha_transport([])
    tool = build_web_search_tool(_ENV, "bocha", transport=transport)
    web_search(tool, "《夺冠》获奖", max_results=6)
    body = transport.calls[0]["body"]
    assert body["query"] == "《夺冠》获奖"
    assert body["count"] == 6


def test_web_search_default_max_results():
    transport = _bocha_transport([])
    tool = build_web_search_tool(_ENV, "bocha", transport=transport)
    web_search(tool, "q")
    assert transport.calls[0]["body"]["count"] == DEFAULT_MAX_RESULTS


def test_web_search_baidu_default_max_results():
    transport = _baidu_transport([])
    tool = build_web_search_tool(_ENV, "baidu", transport=transport)
    web_search(tool, "q")
    assert transport.calls[0]["body"]["resource_type_filter"][0]["top_k"] == \
        DEFAULT_MAX_RESULTS


def test_web_search_returns_error_instead_of_raising():
    tool = build_web_search_tool(_ENV, "baidu", transport=_failing_transport())
    hits, error = web_search(tool, "q")
    assert hits == []
    assert "Invalid token" in error


def test_web_search_missing_api_key_returns_error():
    """密钥缺失属配置问题：工具返回 ok=False，入口转成 error 字符串。"""
    bare = Settings(baidu_search_api_key="", bocha_search_api_key="")
    tool = build_web_search_tool(bare, "bocha", transport=_bocha_transport([]))
    hits, error = web_search(tool, "q")
    assert hits == []
    assert "未配置" in error


def test_web_search_bad_payload_returns_error():
    tool = build_web_search_tool(
        _ENV, "bocha", transport=_failing_transport(200, {"code": 500, "msg": "限额"}))
    hits, error = web_search(tool, "q")
    assert hits == []
    assert "限额" in error


def test_web_search_empty_results_is_not_an_error():
    tool = build_web_search_tool(_ENV, "bocha", transport=_bocha_transport([]))
    hits, error = web_search(tool, "q")
    assert hits == [] and error == ""


def test_web_search_error_has_fallback_when_tool_gives_none():
    """工具失败却没说原因时，用 "<工具名> 搜索失败" 兜底，error 永不为空串。"""

    class _SilentFailure:
        name = "silent_search"

        def execute(self, params):
            return ToolResult(tool=self.name, ok=False)

    hits, error = web_search(_SilentFailure(), "q")
    assert hits == []
    assert error == "silent_search 搜索失败"


def test_search_provider_httpx2_lazy_import_red_line(monkeypatch):
    """注入 transport 全程不 import httpx2（懒导入红线，同 test_tools）。"""
    monkeypatch.delitem(sys.modules, "httpx2", raising=False)
    bocha = build_web_search_tool(
        _ENV, "bocha", transport=_bocha_transport(
            [{"name": "t", "url": "https://x/1", "summary": "正文"}]))
    baidu = build_web_search_tool(
        _ENV, "baidu", transport=_baidu_transport(
            [{"title": "t", "url": "https://x/1", "content": "正文"}]))
    wikipedia = build_web_search_tool(
        _ENV, "wikipedia", transport=_mediawiki_transport(
            [{"index": 1, "title": "t", "fullurl": "https://x/1", "snippet": "正文"}]))
    for tool in (bocha, baidu, wikipedia):
        hits, error = web_search(tool, "q")
        assert error == "" and len(hits) == 1
    assert "httpx2" not in sys.modules
