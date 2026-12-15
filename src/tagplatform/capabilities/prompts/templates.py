"""Prompt 模板文案常量：本地化的唯一权威源（git 即版本机制）。

初始值 = models.py（四层重构 Task 3 时点）`_PROMPT_V1_CLOSED_TEXT`/
`_PROMPT_V1_OPEN_TEXT` 的逐字复制——0016 迁移播种的就是该常量，线上库
closed/open v1 激活行文案与此逐字一致（test_prompts_local 以迁移文件的
冻结字面量为基准做逐字比对）。改文案 = 改常量 + 全量回归 + commit，
git 历史即版本史。

模板文本不得出现字面花括号——render_prompt 是 str.format，字面花括号
（JSON 示例等）请双写 {{ }} 转义（test_prompts_local 有无残留花括号断言）。
分层红线：本模块不得 import fastapi / sqlalchemy（无 DB 依赖是本地化的
全部意义）。
"""

# closed v2：候选标签不再经 {candidates} 占位符注入（ClosedTagProducer
# 按目录分组、以「## 候选标签」文本块插入在渲染后正文的「## 影视内容」
# 节之前，块内逐行给出目录头与每个标签的 tag_id/名称/描述/别名，非
# JSON）。模板只保留 {content} 占位符，新增「评估流程」与输出前自查。
# v8（2026-12 多模态融合）：evidence 改为 content/scene/frame 三模态嵌套
# 结构，文案用缩进 bullet 描述。
# v4（2026-12-13 输出契约 v4，spec docs/superpowers/specs/
# 2026-12-13-closed-v4-contract-design.md）：strengths 拍平（applicability
# 对象化 + 三模态节收进 strengths）+ evidences 场景键 map（每模态至多
# 3 键）；内嵌双标签完整示例（演示 }}, {{ 元素边界）与空选择二选一
# 排他表述——型 1 边界滑倒/型 2 尾随第二个 tags 键的 prompt 解药。
CLOSED_TEMPLATE_TEXT = "\n".join([
    "你是影视内容标签专家。下面先给出本批候选标签清单（来自同一目录，",
    "每个标签给出 tag_id、标签名称、标签描述与标签别名），随后是影视",
    "内容的结构化描述；请逐个判断候选标签是否适用于该内容。",
    "",
    "## 影视内容",
    "{content}",
    "",
    "## 评估流程",
    "对每个候选标签依次执行：",
    "1. 读标签名称、标签描述与标签别名，理解标签的确切内涵与使用条件；",
    "2. 分别从摘要（content 模态）、场景描述（scene 模态）、关键帧图片",
    "   （frame 模态）检索支持或反驳该标签的证据；",
    "3. 先定 applicability（1–5）并写一句理由，再逐模态独立评定 score",
    "   （1–5），以场景为键摘录证据；",
    "4. 仅输出适用的标签，不适用则跳过。",
    "",
    "## 任务与输出格式",
    "Applicability 与各模态 score 是独立维度，必须分别评分，不能互相",
    "替代。每个选中标签输出以下字段：",
    "- tag_id（必须与候选标签清单中的 tag_id 完全一致，不得编造）；",
    "- applicability：对象 {{\"score\": 整数, \"reason\": 字符串}}。score 为",
    "  1–5（1=完全不适用；2=存在弱关联；3=部分符合但非主要特征；",
    "  4=高度符合且具有明显内容特征；5=完全符合且是作品核心特征），",
    "  reason 为一句话打分理由（非空）。",
    "- strengths：对象，必含 content、scene、frame 三个模态节，每节为",
    "  {{\"score\": 整数, \"evidences\": 对象}}。score 为 1–5 整数；",
    "  evidences 以场景为键：键必须是正文中已有的 scene_id，值为该模态",
    "  下此场景的证据摘要（每模态至多 3 个键，选最有力的；无证据时",
    "  evidences 为空对象 {{}}）。",
    "",
    "输出示例（两个标签——注意元素之间用 }}, {{ 分隔、整个输出止于",
    "一个 tags 数组）：",
    "{{\"tags\": [",
    "  {{\"tag_id\": \"101\", \"applicability\": {{\"score\": 4, \"reason\": \"高度符合：核心特征贯穿全片\"}},",
    "   \"strengths\": {{",
    "     \"content\": {{\"score\": 4, \"evidences\": {{\"scene_001\": \"摘要中的证据摘要\"}}}},",
    "     \"scene\":   {{\"score\": 3, \"evidences\": {{}}}},",
    "     \"frame\":   {{\"score\": 4, \"evidences\": {{\"scene_002\": \"关键帧画面的证据摘要\"}}}}",
    "   }}}},",
    "  {{\"tag_id\": \"102\", \"applicability\": {{\"score\": 5, \"reason\": \"完全符合：作品核心特征\"}},",
    "   \"strengths\": {{",
    "     \"content\": {{\"score\": 5, \"evidences\": {{\"scene_001\": \"摘要中的证据摘要\"}}}},",
    "     \"scene\":   {{\"score\": 5, \"evidences\": {{\"scene_003\": \"场景描述的证据摘要\"}}}},",
    "     \"frame\":   {{\"score\": 4, \"evidences\": {{}}}}",
    "   }}}}",
    "]}}",
    "",
    "输出前自查：是否以恰含 \"tags\" 键的 JSON 对象输出；每个标签是否为",
    "独立对象（元素之间 }}, {{ 分隔，同一对象内不重复键）；evidences 的",
    "键是否都来自正文已有场景。",
    "二选一：tags 为非空数组，或恰为 {{\"tags\": []}}（本批全部不适用）——",
    "不要在输出末尾追加第二个 tags 键。只输出 JSON，不要解释文字或",
    "Markdown 代码块。未选中的标签不要输出。",
])

