"""评测/导入测试的共享 helper：被复制的夹件收编（diff 驱动，Task 7）。

沿 tests/library_fixture.py 先例（测试树内的非收集共享模块，文件名不匹配
test_*.py 不被 pytest 收集）。收编纪律：只收编**逐字相同**（或仅注释差）
的复制件；语义真实不同者留在各自测试模块（差异清单见 task-7 报告）。

- ``build_xlsx``——xlsx 字节流构造：test_excel_parse / test_api_imports /
  test_api_tags 三份逐字相同；
- ``_EVAL_DIRS`` / ``_EVAL_TAGS`` / ``_DISJOINT_TAGS`` / ``_eval_xlsx_bytes``
  / ``_eval_library``——迷你评测标签库族：原 test_closed_eval 单份定义、
  被 test_open_eval / test_websearch_eval / test_api_eval 跨模块 import。
  ``_EVAL_DIRS`` 在三模块各有一份、仅 description 文案不同——这里收编
  closed 款（即 ``_eval_xlsx_bytes`` 缺省一直所用的那份）；open/websearch
  各自的本地变体保留在其模块内；
- ``_SCENE_EVAL_DIRS`` / ``_SCENE_EVAL_TAGS`` / ``_scene_eval_library``
  ——场景级评测库族（scene-closed-eval Task 6）：目录 applicable_scope=
  "scene"、标签 t1/t2 复用 content 库同 id，scene 命名空间独立。
- ``_CHARACTER_EVAL_DIRS`` / ``_CHARACTER_EVAL_TAGS`` /
  ``_character_eval_library``——角色级评测库族（character-closed-eval
  Task 4）：目录 applicable_scope="character"、标签 t1/t2 复用 content
  库同 id，character 命名空间独立（与场景库族同构）。
- ``_UPSTREAM_TEMPLATE`` / ``_write_dataset``——迷你 MovieTags 数据集：
  test_open_eval / test_websearch_eval 两份逐字相同（仅 docstring 措辞差）。
  test_closed_eval 的单场景模板是真实差异，保留原样；``_write_dataset``
  恒写 gt/tag-categories.csv（id→名称/类别映射，四列首行对数据集扫描为
  畸形 → 自动跳过，不新增数据集）与 gt/websearch.csv（联网评测真值，
  经 ``_write_websearch_gt``——联网格式三列对闭环扫描同样畸形互斥）；
- ``_WS_DIRS`` / ``_WS_TAGS``——联网评测夹具库（两个 dir_online 目录 +
  三标签）：websearch 运行器与 API 用例共用的起跑库；
- ``_GateLLM``——闸门 LLM（阻塞全部 LLM 调用直至 gate 置位）：
  test_open_eval / test_websearch_eval 两份逐字相同。closed 的按片门控款、
  test_api_eval 的 hold/release 款门控行为不同，均保留原样。
"""

from __future__ import annotations

import io
import threading
from pathlib import Path

import openpyxl

from tagplatform.capabilities.llm import MockLLMClient


# ---------------------------------------------------------------- xlsx 构造


def build_xlsx(rows: list[list]) -> bytes:
    """用 openpyxl 现场构造 xlsx 字节流（首行为表头）。"""
    workbook = openpyxl.Workbook()
    worksheet = workbook.active
    for row in rows:
        worksheet.append(row)
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


# ---------------------------------------------------------------- 迷你评测标签库
# 三路径输入（数据层重构 Task 10）：起跑输入 = 标签库 xlsx（必填）+ gt 文件
# 路径（显式优先，dataset 推导兜底）+ 数据集根（可空回落 override/settings）；
# 评测链自 Task 10 起零 DB——库快照来自 library_from_xlsx 桥接，不再回落
# tag_catalog/tag_define。

