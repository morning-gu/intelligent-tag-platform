"""探针：为 GT 第二轮复核的 8 部无映射影片校验中文百科候选词条。

复用 build_baike_titles 的三道校验：openapi 卡片 desc 含年份 → wapbaike
词条页可抓 → 确认 cn_title。
"""
import json
import re
import ssl
import sys
import urllib.parse
import urllib.request

CTX = ssl.create_default_context()
CTX.check_hostname = False
CTX.verify_mode = ssl.CERT_NONE

OPENAPI = ("https://baike.baidu.com/api/openapi/BaikeLemmaCardApi"
           "?scope=103&format=json&appid=379020&bk_key={key}&bk_length=600")

CANDIDATES = {
    "tt0071315": ("Chinatown (1974)", "1974",
                  ["唐人街", "唐人街（1974年电影）", "唐人街 电影", "唐人街（美国1974年电影）"]),
    "tt0099653": ("Ghost (1990)", "1990",
                  ["人鬼情未了", "人鬼情未了（电影）", "人鬼情未了（1990年电影）", "幽灵"]),
    "tt0105695": ("Unforgiven (1992)", "1992",
                  ["不可饶恕", "不可饶恕（电影）", "不可饶恕（1992年电影）", "豪情盖天"]),
    "tt0107822": ("The Piano (1993)", "1993",
                  ["钢琴课", "钢琴课（1993年电影）", "钢琴课和她的情人", "钢琴别恋"]),
    "tt0112641": ("Casino (1995)", "1995",
                  ["赌城风云", "赌城风云（1995年电影）", "赌国风云", "赌城风云 电影"]),
    "tt0363771": ("The Chronicles of Narnia: The Lion, the Witch and the Wardrobe (2005)", "2005",
                  ["纳尼亚传奇", "纳尼亚传奇（电影）", "纳尼亚传奇：狮子、女巫和魔衣柜",
                   "纳尼亚传奇1：狮子、女巫和魔衣柜", "魔衣柜"]),
    "tt0454876": ("Life of Pi (2012)", "2012",
                  ["少年派的奇幻漂流", "少年派的奇幻漂流（电影）", "少年Pi的奇幻漂流"]),
    "tt0976051": ("The Reader (2008)", "2008",
                  ["朗读者", "朗读者（电影）", "生死朗读", "朗读者（2008年电影）"]),
}


def openapi_lookup(keyword):
    url = OPENAPI.format(key=urllib.parse.quote(keyword))
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(req, timeout=10, context=CTX) as resp:
            return json.loads(resp.read()) or None
    except Exception:
        return None


def page_ok(cn_title):
    url = "https://wapbaike.baidu.com/item/" + urllib.parse.quote(cn_title)
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(req, timeout=12, context=CTX) as resp:
            raw = resp.read(20000).decode("utf-8", "ignore")
        return "_百度百科" in raw
    except Exception:
        return False


def main():
    for tt, (en, year, cands) in CANDIDATES.items():
        hit = None
        for cand in cands:
            data = openapi_lookup(cand)
            if not data or not data.get("title"):
                continue
            desc = data.get("desc") or ""
            if year not in desc:
                continue
            hit = (cand, data["title"], desc)
            break
        if hit:
            cand, lemma, desc = hit
            ok = page_ok(lemma)
            print(f"{tt} {en[:40]}: -> {lemma}（候选={cand}）page_ok={ok}")
            print(f"    desc: {desc[:80]}")
        else:
            print(f"{tt} {en[:40]}: 全部候选未命中年份校验")


if __name__ == "__main__":
    main()