# closed 两栏版（v4，消融实验 2027-01）：无帧档（plot / plot_dialogue）的
# 生成契约——与 CLOSED_TEMPLATE_TEXT（v4 strengths 拍平）同输出形态，
# 差异仅两处：评估流程与 strengths 模态节去掉 frame（关键帧图片不随
# 消息发送，无帧可判），模态节从三个改两个。{content} 占位符与
# 「## 影视内容」节头保留（tag_block 拼接锚定 + MockLLM 场景行解析）。
# 文案互斥锚（MockLLM._closed_output 据此判别档位）：两栏模板必含
# 「两个模态节」且不含「三个模态节」——改文案须保这两条不变。
CLOSED_TEMPLATE_NO_FRAME_TEXT = "\n".join([
    "你是影视内容标签专家。下面先给出本批候选标签清单（来自同一目录，",
    "每个标签给出 tag_id、标签名称、标签描述与标签别名），随后是影视",
    "内容的结构化描述；请逐个判断候选标签是否适用于该内容。",
    "",
    "## 影视内容",
    "{content}",
    "",
    "## 评估流程",
    "对每个候选标签依次执行：",
    "1. 读标签名称、标签描述与标签别名，理解标签的确切内涵与使用条件；",
    "2. 分别从摘要（content 模态）与场景描述（scene 模态）检索支持或",
    "   反驳该标签的证据；",
    "3. 先定 applicability（1–5）并写一句理由，再逐模态独立评定 score",
    "   （1–5），以场景为键摘录证据；",
    "4. 仅输出适用的标签，不适用则跳过。",
    "",
    "## 任务与输出格式",
    "Applicability 与各模态 score 是独立维度，必须分别评分，不能互相",
    "替代。每个选中标签输出以下字段：",
    "- tag_id（必须与候选标签清单中的 tag_id 完全一致，不得编造）；",
    "- applicability：对象 {{\"score\": 整数, \"reason\": 字符串}}。score 为",
    "  1–5（1=完全不适用；2=存在弱关联；3=部分符合但非主要特征；",
    "  4=高度符合且具有明显内容特征；5=完全符合且是作品核心特征），",
    "  reason 为一句话打分理由（非空）。",
    "- strengths：对象，必含 content、scene 两个模态节，每节为",
    "  {{\"score\": 整数, \"evidences\": 对象}}。score 为 1–5 整数；",
    "  evidences 以场景为键：键必须是正文中已有的 scene_id，值为该模态",
    "  下此场景的证据摘要（每模态至多 3 个键，选最有力的；无证据时",
    "  evidences 为空对象 {{}}）。",
    "",
    "输出示例（两个标签——注意元素之间用 }}, {{ 分隔、整个输出止于",
    "一个 tags 数组）：",
    "{{\"tags\": [",
    "  {{\"tag_id\": \"101\", \"applicability\": {{\"score\": 4, \"reason\": \"高度符合：核心特征贯穿全片\"}},",
    "   \"strengths\": {{",
    "     \"content\": {{\"score\": 4, \"evidences\": {{\"scene_001\": \"摘要中的证据摘要\"}}}},",
    "     \"scene\":   {{\"score\": 3, \"evidences\": {{}}}}",
    "   }}}},",
    "  {{\"tag_id\": \"102\", \"applicability\": {{\"score\": 5, \"reason\": \"完全符合：作品核心特征\"}},",
    "   \"strengths\": {{",
    "     \"content\": {{\"score\": 5, \"evidences\": {{\"scene_001\": \"摘要中的证据摘要\"}}}},",
    "     \"scene\":   {{\"score\": 5, \"evidences\": {{\"scene_003\": \"场景描述的证据摘要\"}}}}",
    "   }}}}",
    "]}}",
    "",
    "输出前自查：是否以恰含 \"tags\" 键的 JSON 对象输出；每个标签是否为",
    "独立对象（元素之间 }}, {{ 分隔，同一对象内不重复键）；evidences 的",
    "键是否都来自正文已有场景。",
    "二选一：tags 为非空数组，或恰为 {{\"tags\": []}}（本批全部不适用）——",
    "不要在输出末尾追加第二个 tags 键。只输出 JSON，不要解释文字或",
    "Markdown 代码块。未选中的标签不要输出。",
])

