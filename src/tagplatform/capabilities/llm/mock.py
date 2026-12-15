"""确定性 Mock LLM 客户端：测试与冒烟用，零网络、零随机源。

与阶段 1 的 MockEmbedder 对应：无 random 模块、跨进程确定，全部行为由
sha256 哈希驱动。按 prompt 内容识别四种模式（与任务 8 runner 的组装咬合）：
- 模式 A（封闭提取）：prompt 含 `## 候选标签` 节（ClosedTagProducer
  逐组再分批插入的候选标签块）→ 解析块内标签行（tag_id 从
  `- tag_id：... 标签名称：...` 行提取），按 sha256(run_id + tag_id) 以 ~40% 概率选中，输出 LLM 契约的
  v4 三键（tag_id/applicability:{score,reason}/strengths，strengths 为
  content/scene/frame 三模态节各含 score 与 evidences 场景 map；分数
  哈希键沿用 v3 字面量保跨版本分数连续）；
- 模式 B（开放生成）：固定返回 3 个候选（多线叙事/情感张力/视听风格），
  不含 tag_id（模式 B 的 tag_id 由匹配层赋，LLM 不产出）；
- 模式 C（联网搜索）：prompt 首行即 `## 联网搜索标签生成` 标志节；v2 起
  逐目录二分——分类目录（含 `## 分类规则` 节）按候选行 tag_id + 片名哈希
  确定性选中，新词目录（含 `## 新词生成规则` 节）按片名哈希确定性产出
  含届次/年份数字的目录主题模拟名称（目录名取自 prompt 的目标目录节，
  不与任何特定目录主题绑定）。
- 模式 D（scorer v5 腿，2026-12 拆分 Phase 1+2）：prompt 含「# 评分标准」
  且「# 标签列表」五段式节头（v4 模板无「# 评分标准」——互斥锚，判别在
  模式 A 之前：「# 标签列表」节内的多目录候选块自带 `## 候选标签` 节
  头，v4 标志与 v5 锚同场）→ 平契约 {"tags": [{tag_id, score, reason}]}
  全量打分（候选全 tag_id 皆元素，无 _SELECT_PROB 跳过）；分数哈希键
  scorer_rel|{run_id}|{tag_id}（relevance 腿）/
  scorer_evi|{leg}|{run_id}|{tag_id}（证据腿，leg 由 goal 节 modality_name
  词表判别）；score>=3 的 reason 引用 _parse_scenes 的真实 scene_id，
  无场景行时钳低到 2（哈希键追加 |noscene）——平契约 require_scene_ref
  解析门槛的镜像（score>=3 须引 scene_id）。

场景证据（Task 6）：两模式均解析 prompt 中的场景行（装配层
assemble._render_content_text 组装的 `- {scene_id} [{start_ms}-{end_ms}] {description}`），
每个输出标签按 sha256(evidence|{run_id}|{tag_id 或 tag_name}) 确定性选一条
场景行并将其描述作为 evidence 摘要——时间区间由 producer 从内容中补齐；
演示/冒烟模式下证据链完整、evidence_coverage 非零；prompt 无场景行
（如 title-only 空内容测试）时兜底为空 map（v4 合法形态）。

哈希风格与 MockEmbedder 一致（前 8 hex / 0x100000000）；选中、打分与证据
选取用不同哈希键。
"""
from __future__ import annotations

import hashlib
import json
import re

from tagplatform.capabilities.llm.client import LLMResponse

