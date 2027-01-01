"""确定性 Mock LLM 客户端：测试与冒烟用，零网络、零随机源。

与阶段 1 的 MockEmbedder 对应：无 random 模块、跨进程确定，全部行为由
sha256 哈希驱动。按 prompt 内容识别三种模式（与任务 8 runner 的组装咬合；
模式 A（封闭提取 v4 契约）已随 Phase 5 legacy 臂退役，2026-12-16——
closed 生成统一走模式 D 的评分腿 prompt（system/user 消息结构），v4
形态 prompt 不再分流）：
- 模式 B（开放生成，2026-12 远端重写）：二阶段全片档（prompt 以
  `## 二阶段` 起头）走 `_open_generation(text, film=True)` 产出「多线
  叙事」候选，单场档走 film=False 产出「情感张力/人物冲突/情绪对峙」
  候选（含 desc/dir/scenes/reason，场景行解析与评分腿同锚
  `- scene_id：`——2027-01 统一材料渲染层；角色级
  `_open_character_generation` 解析 `目标角色：` 节角色行与
  `- scene_id：` 场景块首行（单角色材料，二期 Task 5 切换））；
  开放评分走 `_open_scoring_output`（解析 `## 待评估标签` 节逐标签
  产出 relevance/semantics/value_scores 复合契约）；
- 模式 C（联网搜索）：prompt 首行即 `## 联网搜索标签生成` 标志节；v2 起
  逐目录二分——分类目录（含 `## 分类规则` 节）按候选行 tag_id + 片名哈希
  确定性选中，新词目录（含 `## 新词生成规则` 节）按片名哈希确定性产出
  含届次/年份数字的目录主题模拟名称（目录名取自 prompt 的目标目录节，
  不与任何特定目录主题绑定）。v6 增量（关键字检索 + 引用取证，两标志
  节互不为 v5 前缀）：`## 联网搜索关键字生成` 固定返回「目录名+记录/
  名单」两条关键字；`## 联网搜索标签归纳` 按 `- 标签：` 清单行 + `- [n]`
  资料行数确定性产出带引用的归纳行（第一个标签必产出、其余按哈希，
  泛化值写「第N届模拟{标签名}奖」，末位标签补一条无引用行覆盖过滤路径）。
- 模式 D（scorer 评分腿，材料渲染方案 Task 5 起 system/user 消息结构；
  闭环多腿评分腿的生成契约——closed 的另一契约是下方整库直选臂）：
  prompt 含「# 标签列表」（user 末尾候选块）且 system 评分标准段以
  「评分标准（1-5）：」起头（五槽模板随材料渲染方案 Task 6 退役删除
  ——评分腿唯此一形态）→ 平契约
  {"tags": [{tag_id, score, reason}]} 全量打分（候选全 tag_id 皆元素，
  无跳过）；分数哈希键 scorer_rel|{run_id}|{tag_id}（relevance 腿）/
  scorer_evi|{leg}|{run_id}|{tag_id}（证据腿，leg 由 system 角色段
  「仅根据…」子句的模态词判别：场景描述→desc、关键帧→visual、台词→
  dialogue；relevance 角色段无「仅根据」）；score>=3 的 reason 引用
  _parse_scenes 的真实 scene_id，无场景行时钳低到 2（哈希键追加
  |noscene）——平契约 require_scene_ref 解析门槛的镜像（score>=3 须引
  scene_id）。
- 整库直选对照臂（闭环评测，2026-12-20；模式 B/C/D 之外的独立分流）：
  prompt 含「# 选择标准」且「# 标签列表」（评分腿的 stand 锚是
  「评分标准（1-5）：」，互斥）→ `_direct_output` 从标签块按哈希键
  direct|{run_id}|{tag_id} 升序选前 K 个（K 取目标段「最能代表这部
  作品的 N 个标签」），理由引用 _parse_scenes 的真实 scene_id（键
  direct_scene|{run_id}|{tag_id}），无场景行时省略括号。

场景证据（Task 6，模式 D）：解析 prompt 中的场景行——新旧两种格式都
认：旧 `- {scene_id} [{start_ms}-{end_ms}] {description}`（scorer 的
legacy relevance_material / assemble._render_content_text / Cver 材料
组装）与新 `- scene_id：{sid}`（materials.py 渲染层的场景块首行），
score>=3 的 reason 按哈希键 scorer_scene|{run_id}|{tag_id} 确定性选一条
场景行引用——时间区间由 producer 从内容中补齐；演示/冒烟模式下证据链
完整、evidence_coverage 非零；prompt 无场景行（如 title-only 空内容
测试）时钳低分数、省略场景引用（v5 合法形态）。

哈希风格与 MockEmbedder 一致（前 8 hex / 0x100000000）；打分与证据
选取用不同哈希键。
"""
from __future__ import annotations

