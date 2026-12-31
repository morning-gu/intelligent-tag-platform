"""Prompt 模板文案常量：本地化的唯一权威源（git 即版本机制）。

closed 生成模板（CLOSED_TEMPLATE_TEXT / CLOSED_TEMPLATE_NO_FRAME_TEXT
与双 retry hint）已随 Phase 5 legacy 臂退役删除（2026-12-16）——closed
生产器 builds_prompt=True，评分腿 prompt 在 services/generation/closed/
scorer.py 内自拼。材料渲染方案（2026-12-31）Task 4 已加各腿 system
常量族——SCORER_ROLE_* 角色定位段 11 条 + SCORER_STAND_RELEVANCE_SCENE/
CHARACTER 视角化评分标准（spec §9.4 逐字），system/user 消息结构切换
由 Task 5 接线；v5 五段式（SCORER_TEMPLATE_TEXT 五槽）退役在 Task 6
完成删除，过渡期两套并存（本任务只加不删）。本模块现余 SCORER_* 模板
族、DIRECT_* 直选对照臂模板族、CLOSED_VERIFICATION_PROMPT 与组装说明
常量。改文案 = 改常量 + 全量回归 + commit，git 历史即版本史。

SCORER_* 模板文本不得出现字面花括号——format 渲染是 str.format 语义，
字面花括号（JSON 示例等）请双写 {{ }} 转义（SCORER_FORMAT_SCENE_REF
与 SCORER_RETRY_HINT 的拼接例外见各常量注释）。
分层红线：本模块不得 import fastapi / sqlalchemy（无 DB 依赖是本地化的
全部意义）。
"""

# scorer v5（closed 评分架构重构 Phase 1+2，spec docs/
# 2026-12-14-closed-scorer-refactor-design.md §3/§4.3，拍板 2026-12-15）：
# 相关性与证据充分性两类 scorer 共用五段式模板，SCORER_TEMPLATE_TEXT
# 五槽（{goal}/{stand}/{tags}/{input}/{format}）注入差异化内容，文案逐字
# 取自 spec；材料渲染方案 Task 5 起 scorer 消息结构已切 system/user——
# MockLLM 判别锚改走 system 评分标准段节头「评分标准（1-5）：」+
# user「# 标签列表」（mock.py 注释），五段式仅过渡期存量（退役删除在
# Task 6，本任务只加不删）。Phase 1+2 只落内容级
# 文案（SCORER_GOAL_EVIDENCE_CONTENT 的 {modality_name} 是合法占位符，
# 由证据腿名注入——{content} 先例）；场景级 goal/format（spec §3.1/§3.5
# 场景级版）Phase 3 再加（YAGNI）。SCORER_FORMAT_SCENE_REF 是「内容级+
# 角色级」版（score>=3 须引用 scene_id），示例 JSON 花括号按模板红线双写
# 转义。SCORER_RETRY_HINT 含全量打分句（拍板 1），经 scorer 原文拼接
# （prompt + hint，不经 render_prompt 渲染），字面单花括号合法——原文
# 拼接款式（退役的 v4 双 retry hint 同款先例）。
SCORER_TEMPLATE_TEXT = "\n".join([
    "# 目标",
    "{goal}",
    "# 评分标准",
    "{stand}",
    "# 标签列表",
    "{tags}",
    "# 输入数据",
    "{input}",
    "# 输出要求",
    "{format}",
])

# 内容级相关性 goal（spec §3.1 相关性第一条）。
SCORER_GOAL_RELEVANCE_CONTENT = (
    "判断以下标签是否适用于该影视内容。这些标签用于描述整部作品的特征，"
    "请从全片视角评估标签与内容的相关程度。"
)

# 场景级/角色级相关性 goal（Phase 3，spec §3.1 原文）。三级文案
# 只在视角限定句不同，评分引擎其余四槽全部复用。
SCORER_GOAL_RELEVANCE_SCENE = (
    "判断以下标签是否适用于当前场景。这些标签用于描述特定场景中发生的"
    "特征，请基于当前场景的内容评估标签与该场景的相关程度。"
)

SCORER_GOAL_RELEVANCE_CHARACTER = (
    "判断以下标签是否适用于当前角色。这些标签用于描述特定角色的人设或"
    "性格特征，请基于当前角色的出场和表现评估标签与该角色的相关程度。"
)

# 场景级/角色级证据 goal（spec §3.2 原文；{modality_name} 注入同内容级
# ——词表 scorer._EVIDENCE_LEGS，角色级只出现「场景描述/场景台词」两腿）。
SCORER_GOAL_EVIDENCE_SCENE = (
    "从当前场景的{modality_name}中检索支持或反驳该标签的证据，评估证据的"
    "充分程度。"
)