# 场景行格式（装配层 assemble._render_content_text 组装，逐字对齐）：
# `- {scene_id} [{start_ms}-{end_ms}] {description}`；scene_id 取 \S+（候选
# 行首词后跟 " |" 而非 " ["，两类行格式天然互斥，互不误配）
_SCENE_LINE_RE = re.compile(r"^- (\S+) \[(\d+)-(\d+)\] (.+)$", re.MULTILINE)
# 模式 A 标志节（ClosedTagProducer.produce 逐组分批插入候选标签块的标题）
_CLOSED_MARKER = "## 候选标签"
# 模式 A 候选标签行：`- tag_id：{id} 标签名称：{name}`（tag_block 渲染，
# 全角冒号，与场景行/审核行格式互斥）
_CLOSED_TAG_RE = re.compile(r"^- tag_id：(\S+) 标签名称：(.+)$", re.MULTILINE)
# 开放式生成（mtg 流水线）的标志串
_MTG_GEN_MARKER = "## 标签生成任务"
_OPEN_SCORING_MARKER = "## 开放标签评分"
# 相似度复核请求（services/generation/open/mtg/verify.py）：行格式同为全角竖线三段
_MTG_VERIFY_MARKER = "## 相似度复核"
# 标签描述补写请求（services/generation/open/mtg/descriptions.py）：行格式
# `- {tag}（归属目录：...）`，与生成/审核请求互斥
_MTG_DESC_MARKER = "## 通用释义"
# 证据核验请求（services/generation/closed/confidence.py）：CLOSED_TEMPLATE
# 正文 + 五级核验表；必须在 _CLOSED_MARKER 之前分流（核验 prompt 含场景行
# 无组 JSON，掉进模式 A 会破坏确定性）
_CLOSED_VERIFY_MARKER = "## 证据核验"
_VERIFY_LINE_RE = re.compile(r"^- (.+?)｜(.+?)｜(.*)$", re.MULTILINE)
# 联网搜索请求的标志节（services/generation/websearch/prompts.WEBSEARCH_MARKER
# 逐字对齐；capabilities 不得反向依赖 services，故常量就地复制）。v2 起逐
# 目录两种任务：分类任务（prompt 含「## 分类规则」节 + 候选行
# `- 候选标签：{tag_id}｜{name}`，同模块 SOURCE_LINE_TEMPLATE 渲染）输出
# tag_id；新词任务（prompt 含「## 新词生成规则」节）输出库外新词名称。
_WEBSEARCH_MARKER = "## 联网搜索标签生成"
_WEBSEARCH_CLASSIFY_MARKER = "## 分类规则"
_WEBSEARCH_SOURCE_RE = re.compile(r"^- 候选标签：(\S+)｜(.+)$", re.MULTILINE)
# 目标目录节（prompts._base_lines 组装，目录名独占一行）：新词名称嵌目录名
# 做目录通用产出，不与任何特定目录主题（奖项、素材来源等）写死
_WEBSEARCH_DIR_RE = re.compile(r"^## 目标目录\n(.+)$", re.MULTILINE)
# 选中概率阈值（~40%）
_SELECT_PROB = 0.4

# 开放生成固定三候选：名称 / 维度（中文五维名）/ 通用释义（desc 字段，
# 与真实模型一样"只解释这个词本身"，不掺本片剧情）
_OPEN_SEEDS = [
    ("多线叙事", "叙事", "以多条时间线并行推进的叙事结构"),
    ("情感张力", "情绪", "以人物关系中的紧张与拉扯营造的情绪强度"),
    ("视听风格", "风格", "以构图、色彩与剪辑形成的整体视听特征"),
]


def _extract_text(messages: list[dict]) -> str:
    """拼接消息中的全部文本（多模态 content parts；图像 part 无 text 键自然跳过）。"""
    parts = []
    for m in messages:
        c = m.get("content")
        if isinstance(c, str):
            parts.append(c)
        elif isinstance(c, list):
            parts.extend(p.get("text", "") for p in c if isinstance(p, dict))
    return "\n".join(parts)


def _hash_unit(key: str) -> float:
    """哈希 → 确定性 [0,1) 均匀值（sha256 前 8 hex，与 MockEmbedder 同风格）。"""
    h = hashlib.sha256(key.encode("utf-8")).hexdigest()
    return int(h[:8], 16) / 0x1_0000_0000