import hashlib
import json
import re

from tagplatform.capabilities.llm.client import LLMResponse

# 旧格式场景行（legacy relevance_material / assemble._render_content_text
# / Cver 材料组装，逐字对齐）：`- {scene_id} [{start_ms}-{end_ms}]
# {description}`；scene_id 取 \S+（候选行首词后跟 " |" 而非 " ["，两类行
# 格式天然互斥，互不误配）
_SCENE_LINE_RE = re.compile(r"^- (\S+) \[(\d+)-(\d+)\] (.+)$", re.MULTILINE)
# 新格式场景块首行（materials.py 渲染层，spec §5/§6 逐字）：`- scene_id：
# {sid}`——两空格缩进的字段行/台词 bullets 行首带空格不匹配 ^-，候选行
# （- tag_id：…）前缀不同，互不误配；时间区间不渲染（start/end 记 0）
_SCENE_BLOCK_RE = re.compile(r"^- scene_id：(\S+)$", re.MULTILINE)
# 模式 D 标签列表行（tag_block 渲染「# 标签列表」节内的候选块，全角冒号
# 与场景行/审核行格式互斥）
_CLOSED_TAG_RE = re.compile(r"^- tag_id：(\S+) 标签名称：(.+)$", re.MULTILINE)
# 证据核验请求（services/generation/closed/confidence.py 的 Cver 自拼
# 材料）：CLOSED_VERIFICATION_PROMPT 正文 + 判定表。核验 prompt 含场景行
# 但无评分腿节头锚，与模式 D 天然互斥（判别在前仅为口径清晰）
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

    旧格式行由装配层 assemble._render_content_text 组装（逐字对齐），
    时间戳还原为 int；新格式行由 materials.py 场景块首行组装（时间区间
    不渲染 → 记 0，时间由 producer 从内容补齐）。两类行互斥不重复计数
    （同一段 prompt 混排时两类都出）。"""
    scenes = [{"scene_id": sid, "start_ms": int(start), "end_ms": int(end),
               "description": desc}
              for sid, start, end, desc in _SCENE_LINE_RE.findall(text)]
    scenes.extend({"scene_id": sid, "start_ms": 0, "end_ms": 0,
                   "description": ""}
                  for sid in _SCENE_BLOCK_RE.findall(text))
    return scenes


def _closed_verify_output(text: str, messages: list[dict]) -> dict:
    """closed Cver 核验（v2 模态两维）：确定性三模态判定输出。

    分流前提：prompt 含 _CLOSED_VERIFY_MARKER（"## 证据核验" 节只出现在
    核验消息中，与模式 D 的评分腿锚（评分标准段/「# 标签列表」）天然
    互斥）。输出新契约 modalities
    JSON：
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


# 评分腿 prompt 的判别锚。「# 标签列表」节由 scorer 的 user 末尾候选块
# 渲染（tag_block 多目录候选块，节内自带 `## 候选标签` 节头）；stand 锚
# = system 评分标准段节头「评分标准（1-5）：」（材料渲染方案的
# system/user 消息结构——五槽模板退役后评分腿唯此一形态）。「# 输入
# 数据」在 user 起头、候选块在 user 末尾——闭环多腿评分契约；closed 的
# 另一生成契约是直选分支（_DIRECT_* 锚，判别在前）。
_SCORER_GOAL_HEADER = "# 目标"  # 直选缓删分支（_direct_output）的目标节锚
_SCORER_STAND_HEADER = "评分标准（1-5）："
_SCORER_TAGS_HEADER = "# 标签列表"
# 证据腿判别（材料渲染方案 Task 5）：relevance 角色段无「仅根据」子句、
# 证据段有——「仅根据」到首个「，」的子句里的模态词 → 腿名（顺序即判定
# 优先序；兜底 desc 保确定性）。词表与 templates.SCORER_ROLE_* 常量族
# 手抄对齐，tests/test_closed_scorer.py 设 11 常量逐条漂移锁。
_SCORER_LEG_CLAUSE_TOKENS = (("场景描述", "desc"), ("关键帧", "visual"),
                             ("台词", "dialogue"))