SCORER_GOAL_EVIDENCE_CHARACTER = (
    "从该角色出场场景的{modality_name}中检索支持或反驳该标签的证据，"
    "评估证据的充分程度。"
)

# 输出要求（spec §3.5）：内容级+角色级要求 score>=3 引用 scene_id
# （角色级出场场景有多个，须定位到具体场景——SCORER_FORMAT_SCENE_REF
# 一份两用）；场景级输入只有当前场景，引用 scene_id 无定位意义，不要求
# 引用（分析报告 §7 场景级版，示例 reason 相应去掉场景前缀）。示例 JSON
# 花括号按模板红线双写转义。
SCORER_FORMAT_SCENE_NO_REF = (
    "只输出 JSON 对象，例如 {{\"tags\": [{{\"tag_id\": \"529\", \"score\": 4, "
    "\"reason\": \"场景中角色A与B的争执直接展现冲突特征\"}}]}}。"
    "tags 必须覆盖候选清单中的每一个标签：对每个 tag_id 都给出评分，"
    "不适用给低分，不得跳过；候选清单为空时才输出 {{\"tags\": []}}。"
    "每个 tag_id 恰好出现一次——已输出的标签不得重复。"
    "score 为 1-5 整数。reason 非空。只输出 JSON。"
)

# 内容级证据 goal（spec §3.1 证据第一条）；{modality_name} = 场景描述/
# 场景台词/场景视觉（Task 7 按腿 .format 注入）。
SCORER_GOAL_EVIDENCE_CONTENT = (
    "从全部场景的{modality_name}中检索支持或反驳该标签的证据，评估证据的"
    "充分程度。"
)

# 内容相关性评分标准（bullets = spec §3.2 逐字；节头 2026-12-31 统一为
# 「评分标准（1-5）：」——材料渲染方案视角化变体同构，v7 药方句红线：
# 判定 bullets 不动）。
SCORER_STAND_RELEVANCE = "\n".join([
    "评分标准（1-5）：",
    "- 1 = 标签与内容完全不相关：标签描述的特征在内容中不存在",
    "- 2 = 存在弱关联：内容中有与标签相关的对象或话题，但核心特征缺乏明确依据",
    "- 3 = 部分符合：标签的核心概念有明确依据，但非内容的主要特征",
    "- 4 = 高度符合：标签是内容的主要特征，具有明显的内容支撑",
    "- 5 = 完全符合：标签是内容的核心特征，贯穿全片或构成作品核心",
])

# relevance 评分标准附加段（题材类型判据细化，弱模型提升实验
# 2026-12-29）：relevance_prompt="genre" 时以 \n\n 拼在
# SCORER_STAND_RELEVANCE 之后（scorer.py 组装）。badcase 实锤：2df6 题材
# rel8 被 gate 杀 47 个、app=3 占 33——reason 同型「题材明确存在但非主导
# 被 3 分拦截」；细则 = 题材不互斥、成规模支撑即 4。文本无花括号（模板
# 红线）。
SCORER_STAND_GENRE_REFINE = "\n".join([
    "题材类型目录附加判定细则（适用于「题材类型」目录的标签）：",
    "- 题材标签不互斥：一部作品可以同时属于多个题材；",
    "- 只要该题材在作品中明确成立、有成规模或贯穿性的情节支撑，即应判 4",
    "——「该题材不是影片最突出的类型」不是降到 3 分的理由；",
    "- 仅当该题材只在个别片段零散出现、缺乏贯穿性依据时才判 3 分及以下。",
])

# 证据充分性评分标准（bullets = spec §3.2 逐字；节头 2026-12-31 统一为
# 「评分标准（1-5）：」，同 SCORER_STAND_RELEVANCE 口径），两条证据腿共用。
SCORER_STAND_EVIDENCE = "\n".join([
    "评分标准（1-5）：",
    "- 1 = 该模态无支持或反驳该标签的证据",
    "- 2 = 仅有间接或模糊关联，证据不足以支撑判定",
    "- 3 = 有明确证据，但非该模态的主要发现，证据较为局部",
    "- 4 = 该模态有直接且明显的支持证据，能有效支撑标签判定",
    "- 5 = 该模态证据充分且具有区分度，是判定该标签的核心依据",
])

# —— 各腿 system 角色定位段 + 视角化评分标准（材料渲染方案 Task 4，
# spec §9.4 逐字转录）：新 system/user 消息结构（Task 5 接线）的 system
# 三段 = 角色定位段 + 评分标准段 + 输出要求段；候选清单不进 system
# （user 末尾「# 标签列表」）。角色段是各腿 system prompt 的差异所在；
# 证据段以「仅根据…，检索支持或反驳候选标签的证据，并评估证据充分
# 程度。」句式限定本腿模态（末句圈禁跨模态证据）——「仅根据」子句是
# mock 判别依据。视角化评分标准 = SCORER_STAND_RELEVANCE 的视角词替换
# （内容→当前场景/目标角色），节头统一「评分标准（1-5）：」，判定
# bullets 逐字同构。本组文本均无花括号（模板红线）。