# closed 模式解析重试的格式纠正提示（2026-11-22 文案集中：逐字搬自
# closed/producer.py 的 _RETRY_HINT，重调本组一次）。解析端是
# closed/parse.parse_closed_output——重试描述的输出形状与解析契约
# 两侧必须同改。v3（2026-12-12）：契约键控化——恰含 "tags" 键的对象
# 形态（与 response_format=json_object 的强制对象输出对齐）。
# v4（2026-12-13）：键名同步 v4 契约（strengths 拍平 + evidences 场景
# map）+ 空选择二选一排他句；v3.1 独立元素句保留。本常量经 producer
# 原文拼接（不经 render_prompt 渲染），字面单花括号合法。
CLOSED_RETRY_HINT = (
    "\n\n上一次输出不符合契约：顶层必须输出恰含 \"tags\" 键的 JSON 对象"
    ' {"tags": [...]}；每个标签是 tags 数组的一个独立元素（元素之间用 '
    '}, { 分隔，同一对象内不得重复 tag_id/applicability/strengths 键，'
    '也不要在末尾追加第二个 tags 键）。每个元素含：tag_id（字符串，与'
    "候选清单一致）；applicability 对象 {\"score\": 1–5 整数, \"reason\": "
    "非空一句话理由}；strengths 对象，必含 content、scene、frame 三个"
    "模态节，每节 {\"score\": 1–5 整数, \"evidences\": 对象}（键为正文中"
    "已有的 scene_id、值为证据摘要，可为空对象）。二选一：非空数组，或"
    "恰为 {\"tags\": []}。不要裸数组、解释文字或 Markdown 代码块。"
)

# 两栏版重试提示（消融 v4）：模态节数与两栏模板一致，契约形态与
# CLOSED_RETRY_HINT（v4 strengths 拍平）同口径键控（解析端按 "tags"
# 键控校验，重试描述必须同改）。
CLOSED_RETRY_HINT_NO_FRAME = (
    "\n\n上一次输出不符合契约：顶层必须输出恰含 \"tags\" 键的 JSON 对象"
    ' {"tags": [...]}；每个标签是 tags 数组的一个独立元素（元素之间用 '
    '}, { 分隔，同一对象内不得重复 tag_id/applicability/strengths 键，'
    '也不要在末尾追加第二个 tags 键）。每个元素含：tag_id（字符串，与'
    "候选清单一致）；applicability 对象 {\"score\": 1–5 整数, \"reason\": "
    "非空一句话理由}；strengths 对象，必含 content/scene 两个模态节，"
    "每节 {\"score\": 1–5 整数, \"evidences\": 对象}（键为正文中已有的 "
    "scene_id、值为证据摘要，可为空对象）。二选一：非空数组，或恰为 "
    "{\"tags\": []}。不要裸数组、解释文字或 Markdown 代码块。"
)

