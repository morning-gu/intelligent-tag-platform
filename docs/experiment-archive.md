# 智能标签平台实验存档 v1

## 目标

一次实验的归档应回答五件事：当时遇到了什么问题、这次从哪里接续、实际改了什么、用什么条件跑、逐片得到了什么。实验页的简要结论由少量带出处的观察组成。具体标签、分数、理由和阶段审计由结构化记录提供。

本规范适用于生产打标、闭环评测、开放评测、联网搜索评测，以及对既有标签的模型或人工复评。v1 定义从现在开始写入的新格式。现有的生产任务 API、评测目录和历史归档提供字段设计的参考。

## 存放与定位

本机建议使用一个可配置的归档根目录，例如 `D:/w00998271/experiment-archive`。各 worktree 可以把实验写入同一个归档。Git 保存归档规范、归档所引用的源码及提示词等研发内容。运行时记录独立存放，实验仍可在 worktree 删除或 Git 分支改名后读取。

```text
<archive-root>/
  archive.json
  experiments/
    <experiment_id>/
      experiment.json
      runs/
        <run_id>/
          run.json
          movies/
            <movie_id>.json
          artifacts/
            prompts/
            inputs/
            audit/
```

| 文件 | 权威内容 |
| --- | --- |
| `archive.json` | 归档入口，记录研究方向目录和实验 ID 清单 |
| `experiment.json` | 来龙去脉、演进关系、计划配置、各次运行入口和简要结论 |
| `run.json` | 一次实际执行的代码、配置、输入、阶段、统计和影片索引 |
| `movies/<movie_id>.json` | 一部影片在该次运行中的标签、评审、决策、证据和审计 |
| `artifacts/` | 输入快照、提示词、详细调用和原始报告等附件，由记录按需引用 |