# 内容级 relevance 角色段（spec §9.4「内容级 relevance」小节第一段）。
SCORER_ROLE_CONTENT_RELEVANCE = (
    "你是影视内容标签评审员。判断候选标签是否适用于整部作品，从全片视角"
    "评估标签与内容的相关程度。"
)

SCORER_ROLE_CONTENT_EVIDENCE_DESC = (
    "你是影视内容证据评审员。仅根据全部场景的场景描述、氛围和地点，"
    "检索支持或反驳候选标签的证据，并评估证据充分程度。"
    "不要把台词或关键帧当作本腿证据。"
)

SCORER_ROLE_CONTENT_EVIDENCE_DIALOGUE = (
    "你是影视内容证据评审员。仅根据全部场景的台词，检索支持或反驳候选"
    "标签的证据，并评估证据充分程度。不要把场景描述或关键帧当作本腿"
    "证据。"
)

SCORER_ROLE_CONTENT_EVIDENCE_VISUAL = (
    "你是影视内容证据评审员。仅根据关键帧中的视觉信息，检索支持或反驳"
    "候选标签的证据，并评估证据充分程度。"
    "场景文本只用于定位 scene_id 和理解上下文，不能替代关键帧作为视觉"
    "证据。"
)

SCORER_ROLE_SCENE_RELEVANCE = (
    "你是影视场景标签评审员。判断候选标签是否适用于当前场景，基于当前"
    "场景的内容评估标签与该场景的相关程度。"
)

SCORER_ROLE_SCENE_EVIDENCE_DESC = (
    "你是影视场景证据评审员。仅根据当前场景的场景描述、氛围、地点、"
    "背景音乐和音频事件，检索支持或反驳候选标签的证据，并评估证据充分"
    "程度。不要把台词或关键帧当作本腿证据。"
)

SCORER_ROLE_SCENE_EVIDENCE_DIALOGUE = (
    "你是影视场景证据评审员。仅根据当前场景的台词，检索支持或反驳候选"
    "标签的证据，并评估证据充分程度。不要把场景描述或关键帧当作本腿"
    "证据。"
)

SCORER_ROLE_SCENE_EVIDENCE_VISUAL = (
    "你是影视场景证据评审员。仅根据当前场景的关键帧，检索支持或反驳"
    "候选标签的证据，并评估证据充分程度。"
    "场景文本只用于理解上下文，不能替代关键帧作为视觉证据。"
)

SCORER_ROLE_CHARACTER_RELEVANCE = (
    "你是影视角色标签评审员。判断候选标签是否适用于目标角色，基于该"
    "角色的出场、行为、选择、互动和台词，评估标签与该角色的相关程度。"
)

SCORER_ROLE_CHARACTER_EVIDENCE_DESC = (
    "你是影视角色证据评审员。仅根据目标角色出场场景的场景描述、氛围、"
    "地点和目标角色情绪，检索支持或反驳候选标签的证据，并评估证据充分"
    "程度。不要把台词或关键帧当作本腿证据。"
)

SCORER_ROLE_CHARACTER_EVIDENCE_DIALOGUE = (
    "你是影视角色证据评审员。仅根据目标角色出场场景的全部台词，检索"
    "支持或反驳候选标签的证据，并评估证据充分程度。台词包括目标角色与"
    "其他角色的互动，不要只看目标角色自己的发言。"
)

# 场景级 relevance 评分标准段（spec §9.4「场景级 relevance」小节：节头
# 统一 + 视角词「内容→当前场景」，bullets 与 SCORER_STAND_RELEVANCE
# 逐字同构）。场景级各腿输出要求用 SCORER_FORMAT_SCENE_NO_REF（Task 5）。
SCORER_STAND_RELEVANCE_SCENE = "\n".join([
    "评分标准（1-5）：",
    "- 1 = 标签与当前场景完全不相关：标签描述的特征在场景中不存在",
    "- 2 = 存在弱关联：场景中有与标签相关的对象或话题，但核心特征缺乏明确依据",
    "- 3 = 部分符合：标签的核心概念有明确依据，但非该场景的主要特征",
    "- 4 = 高度符合：标签是该场景的主要特征，具有明显的场景支撑",
    "- 5 = 完全符合：标签是该场景的核心特征，构成场景的主要内容或关键看点",
])