# scorer v5（closed 评分架构重构 Phase 1+2，spec docs/
# 2026-12-14-closed-scorer-refactor-design.md §3/§4.3，拍板 2026-12-15）：
# 相关性与证据充分性两类 scorer 共用五段式模板，SCORER_TEMPLATE_TEXT
# 五槽（{goal}/{stand}/{tags}/{input}/{format}）注入差异化内容，文案逐字
# 取自 spec；段头「# 评分标准」「# 标签列表」是 MockLLM 判别 v5 prompt 的
# 互斥锚（v4 模板无此节头），改文案不得动五节头。Phase 1+2 只落内容级
# 文案（SCORER_GOAL_EVIDENCE_CONTENT 的 {modality_name} 是合法占位符，
# 由证据腿名注入——{content} 先例）；场景级 goal/format（spec §3.1/§3.5
# 场景级版）Phase 3 再加（YAGNI）。SCORER_FORMAT_SCENE_REF 是「内容级+
# 角色级」版（score>=3 须引用 scene_id），示例 JSON 花括号按模板红线双写
# 转义。SCORER_RETRY_HINT 含全量打分句（拍板 1），经 scorer 原文拼接
# （prompt + hint，不经 render_prompt 渲染），字面单花括号合法——同
# CLOSED_RETRY_HINT 款式。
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

# 内容级证据 goal（spec §3.1 证据第一条）；{modality_name} = 场景描述/
# 场景台词/场景视觉（Task 7 按腿 .format 注入）。
SCORER_GOAL_EVIDENCE_CONTENT = (
    "从全部场景的{modality_name}中检索支持或反驳该标签的证据，评估证据的"
    "充分程度。"
)

# 内容相关性评分标准（spec §3.2 逐字）。
SCORER_STAND_RELEVANCE = "\n".join([
    "内容相关性评分标准（1-5）：",
    "- 1 = 标签与内容完全不相关：标签描述的特征在内容中不存在",
    "- 2 = 存在弱关联：内容中有与标签相关的对象或话题，但核心特征缺乏明确依据",
    "- 3 = 部分符合：标签的核心概念有明确依据，但非内容的主要特征",
    "- 4 = 高度符合：标签是内容的主要特征，具有明显的内容支撑",
    "- 5 = 完全符合：标签是内容的核心特征，贯穿全片或构成作品核心",
])

# 证据充分性评分标准（spec §3.2 逐字），两条证据腿共用。
SCORER_STAND_EVIDENCE = "\n".join([
    "证据充分性评分标准（1-5）：",
    "- 1 = 该模态无支持或反驳该标签的证据",
    "- 2 = 仅有间接或模糊关联，证据不足以支撑判定",
    "- 3 = 有明确证据，但非该模态的主要发现，证据较为局部",
    "- 4 = 该模态有直接且明显的支持证据，能有效支撑标签判定",
    "- 5 = 该模态证据充分且具有区分度，是判定该标签的核心依据",
])

# 输出要求（spec §3.5 内容级版，含全量打分句——拍板 1）；示例 JSON 的
# 字面花括号双写转义（模板文本红线）。
SCORER_FORMAT_SCENE_REF = (
    "只输出 JSON 对象，例如 {{\"tags\": [{{\"tag_id\": \"529\", \"score\": 4, "
    "\"reason\": \"scene_003中角色A与B的争执直接展现冲突特征\"}}]}}。"
    "tags 必须覆盖候选清单中的每一个标签：对每个 tag_id 都给出评分，"
    "不适用给低分，不得跳过；候选清单为空时才输出 {{\"tags\": []}}。"
    "score 为 1-5 整数。reason 非空，score>=3 时必须引用正文中已有的 "
    "scene_id。只输出 JSON。"
)

