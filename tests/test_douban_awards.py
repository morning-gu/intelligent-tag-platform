"""豆瓣获奖页直查工具的解析器与参数校验契约（零网络：fetch 注入）。"""
import pytest

from tagplatform.capabilities.tools.douban_awards import (
    DoubanAwardsTool,
    build_douban_awards_tool,
    make_douban_awards_tool,
    parse_award_page,
    resolve_slug,
)


def _stub_page(sections: list[tuple[str, list[tuple[str, str]]]]) -> str:
    """(分节名, [(类目, 获奖者)]) → 豆瓣 awards 页形状的 HTML。"""
    parts = ["<html><body>"]
    for name, entries in sections:
        parts.append(f"<h4>{name}</h4><ul>")
        for category, winner in entries:
            parts.append(f"<li><dt>{category}</dt><dd>{winner}</dd></li>")
        parts.append("</ul>")
    parts.append("</body></html>")
    return "".join(parts)


def test_resolve_slug_families_and_editions():
    assert resolve_slug("第42届金球奖") == ("golden-globes", 42)
    assert resolve_slug("第64届奥斯卡金像奖") == ("oscar", 64)
    assert resolve_slug("第70届威尼斯国际电影节") == ("venice", 70)
    assert resolve_slug("第46届戛纳电影节") == ("cannes", 46)
    assert resolve_slug("第41届柏林国际电影节") == ("berlinale", 41)
    # 届次含分隔空白也认
    assert resolve_slug("第 49 届金球奖") == ("golden-globes", 49)
    # 缺届次 / 未识别机构 → None
    assert resolve_slug("金球奖") is None
    assert resolve_slug("第42届圣丹斯电影节") is None


def test_execute_requires_award():
    tool = make_douban_awards_tool(fetch=lambda s, n: None)
    result = tool.execute({})
    assert not result.ok
    assert "award" in result.error


def test_execute_accepts_query_key_fallback():
    """模型偶发把参数名写成 query（与搜索腿同形，run-ee71 实测）：
    工具容错取 query 值，不让一次键名笔误白费一轮。"""
    page = _stub_page([("电影类", [("最佳影片", "《爱》")])])
    tool = make_douban_awards_tool(fetch=lambda s, n: page)
    result = tool.execute({"query": "第42届金球奖"})
    assert result.ok
    assert result.raw["award"] == "第42届金球奖"


def test_execute_unresolvable_award_error_guides_retry():
    """缺届次/机构未识别 → 错误文案列支持的机构（模型可换方向）。"""
    tool = make_douban_awards_tool(fetch=lambda s, n: None)
    result = tool.execute({"award": "金球奖"})
    assert not result.ok
    assert "届次" in result.error and "金球" in result.error


def test_execute_fetch_failure_returns_error():
    tool = make_douban_awards_tool(fetch=lambda s, n: None)
    result = tool.execute({"award": "第42届金球奖"})
    assert not result.ok
    assert "豆瓣获奖页抓取失败" in result.error
    assert "搜索工具" in result.error  # 指正改用搜索腿


def test_execute_returns_single_item_with_full_page():
    page = _stub_page([
        ("电影类", [
            ("最佳剧情片", "《爱》（第2"),
            ("剧情片最佳男主角", "摩根·弗里曼《逍遥法外》"),
        ]),
        ("其它奖项", [("终身成就奖", "某导演")]),
    ])
    tool = make_douban_awards_tool(fetch=lambda s, n: page)
    result = tool.execute({"award": "第40届金球奖"})
    assert result.ok
    assert len(result.items) == 1
    item = result.items[0]
    assert item["title"] == "豆瓣第40届金球奖获奖名单"
    assert item["url"] == "https://movie.douban.com/awards/golden-globes/40/"
    assert item["source"] == "douban_awards"
    assert "最佳剧情片：《爱》（第2" in item["content"]
    assert "终身成就奖：某导演" in item["content"]
    assert result.raw == {"award": "第40届金球奖", "slug": "golden-globes",
                           "edition": 40, "section_count": 2}


def test_parse_award_page_ignores_malformed_entries():
    """dt/dd 不成对的 li、无 h4 的散段、script 块都不进结果。"""
    page = (
        "<html><body>"
        "<script>var x = '<h4>伪节</h4>'</script>"
        "<h4>电影类</h4><ul>"
        "<li><dt>最佳影片</dt><dd>《爱》</dd></li>"
        "<li>没有 dt/dd 的条目</li>"
        "<li><dt>空类目</dt><dd></dd></li>"
        "</ul>"
        "<div>h4 之外的散落内容</div>"
        "</body></html>"
    )
    sections = parse_award_page(page)
    assert sections == [("电影类", ["最佳影片：《爱》"])]


def test_parse_award_page_unescapes_entities_and_collapses_ws():
    """HTML 实体还原（&amp; 等）+ 空白折叠；h4 首尾的「-」清理。"""
    page = (
        "<html><body>"
        "<h4>电影类 -</h4><ul>"
        "<li><dt>最佳音乐/喜剧片</dt><dd>《爱 &amp; 冰》&#39;临时</dd></li>"
        "</ul></body></html>"
    )
    sections = parse_award_page(page)
    assert sections == [("电影类",
                         ["最佳音乐/喜剧片：《爱 & 冰》'临时"])]


def test_make_and_build_factories():
    """make_* 带注入 fetch；build_* 走默认抓取腿（无 key 依赖）。"""
    assert isinstance(make_douban_awards_tool(fetch=lambda s, n: None),
                       DoubanAwardsTool)
    assert isinstance(build_douban_awards_tool(), DoubanAwardsTool)


@pytest.mark.parametrize("award,slug,edition", [
    ("第42届金球奖", "golden-globes", 42),
    ("第64届奥斯卡金像奖", "oscar", 64),
    ("第70届威尼斯国际电影节", "venice", 70),
])
def test_execute_url_by_family(award, slug, edition):
    """不同家族 → 对应 slug 的 URL（页桩按 slug 回显捕获）。"""
    seen: list[tuple[str, int]] = []

    def fetch(slug, edition):
        seen.append((slug, edition))
        return _stub_page([("电影类", [("最佳影片", "《爱》")])])

    tool = make_douban_awards_tool(fetch=fetch)
    result = tool.execute({"award": award})
    assert result.ok and seen == [(slug, edition)]