# 角色级 relevance 评分标准段（spec §9.4「角色级 relevance」小节：节头
# 统一 + 视角词「内容→目标角色」，bullets 与 SCORER_STAND_RELEVANCE
# 逐字同构）。
SCORER_STAND_RELEVANCE_CHARACTER = "\n".join([
    "评分标准（1-5）：",
    "- 1 = 标签与目标角色完全不相关：标签描述的特征在角色表现中不存在",
    "- 2 = 存在弱关联：角色表现中有与标签相关的迹象，但核心特征缺乏明确依据",
    "- 3 = 部分符合：标签的核心概念有明确依据，但非该角色的主要特征",
    "- 4 = 高度符合：标签是该角色的主要特征，具有明显的行为或台词支撑",
    "- 5 = 完全符合：标签是该角色的核心特征，贯穿多处表现并构成人物关键辨识点",
])

# 输出要求（spec §3.5 内容级版，含全量打分句——拍板 1）；示例 JSON 的
# 字面花括号双写转义（模板文本红线）。
SCORER_FORMAT_SCENE_REF = (
    "只输出 JSON 对象，例如 {{\"tags\": [{{\"tag_id\": \"529\", \"score\": 4, "
    "\"reason\": \"scene_003中角色A与B的争执直接展现冲突特征\"}}]}}。"
    "tags 必须覆盖候选清单中的每一个标签：对每个 tag_id 都给出评分，"
    "不适用给低分，不得跳过；候选清单为空时才输出 {{\"tags\": []}}。"
    "每个 tag_id 恰好出现一次——已输出的标签不得重复。"
    "score 为 1-5 整数。reason 非空，score>=3 时必须引用正文中已有的 "
    "scene_id，且必须使用与正文完全一致的形式（如 scene_010，不是 "
    "scene_10）；即使标签描述的是全片性特征（风格、氛围、基调），"
    "score>=3 的 reason 也必须挑选最具代表性的场景引用其 scene_id "
    "作为支撑。输出前自查：tags 元素数量与候选清单一致，无重复 "
    "tag_id，所引 scene_id 均与正文一致。只输出 JSON。"
)

# 统一重试提示（spec §4.3 文案，含「必须覆盖候选清单中的全部标签」
# 完整性句；v7 2026-12-16 追加防重复/格式句——真跑实锤的重复 tag 与
# 短 scene_id 两类违规在重试提示里给定向纠正）。
SCORER_RETRY_HINT = (
    "\n\n上一次输出不符合契约：顶层必须输出恰含 tags 键的 JSON 对象"
    ' {"tags": [...]}；每个元素含 tag_id（字符串）、score（1-5 整数）、'
    "reason（非空一句话理由）。tags 必须覆盖候选清单中的全部标签——对每个 "
    "tag_id 都给出评分，不适用给低分，不得跳过；每个 tag_id 恰好出现"
    "一次（已输出的不得重复，尚未输出的必须补齐）。引用场景必须使用"
    "与正文完全一致的 scene_id 形式（如 scene_010，不是 scene_10）。"
    "不要裸数组、解释文字或 Markdown 代码块。"
)

# 直选系模板族（历史命名：原整库直选对照臂 2026-12-20，直选已于
# 2026-12-29 退役——DIRECT_GOAL/STAND/STAND_HEADER/CONTENT_HEADER/
# RETRY_HEAD 现为 LLM 召回腿（llm_recall）与 LLM 重排腿（rank_strategies）
# 的共用文案，与 SCORER_* 同一管理方式；{k} 是唯一占位符。节头锚与
# 评分腿的锚「# 评分标准」互斥，改文案不得动节头）。
DIRECT_STAND_HEADER = "# 选择标准"
DIRECT_CONTENT_HEADER = "# 影视内容"

DIRECT_GOAL = (
    "从下方标签库中选出适用于该影视内容的标签。这些标签用于描述整部作品的"
    "特征，请从全片视角选出最能代表这部作品的 {k} 个标签，并按相关程度从"
    "高到低排序。"
)

# 选择标准（spec 逐字）：三档相关程度 + 优先级/去重/覆盖面一句。
DIRECT_STAND = "\n".join([
    "相关程度（从高到低）：",
    "- 完全符合：标签是内容的核心特征，贯穿全片或构成作品核心",
    "- 高度符合：标签是内容的主要特征，具有明显的内容支撑",
    "- 部分符合：标签的核心概念有明确依据，但非内容的主要特征",
    "优先选择相关程度高的标签；含义重复的标签只保留最贴切的一个，"
    "使 {k} 个标签尽量覆盖作品的不同方面。",
])