def _score_five_point(key: str) -> int:
    """哈希 → 4 或 5 分，确保 mock 闭环结果通过适用性门槛。"""
    return 4 + int(_hash_unit(key) * 2)


def _parse_scenes(text: str) -> list[dict]:
    """解析 prompt 中的全部场景行（无场景行 → []，title-only 兜底的前置）。

    行格式由装配层 assemble._render_content_text 组装（逐字对齐），时间戳还原为 int。"""
    return [{"scene_id": sid, "start_ms": int(start), "end_ms": int(end),
             "description": desc}
            for sid, start, end, desc in _SCENE_LINE_RE.findall(text)]


def _pick_evidence(scenes: list[dict], hash_key: str) -> list[dict]:
    """按 sha256(哈希键) 确定性选一条场景行作一元素证据卡（无场景行 → []）。

    哈希键 `evidence|{run_id}|{tag_id 或 tag_name}`（与选中/打分哈希键区分，
    互不耦合）；前 8 hex → [0,1) 均匀值按场景数分桶定位（[0,1) 严格小于 1，
    桶下标恒落在合法区间）。description 定为场景描述（Task 6 拍板）。
    """
    if not scenes:
        return []
    scene = scenes[int(_hash_unit(hash_key) * len(scenes))]
    return [{"scene_id": scene["scene_id"], "start_ms": scene["start_ms"],
             "end_ms": scene["end_ms"], "description": scene["description"]}]


def _closed_verify_output(text: str, messages: list[dict]) -> dict:
    """closed Cver 核验（v2 模态两维）：确定性三模态判定输出。

    分流前提：_CLOSED_VERIFY_MARKER 在 _CLOSED_MARKER 之前判（"## 证据
    核验" 节只出现在核验消息中）。输出新契约 modalities JSON：
    - content 恒 relevant（整体资产文本必在 prompt 中）；
    - scene 按场景行有无（_SCENE_LINE_RE 命中即相关）；
    - frame 按 messages 是否带图片 part（核验消息多模态时才有）；
    分值哈希采样 4/5（与旧口径等值，_score_five_point 确定性）。
    """
    content_part = messages[0]["content"]
    has_frame_parts = (isinstance(content_part, list)
                       and any(part.get("type") == "image_url"
                               for part in content_part
                               if isinstance(part, dict)))
    modalities: dict[str, dict] = {
        "content": {"r": 1, "sufficiency": "充分",
                    "t": _score_five_point("verify|content|" + text[:64]),
                    "v": _score_five_point("verify|v|content|" + text[:64])},
    }
    if _SCENE_LINE_RE.search(text):
        modalities["scene"] = {
            "r": 1, "sufficiency": "支持",
            "t": _score_five_point("verify|scene|" + text[:64]),
            "v": _score_five_point("verify|v|scene|" + text[:64])}
    if has_frame_parts:
        modalities["frame"] = {
            "r": 1, "sufficiency": "辅助",
            "t": _score_five_point("verify|frame|" + text[:64]),
            "v": _score_five_point("verify|v|frame|" + text[:64])}
    return {"modalities": modalities}


# 模式 A 契约的模态节数识别（消融 2027-01）：全量模板文案是
# 「content、scene、frame 三个模态节」，两栏模板是「content、scene
# 两个模态节」——两串天然互斥，MockLLM 借此判别输入档位并输出对应
# 模态集（两栏时不产 frame 节，与 parse 的两栏契约闭环）。
_CLOSED_THREE_MODALITIES_MARKER = "三个模态节"
_CLOSED_TWO_MODALITIES_MARKER = "两个模态节"