def _scorer_leg_of_role(role: str) -> str:
    """system 角色段 → 腿名（"rel"=relevance，否则证据腿名）。

    判别契约（spec §9.4）：relevance 角色段不含「仅根据」；证据段以
    「仅根据…，检索支持或反驳候选标签的证据…」句式限定本腿模态——取
    「仅根据」之后到首个「，」的子句，按 _SCORER_LEG_CLAUSE_TOKENS 顺序
    判模态词，全不命中兜底 desc（确定性）。
    """
    if "仅根据" not in role:
        return "rel"
    clause = role.partition("仅根据")[2].partition("，")[0]
    for token, leg in _SCORER_LEG_CLAUSE_TOKENS:
        if token in clause:
            return leg
    return "desc"


# 整库直选 prompt 的判别锚（templates.DIRECT_STAND_HEADER /
# DIRECT_CONTENT_HEADER 手抄逐字对齐——沿 _SCORER_*_HEADER 先例：锚点用
# 字面常量，不 import templates；tests 设漂移锁）。「# 选择标准」与评分腿
# 的 stand 锚互斥，直选分流置于评分腿之前。
_DIRECT_STAND_HEADER = "# 选择标准"
_DIRECT_CONTENT_HEADER = "# 影视内容"
# 目标段里的选中数量（templates.DIRECT_GOAL 的「最能代表这部作品的 {k}
# 个标签」渲染后的形态）
_DIRECT_K_RE = re.compile(r"最能代表这部作品的 (\d+) 个标签")


def _scorer_output(text: str, run_id: str) -> dict:
    """模式 D：scorer 评分腿输出（平契约 {tag_id, score, reason}，全量打分）。

    分流前提：prompt 含「评分标准（1-5）：」且「# 标签列表」（_extract_text
    已拼 system+user——system 评分标准段 + user 末尾候选块）。候选行 =
    `_CLOSED_TAG_RE` 解析「# 标签列表」之后的全文（候选块在 user 末尾，
    无结束节头；重试注记的「1.101、2.102」序号文本不匹配该行格式，天然
    不污染）——**每个候选 tag_id 恰一个元素**（拍板 1 全量打分契约：
    解析端按候选清单完整性校验，缺元素即整批拒绝，故 mock 无按 tag_id
    抽签跳过、闭环必须模范契约——退役的模式 A 曾以 ~40% 概率抽签）。

    - 腿判别：system 角色段（「评分标准（1-5）：」之前的全文）经
      `_scorer_leg_of_role`——无「仅根据」→ relevance 腿，分数键
      `scorer_rel|{run_id}|{tag_id}`；有 → 证据腿（「仅根据…，」子句
      模态词判 leg），键 `scorer_evi|{leg}|{run_id}|{tag_id}`。
    - reason：`mock 判定理由：{tag_id}（{scene_id}）`——score>=3 时引用
      `_parse_scenes` 解析的真实 scene_id（`scorer_scene|…` 键确定性选
      一）。无场景行时省略括号并钳低 score 至 2（键追加 `|noscene` 保
      哈希流独立）——require_scene_ref 的镜像：parse_unified_output 对
      score>=3 强制 scene_id 引用，mock 不合规会被自己的输出反噬。
    """
    role = text.partition(_SCORER_STAND_HEADER)[0]
    section = text.partition(_SCORER_TAGS_HEADER)[2]
    scenes = _parse_scenes(text)
    leg = _scorer_leg_of_role(role)
    prefix = (f"scorer_rel|{run_id}|" if leg == "rel"
              else f"scorer_evi|{leg}|{run_id}|")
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