# 选择标准变体（情感氛围近义消歧，弱模型提升实验 2026-12-29）：仅
# llm_global 腿 prompt_variant="emotion_synonym" 消费（llm_recall.py）。
# 与 DIRECT_STAND 的唯一差异 = 末段：情感氛围目录豁免「含义重复只保留
# 一个」（badcase 实锤：单情绪选择使情感 rel8 的 58 个 miss 全部为纯池漏
# ——tense 在场而 melancholy/atmospheric 等并存情绪未入池）；其余目录
# 仍保留去重句。{k} 占位符与 DIRECT_STAND 同款。
DIRECT_STAND_EMO_SYNONYM = "\n".join([
    "相关程度（从高到低）：",
    "- 完全符合：标签是内容的核心特征，贯穿全片或构成作品核心",
    "- 高度符合：标签是内容的主要特征，具有明显的内容支撑",
    "- 部分符合：标签的核心概念有明确依据，但非内容的主要特征",
    "优先选择相关程度高的标签，使 {k} 个标签尽量覆盖作品的不同方面。",
    "「情感氛围」目录例外：作品的情绪基调多维并存（如既紧张又忧郁、既悬疑"
    "又压抑），该目录下含义相近的标签不要只保留一个——凡标签描述刻画的"
    "情绪在作品中有明确体现，都应纳入候选、按贴切程度从高到低排序；判断"
    "以标签描述为准，不要只看标签名称。其余目录含义重复的标签仍只保留"
    "最贴切的一个。",
])

# 重试前缀（组装器按「DIRECT_RETRY_HEAD + 上一次的错误消息 + 各腿尾段」
# 原文追加；错误消息原样拼接、不经 str.format——模型写进 tag_id 的花括
# 号不会被误读成占位符）。直选专属的 DIRECT_FORMAT/DIRECT_RETRY_TAIL/
# DIRECT_PROMPT_VERSION 已随 2026-12-29 退役删除（召回/重排腿各有自己的
# 格式与尾段）。
DIRECT_RETRY_HEAD = "\n\n上一次输出不符合契约，违规点："

# LLM 召回无 reason 契约（闭环策略化 2026-12-23 T4；机制移植自
# 2026-12-23 无 reason 召回臂实验——131 片 127 成功、输出 −81%、零质量
# 损失；区间话术重试恢复 13% 首轮拒答）。goal/stand 沿用 DIRECT_GOAL/
# DIRECT_STAND 原文（实验口径：仅换输出格式段）；节头沿用实验验证过的
# 「# 任务/# 选择标准/# 候选标签/# 影视内容/# 输出格式」（llm_recall
# 模块内定义）。{lo}=区间下限 ceil(0.8·k)。
LLM_RECALL_FORMAT = (
    "只输出一个 JSON 数组，形如 [\"529\", \"10011\", ...]。给出 {lo} 至 "
    "{k} 个元素，按相关程度从高到低排列；数量不足 {k} 个也可以，但至少"
    "给出 {lo} 个。元素必须是上方标签库中的 tag_id 字符串（每个 tag_id "
    "只出现一次），不要输出标签名、reason 或任何说明。只输出 JSON，"
    "不要解释文字或 Markdown 代码块。"
)
LLM_RECALL_RETRY_TAIL = (
    "。请重新输出：只输出一个 JSON 数组，元素为候选清单中的 tag_id "
    "字符串，给出 {lo} 至 {k} 个、按相关程度从高到低排列、不重复；"
    "数量不足 {k} 个也可以，但至少给出 {lo} 个。只输出 JSON。"
)

# LLM 重排契约（闭环策略化 2026-12-23 T5）：带 reason——重排腿 reason 是
# 合规锚+精度锚（分腿结论：去 reason 拒答 27.5% 顽固且 P@θ.2 显著
# −1.7pp，12-23 实验）；数量区间话术 = 12-23 修复轮 59/59 零失败口径。
# 输出形状沿用 DIRECT_FORMAT 的 {"tags":[{tag_id, reason}]}（解析复用
# parse_direct_output + min_count 区间）。goal 经 .format(k=…)、format
# 经 .format(k=…, min_n=…) 注入；JSON 示例花括号双写转义。
# 重排 goal/stand 按腿参数拆分重组（统一比较式重排腿 2026-12-25）：
# 引导句由输入域（input_domain）选择，判据节由判据（criterion）选择。
# RERANK_GOAL = LEAD_GATED + TASK_RELEVANCE 逐字节合成——REF 过门口径
# 文本不变红线。「整体重排」锚两判据共用（mock/测试桩按此分流）。
RERANK_LEAD_GATED = "下方候选标签已通过相关性门控，按相关性分数降序排列。"
RERANK_LEAD_POOL = "下方为召回得到的候选标签。"
RERANK_TASK_RELEVANCE = (
    "请通读影视内容，对全部候选做一次整体重排：选出与影片内容最相关的 "
    "{k} 个标签（用 tag_id 表示），按相关程度从高到低输出，并为每个标签"
    "给出 reason。")