def _closed_output(text: str, run_id: str) -> dict:
    """模式 A：解析候选标签块，哈希采样选中项（确定性伪判定），逐标签附证据模态节。

    ClosedTagProducer 按目录分组、组内再分批，以 `## 候选标签` 节插入
    渲染后正文之前（tag_block 文本块，非 JSON）；一批一次调用，本函数
    单次只解析一个块——块内标签行即该批候选。场景行在
    content 节（候选块之后），对全文解析即可。v4 输出契约：元素为
    {tag_id, applicability:{score,reason}, strengths}——content/scene/
    frame 三模态节各含 score 与 evidences 场景 map（sid → 场景描述；
    哈希键带模态维度，三模态打分/取证据互不耦合）。**分数哈希键沿用
    v3 字面量**（applicability|…、evidence_strength|modality|…）——保
    分数连续性与同 run_id 重调确定性（Ccons=1.0 语义），仅输出形状换轨；
    无场景行（title-only）时 map 自然为空（v4 D3 合法形态）。

    v4 消融（2027-01）：按模板文案的模态节数识别档位——两栏模板
    （plot / plot_dialogue 档）只产 content/scene 两模态节；全量模板
    照常三模态。
    """
    # 候选块从标志节起到「## 影视内容」节前截止；关键帧 text part 在其后
    # （_extract_text 拼接全部文本 part），不影响块内行解析
    section = text.split(_CLOSED_MARKER, 1)[1].split("\n\n## 影视内容", 1)[0]
    scenes = _parse_scenes(text)
    no_frame = (_CLOSED_TWO_MODALITIES_MARKER in text
                and _CLOSED_THREE_MODALITIES_MARKER not in text)
    modalities = ("content", "scene") if no_frame else (
        "content", "scene", "frame")
    items = []
    for tag_id, _tag_name in _CLOSED_TAG_RE.findall(section):
        if _hash_unit(run_id + tag_id) >= _SELECT_PROB:
            continue
        strengths: dict[str, dict] = {}
        for modality in modalities:
            picked = _pick_evidence(
                scenes, f"evidence|{modality}|{run_id}|{tag_id}")
            strengths[modality] = {
                # 哈希键沿用 v3 键名（evidence_strength|…）：跨版本分数连续
                "score": _score_five_point(
                    f"evidence_strength|{modality}|{run_id}|{tag_id}"),
                "evidences": {item["scene_id"]: item["description"]
                              for item in picked},
            }
        items.append({
            "tag_id": tag_id,
            # 哈希键沿用 v3 键名（applicability|…）：同上，分数连续
            "applicability": {
                "score": _score_five_point(
                    f"applicability|{run_id}|{tag_id}"),
                "reason": f"mock 判定理由：{tag_id}",
            },
            "strengths": strengths,
        })
    # 键控契约对齐：与真实模型口径一致输出 {"tags": [...]}（空数组 =
    # 本批均不适用）
    return {"tags": items}


# scorer v5 五段式 prompt 的判别锚（templates.SCORER_TEMPLATE_TEXT 的
# 节头，逐字对齐——v4 模板无「# 评分标准」节头，Task 2 设计的互斥锚，
# 改文案不得动五节头。「# 标签列表」节由 tag_block 多目录候选块渲染，
# 节内自带 `## 候选标签` 节头，故 v5 判别必须在 _CLOSED_MARKER 之前）。
_SCORER_GOAL_HEADER = "# 目标"
_SCORER_STAND_HEADER = "# 评分标准"
_SCORER_TAGS_HEADER = "# 标签列表"
_SCORER_INPUT_HEADER = "# 输入数据"
# 证据腿判别词（SCORER_GOAL_EVIDENCE_CONTENT 的「评估证据的充分程度」
# ——relevance goal 无此短语）与 modality_name 三词表 → 腿名映射
_SCORER_EVIDENCE_MARKER = "证据的充分程度"
_SCORER_MODALITY_LEGS = (("场景描述", "desc"), ("场景台词", "dialogue"),
                         ("场景视觉", "visual"))