# 评测迷你标签库：gt 标签 t1/t2/t7/t9 全部入库（交集非空），挂 content
# 级目录（挂载点恒解析为影片级，resolve_mount 不丢行）
_EVAL_DIRS = [
    {"dir_id": "dir_eval", "parent_id": None, "level": 1, "dir_name": "评测标签",
     "dir_type": "dir_static", "applicable_scope": "content",
     "description": "闭环评测单测用迷你目录", "aliases": []},
]
_EVAL_TAGS = [
    {"tag_id": tag_id, "dir_id": "dir_eval", "tag_name": name,
     "tag_type": "val_fixed", "description": "评测夹具标签", "status": "active"}
    for tag_id, name in (("t1", "悬疑"), ("t2", "动作"),
                         ("t7", "喜剧"), ("t9", "爱情"))
]
# 零交集库（Review Focus 2 夹具）：标签 id 全在 gt 之外
_DISJOINT_TAGS = [
    {"tag_id": "x1", "dir_id": "dir_eval", "tag_name": "零交集甲",
     "tag_type": "val_fixed", "description": "评测夹具标签", "status": "active"},
    {"tag_id": "x2", "dir_id": "dir_eval", "tag_name": "零交集乙",
     "tag_type": "val_fixed", "description": "评测夹具标签", "status": "active"},
]

# 场景级评测夹具库（scene-closed-eval Task 6）：目录 applicable_scope=
# "scene"，两标签 t1/t2 复用同 tag_id——scene 库的 tag 命名空间与 content
# 库独立，测试库直接用 t1/t2 即可
_SCENE_EVAL_DIRS = [
    {"dir_id": "dir_scene_eval", "parent_id": None, "level": 1,
     "dir_name": "场景标签", "dir_type": "dir_static",
     "applicable_scope": "scene",
     "description": "场景级闭环评测单测用迷你目录", "aliases": []},
]
_SCENE_EVAL_TAGS = [
    {"tag_id": tag_id, "dir_id": "dir_scene_eval", "tag_name": name,
     "tag_type": "val_fixed", "description": "场景评测夹具标签",
     "status": "active"}
    for tag_id, name in (("t1", "悬疑"), ("t2", "动作"))
]

# 联网评测夹具库（websearch v6）：两个 dir_online 目录——奖项（含一枚
# 泛化值标签，真值奖项名不进 mismatched 的对照面）+ 素材来源（全固定值，
# 真值名称必须落在 s1/s2 清单里）
_WS_DIRS = [
    {"dir_id": "dir_ws_award", "parent_id": None, "level": 1, "dir_name": "获奖情况/荣誉",
     "dir_type": "dir_online", "applicable_scope": "content", "description": "联网评测夹具：奖项", "aliases": []},
    {"dir_id": "dir_ws_source", "parent_id": None, "level": 1, "dir_name": "素材来源",
     "dir_type": "dir_online", "applicable_scope": "content", "description": "联网评测夹具：来源", "aliases": []},
]
_WS_TAGS = [
    {"tag_id": "g1", "dir_id": "dir_ws_award", "tag_name": "金鸡奖", "tag_type": "val_generalized",
     "description": "夹具泛化标签", "status": "active"},
    {"tag_id": "s1", "dir_id": "dir_ws_source", "tag_name": "小说改编", "tag_type": "val_fixed",
     "description": "夹具固定标签", "status": "active"},
    {"tag_id": "s2", "dir_id": "dir_ws_source", "tag_name": "原创剧本", "tag_type": "val_fixed",
     "description": "夹具固定标签", "status": "active"},
]