def _direct_output(text: str, run_id: str) -> dict:
    """整库直选对照臂：从标签块按哈希确定性选出 K 个标签。

    分流前提：prompt 含「# 选择标准」且「# 标签列表」（与评分腿的 stand
    锚「评分标准（1-5）：」互斥）。候选 tag_id = `_CLOSED_TAG_RE` 解析
    「# 标签列表」到「# 影视内容」节（tag_block 多目录候选块渲染，与
    评分腿同款行格式）；
    K 取目标段（# 目标…# 选择标准）里「最能代表这部作品的 N 个标签」，
    取不到按 0（产出空数组——与解析端「数量 = K」契约仍相符）。

    - 选取：按哈希键 `direct|{run_id}|{tag_id}` 升序取前 K 个，输出顺序
      即 mock 的「相关程度从高到低」；哈希键只掺 run_id 与 tag_id，同一
      run 下选择稳定，换 run 换选择。
    - 理由：`mock 直选理由：{tag_id}（{scene_id}）`——场景按
      `direct_scene|{run_id}|{tag_id}` 从 `_parse_scenes` 的真实场景行里
      确定性选一条（与评分腿同一取法），无场景行时省略括号。
    """
    goal = (text.partition(_SCORER_GOAL_HEADER)[2]
            .partition(_DIRECT_STAND_HEADER)[0])
    section = (text.partition(_SCORER_TAGS_HEADER)[2]
               .partition(_DIRECT_CONTENT_HEADER)[0])
    match = _DIRECT_K_RE.search(goal)
    k = int(match.group(1)) if match else 0
    scenes = _parse_scenes(text)
    ranked = sorted(
        (tag_id for tag_id, _tag_name in _CLOSED_TAG_RE.findall(section)),
        key=lambda tag_id: _hash_unit(f"direct|{run_id}|{tag_id}"))
    items = []
    for tag_id in ranked[:k]:
        reason = f"mock 直选理由：{tag_id}"
        if scenes:
            scene = scenes[int(_hash_unit(
                f"direct_scene|{run_id}|{tag_id}") * len(scenes))]
            reason = f"mock 直选理由：{tag_id}（{scene['scene_id']}）"
        items.append({"tag_id": tag_id, "reason": reason})
    return {"tags": items}


def _candidate_ids_from_block(text: str) -> list[str]:
    """「# 候选标签」节（LLM 召回/重排共用候选块节头，闭环策略化）→
    tag_id 列表（tag_block 渲染，行格式与 _CLOSED_TAG_RE 同款）。"""
    section = (text.partition("# 候选标签")[2]
               .partition("# 影视内容")[0])
    return [tag_id for tag_id, _name in _CLOSED_TAG_RE.findall(section)]


def _llm_recall_output(text: str, run_id: str) -> list:
    """LLM 召回无 reason 契约（闭环策略化 T4）：裸 id 数组——哈希序=
    mock 的相关度序，全量返回（[lo, k] 区间截断在解析端）。"""
    ranked = sorted(_candidate_ids_from_block(text),
                    key=lambda tag_id: _hash_unit(
                        f"llm_recall|{run_id}|{tag_id}"))
    return ranked


def _rerank_output(text: str, run_id: str) -> dict:
    """LLM 重排契约（闭环策略化 T5/T6）：{"tags": [{tag_id, reason}]}——
    哈希序=mock 的相关度序；k 取 goal 段「最相关的 N 个标签」（解析端
    数量契约 [min_n, k] 不截断超配，mock 侧自行截到 k）。"""
    ranked = sorted(_candidate_ids_from_block(text),
                    key=lambda tag_id: _hash_unit(
                        f"llm_rank|{run_id}|{tag_id}"))
    match = re.search(r"最相关的 (\d+) 个标签", text)
    k = int(match.group(1)) if match else len(ranked)
    return {"tags": [{"tag_id": tag_id, "reason": f"mock 重排理由：{tag_id}"}
                     for tag_id in ranked[:k]]}