def _scorer_output(text: str, run_id: str) -> dict:
    """模式 D：scorer v5 腿输出（平契约 {tag_id, score, reason}，全量打分）。

    分流前提：prompt 含「# 评分标准」且「# 标签列表」（v4 模板无前者，
    互斥锚）。候选行 = `_CLOSED_TAG_RE` 解析「# 标签列表」到「# 输入数据」
    节（tag_block 多目录候选块渲染，标签行与 v4 同款格式）——**每个候选
    tag_id 恰一个元素**（拍板 1 全量打分契约：解析端按候选清单完整性
    校验，缺元素即整批拒绝，故 mock 无 _SELECT_PROB 跳过、闭环必须模范
    契约）。

    - 腿判别：goal 节（# 目标…# 评分标准）含「证据的充分程度」→ 证据腿
      （modality_name 词表判 leg，未知词表回退 desc 保确定性），分数键
      `scorer_evi|{leg}|{run_id}|{tag_id}`；否则 relevance 腿，键
      `scorer_rel|{run_id}|{tag_id}`。
    - reason：`mock 判定理由：{tag_id}（{scene_id}）`——score>=3 时引用
      `_parse_scenes` 解析的真实 scene_id（`scorer_scene|…` 键确定性选
      一）。无场景行时省略括号并钳低 score 至 2（键追加 `|noscene` 保
      哈希流独立）——require_scene_ref 的镜像：parse_unified_output 对
      score>=3 强制 scene_id 引用，mock 不合规会被自己的输出反噬。
    """
    goal = (text.partition(_SCORER_GOAL_HEADER)[2]
            .partition(_SCORER_STAND_HEADER)[0])
    section = (text.partition(_SCORER_TAGS_HEADER)[2]
               .partition(_SCORER_INPUT_HEADER)[0])
    scenes = _parse_scenes(text)
    if _SCORER_EVIDENCE_MARKER in goal:
        leg = next((name for token, name in _SCORER_MODALITY_LEGS
                    if token in goal), "desc")
        prefix = f"scorer_evi|{leg}|{run_id}|"
    else:
        prefix = f"scorer_rel|{run_id}|"
    items = []
    for tag_id, _tag_name in _CLOSED_TAG_RE.findall(section):
        score = (_score_five_point(prefix + tag_id) if scenes else
                 min(2, _score_five_point(prefix + tag_id + "|noscene")))
        reason = f"mock 判定理由：{tag_id}"
        if scenes and score >= 3:
            scene = scenes[int(_hash_unit(
                f"scorer_scene|{run_id}|{tag_id}") * len(scenes))]
            reason = f"mock 判定理由：{tag_id}（{scene['scene_id']}）"
        items.append({"tag_id": tag_id, "score": score, "reason": reason})
    return {"tags": items}


def _open_output(text: str, run_id: str) -> list[dict]:
    """模拟单场或全片候选，使用对应数量的场景证据。"""
    scene_ids = [scene["scene_id"] for scene in _parse_scenes(text)]
    round_id = run_id.rsplit(":", 1)[-1]
    scope = "film" if round_id == "film" or round_id.startswith("film-dir-") else "scene"
    if not scene_ids:
        scene_ids = re.findall(r"^场景 ID：(.+)$", text, re.MULTILINE)
    if scope == "film" and not scene_ids:
        scene_ids = re.findall(r'"scene_id": "([^"]+)"', text)
    evidence = scene_ids[:2] if scope == "film" else scene_ids[:1]
    directories = re.findall(r"^- ([^｜\n]+)｜[^\n]+$", text, re.MULTILINE)
    target = {"dir": directories[0]} if len(directories) == 1 else {}
    return [
        {"tag": name, "dimension": dimension, "scenes": evidence, "scope": scope,
         "desc": desc, "reason": f"模拟依据 #{index + 1}", **target}
        for index, (name, dimension, desc) in enumerate(_OPEN_SEEDS)
    ]