RERANK_TASK_AUDIENCE = (
    "请通读影视内容，对全部候选做一次整体重排：选出普通观众最可能用来"
    "描述这部影片的 {k} 个标签（用 tag_id 表示），按观众认可度从高到低"
    "输出，并为每个标签给出 reason。")
RERANK_GOAL = RERANK_LEAD_GATED + RERANK_TASK_RELEVANCE
# 观众认可判据的选择标准（与 DIRECT_STAND 的相关程度分级同构；llm_rank
# 专用——DIRECT_STAND 仍被 llm_recall/direct_select 沿用，不动）。
RERANK_STAND_AUDIENCE = "\n".join([
    "认可程度（从高到低）：",
    "- 广泛认可：普通观众描述这部影片时最常用的标签，是作品最突出的特征",
    "- 较多认可：观众常会用到的标签，有明显的内容支撑",
    "- 部分认可：部分观众会使用的标签，描述作品的某个方面",
    "优先选择认可程度高的标签；含义重复的标签只保留最贴切的一个，"
    "使 {k} 个标签尽量覆盖作品的不同方面。",
])
RERANK_FORMAT = (
    "只输出一个 JSON 对象，形如 {{\"tags\": [{{\"tag_id\": \"529\", "
    "\"reason\": \"一句话说明依据\"}}, ...]}}。"
    "tags 最多包含 {k} 个元素、至少 {min_n} 个，按相关程度从高到低排列；"
    "tag_id 必须取自上方候选清单，每个 tag_id 只出现一次；reason 为非空"
    "字符串，尽量引用正文里已有的 scene_id（如 scene_003）作为依据。"
    "只输出 JSON，不要解释文字或 Markdown 代码块。"
)
RERANK_RETRY_TAIL = (
    "。请重新输出：顶层必须恰含 tags 键的 JSON 对象；"
    "tags 最多 {k} 个、至少 {min_n} 个，按相关程度从高到低排列；"
    "tag_id 必须是候选清单中的 tag_id 且不重复；每个元素含非空 reason。"
    "只输出 JSON。"
)

# 证据核验（closed 置信度 Cver，v3 重做）：角色定位 + 原始资产材料
# 自拼（不复用 spec.prompt_text——生成契约正文含候选清单与输出指令残留，
# 长上下文下证据条目易被淹没）。组装方（closed/confidence.py
# _verify_evidence）按「本常量 → ## 影视内容（assemble._render_content_text
# 渲染的资产文本）→ ### 待核验标签（含标签描述与别名，缺则省行）→
# 证据条目（带时间区间）→ 输出行」拼接（不走 render_prompt——本常量
# 无占位符），输出行由组装方置尾（模态 JSON 契约单花括号，放常量外）。
# 输出契约小 JSON：{"modalities": {content/scene/frame: {"r": 0|1,
# "sufficiency": 充分|支持|辅助, "t": 1–5, "v": 1–5}}}（Rn=0 的模态
# 省略 t/v）。
CLOSED_VERIFICATION_PROMPT = "\n".join([
    "## 证据核验",
    "",
    "你是影视内容标签证据核验员。下面先给出原始资产材料：渲染后的资产",
    "文本（含标题、摘要、人物与逐场景描述及明细行，对应 content 模态=",
    "整体描述与 scene 模态=场景行），以及各场景关键帧图片（对应 frame",
    "模态，资产帧可用时随消息附带）。随后给出一个待核验标签（含标签",
    "描述、别名与打分理由）及其证据条目。请逐条对照原始资产材料，",
    "对每个模态（content/scene/frame）分别完成三项判定：",
    "",
    "一、模态标签相关性 Rn（判断该模态是否具备对该标签的评价资格，",
    "不是证据质量）：",
    "  1（relevant）：该模态能表达标签涉及的信息类型、提供与标签相关的",
    "  事实依据或能够验证标签；",
    "  0（irrelevant）：该模态不具备评价当前标签的有效信息能力。",
    "  Rn 判 0 的模态无需打分，t/v 省略。",
    "",
    "二、证据充分度三档（仅 Rn=1 的模态需要，描述该模态证据的直接性与",
    "充分程度，用于本地权重分配）：",
    "  充分：该模态自身提供最直接、最充分的证据，可独立支撑结论；",
    "  支持：该模态提供相对充分的证据，与其他模态共同有效支撑；",
    "  辅助：该模态仅提供辅助信息，不足以主导支撑。",
    "",
    "三、真实性 T 与可核验性 V（仅 Rn=1 的模态需要，各 1–5 整数）：",
    "真实性 T（证据描述与原始资产内容相符程度，有无幻觉、错误描述或",
    "过度推断）：",
    "  1=证据与原始内容明显矛盾或完全不存在；2=大部分证据无法从原始",
    "  内容中受到支持；3=证据受到原始内容支持较弱，包含较多推断成分",
    "  和未经证实的信息；4=证据基本受到原始内容支持，只存在少量不影响",
    "  结论的偏差；5=证据完全受到原始内容支持，描述正确。",
    "可核验性 V（证据是否具体、明确，能否在原始内容中定位并验证）：",
    "  1=无法定位或核验；2=几乎没有明确的核验依据；3=证据有一定细节，",
    "  但定位和核验存在困难，或描述笼统，需要较多上下文进行推断；",
    "  4=证据较为具体，可验定位和核验；5=证据具体、定位明确，可验直接",
    "  核验。",
])