def _open_generation(text, film):
    ids = _SCENE_BLOCK_RE.findall(text)
    directory = re.search(r"^## 目标目录\n- (.+)$", text, re.M)
    if not directory or not ids:
        return {"tags":[]}
    names = ["多线叙事"] if film else ["情感张力","人物冲突","情绪对峙"]
    if film:
        reason = f"场景{'、'.join(ids[:2])}中的人物关系和情节推进"
        return {"tags":[dict(tag=name, desc=f"以{name}为核心的影视叙事表现手法", dir=directory[1],
                             reason=reason)
                        for name in names]}
    return {"tags":[dict(tag=name, desc=f"以{name}为核心的影视叙事表现手法", dir=directory[1],
                         scenes=[sid], reason="场景中的人物关系和情节推进")
                    for sid in ids for name in names]}


def _open_character_generation(text):
    """角色级生成（二期 Task 5 单角色材料）：解析 `目标角色：` 节行（统一
    材料的目标角色行 `- {name}：…`，节内连续行解析避免误吞出场场景块的
    `- scene_id：` 行）与 `_SCENE_BLOCK_RE` 场景块——每角色 × 每目录一行，
    reason 引用前两个场景 id；出场场景块不足 2 个时返回空（生成侧
    MIN_CHARACTER_EVIDENCE_SCENES 门槛的镜像）。"""
    ids = _SCENE_BLOCK_RE.findall(text)
    target_section = text.partition("目标角色：\n")[2]
    char_names = []
    for line in target_section.splitlines():
        name = re.match(r"^- ([^：\n]+)：", line)
        if not name:
            break
        char_names.append(name.group(1))
    dir_section = text.split("## 目标目录", 1)[1] if "## 目标目录" in text else ""
    dirs = re.findall(r"^- (.+)$", dir_section, re.M)
    if not char_names or not dirs or len(ids) < 2:
        return {"tags": []}
    rows = []
    for name in char_names:
        for path in dirs:
            rows.append(
                dict(
                    character=name,
                    tag="重信守诺",
                    desc="在多场情境中坚持兑现承诺的人物特质",
                    dir=path,
                    reason=f"角色在{ids[0]}和{ids[1]}中均体现出稳定的行为倾向",
                )
            )
    return {"tags": rows}


def _open_quality_scoring_output(text):
    rows = []
    for block in re.split(r"^- 候选编号：", text.split("## 待评估标签")[-1], flags=re.M)[1:]:
        num = int(block.splitlines()[0].strip())
        rows.append(
            dict(
                id=num,
                semantics=dict(score=4 if "通用释义：" in block else None, reason="名称与目录定义匹配"),
                presentation=dict(score=4, reason="具有区分度"),
                search=dict(score=4, reason="具有区分度"),
                recommendation=dict(score=4, reason="具有区分度"),
            )
        )
    return {"reviews": rows}


def _open_scoring_output(text):
    ids = re.findall(r"^- 场景：([^\s（]+)", text, re.M)
    rows = []
    for block in re.split(r"^- 标签：", text.split("## 待评估标签")[-1], flags=re.M)[1:]:
        name = block.splitlines()[0]
        evidence = ids[:1] if "取证层级：scene" in block else ids[:2]
        rows.append(dict(tag=name, relevance=dict(score=5,reason="场景支持 "+"、".join(evidence))))
    return {"reviews":rows}


def _open_character_scoring_output(text):
    ids = re.findall(r"^- 场景：([^\s（]+)", text, re.M)
    evidence = ids[:2]
    rows = []
    for block in re.split(r"^- 候选编号：", text.split("## 待评估标签")[-1], flags=re.M)[1:]:
        num = int(block.splitlines()[0].strip())
        rows.append(
            dict(
                id=num,
                relevance=dict(score=5, reason="场景支持 " + "、".join(evidence)),
            )
        )
    return {"reviews": rows}


def _open_scene_scoring_output(text):
    ids = set(re.findall(r"^- 场景：([^\s（]+)", text, re.M))
    rows = []
    for block in re.split(r"^- 候选编号：", text.split("## 待评估标签")[-1], flags=re.M)[1:]:
        num = int(block.splitlines()[0].strip())
        match = re.search(r"^\s*- 对应场景：(\S+)$", block, re.M)
        evidence = [match[1]] if match and match[1] in ids else []
        rows.append(dict(id=num, relevance=dict(score=5,reason="场景支持 "+"、".join(evidence))))
    return {"reviews":rows}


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