def _eval_xlsx_bytes(dirs=None, tags=None) -> bytes:
    """迷你评测标签库 xlsx 字节流（双表模板形制，三路径输入的库文件）。

    行内容与 _EVAL_DIRS/_EVAL_TAGS（或传入覆盖）同构：tag_id / 目录名逐字
    对齐，库装配走 library_from_xlsx 与生产同源。API 层用例把字节写盘作
    library_xlsx_path；服务层用例直接桥接成 TagLibrary 传入。
    """
    from tagplatform.services.tags.governance.excel import (
        DUAL_DIR_COLUMNS,
        DUAL_DIR_SHEET,
        DUAL_TAG_COLUMNS,
        DUAL_TAG_SHEET,
    )

    dir_list = _EVAL_DIRS if dirs is None else dirs
    tag_list = _EVAL_TAGS if tags is None else tags
    dir_name_by_id = {d["dir_id"]: d["dir_name"] for d in dir_list}
    workbook = openpyxl.Workbook()
    workbook.active.title = "填写说明"
    workbook.active.append(["模板说明：评测迷你库"])
    sheet = workbook.create_sheet(DUAL_DIR_SHEET)
    sheet.append(list(DUAL_DIR_COLUMNS))
    for d in dir_list:
        sheet.append([d["dir_id"], d.get("level"), None, d["dir_name"],
                      d.get("dir_type"), d.get("applicable_scope"),
                      d.get("description") or "", None])
    sheet = workbook.create_sheet(DUAL_TAG_SHEET)
    sheet.append(list(DUAL_TAG_COLUMNS))
    for t in tag_list:
        sheet.append([t["tag_id"], t["tag_name"],
                      dir_name_by_id.get(t["dir_id"]), t.get("tag_type"),
                      t.get("description") or "", None])
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def _eval_library(dirs=None, tags=None):
    """迷你评测库（xlsx 桥接同源）→ 内存 TagLibrary（服务层 start 的 library 形参）。"""
    from tagplatform.services.tags.library_xlsx import library_from_xlsx

    return library_from_xlsx(_eval_xlsx_bytes(dirs=dirs, tags=tags))


def _scene_eval_library():
    """场景级评测库（scene-scope 目录 + t1/t2）→ 内存 TagLibrary。"""
    return _eval_library(dirs=_SCENE_EVAL_DIRS, tags=_SCENE_EVAL_TAGS)


# 角色级评测夹具库（character-closed-eval Task 4）：与场景库族同构——
# 目录 applicable_scope="character"，两标签 t1/t2 复用同 tag_id（character
# 库的 tag 命名空间与 content/scene 库独立，测试库直接用 t1/t2 即可）
_CHARACTER_EVAL_DIRS = [
    {"dir_id": "dir_character_eval", "parent_id": None, "level": 1,
     "dir_name": "角色标签", "dir_type": "dir_static",
     "applicable_scope": "character",
     "description": "角色级闭环评测单测用迷你目录", "aliases": []},
]
_CHARACTER_EVAL_TAGS = [
    {"tag_id": tag_id, "dir_id": "dir_character_eval", "tag_name": name,
     "tag_type": "val_fixed", "description": "角色评测夹具标签",
     "status": "active"}
    for tag_id, name in (("t1", "悬疑"), ("t2", "动作"))
]


def _character_eval_library():
    """角色级评测库（character-scope 目录 + t1/t2）→ 内存 TagLibrary。"""
    return _eval_library(dirs=_CHARACTER_EVAL_DIRS, tags=_CHARACTER_EVAL_TAGS)


# ---------------------------------------------------------------- 迷你数据集
# open/websearch 款（两场景模板）。closed 款（单场景）见
# test_closed_eval.py 的本地 _write_dataset——模板内容真实不同，不合并。

_UPSTREAM_TEMPLATE = """{{
  "schema_version": "1.0",
  "asset": {{"asset_id": "{tt}", "asset_type": "movie", "title": "{title}"}},
  "content": {{
    "description": "一部测试影片的整体剧情描述。",
    "characters": [{{"character_id": "character_001", "name": "主角"}}],
    "scenes": [
      {{
        "scene_id": "scene_001", "start_ms": 0, "end_ms": 60000,
        "description": "两名人物在开场场景中发生激烈争执。",
        "dialogues": [
          {{"dialogue_id": "d1", "speak_id": "character_001", "text": "你好。",
             "start_ms": 1000, "end_ms": 2000}}
        ]
      }},
      {{"scene_id": "scene_002", "start_ms": 60000, "end_ms": 90000,
        "description": "两人再次相遇并解释冲突起因。"}}
    ]
  }}
}}
"""