# —— 以下为组装说明常量（2026-12 置信度配套）：非模板、不经
# render_prompt 渲染（无占位符替换），仅供 registry / 配置页展示组装
# 配方，故允许出现字面单花括号（如 {input} 等槽名）——模板文本的花
# 括号转义红线不适用于本组。文案与 services/generation 的实际拼装逐字
# 对齐：改组装行为时同步本组说明（Phase 5 Task 3 起换 v5 口径）。

# closed 生成消息的组装配方（v5 口径）：指明各评分腿 prompt 的五槽
# 注入（原始资产插入位置 = input 槽）、候选块与关键帧的注入方式。
# closed 生产器 builds_prompt=True——不再消费外部模板（spec.prompt_text
# 恒空串），腿 prompt 在 closed/scorer.py 内自拼。
CLOSED_ASSEMBLY_NOTE = "\n".join([
    "组装说明（closed 生成 · 原始资产插入位置）：",
    "",
    "1. v5 评分腿自拼 prompt（producer builds_prompt=True，spec.prompt_text",
    "   恒空串）：每腿 prompt = SCORER_TEMPLATE_TEXT 五槽注入——goal/stand",
    "   直取 SCORER_* 常量（relevance 腿 GOAL/STAND_RELEVANCE；证据腿",
    "   GOAL_EVIDENCE_CONTENT.format(modality_name=腿名)/STAND_EVIDENCE）、",
    "   format 槽 SCORER_FORMAT_SCENE_REF.format() 空参反转义（双写花括号",
    "   还原）；解析失败重试 = prompt + SCORER_RETRY_HINT 原文拼接。",
    "2. tags 槽（候选标签注入）：render_multi_dir_candidate_block 渲染的",
    "   「## 候选标签」块——本批候选按 dir_id 聚合（目录/标签信息查",
    "   spec.library），节内逐行给出目录名称/描述与每个标签的",
    "   tag_id/名称/描述/别名。",
    "3. input 槽（原始资产文本的插入位置）：relevance 腿填 relevance_material",
    "   （assemble._render_content_text 渲染全文：《标题》、摘要、人物",
    "   （最多 8 个），逐场景「- scene_id [start_ms-end_ms] 场景描述」并",
    "   缩进附加明细行：氛围、人物情绪（最多 6 条）、地点、音乐、声音",
    "   （最多 2 条）、台词（最多 3 条），台词随 input_modalities 档位",
    "   滤除）；desc/dialogue 证据腿填 desc_material/dialogue_material",
    "   （标题+摘要+人物行+逐场景行+氛围地点/台词缩进行）；visual 腿",
    "   text part 用 desc_material（场景行给模型 scene_id 供 reason 引用）。",
    "4. 关键帧（visual 腿，帧预算 closed_frame_budget，默认 10，v11 语义）：",
    "   资产帧目录可用时，>0 取按时长降序的前 N 个有帧场景、每场景 1 张",
    "   中帧，以多模态消息 parts（〔关键帧〕场景 ID 第 N/M 张 + base64",
    "   图片）随请求发送（text part 在前、帧跟后）；0 = 纯文本请求；",
    "   负值 = 每个场景取头/中/尾帧（旧 v8 行为，A/B 对照臂）。无帧",
    "   （老资产或帧根未配置）退化为纯文本请求，不是错误。",
])

# 置信度三环节携带资产总标注（2026-12 配置页直观化；v5 口径 Phase 5
# Task 3 重写）：置信度卡以本常量为卡头醒目标注行，指明三环节各自
# 携带的材料。文案与 closed/confidence.py 的实际组装对齐：Ccons 重评
# （_reconsistency_sevi）走 v5 证据腿重评（每腿材料与生成同源，不再以
# spec.prompt_text 起头）；Cver 核验（_verify_evidence）自拼材料——
# assemble._render_content_text 渲染的资产文本不复用生成契约正文；两
# 者有帧时均附同一组关键帧多模态 parts；Cmod（_compute_c_mod）纯本地
# 算术。
CLOSED_CONFIDENCE_ASSETS_NOTE = (
    "携带资产：Ccons 重评走 v5 证据腿重评（每轮对启用腿集各调一次"
    "score_evidence，腿材料与生成同源——desc/dialogue/visual 各腿材料，"
    "visual 腿有帧时带与生成同一组关键帧图片，多模态 parts，无帧资产"
    "退化为纯文本）；Cver 核验不复用生成契约正文，自拼原始资产材料"
    "（assemble._render_content_text 渲染的资产文本，含标题、摘要、人物"
    "与逐场景描述及明细行），有帧时附与生成时同一组关键帧图片；Cmod"
    "为纯本地算术，不调用 LLM、不携带资产。"
)