# ---- v6（关键字检索 + 引用取证）分支 ----

# v6 两种调用的分流标志（services/generation/websearch/prompts.py 的
# WEBSEARCH_KEYWORD_MARKER / WEBSEARCH_SUMMARY_MARKER 逐字对齐；capabilities
# 不得反向依赖 services，故常量就地复制）。注意均不以 v5 标志节
# （「## 联网搜索标签生成」）为前缀，分支天然互斥。
_WEBSEARCH_KEYWORD_MARKER = "## 联网搜索关键字生成"
_WEBSEARCH_SUMMARY_MARKER = "## 联网搜索标签归纳"
# v6 目录标签清单行（prompts.V6_TAG_LINE_TEMPLATE 渲染，逐字对齐解析）：
# `- 标签：{tag_id}｜{tag_name}｜{tag_type}｜{description}`
_V6_TAG_LINE_RE = re.compile(r"^- 标签：(.+?)｜(.+?)｜(.+?)｜(.*)$", re.MULTILINE)
# 检索资料行（prompts._hit_line 渲染）：`- [n] 标题｜摘要（链接）`
_V6_HIT_LINE_RE = re.compile(r"^- \[\d+\]", re.MULTILINE)


# ---- v7（function calling 智能体）分支 ----

# v7 分流标志（prompts.WEBSEARCH_V7_MARKER 逐字对齐，就地复制同上）
_WEBSEARCH_V7_MARKER = "## 联网搜索智能体"


def _title_of(text: str) -> str:
    """从 prompt 文本取片名（「## 影片」节的《…》行，v7 分流用）。"""
    match = _WEBSEARCH_TITLE_RE.search(text)
    return match.group(1) if match else ""


def _websearch_v7_messages(messages: list[dict], title: str) -> dict:
    """v7 智能体轮次输出：无 role=tool 消息 → 发起一次 bocha_search 调用；
    有 → 交稿（按标签清单行产出，第一个标签引 [1]）。

    - 首轮（消息里只有初始 user）：返回 tool_calls（bocha_search，
      query =《片名》+目录名+获奖名单——目录名取自首条消息的目标目录节），
      raw 信封 finish_reason="tool_calls"（与真实端点形状一致）；
    - 检索轮（有 role=tool 消息）：从 role=tool 消息内容里数 `- [n]` 资料
      行；无资料行按空产出（模型口径：资料里没有依据不产出）；有资料行
      时从首条 user 消息的 `- 标签：` 清单行确定性产出——第一个标签必
      产出（理由引 [1]），其余按 `_hash_unit("websearch-v7|" + 片名 +
      tag_id) < 0.5` 决定，泛化值写「第N届模拟{标签名}奖」（v6 归纳同款）。
    """
    initial = str(messages[0]["content"])
    tool_messages = [m for m in messages if m.get("role") == "tool"]
    dir_match = _WEBSEARCH_DIR_RE.search(initial)
    dir_name = dir_match.group(1) if dir_match else ""
    if not tool_messages:
        return {"tool_calls": [{
            "id": "mock-tool-1",
            "type": "function",
            "function": {
                "name": "bocha_search",
                "arguments": json.dumps(
                    {"query": f"《{title}》{dir_name}获奖名单"},
                    ensure_ascii=False),
            },
        }]}
    tool_text = "\n".join(str(m.get("content")) for m in tool_messages)
    hit_count = len(_V6_HIT_LINE_RE.findall(tool_text))
    if hit_count == 0:
        return {"tags": []}
    rows: list[dict] = []
    tags = _V6_TAG_LINE_RE.findall(initial)
    for index, (tag_id, tag_name, tag_type, _description) in enumerate(tags):
        key = "websearch-v7|" + title + tag_id
        name = tag_name
        if tag_type == "val_generalized":
            name = f"第{20 + int(_hash_unit(key) * 40)}届模拟{tag_name}奖"
        if index == 0 or _hash_unit(key) < 0.5:
            rows.append({"tag_id": tag_id, "tag_name": name,
                         "reason": f"模拟依据[1]"})
    return {"tags": rows}