# 补写请求的候选行：`- {tag}（归属目录：{path}）`
_DESC_LINE_RE = re.compile(r"^- (.+?)（归属目录：(.+?)）$", re.MULTILINE)


def _desc_output(text: str) -> dict:
    """通用释义补写：按清单里的标签名回一条"以…为特征"的通用定义。"""
    items = []
    for tag, _dir in _DESC_LINE_RE.findall(text):
        name = tag.strip()
        items.append({"tag": name, "desc": f"以{name}为核心特征的表现方式"})
    return {"items": items}


def _verify_output(text: str) -> dict:
    """相似度复核：候选与库标签字面相同才算同一概念（确定性伪判定）。

    真实模型的判据是语义；mock 只按字面相等给 true，保证测试里
    "只有同名才替换"这条路径可预期。
    """
    results = [
        {"candidate": candidate.strip(),
         "same": candidate.strip() == library.strip()}
        for candidate, library, _cos in _VERIFY_LINE_RE.findall(text)
    ]
    return {"results": results}


def _open_scoring_output(text: str) -> dict:
    """模拟共用评分协议，按输入 ID 和取证层级返回独立评分。"""
    material, _, label_json = text.rpartition("\n\n## 待评估标签\n")
    labels, _ = json.JSONDecoder().raw_decode(label_json)
    scene_ids = re.findall(r"^- (\S+) \[\d+-\d+\]", material, re.MULTILINE)
    if not scene_ids:
        scene_ids = list(dict.fromkeys(re.findall(r"^〔关键帧〕(\S+) ", material, re.MULTILINE)))
    reviews = []
    for label in labels:
        evidence = [scene_id for scene_id in label["scene_ids"] if scene_id in scene_ids]
        if label["level"] != "scene" and len(evidence) < 2:
            evidence = scene_ids[:2]
        reviews.append({
            "id": label["id"],
            "relevance": {"score": 4 if evidence else None, "reason": "模拟场景依据"},
            "semantics": {"score": 3 if label["desc"] else None,
                          "reason": "模拟名称、释义和目录依据" if label["desc"] else "缺少释义"},
            "value_scores": {
                "presentation": {"score": 3, "reason": "模拟呈现依据"},
                "search": {"score": 3, "reason": "模拟搜索依据"},
                "recommendation": {"score": 3, "reason": "模拟推荐依据"},
            },
            "confidence": 0.9,
            "evidence_scene_ids": evidence,
        })
    return {"reviews": reviews}


def _quality_output(text: str) -> dict:
    material, _, label_json = text.rpartition("\n\n## 待评估标签\n")
    labels = json.loads(label_json)
    scenes = _parse_scenes(material)
    rows = [{
        "id": label["id"],
        "relevance": {"score": 4 if scenes else None, "reason": "模拟内容评分"},
        "semantics": {"score": 4 if label["desc"] else None, "reason": "模拟语义评分"},
        "value": {"score": 4 if scenes else None, "reason": "模拟标签价值评分"},
        "evidence": scenes[:1],
    } for label in labels]
    return {"tags": rows}


# 片名行（prompts 的「## 影片」节，独占一行；规则示例里的《夺冠》等行首
# 不是书名号，天然不误配）
_WEBSEARCH_TITLE_RE = re.compile(r"^《(.+?)》$", re.MULTILINE)