def _write_websearch_gt(root: Path) -> Path:
    """写 gt/websearch.csv（联网评测真值，Task 7 新格式三列）：
    tt0000001/2 各两条（素材来源 + 获奖情况/荣誉），tt0000003–6 各一条
    素材来源（6 片数据集的熔断用例用）。获奖名称与 FakeWebSearchProducer
    的缺省 canned 对齐：tt0000001 全命中、tt0000002 届次差 20/21 不命中
    ——列表级 recall = (1+0+1+1)/4 = 0.75 由该差异钉死。"""
    gt = root / "gt"
    gt.mkdir(parents=True, exist_ok=True)
    rows = ["movieId,dirName,tagName",
            "tt0000001,素材来源,小说改编",
            "tt0000001,获奖情况/荣誉,第33届中国电影金鸡奖最佳故事片奖",
            "tt0000002,素材来源,原创剧本",
            "tt0000002,获奖情况/荣誉,第20届模拟金鸡奖最佳导演奖",
            "tt0000003,素材来源,原创剧本",
            "tt0000004,素材来源,原创剧本",
            "tt0000005,素材来源,原创剧本",
            "tt0000006,素材来源,原创剧本"]
    path = gt / "websearch.csv"
    path.write_text("\n".join(rows) + "\n", encoding="utf-8")
    return path


def _write_dataset(root: Path, *, six: bool = False) -> None:
    """内置夹具：迷你 MovieTags 数据集（gt 两份 + 影片内容 JSON）。

    gt/emotion.csv 三片 × 4 标签 + 畸形 bad.csv + data/<tt>/content.json
    （两场景模板；test_closed_eval.py 的 closed 款为单场景，模板不同故
    各自保留）；six=True 时 gt 与内容各扩到 6 片。恒写 gt/tag-categories.csv
    （GT 对比用 id→名称映射：t1/t2/t7 情感类不参与对比、t9 source_material、
    t11/t12 award——联网搜索 GT 对比夹具）；联网评测真值 gt/websearch.csv
    （联网格式三列，与闭环列表互不可见）随 _write_websearch_gt 落盘。
    """
    gt = root / "gt"
    gt.mkdir(parents=True)
    gt_ids = ["tt0000001", "tt0000002", "tt0000003"]
    if six:
        gt_ids += ["tt0000004", "tt0000005", "tt0000006"]
    rows = ["movieId,tagId,relevance"]
    for tt in gt_ids:
        for tag, rel in (("t1", "0.9"), ("t2", "0.4"), ("t7", "0.1"),
                         ("t9", "0.8")):
            rows.append(f"{tt},{tag},{rel}")
    (gt / "emotion.csv").write_text("\n".join(rows) + "\n", encoding="utf-8")
    (gt / "bad.csv").write_text("movieId,tagId\ntt0000001,t1\n",
                                encoding="utf-8")
    # GT 对比用 id→名称/类别映射（联网搜索评测 GT 段）：t1/t2/t7 情感类
    # 不参与对比、t9 source_material、t11/t12 award。tag-categories.csv
    # 与数据集扫描（*.csv 均带 movieId,tagId,relevance 首行）的碰撞安全：
    # 四列首行不合法 → scan 跳过，emotion 之外的用例不受影响。
    (gt / "tag-categories.csv").write_text(
        "tagId,tag,category,movies_rel_gt_0.4\n"
        "t1,悬疑,emotion,131\n"
        "t2,动作,emotion,121\n"
        "t7,喜剧,emotion,111\n"
        "t9,爱情,source_material,11\n"
        "t11,金棕榈奖,award,3\n"
        "t12,奥斯卡最佳影片,award,2\n",
        encoding="utf-8")
    entries = [("tt0000001", "A Movie"), ("tt0000002", "B Movie")]
    if six:
        entries += [("tt0000003", "C Movie"), ("tt0000004", "D Movie"),
                    ("tt0000005", "E Movie"), ("tt0000006", "F Movie")]
    data = root / "data"
    for tt, title in entries:
        movie_dir = data / tt
        movie_dir.mkdir(parents=True)
        (movie_dir / "content.json").write_text(
            _UPSTREAM_TEMPLATE.format(tt=tt, title=title), encoding="utf-8")
    _write_websearch_gt(root)


# ---------------------------------------------------------------- 闸门 LLM


class _GateLLM(MockLLMClient):
    """闸门 LLM（互斥用例的 closed 侧）：hold 后阻塞调用，保持 run 活跃；
    10s 未放行自恢复防挂死，放行后走 mock 正常完成。"""

    def __init__(self) -> None:
        super().__init__()
        self.gate = threading.Event()

    def complete(self, messages, run_id, json_mode=True):
        self.gate.wait(10)
        return super().complete(messages, run_id)