def _websearch_v6_keywords(text: str) -> dict:
    """v6 关键字生成：目录名 +「记录 / 名单」两个关键字（确定性）。

    目录名取 prompt 的目标目录节（_WEBSEARCH_DIR_RE）；真实模型按 prompt
    规则产出 2-5 个关键字，mock 固定两条即可驱动「一条关键字检索一次」
    的 producer 路径。
    """
    dir_match = _WEBSEARCH_DIR_RE.search(text)
    dir_name = dir_match.group(1) if dir_match else ""
    return {"keywords": [f"{dir_name}记录", f"{dir_name}名单"]}


def _websearch_v6_summary(text: str) -> dict:
    """v6 标签归纳：按标签清单行 + 资料行数确定性产出。

    - 有资料行时第一个标签必产出（理由引 [1]），其余标签按
      `_hash_unit("websearch-v6|" + 片名 + tag_id) < 0.5` 决定是否产出；
    - 泛化值标签的 tag_name 写 `第{N}届模拟{标签名}奖`（N 由同一哈希采样
      20–59 届）——覆盖「实际值 ≠ 泛化标签名」的解析口径；
    - 产出理由按行序循环引用资料编号（第一个标签恒引 [1]），producer 的
      「每条标签证据只取其引用资料」路径因此有非 [1] 的引用可测；
    - 最后一个标签额外按同一哈希 < 0.35 产出一条理由不含引用的行——
      被 parse_websearch_summary 以「未引用有效资料」过滤，覆盖过滤路径；
    - 无资料行时返回空数组（prompt 规则：资料里没有依据不产出）。
    """
    match = _WEBSEARCH_TITLE_RE.search(text)
    title = match.group(1) if match else ""
    hit_count = len(_V6_HIT_LINE_RE.findall(text))
    if hit_count == 0:
        return {"tags": []}
    rows: list[dict] = []
    tags = _V6_TAG_LINE_RE.findall(text)
    for index, (tag_id, tag_name, tag_type, _description) in enumerate(tags):
        key = "websearch-v6|" + title + tag_id
        name = tag_name
        if tag_type == "val_generalized":
            name = f"第{20 + int(_hash_unit(key) * 40)}届模拟{tag_name}奖"
        if index == 0 or _hash_unit(key) < 0.5:
            ref = (index % hit_count) + 1
            rows.append({"tag_id": tag_id, "tag_name": name,
                         "reason": f"模拟依据[{ref}]"})
        if index == len(tags) - 1 and _hash_unit(key) < 0.35:
            rows.append({"tag_id": tag_id, "tag_name": name,
                         "reason": "模拟无引用依据"})
    return {"tags": rows}