# 置信度 Ccons（评分一致性）重评调用的组装配方（v5 证据腿口径，Phase 5
# Task 2 起生效）：单标签经 closed/scorer 证据腿重评。
CLOSED_CONFIDENCE_CCONS_NOTE = "\n".join([
    "组装说明（置信度 Ccons 评分一致性重评）：",
    "",
    "1. 材料（v5 证据腿重评）：每轮对启用腿集（desc/dialogue 恒跑、",
    "   visual 按 producer._visual_leg_on 同判据）各调一次 score_evidence",
    "   （tags 槽单标签、trace 恒 None 不进漏斗）——腿材料/权重/哈希键",
    "   与生成时同源；visual 腿有帧时带关键帧图片（多模态 parts，与生成",
    "   同一组帧——多次判定同条件测量）。",
    "2. 调用：同一 run_id 下重复调用 2 次（第 1 次即生成时的原始判定，",
    "   不重调）；每轮腿分经 fuse_sevi 按 cfg.scorer_evi_weights 归一",
    "   融合为该轮 Sevi（0–1）。",
    "3. 计算：三次 Sevi（原始 + 2 次重评）的总体方差 As（÷3，ddof=0），",
    "   Ccons = exp(−As/b)，b 为波动容忍参数（默认 0.2）。",
])

# 置信度 Cver（证据核验）的组装配方：核验常量 + 自拼原始资产文本 +
# 待核验标签（含描述/别名）与证据条目，输出行置尾。
CLOSED_CONFIDENCE_CVER_NOTE = "\n".join([
    "组装说明（置信度 Cver 证据核验 · 原始资产插入位置）：",
    "",
    "1. 材料：CLOSED_VERIFICATION_PROMPT（角色定位 + Rn 相关性 / 充分度",
    "   三档 / T 真实性 / V 可核验性判定表）+「## 影视内容」节——",
    "   assemble._render_content_text(spec.content) 渲染的原始资产文本",
    "   （不复用生成契约正文 spec.prompt_text，无候选清单与生成输出",
    "   指令残留）+ 待核验标签（含标签描述、别名与打分理由，经",
    "   spec.library 反查，缺则省行）与该标签的证据条目（带时间区间）。",
    "2. 调用：资产帧可用时带上与生成时同一组关键帧图片（多模态 parts，",
    "   即 frame 模态的核验材料），无帧时纯文本；输出行（模态 JSON",
    "   契约）置消息末尾；模型按模态输出 JSON（Rn/sufficiency/T/V），",
    "   本地映射权重菜单后加权求和。",
    "3. 计算（本地）：T、V 各按 (x−1)/4 归一到 0–1，模态分",
    "   Cver,n = 0.6·T + 0.4·V；Cver = Σ Rn·Qn·Cver,n，Qn 由充分度",
    "   组合查固定菜单（LLM 不做数值计算）。",
])

# 置信度 Cmod（跨模态一致性）为纯本地算术，无 LLM 调用与资产注入
# （v5 词表下恒占位——Phase 4 重定义，文案 Phase 5 Task 3 换 v5 口径）。
CLOSED_CONFIDENCE_CMOD_NOTE = "\n".join([
    "组装说明（置信度 Cmod 跨模态一致性）：",
    "",
    "1. 纯本地计算，不调用 LLM、不注入资产文本：读 ProducedTag.",
    "   evidence_scores 的三模态原始强度（1–5）。v5 scorer 臂产出",
    "   desc/dialogue/visual 词表——键集守卫判非 legacy 三元组",
    "   （content/scene/frame）时恒记 0.5 占位（报告标 partial，Cmod 语义",
    "   待 Phase 4 随新词表重定义）；仅 legacy 键集进计算链。",
    "2. 计算链：s_m = (v−1)/4 归一化 → 两两差 d12/d13/d23 →",
    "   Cs = 1−(d12+d13+d23)/3（支持度）、Cc = max(dij)（冲突度）→",
    "   Cmod = j·Cs + (1−j)·(1−Cc)，j 为融合系数（默认 0.5）。",
])