def _websearch_output(text: str) -> dict:
    """联网搜索 v2：按目录任务二分，片名哈希确定性产出。

    - 分类任务（prompt 含 `## 分类规则` 节）：只从 prompt 候选清单里取
      tag_id（与真实模型口径一致：库外名称不新造），输出 `{"tags": [...]}`；
    - 新词任务（prompt 含 `## 新词生成规则` 节）：按片名哈希产出 1–2 条
      含届次/年份数字的模拟名称——名称嵌 prompt 目标目录的目录名，本
      模式面向任意 dir_online 目录，不与特定目录主题绑定（v2 parse 已
      放宽为非硬性，但保持带数字风格与 prompt 规则相称）。

    哈希键只掺片名不掺目录名：换目录不改数值口径，测试期望值稳定。
    候选清单为空时 tags 自然为空数组。
    """
    match = _WEBSEARCH_TITLE_RE.search(text)
    title = match.group(1) if match else ""
    dir_match = _WEBSEARCH_DIR_RE.search(text)
    dir_name = dir_match.group(1) if dir_match else ""
    if _WEBSEARCH_CLASSIFY_MARKER in text:
        picked: list[str] = []
        for tag_id, _name in _WEBSEARCH_SOURCE_RE.findall(text):
            if _hash_unit("websearch|source|" + title + tag_id) < 0.3:
                picked.append(tag_id)
        return {"tags": [
            {"tag_id": tag_id, "reason": "模拟检索资料：候选清单匹配线索"}
            for tag_id in picked[:2]
        ]}
    names = [{
        "name": (f"第{20 + int(_hash_unit('websearch|edition|' + title) * 40)}届"
                 f"模拟{dir_name}年度盘点入选"),
        "reason": "模拟检索资料：目录相关线索",
    }]
    if _hash_unit("websearch|second|" + title) < 0.4:
        names.append({
            "name": (f"{2018 + int(_hash_unit('websearch|year|' + title) * 7)}年度"
                     f"模拟{dir_name}推选结果"),
            "reason": "模拟检索资料：目录相关线索",
        })
    return {"tags": names}


class MockLLMClient:
    """确定性伪 LLM：哈希即输出，测试与 mock 配置专用。

    能力位 `zero_network = True`：mtg 管线构造 judge/verify 阶段客户端时按
    能力探测（getattr，而非 isinstance 本类）决定"复用传入客户端还是按阶段
    参数另建真实客户端"——管线因此不 import 测试替身的类型，任何声明该
    能力位的零网络客户端都适配。
    """

    zero_network = True

    def __init__(self, model: str = "mock-1"):
        self.model = model

    def complete(self, messages: list[dict], run_id: str) -> LLMResponse:
        text = _extract_text(messages)
        first_message = str(messages[0]["content"])
        if first_message.startswith(_OPEN_SCORING_MARKER):
            out = _open_scoring_output(_extract_text(messages[1:]))
        elif first_message.startswith("## 标签质量评估"):
            out = _quality_output(text)
        elif first_message.startswith("## 候选语义判重"):
            out = {"groups": []}
        elif _MTG_VERIFY_MARKER in text:
            out = _verify_output(text)
        elif _MTG_DESC_MARKER in text:
            out = _desc_output(text)
        elif _CLOSED_VERIFY_MARKER in text:
            out = _closed_verify_output(text, messages)
        elif first_message.startswith(_WEBSEARCH_MARKER):
            out = _websearch_output(text)
        elif _SCORER_STAND_HEADER in text and _SCORER_TAGS_HEADER in text:
            # v5 双锚（v4 模板无「# 评分标准」）；须在 _CLOSED_MARKER 之前
            # ——「# 标签列表」节内的多目录候选块自带 `## 候选标签` 节头
            out = _scorer_output(text, run_id)
        elif _CLOSED_MARKER in text:
            out = _closed_output(text, run_id)
        else:
            out = _open_output(text, run_id)
        content = json.dumps(out, ensure_ascii=False)
        usage = {"prompt_tokens": 100, "completion_tokens": 50}
        # raw 保留 OpenAI 信封形状（choices[0].message.content），与真实
        # 客户端成功响应结构一致，便于上层统一处理与调试对账
        return LLMResponse(content=content, usage=usage,
                           raw={"choices": [{"message": {"content": content},
                                             "finish_reason": "stop"}],
                                "usage": usage, "mock": True},
                           ok=True)