四种 JSON 文件都使用 UTF-8，带 `schema_version: 1` 和固定的 `record_type`。字段类型、必填性和枚举见 [JSON Schema](experiment-archive.schema.json)。校验器应开启日期与 URI 的格式校验。图关系、文件与哈希、统计口径等跨文件约束按本文校验。向 v1 增加可选字段时旧读者可跳过，改变既有字段语义要升版本。 [JSON Schema Draft 2020-12](https://json-schema.org/draft/2020-12)

路径由 ID 推导。小写 ASCII ID 允许数字、下划线和连字符，创建后保持稳定。实验 ID 和运行 ID 在归档内各自唯一，配置组 ID 在实验内唯一，标签 ID 和证据 ID 在单片文件内唯一。影片 ID 在归档范围内复用，例如已确认 IMDb ID 的影片可使用 `imdb-tt0163025`。内部资产和场景 ID 留在输入快照或外部标识字段，缺乏可靠影片对照时保留独立 ID。跨片对照根据影片 ID 或明确确认的映射进行。

## 实验演进

研究方向 `track_id` 是便于浏览的分组。一个实验对应一次有明确目的的验证阶段，具有自己的问题、样本或实验设计和结论。同一实验的并列对照记录在 `variants`，同一配置组的多次实际执行分别登记在 `runs`。当上一阶段的结果形成了下一步有独立目的、样本计划或验收判断的验证阶段时，新建带关系的实验节点。

每个实验有零个或一个 `primary_parent`，网页沿这条边展开主树。父边包含实验 ID、关系及一句话说明。其他关系放在 `links`，从节点详情链接过去。Git 的仓库、提交和分支快照放在每个 `run.source`，可以用来筛选和定位实际代码。

| 关系 | 何时使用 | 常见情况 |
| --- | --- | --- |
| `continues` 延续 | 依赖前一实验的输出或观察，沿同一研究路线完成一个新的验证阶段 | 小样本通过后扩批，保留样本改测边界场景，修正一次失败暴露的流程问题后验证，加做缺失的基线或消融，再验证不同模型或素材条件下的适用范围，根据前序错例校准评分规则 |
| `forks` 分叉 | 从前一个实验取背景或基线，另开一个可以独立推进的方案 | 从同一热梗基线分别做检索来源和评审口径两个方向，各自演进 |
| `merges` 合流 | 新实验同时继承两条或多条路线的明确改动 | 将已经各自验证的去重策略和目录配额组合验证。主父边与其他来源边都用 `merges`，并分别注明继承内容 |
| `replicates` 独立复验 | 把重复验证既有结论本身作为一个独立实验，按既定协议明确核验复现条件 | 使用独立批次、环境或评审者复验，并逐项注明可比部分和不同条件 |
| `compares_with` / `inspired_by` | 记录横向对照或研究启发 | 借用一个旧实验作参照，或者阅读其结论后提出另一个问题 |

同一个 Git 提交可以对应多个实验节点。同一实验的运行也可以出自不同提交，例如代码是设计中的比较变量。建立父边以明确的研究依赖为准。主父边和合流边构成有向无环图。横向关系允许互链。合流至少保留一个额外的合流来源。时间戳用于排序，补录时仍按证据记录父边。

运行级关系通过 `run.links` 记录，包括同配置重复 `repeats`、技术失败重跑 `retries`、从检查点接续 `resumes`、复用冻结输入 `replays`、与其他运行对比 `compares_with` 和归档修订 `supersedes`。每次实际执行分配新 `run_id`，同一个 `variant_id` 内 `attempt` 从 1 递增。断点接续产生的新执行记录须标明继承了哪些片或候选，比较耗时时区分本次新增工作和原始执行。复评同一批标签时保留上游运行引用，以及后文定义的单标签引用。

### 实验条目怎么写

- `brief` 包含背景、问题、假设、对照设计和验收标准。简要写明变量、保持一致的条件、样本范围和希望观察的指标。
- `changes` 记录变更领域和实际含义，必要时填 `before`、`after`。例如“生成目录批次从 1 增至 3，场景批次和独立复评请求上限沿用基线”。提交和生效值另见运行。
- `variants` 记录每组目的与计划值，包括基线、处理组、探索组及计划跳过的组。`runs` 逐一索引已经归档的执行，失败、取消和部分完成的运行也可查。
- `outcome` 可在得到结果后补写。每条 `observations` 给出一句可核查的发现、支持的运行 ID，并可附指标 ID 或逐片标签引用。`decision` 写现在采纳、放弃、继续或尚无定论及其依据。`limitations` 记录单次运行、样本偏差、同模型评审、异常耗时或未控制变量等影响。


## 一次运行的输入和生效配置

`run.json` 的 `kind` 区分打标和评测，`mode` 标记开放、闭环、联网搜索等路径。`execution` 指定实际做了生成、生成并评测，还是只评测冻结标签。评测运行按实际做过的阶段归档。生产批量操作中的多个单片任务可归成一次运行，原任务号作为影片外部标识保留。

| 字段 | 需要留下的信息 |
| --- | --- |
| `source` | 仓库标识、完整提交哈希、运行当时的 Git 分支名或 `null`、工作区是否有改动。非干净源码须保留与执行有关的补丁和未跟踪脚本快照。仅存在于临时 checkout 的代码可附源码快照。 |
| `inputs` | 选片规则和实际有序片单，数据集和标签库的名称、版本或哈希、相关输入快照。逐片输入另记素材、使用的模态、参考标签和候选快照。 |
| `config.effective` | 归档程序采集的生效值。记录影响结果的请求覆盖、默认值、批次、各层并发、启用模态、候选和挂载配额、聚类与去重阈值、搜索是否启用及来源、随机设置、重试和超时等。用一致的嵌套字段名，例如 `generation_batch.scenes`。计划值与实际值不同时附 `requested` 或变更说明。 |
| `config.models` | 按角色保存生成、Judge、独立复评、嵌入等模型，记录服务商、部署模型名、可核实的修订版本、采样与调用参数。服务地址以网关别名表达。 |
| `config.prompts` | 每阶段实际使用的各角色提示词与模板文件。提示词变体名仅作显示，附件及其哈希用于核对同版本。需要复盘动态拼接时保存脱敏后的渲染输入或足够重建的参数。 |
| `config.rubrics` 和 `config.assessors` | 评分维度、范围、过线和组合规则，实际评审角色、模型、人或参考标签的来源。分别保存 Judge 和独立复评。若共用模型，将独立性记为 `same_model`，以便读者判断结果。 |
| `stages` | 实际计划的阶段及依赖，阶段 ID 按语义复用，例如 `generate_scene`、`semantic_dedup`、`judge`、`mount`、`independent_review`。阶段可以跳过，审计行写明状态。 |

可共享的输入附件包括实验所用的标签库定义、GT 片单与标注、素材片段及其版本。大文件可由不可变外部标识和可核实哈希定位，网页在主要视图中只依赖归档里的摘要、证据摘录及定位信息。保存配置白名单和必要的脱敏附件；API 密钥、会话凭据、整份 `.env`、带秘密的请求头以及无关的数据库内容不进入归档。

## 审计与指标

运行和影片共用 `audit` 行。每行包含阶段 ID、状态、计时、计数、错误与附件；同一作用域的标准审计行按阶段汇总，重复调用与重试的明细通过附件保存。至少记录实际获取的阶段输入输出数量、丢弃和错误数量，以及阶段耗时。生成批次或模型调用明细可保留请求计数、队列等待、调用尝试、token 数和解析失败。

| 字段 | 口径 |
| --- | --- |
| `started_at` / `finished_at` | 带时区的 ISO 8601 时间，表示运行实际开始和结束。时间线展示用这两个时间，计时优先采集单调时钟。 |
| `timing.wall_ms` | 该作用域内阶段首项开始至末项完成的实测经过时间。并发阶段可能重叠。 |
| `timing.queue_ms` | 该作用域内该阶段有记录的任务排队等待时间之和，适用时在审计附件保留样本数。 |
| `timing.call_sum_ms` | 该作用域内该阶段全部实际调用尝试的耗时之和，包括记录到的重试。 |
| `counts` | 数量按键保存，每个键在 `run.metric_definitions` 说明单位、对象和口径。例如 `judge_input_tags` 可以定义为去重后实际送审的标签数。 |
| `metrics` | 使用同一字典记录业务指标的值和样本口径。比率保存 0 至 1 的值及整数分子、分母，分母为 0 时值为 `null`。均值注明样本数和单位。 |

运行总耗时可以在 `metrics.run_wall_ms` 保存实测值。阶段墙钟、累计排队和累计调用时间应分别展示。并行运行时各阶段耗时之和可能超过总耗时。评审通过率的定义要写明标签来自哪个集合、评审角色、评分规则以及未评、失败和跳过项是否进入分母。横向比较时核对样本、评分口径和统计人群。扩批前后优先同时给出交集影片对照与新增影片结果。两个评分口径不同的指标可以并列展示，并标出差异。

## 逐片结果

`run.movies` 是实际计划和执行过的完整有序片单。每片保留一个文件，失败、未开始即跳过、部分完成也写入状态和可用数据。影片状态 `succeeded` 表示完成计划工作，零标签也是有效结果。`partial` 表示仅完成部分计划阶段，例如已生成但复评失败。运行状态按整次执行记录，同一次运行可以包含成功和失败影片。其余枚举和错误字段见 Schema。

| 组件 | 读取和写入约定 |
| --- | --- |
| `inputs` | 标记具体使用的素材快照、场景清单、参考标签、冻结候选及版本。实际有采集时用 `modalities` 记录逐片模态，帮助解释素材缺失造成的差异。`external_ids` 可含 IMDb、平台资产、生成任务或评测任务编号。 |
| `tags` | 保存可追踪到的候选、结果和参考标签，保留标签名称、释义、全片或场景级、目录路径、命中旧标签或新词、候选来源、生成理由与证据 ID。全片标签可以用具体场景作证据，`scope.level` 仍为 `film`。 |
| `tag_sets` | 每个键对应一组有序标签 ID。约定键包括 `candidates`、`generated`、`review_input`、`pending_review`、`mounted`、`reference`，分别表示观测到的候选、生成终选、送评输入、生产待审、实挂和参考标签。已执行且结果为空时用空数组。生产实挂和评测中的模拟生成产出分别读取对应集合。 |
| `assessments` | 可为同一标签记录多次独立的评分。引用阶段、实际评审者、规则、维度分及通过状态，写入该评审的理由和依据。评分键引用评分规则中有定义的维度。未给分的维度留空，生成相关度、检索相似度、置信度等非评审分数可放入标签自己的 `metrics`，并引用运行的指标定义。 |
| `decisions` | 按处理顺序记录保留、淘汰、合并、替换、挂载等动作及触发原因。`other_tag_ids` 指向本片参与合并或替换的条目。理由缺失时使用 `null` 并记录缺口。 |
| `evidence` | 记录证据种类与可复查位置，按实际情况保存场景、时间范围、原文片段、网页链接，以及可选源附件。理由和引用分别保存。 |
| `audit` / `metrics` | 使用本次运行的阶段和指标定义，保存该片的耗时、计数、质量指标和异常。 |

标签 ID 仅在单片文件内唯一。独立复评或回放保留被评标签的快照，并用 `origin_ref` 指向上游 `run_id + movie_id + tag_id`。源文件即使暂不可读，该次复评仍有可显示的标签、分数和理由。新标签、库内旧词和同名不同场景候选以 ID 辨认。记录生成理由与具体评审理由时应保留各自原文或忠实摘录。

对确实未获得的数据，在对应条目或文件的 `gaps` 中写明原因和说明，`path` 使用相对文件根的 JSON Pointer。典型原因有未采集、不可用、不适用、已脱敏。数值 0 表示实测为零，空输出集合表示实测为空。读取端对缺失、未执行和失败应有各自的状态。未知生效值用缺口标明，避免用计划值填充实际字段。

## 写入和读取约定

1. **开跑时记录实验和生效输入。** 先分配实验、运行和影片 ID，保存计划、关系、代码状态、配置与输入证据。运行中间结果可以放在临时目录。v1 的可读运行目录采用终态快照，运行中进度由现有平台提供。
2. **收尾时发布。** 包括失败、取消和中断。先完成并校验附件、逐片文件及 `run.json`，在同一卷将写完的运行目录移到正式位置，再用临时文件和原子替换更新 `experiment.json`，最后更新根索引。并发写入须串行更新同一份共享索引，避免覆盖彼此。中途失败可以从临时记录补发，已发布运行保持不可变；后续更正写新运行并关联 `supersedes`。发布前校验可重跑，只有已登记的运行进入读端。
3. **附件必须可定位及校验。** 本地附件路径相对 `run.json` 所在目录，只使用正斜杠，且落在 `artifacts/` 下。记录文件字节数、原始字节的 SHA-256、媒体类型、可见级别。解析时拒绝绝对路径、回退段、外部跳转和实际落到根目录之外的文件。受限附件不得通过默认网页静态目录公开。
4. **先读小文件，再点开细节。** 从 `archive.json` 列出的实验 ID 读取各实验条目，按主父边构树。节点展示标题、变更和简要结论，配置组下展开各运行。点开运行读取片单、指标与阶段审计，点开影片才加载标签和证据。影片对照按同一影片 ID 对齐。引用找不到时显示缺失对象及已知 ID，其他节点仍可浏览。
5. **校验引用。** 索引 ID、路径和文件内容一致。实验和运行内的配置组匹配，片单与逐片文件一一对应。标签集合、评审证据、评分规则、模型、指标、阶段和关系边都应引用对应作用域的真实记录。写入端还应检查附件边界及哈希、无环关系、同一配置组的执行序号唯一，以及评分、分母和计时有效。

## 现有产物为新格式提供的字段

- 生产打标的任务详情、预挂标签、正式挂载和开放生成审计分别有自己的来源。导出时应以实际获取到的待审和实挂快照填相应集合。开放生成审计已有候选、去重、评分、挂载及阶段耗时等数据。 [任务详情](../src/tagplatform/orchestration/tasks.py) · [开放生成审计](../src/tagplatform/services/generation/open/mtg/pipeline.py)
- 闭环、开放、联网搜索评测的报告、原始结果和审计可作为运行和逐片记录的来源。开放评测的生成标签、Judge、独立复评应分别提取为标签和评分记录。 [评测产物读取](../src/tagplatform/orchestration/eval.py) · [开放评测报告](../src/tagplatform/services/eval/open_report.py)
- 并发试验已有生效批次、影片并发和详细调用审计；历史热梗归档也出现过送审前候选复用。v1 为这些场景保留运行对照和上游输入引用。已有历史记录可日后按需回填，具体旧文件结构留给回填工具处理。


## 示例与网页交接

下面是四种记录组成的最小示例，影片、指标和 SHA 都是合成数据。网页可用它实现首次加载、点开实验、点开运行和点开影片四步。

小样本结果触发扩批时，新增实验 `exp-batch-expanded`，其 `primary_parent` 为 `{"experiment_id":"exp-batch-pilot","relation":"continues","reason":"试跑通过后，用扩展片单查验稳定性。"}`。新增运行可继续引用原来的 Git 提交、模型和提示词。扩批的选片规则与实际片单保存在新增运行中，简要结论应注明交集、扩展样本和变化的条件。

### 四个文件


`archive.json`

```json
{
  "schema_version": 1,
  "record_type": "archive",
  "archive_id": "tagplatform-lab",
  "title": "影视标签实验",
  "tracks": [{"track_id": "open-batch", "title": "开放生成批次"}],
  "experiment_ids": ["exp-batch-pilot"]
}
```

`experiments/exp-batch-pilot/experiment.json`

```json
{
  "schema_version": 1,
  "record_type": "experiment",
  "experiment_id": "exp-batch-pilot",
  "track_id": "open-batch",
  "title": "开放生成 4×1 小样本试跑",
  "created_at": "2026-12-07T10:00:00+08:00",
  "primary_parent": null,
  "links": [],
  "brief": {
    "background": "合批后需要检查标签结果和复评链路。",
    "question": "4×1 能否在小样本上完整产出并复评？",
    "hypothesis": "合批流程能产出与影片证据对应的标签。",
    "design": "选择一部影片，关闭热梗搜索，固定模型和模板。",
    "success_criteria": ["生成及复评均完成", "通过项能定位到片内证据"]
  },
  "changes": [
    {
      "area": "config",
      "description": "调整场景批次，目录批次保持 1。",
      "before": {"scenes": 1, "directories": 1},
      "after": {"scenes": 4, "directories": 1}
    }
  ],
  "variants": [
    {
      "variant_id": "batch-4x1",
      "title": "4×1",
      "purpose": "treatment",
      "planned_parameters": {"generation_batch": {"scenes": 4, "directories": 1}}
    }
  ],
  "runs": [{"run_id": "run-batch-pilot-01", "variant_id": "batch-4x1", "attempt": 1}],
  "outcome": {
    "observations": [
      {
        "statement": "试跑完成，唯一送评标签通过。",
        "run_ids": ["run-batch-pilot-01"],
        "metric_ids": ["review_pass_rate"],
        "examples": [{"run_id": "run-batch-pilot-01", "movie_id": "fixture-night-station", "tag_id": "tag-01"}]
      }
    ],
    "decision": {"action": "continue", "reason": "先扩大样本检查稳定性。"},
    "limitations": ["仅一部影片，无对照组。"]
  }
}
```

`experiments/exp-batch-pilot/runs/run-batch-pilot-01/run.json`

```json
{
  "schema_version": 1,
  "record_type": "run",
  "experiment_id": "exp-batch-pilot",
  "run_id": "run-batch-pilot-01",
  "variant_id": "batch-4x1",
  "attempt": 1,
  "kind": "evaluation",
  "mode": "open",
  "execution": "generate_and_evaluate",
  "status": "completed",
  "started_at": "2026-12-07T10:00:00+08:00",
  "finished_at": "2026-12-07T10:00:03+08:00",
  "source": {
    "repo": "morning-gu/intelligent-tag-platform",
    "commit": "0123456789abcdef0123456789abcdef01234567",
    "ref": "main",
    "dirty": false
  },
  "links": [],
  "inputs": {"selection": "固定一片，按片单顺序处理。", "dataset": {"id": "demo-films", "version": "v1"}, "library": null},
  "config": {
    "effective": {
      "generation_batch": {"scenes": 4, "directories": 1},
      "concurrency": {"movies": 1, "review": 1},
      "modalities": ["script"],
      "web_memes_enabled": false
    },
    "models": {
      "generator": {"provider": "demo", "model": "generator-a", "revision": null},
      "reviewer": {"provider": "demo", "model": "reviewer-b", "revision": null}
    },
    "prompts": [],
    "rubrics": {
      "support-v1": {"title": "内容支持度", "dimensions": {"support": {"title": "内容支持度", "min": 0, "max": 3}}, "rule": "支持度达到 2 分即通过。"}
    },
    "assessors": {"review-panel": {"role": "independent_review", "independence": "different_model", "model_id": "reviewer"}}
  },
  "stages": [
    {"stage_id": "generate_scene", "title": "逐场生成", "depends_on": [], "model_id": "generator"},
    {"stage_id": "independent_review", "title": "独立复评", "depends_on": ["generate_scene"], "model_id": "reviewer"}
  ],
  "metric_definitions": {
    "reviewed_tags": {"title": "已复评标签数", "unit": "count", "population": "本次实际完成独立复评的送评标签", "definition": "按片内标签 ID 计数。"},
    "review_pass_rate": {
      "title": "独立复评通过率",
      "unit": "ratio",
      "population": "本次实际完成独立复评的送评标签",
      "definition": "通过标签数除以已复评标签数，未评标签不计入分母。",
      "rubric_id": "support-v1",
      "assessor_id": "review-panel"
    }
  },
  "metrics": {"review_pass_rate": {"value": 1, "numerator": 1, "denominator": 1}},
  "movies": [{"movie_id": "fixture-night-station", "title": "夜站（虚构）", "status": "succeeded"}],
  "audit": [
    {
      "stage_id": "independent_review",
      "status": "completed",
      "timing": {"wall_ms": 620, "queue_ms": 30, "call_sum_ms": 590},
      "counts": {"reviewed_tags": 1}
    }
  ],
  "gaps": [{"path": "/config/prompts", "reason": "not_captured", "detail": "合成示例未执行模型调用。"}]
}
```

`experiments/exp-batch-pilot/runs/run-batch-pilot-01/movies/fixture-night-station.json`

```json
{
  "schema_version": 1,
  "record_type": "movie",
  "run_id": "run-batch-pilot-01",
  "movie_id": "fixture-night-station",
  "title": "夜站（虚构）",
  "external_ids": {"fixture": "film-0001"},
  "status": "succeeded",
  "modalities": ["script"],
  "inputs": [{"role": "content", "label": "虚构剧本 v1", "external_id": "fixture:night-station-v1"}],
  "tag_sets": {"generated": ["tag-01"], "review_input": ["tag-01"]},
  "tags": [
    {
      "tag_id": "tag-01",
      "name": "末班车重逢",
      "description": "两位多年未见的朋友在车站等到末班车时重逢。",
      "scope": {"level": "film", "scene_ids": []},
      "catalog": {"match_type": "new_word", "directory_path": ["剧情", "情节"]},
      "origin": "generated",
      "source_reason": "车站重逢推动结局。",
      "source_evidence_ids": ["proof-1"],
      "assessments": [
        {
          "assessment_id": "review-01",
          "stage_id": "independent_review",
          "assessor_id": "review-panel",
          "rubric_id": "support-v1",
          "verdict": "pass",
          "scores": {"support": 3},
          "reason": "结尾明确写到二人在末班车到站时重逢。",
          "evidence_ids": ["proof-1"]
        }
      ],
      "decisions": [{"stage_id": "generate_scene", "action": "keep", "reason": "概括了贯穿影片的赴约主线。"}]
    }
  ],
  "evidence": [
    {
      "evidence_id": "proof-1",
      "kind": "script",
      "locator": "虚构剧本 v1，第六场",
      "scene_id": "scene-06",
      "quote": "末班车进站时，她在站台看见了十年未见的朋友。"
    }
  ],
  "audit": [
    {
      "stage_id": "independent_review",
      "status": "completed",
      "timing": {"wall_ms": 620, "queue_ms": 30, "call_sum_ms": 590},
      "counts": {"reviewed_tags": 1}
    }
  ],
  "metrics": {"review_pass_rate": {"value": 1, "numerator": 1, "denominator": 1}}
}
```
