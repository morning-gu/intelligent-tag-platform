"""构建 tt → 百科中文词条名映射（百科直连检索实验的数据准备）。

三阶段：
  1. 百科 openapi 卡片接口直接用英文片名探测（部分音译名可解析，
     如 Vertigo→迷魂记），解析结果用影片年份校验；
  2. 未解析的交给 LLM 批量翻译成中文上映名，再经 openapi 用中文候选
     校验（desc 含年份）；
  3. 全部结果用 wapbaike 词条页抓取做最终可用性校验。

输出 gt-converted/baike-titles.csv：movieId,title_en,cn_title,resolve_via,
desc,year_ok,page_ok。翻译与校验都以影片年份为锚，可疑行人工复核。
"""

from __future__ import annotations

import csv
import json
import os
import re
import sys
import urllib.parse
import urllib.request
import ssl
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from tagplatform.capabilities.llm.client import OpenAIClient  # noqa: E402


def _load_dotenv() -> None:
    path = ROOT / ".env"
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip())


_load_dotenv()

RAW = ROOT / "data/outputs/eval/websearch/run-20261218-010610-bf4b/raw_results.json"
OUT = ROOT / "gt-converted/baike-titles.csv"

_CTX = ssl.create_default_context()
_CTX.check_hostname = False
_CTX.verify_mode = ssl.CERT_NONE

_OPENAPI = ("https://baike.baidu.com/api/openapi/BaikeLemmaCardApi"
            "?scope=103&format=json&appid=379020&bk_key={key}&bk_length=600")


def openapi_lookup(keyword: str) -> dict | None:
    url = _OPENAPI.format(key=urllib.parse.quote(keyword))
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(req, timeout=10, context=_CTX) as resp:
            data = json.loads(resp.read())
    except Exception:  # noqa: BLE001
        return None
    return data or None


def page_ok(cn_title: str) -> bool:
    url = "https://wapbaike.baidu.com/item/" + urllib.parse.quote(cn_title)
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(req, timeout=12, context=_CTX) as resp:
            raw = resp.read(20000).decode("utf-8", "ignore")
    except Exception:  # noqa: BLE001
        return False
    return "_百度百科" in raw


def year_ok(desc: str, year: str) -> bool:
    return bool(year) and bool(desc) and year in desc


def main() -> None:
    movies = json.loads(RAW.read_text())
    films = [(m["tt"], m["title"]) for m in movies]
    print(f"共 {len(films)} 部影片")

    rows: list[dict] = []
    pending: list[tuple[str, str, str]] = []  # (tt, title_en, year)
    for tt, title in films:
        year_match = re.search(r"\((\d{4})\)\s*$", title)
        year = year_match.group(1) if year_match else ""
        base = re.sub(r"\s*\(\d{4}\)\s*$", "", title).strip()
        resolved = None
        for candidate in (base, title, f"{base} 电影"):
            data = openapi_lookup(candidate)
            if not data or not data.get("title"):
                continue
            desc = data.get("desc") or ""
            if year and not year_ok(desc, year):
                continue
            resolved = (data["title"], desc, f"openapi:{candidate}")
            break
        if resolved:
            rows.append({"tt": tt, "title_en": title, "cn": resolved[0],
                         "desc": resolved[1], "via": resolved[2]})
        else:
            pending.append((tt, title, year))
    print(f"openapi 直接解析 {len(rows)} 部，待 LLM 翻译 {len(pending)} 部")

    if pending:
        llm = OpenAIClient("Qwen3.8-27B", temperature=0.1)
        listing = "\n".join(f"{tt}\t{title}" for tt, title, _ in pending)
        prompt = (
            "以下是英文电影片名（含年份）。请给出每部影片通行的中文上映名"
            "（中国大陆通行译名，不带年份、不带副标题括号），输出 JSON 对象，"
            "键为左侧的影片ID，值为中文片名字符串。只输出 JSON。\n\n" + listing)
        resp = llm.complete([{"role": "user", "content": prompt}], "baike-titles")
        if not resp.ok:
            raise SystemExit(f"LLM 翻译失败: {resp.raw.get('error')}")
        match = re.search(r"\{.*\}", resp.content, re.S)
        if not match:
            raise SystemExit("LLM 输出无 JSON")
        cn_map = json.loads(match.group(0))
        print(f"LLM 翻译返回 {len(cn_map)} 条")
        for tt, title, year in pending:
            cn = (cn_map.get(tt) or "").strip()
            if not cn:
                rows.append({"tt": tt, "title_en": title, "cn": "", "desc": "",
                             "via": "llm:empty"})
                continue
            data = openapi_lookup(cn)
            desc = (data or {}).get("desc") or ""
            ok = year_ok(desc, year) if data else False
            rows.append({"tt": tt, "title_en": title, "cn": cn, "desc": desc,
                         "via": f"llm:{'ok' if ok else 'year?'}"})

    for row in rows:
        row["page_ok"] = page_ok(row["cn"]) if row["cn"] else False
        row["year_ok"] = year_ok(row.get("desc") or "",
                                 re.search(r"\((\d{4})\)\s*$",
                                           row["title_en"]).group(1)
                                 if re.search(r"\((\d{4})\)\s*$",
                                              row["title_en"]) else "")

    OUT.parent.mkdir(parents=True, exist_ok=True)
    with OUT.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=["movieId", "title_en",
                                                "cn_title", "resolve_via",
                                                "desc", "year_ok", "page_ok"])
        writer.writeheader()
        for row in rows:
            writer.writerow({"movieId": row["tt"], "title_en": row["title_en"],
                             "cn_title": row["cn"], "resolve_via": row["via"],
                             "desc": row["desc"], "year_ok": row["year_ok"],
                             "page_ok": row["page_ok"]})

    n_ok = sum(1 for r in rows if r["cn"] and r["page_ok"])
    n_bad = [r for r in rows if not (r["cn"] and r["page_ok"])]
    print(f"\n完成：映射可用 {n_ok}/{len(rows)}；问题行 {len(n_bad)} 条：")
    for r in n_bad:
        print(f"  {r['tt']} {r['title_en']} -> 「{r['cn']}」 via={r['via']} "
              f"desc={r['desc'][:40]}")


if __name__ == "__main__":
    main()