# 统一重试提示（spec §4.3 文案，含「必须覆盖候选清单中的全部标签」
# 完整性句）。
SCORER_RETRY_HINT = (
    "\n\n上一次输出不符合契约：顶层必须输出恰含 tags 键的 JSON 对象"
    ' {"tags": [...]}；每个元素含 tag_id（字符串）、score（1-5 整数）、'
    "reason（非空一句话理由）。tags 必须覆盖候选清单中的全部标签——对每个 "
    "tag_id 都给出评分，不适用给低分，不得跳过。不要裸数组、解释文字或 "
    "Markdown 代码块。"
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
# 配方，故允许出现字面单花括号（如 {content}）——模板文本的花括号
# 转义红线不适用于本组。文案与 services/generation 的实际拼装逐字
# 对齐：改组装行为时同步本组说明。

# closed 生成消息的组装配方：指明原始资产文本在 prompt 中的插入位置
# （{content} 占位符）与渲染格式，以及候选分组 JSON、关键帧的注入方式。
CLOSED_ASSEMBLY_NOTE = "\n".join([
    "组装说明（closed 生成 · 原始资产插入位置）：",
    "",
    "1. 模板渲染：CLOSED_TEMPLATE_TEXT 经 render_prompt 渲染，唯一占位符",
    "   {content} 即原始资产文本的插入位置，填入 assemble._render_content_text",
    "   的渲染结果：《标题》、摘要、人物（最多 8 个），随后逐场景输出",
    "   「- scene_id [start_ms-end_ms] 场景描述」并缩进附加明细行：氛围、",
    "   人物情绪（最多 6 条）、地点、音乐、声音（最多 2 条）、台词（最多",
    "   3 条）。正文全文 = 模板渲染结果（spec.prompt_text），生成与置信度",
    "   计算复用同一份。",
    "2. 候选标签注入：召回候选按目录分组，以「## 候选标签」节插入在渲染后",
    "   正文之前（「## 影视内容」节前，不走 {candidates} 占位符）；节内",
    "   逐行给出目录名称/描述与每个标签的 tag_id/名称/描述/别名。",
    "3. 关键帧（v11 帧预算 closed_frame_budget，默认 10）：资产帧目录可用",
    "   时，>0 取按时长降序的前 N 个有帧场景、每场景 1 张中帧，以多模态",
    "   消息 parts（〔关键帧〕场景 ID 第 N/M 张 + base64 图片）随请求",
    "   发送；0 = 纯文本请求；负值 = 每个场景取头/中/尾帧（旧 v8 行为，",
    "   A/B 对照臂）。无帧（老资产或帧根未配置）退化为纯文本请求，不是",
    "   错误。",
])

# 置信度三环节携带资产总标注（2026-12 配置页直观化）：closed 模板卡以
# 「必需占位符：{content}」指明资产插入位置，置信度卡对应以本常量为卡
# 头醒目标注行，指明三环节各自携带的材料。文案与 closed/confidence.py
# 的实际组装对齐：Ccons 重评（_reconsistency_scores）以 spec.prompt_text
# 起头（复用生成契约）；Cver 核验（_verify_evidence）自拼材料——
# assemble._render_content_text 渲染的资产文本不复用生成契约正文；两者
# 有帧时均附同一组关键帧多模态 parts；Cmod（_compute_c_mod）纯本地
# 算术。
CLOSED_CONFIDENCE_ASSETS_NOTE = (
    "携带资产：Ccons 重评以 spec.prompt_text 起头（原始资产文本已在"
    "模板 {content} 位置渲染就位）；Cver 核验不复用生成契约正文，自拼"
    "原始资产材料（assemble._render_content_text 渲染的资产文本，含"
    "标题、摘要、人物与逐场景描述及明细行），有帧时附与生成时同一组"
    "关键帧图片（多模态 parts，无帧资产退化为纯文本）；Cmod 为纯本地"
    "算术，不调用 LLM、不携带资产。"
)

# 置信度 Ccons（评分一致性）重评调用的组装配方：原始资产文本经
# spec.prompt_text 注入（与生成同源）。
CLOSED_CONFIDENCE_CCONS_NOTE = "\n".join([
    "组装说明（置信度 Ccons 评分一致性重评）：",
    "",
    "1. 材料：复用生成时的 spec.prompt_text——原始资产文本已在其 {content}",
    "   位置渲染就位——把单标签「## 候选标签」块插入「## 影视内容」节前",
    "   （目录名/描述与该标签的 tag_id/名称/描述/别名，与生成时候选块",
    "   同构）。",
    "2. 调用：有帧时消息带关键帧图片（多模态 parts，与生成/Cver 核验",
    "   同一组帧——三次判定同条件测量）；无帧纯文本。同一 run_id 下",
    "   重复调用 2 次（第 1 次即生成时的原始判定，不重调）；每次按",
    "   closed 输出契约解析，三模态 strengths.score 加权融合为该次 Sevi 分。",
    "3. 计算：三次 Sevi（原始 + 2 次重评）的总体方差 As，",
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

# 置信度 Cmod（跨模态一致性）为纯本地算术，无 LLM 调用与资产注入。
CLOSED_CONFIDENCE_CMOD_NOTE = "\n".join([
    "组装说明（置信度 Cmod 跨模态一致性）：",
    "",
    "1. 纯本地计算，不调用 LLM、不注入资产文本：取该标签 content/scene/",
    "   frame 三模态的 strengths.score（1–5 整数，来自生成时输出）；",
    "   任一模态缺失时 Cmod 记 0.5 占位（报告标 partial）。",
    "2. 计算链：s_m = (v−1)/4 归一化 → 两两差 d12/d13/d23 →",
    "   Cs = 1−(d12+d13+d23)/3（支持度）、Cc = max(dij)（冲突度）→",
    "   Cmod = j·Cs + (1−j)·(1−Cc)，j 为融合系数（默认 0.5）。",
])