class MockLLMClient:
    """确定性伪 LLM：哈希即输出，测试与 mock 配置专用。

    能力位 `zero_network = True`：开放管线构造 judge/verify 阶段客户端时按
    能力探测（getattr，而非 isinstance 本类）决定"复用传入客户端还是按阶段
    参数另建真实客户端"——管线因此不 import 测试替身的类型，任何声明该
    能力位的零网络客户端都适配。
    """

    zero_network = True

    def __init__(self, model: str = "mock-1"):
        self.model = model

    def complete(self, messages: list[dict], run_id: str,
                 json_mode: bool = True) -> LLMResponse:
        text = _extract_text(messages)
        first_message = str(messages[0]["content"])
        body = _extract_text(messages[1:])
        if first_message.startswith(("## 一阶段标签生成任务","## 二阶段标签生成任务")):
            out = _open_generation(body, first_message.startswith("## 二阶段"))
        elif first_message.startswith("## 角色级标签生成任务"):
            out = _open_character_generation(body)
        elif first_message.startswith("## 开放标签纯文本质量评分"):
            out = _open_quality_scoring_output(body)
            for row in out["reviews"]:
                if "仅评语义准确性" in first_message:
                    for key in ("presentation", "search", "recommendation"):
                        row.pop(key)
                elif "仅评标签价值" in first_message:
                    row.pop("semantics")
                if "影片衍生热梗" in first_message:
                    row.pop("recommendation", None)
        elif first_message.startswith("## 开放标签角色级评分"):
            out = _open_character_scoring_output(body)
        elif first_message.startswith("## 开放标签场景级评分"):
            out = _open_scene_scoring_output(body)
        elif first_message.startswith("## 开放标签评分"):
            out = _open_scoring_output(body)
        elif first_message.startswith("## 候选语义判重"):
            out = {"groups": []}
        elif first_message.startswith("## 相似度复核"):
            pairs = re.findall(r"^- 候选标签：(.+)\n  - 已有标签：(.+)$",body,re.M)
            out = {"results":[dict(candidate=a,same=a==b) for a,b in pairs]}
        elif _CLOSED_VERIFY_MARKER in text:
            out = _closed_verify_output(text, messages)
        elif first_message.startswith(_WEBSEARCH_KEYWORD_MARKER):
            # v6 关键字生成（置于 v5 联网分支之前，两个标志节互不为前缀）
            out = _websearch_v6_keywords(text)
        elif first_message.startswith(_WEBSEARCH_V7_MARKER):
            # v7 智能体（function calling）：首轮发工具调用、检索轮交稿
            out = _websearch_v7_messages(messages, _title_of(text))
        elif first_message.startswith(_WEBSEARCH_SUMMARY_MARKER):
            # v6 标签归纳
            out = _websearch_v6_summary(text)
        elif first_message.startswith(_WEBSEARCH_MARKER):
            out = _websearch_output(text)
        elif "整体重排" in text:
            # LLM 重排契约（闭环策略化 T6）：「整体重排」为 RERANK_GOAL
            # 独有锚（评分/直选 prompt 均无此句）
            out = _rerank_output(text, run_id)
        elif "# 输出格式" in text and "JSON 数组" in text:
            # LLM 召回无 reason 契约（闭环策略化 T4/T6）：裸数组输出
            # 格式段独有「JSON 数组」字样（评分/直选为 JSON 对象）
            out = _llm_recall_output(text, run_id)
        elif _DIRECT_STAND_HEADER in text and _SCORER_TAGS_HEADER in text:
            # 整库直选对照臂（「# 选择标准」+「# 标签列表」双锚——与评分腿
            # 的 stand 锚「评分标准（1-5）：」互斥，置于评分腿分流之前）
            out = _direct_output(text, run_id)
        elif _SCORER_STAND_HEADER in text and _SCORER_TAGS_HEADER in text:
            # 评分腿双锚（system 评分标准段节头 + user 末尾候选块——五槽
            # 模板退役后评分腿唯此一形态）——闭环多腿评分腿的生成契约
            # （closed 的另一契约是上一分支的整库直选；模式 A 已退役，v4
            # 形态 prompt 落默认空输出）
            out = _scorer_output(text, run_id)
        else:
            out = {"tags": []}
        # v7 工具调用载荷只在 dict 契约分支出现；LLM 召回分支产出裸数组
        # （list.pop 不收 (key, default) 两参——f15c0a7 回归，2026-12-24 修）
        tool_calls = out.pop("tool_calls", None) if isinstance(out, dict) \
            else None
        content = json.dumps(out, ensure_ascii=False)
        usage = {"prompt_tokens": 100, "completion_tokens": 50}
        if tool_calls:
            # v7 工具调用轮：finish_reason="tool_calls"、tool_calls 进 message
            # （与真实端点的 FC 形状一致；content 空串）
            return LLMResponse(content="", usage=usage,
                               raw={"choices": [{"message": {"content": "",
                                                             "tool_calls": tool_calls},
                                                 "finish_reason": "tool_calls"}],
                                    "usage": usage, "mock": True},
                               ok=True, tool_calls=tool_calls, latency_ms=0)
        # raw 保留 OpenAI 信封形状（choices[0].message.content），与真实
        # 客户端成功响应结构一致，便于上层统一处理与调试对账
        return LLMResponse(content=content, usage=usage,
                           raw={"choices": [{"message": {"content": content},
                                             "finish_reason": "stop"}],
                                "usage": usage, "mock": True},
                           ok=True, latency_ms=0)
