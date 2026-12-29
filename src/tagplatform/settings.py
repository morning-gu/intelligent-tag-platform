"""配置层：全局 Settings 与缓存读取。

分层红线：本模块不得 import fastapi（设计文档 §9.4）。
环境变量前缀 `TAGPLT_`（如 `TAGPLT_DATABASE_PATH`）。
"""

from functools import lru_cache
from pathlib import Path
from typing import Annotated

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


OPEN_BATCH_SIZE_MIN = 1
OPEN_BATCH_SIZE_MAX = 16
OpenBatchSize = Annotated[int, Field(ge=OPEN_BATCH_SIZE_MIN, le=OPEN_BATCH_SIZE_MAX)]


class Settings(BaseSettings):
    """平台全局配置。

    后续任务统一经 `get_settings()` 取配置；测试可直接构造
    `Settings(database_path=":memory:")` 覆盖默认值。
    """

    model_config = SettingsConfigDict(env_prefix="TAGPLT_", env_file=".env",
                                     extra="ignore")

    # 内容管理和评测启动时共用的默认数据集。留空时由前端选择。
    dataset_root: str = ""
    # SQLite 数据库文件路径
    database_path: str = "data/tagplatform.db"
    # 数据库 URL（数据层重构 Task 1）：如 sqlite:///data/tagplatform.db
    # 或 postgresql+psycopg://…；空串 = 未指定，回落 sqlite 文件路径口径
    # （统一由 database_engine_url property 裁决，database_path 旧口径
    # 继续兼容；TAGPLT_DATABASE_URL 可覆盖）
    database_url: str = ""
    # Gauss/PG：TAGPLT_DATABASE_PASSWORD 整串覆盖 URL 密码段（密码含 @ 免转义）
    database_password: str = Field(default="", repr=False)
    # Gauss 目标 schema（search_path 隔离；共享实例默认收敛 tagplatform）。
    # 空值归一见 _normalize_db_schema：显式空串（pydantic present-but-empty
    # 会覆盖默认值）视同未配置，堵共享库 public 落点
    db_schema: str = "tagplatform"

    @field_validator("db_schema")
    @classmethod
    def _normalize_db_schema(cls, value: str) -> str:
        """db_schema 归一：去首尾空白，空串 → tagplatform（默认口径）。

        共享 Gauss 实例上空 schema 会在连接层（engines._gauss_connect_
        kwargs）兜底 public——多租户互踩同一 schema。app 装配与 alembic
        env 都经 Settings 取值，这里归一后空 schema 到不了连接层；连接层
        自身的 public 兜底仅服务直接调用该纯函数的场景（测试钉死，不改）。
        """
        return value.strip() or "tagplatform"

    # 句向量模型（1024 维）。2026-11-05 由 e5-base 换到 BGE-M3：
    # 同一批 87 条人工标注上 AUC 0.903→0.928，且"重复 vs 新词"的分差
    # 0.028→0.187（e5 把所有中文短词挤在 0.85-0.95，阈值只能在噪声里切）。
    # 换模型必须重灌 tag_catalog.embedding / tag_define.embedding（python -m tagplatform.reembed）。
    embedding_model: str = "BAAI/bge-m3"
    # True 时用确定性 MockEmbedder（测试专用，绝不触发模型下载）
    use_mock_embedder: bool = False
    # 嵌入后端：local（默认，sentence-transformers 本地加载）/ remote
    # （OpenAI 兼容 /v1/embeddings，如 http://9.15.87.193:8193/v1 的 bge-m3）。
    # 两后端同模型同一语义空间（bge-m3 纯文本无前缀），阈值无需重校准；
    # 切换后端后库内存量向量建议跑 python -m tagplatform.reembed 重灌归一。
    embedding_backend: str = "local"
    # remote 后端服务地址（含 /v1 前缀，与 OPENAI_BASE_URL 口径一致）
    embedding_api_base: str = ""
    embedding_api_model: str = "bge-m3"
    # 大目录分批请求上限（551 条目录标签 ≈ 18 批）
    embedding_api_batch: int = 32
    embedding_api_timeout: float = 60.0

    # ---------- 阶段 2：智能标签生产（LLM 客户端与生成流水线） ----------

    # LLM 模型名（OpenAI 兼容端点）
    llm_model: str = "Qwen3.8-27B"
    # Base URL / API Key 的环境变量名（.env 提供，make_llm_client 构建 transport 时读取）
    llm_base_url_env: str = "OPENAI_BASE_URL"
    llm_api_key_env: str = "OPENAI_API_KEY"
    # 采样温度
    llm_temperature: float = 0.7
    # 请求体额外字段（JSON 对象，经 OpenAI SDK extra_body 合并进请求顶层）：
    # 端点专属开关的通用出口，如 vLLM 的
    # {"chat_template_kwargs": {"enable_thinking": false}}（qwen3 系默认
    # 模板开思维链，思维链后输出形态漂移——closed 判定实测从数组漂成单
    # 对象；transformers serving 忽略未知字段不受影响）。空 = 不附加
    llm_extra_body: dict | None = None
    # 相邻 LLM 请求最小间隔秒数（限速）
    llm_request_interval: float = 0.5
    # LLM 传输超时三件套（秒，2026-12-13 端点假死/滴流事故后引入）：
    # connect=建连；read=相邻 SSE 字节静默上限（防全静默挂起）；
    # call=单次请求总时限（防滴流挂起——per-read 计时会被偶发字节
    # 重置，唯总时限可兜）。write/pool 维持 SDK 默认 600s（多帧
    # base64 上传不随 read 收紧）。可经 TAGPLT_LLM_* 环境变量覆盖
    llm_connect_timeout: float = Field(default=5.0, gt=0)
    llm_read_timeout: float = Field(default=60.0, gt=0)
    llm_call_timeout: float = Field(default=1200.0, gt=0)
    # complete() 传输重试次数（原写死 3；真实评测跑可降 2 收敛更快）
    llm_max_retries: int = Field(default=3, ge=1)
    # 在途 LLM 请求全进程预算（信号量容量，4 run × 并发 4 满配口径）
    llm_max_inflight: int = Field(default=16, ge=1)
    # 活跃评测 run 总数上限（closed/open/websearch 三形态合计，
    # TAGPLT_EVAL_MAX_ACTIVE_RUNS 可覆盖）：与 llm_max_inflight 同属
    # eval-concurrent 设计（准入放开 + 网关护栏）的两个旋钮，独立可配
    # ——4 run × 4 在途是默认组合，不是耦合常量
    eval_max_active_runs: int = Field(default=4, ge=1)
    # True 时用确定性 MockLLMClient（测试专用，零网络）
    use_mock_llm: bool = False
    # 模式 A 向量召回全局 top-k；配置名为兼容旧环境变量/API 保留
    recall_top_k_per_type: int = 50
    # 模式 A 判定：G——单批最大打分数量（每批一次 LLM 调用，防输出截断）
    # 兼 per_dir 预算步长（B_i = B_0 + N_i//(λ·G) 的分母），两模式共享；
    # 组内全部批次完成后才合并门控截断。<=0 视为 1
    closed_batch_size: int = 5
    # ---------- producer v10：分目录召回预算与选择门槛（2026-12，spec
    # docs/superpowers/specs/2026-12-10-closed-per-dir-recall-design.md） ----------
    # 闭环召回策略：per_dir（分目录预算，v10 默认）/ global（旧全局
    # top-k 路径，保留供 A/B 单变量对照）。非法值启动即错
    closed_recall_mode: str = "per_dir"
    # 召回倍数 R：预期召回总数 T = K×R（T 仅作保底推导输入，允许 ΣC_i 超出）
    closed_recall_multiplier: int = 5
    # 召回批次递增系数 λ：B_i = B_0 + N_i//(λ·G)，越大目录预算增长越慢
    #（≥1 校验：λ=0 会让公式除零）
    closed_recall_lambda: int = 6
    # 单目录召回上限 T_D：C_i = min(G·B_i, T_D, N_i)；0 按字面语义（全部
    # C_i=0 → 空候选显式失败）
    closed_recall_per_dir_cap: int = 50
    # 选择门槛 Z：组内最高 Sf 严格大于该值的目录才有每目录保底资格
    #（v10「有效目录」口径）
    closed_selection_threshold: float = 0.5
    # ---------- producer v11：帧预算（2026-12，spec
    # docs/superpowers/specs/2026-12-12-closed-empty-retry-frame-budget-design.md） ----------
    # 多模态请求帧预算：>0 = 有帧场景按时长降序取前 N、每场景 1 张中帧
    #（单请求 ≤N 帧——治「每批全量重发 15-159 帧」的端点退化触发面与
    # 十倍冗余）；0 = 纯文本不发帧；负 = 旧 v8 头/中/尾三帧全量（A/B
    # 对照臂）。生产/评测共享生效
    closed_frame_budget: int = 10

    # ---------- 闭环 rerank 排序腿（2026-12-24，网关交叉编码器） ----------
    # rerank_model 排序策略的模型名：POST {llm_base}/rerank（Cohere 风格
    # results[{index, relevance_score}]），base/key 复用 LLM 端点两环境
    # 变量（llm_base_url_env/llm_api_key_env 指向名）
    closed_rank_rerank_model: str = "Qwen3-Rerank-4B"

    # ---------- 闭环片内并发（2026-12，单影片锚点级并行打分） ----------
    # 场景/角色锚点同时打分的最大并发数：>1 时 _score_mount_pools 的
    # 逐锚点循环改线程池并行（锚点间彼此独立——relevance→门控→证据腿
    # 只在锚内有序）；1 = 串行（与旧代码逐字节相同的零漂移路径）。
    # 仅影片内部并发，影片间并发不受此字段影响（沿用 generation_workers/
    # eval_max_active_runs）。env TAGPLT_CLOSED_INNER_CONCURRENCY。
    closed_inner_concurrency: int = Field(default=4, ge=1)

    @field_validator("closed_recall_mode")
    @classmethod
    def _check_closed_recall_mode(cls, value: str) -> str:
        if value not in ("global", "per_dir"):
            raise ValueError(
                f"closed_recall_mode 需为 global 或 per_dir，当前: {value!r}")
        return value

    @field_validator("closed_recall_lambda")
    @classmethod
    def _check_closed_recall_lambda(cls, value: int) -> int:
        if value < 1:
            raise ValueError(
                f"closed_recall_lambda 需 ≥ 1（预算公式 λ·G 作分母，0 会除零），"
                f"当前: {value}")
        return value

    @field_validator("closed_recall_per_dir_cap")
    @classmethod
    def _check_closed_recall_per_dir_cap(cls, value: int) -> int:
        if value < 0:
            raise ValueError(
                f"closed_recall_per_dir_cap 需 ≥ 0（负值曾是 env 拼写错误"
                f"入口——召回层已钳为 C_i=0，此处启动即错防误配），"
                f"当前: {value}")
        return value
    # ---------- 阶段 2.6：ICXML 式生成召回（2026-12，实验开关） ----------
    # LLM 自由生成标签词再语义映射回标签库（ICXML generate+rerank 的移植）：
    # 在向量召回之外多开一条「生成腿」，两路候选按 tag_id 去重合并（取较高
    # 映射余弦）。默认关（零行为变化）；TAGPLT_CLOSED_GENERATE_RECALL=true
    # 开启（闭环评测/生成均生效）
    closed_generate_recall: bool = False
    # 生成腿让 LLM 自由生成的标签词数量上限
    closed_generate_recall_count: int = 20
    # 生成词映射回库的余弦下限（低于此值视为映射失败、不收该词）
    closed_generate_recall_min_cos: float = 0.45
    # 封闭式生成的三模态证据权重（逗号分隔，顺序固定 content,scene,frame）：
    # 融合分 Sevi = Σ w_m×(S_m−1)/4。权重和会归一化处理，3:3:4 写成
    # "0.3,0.3,0.4" 或 "3,3,4" 均可（TAGPLT_CLOSED_EVI_WEIGHTS 可覆盖）
    # ---------- 阶段 2.5：closed 产出的置信度计算（2026-12） ----------
    # 置信度 Craw = w1·Ccons + w2·Cver + w3·Cmod（评分一致性 / 证据可验性 /
    # 跨模态一致性）。逗号分隔，顺序固定 (Ccons, Cver, Cmod)，权重和归一化
    #（TAGPLT_CLOSED_CONFIDENCE_WEIGHTS 可覆盖，"45,30,25" 与 "0.45,0.30,0.25" 等价）
    closed_confidence_weights: str = "0.45,0.30,0.25"
    # Ccons 的波动容忍参数 b：Ccons = exp(−As/b)（As = 三次 Sevi 融合分的总体方差）
    closed_confidence_variance_tolerance: float = 0.2
    # Cmod 的融合系数 j：Cmod = j·Cs + (1−j)·(1−Cc)
    closed_confidence_fusion_j: float = 0.5
    # closed 置信度计算总开关（TAGPLT_CLOSED_CONFIDENCE_ENABLED）：False =
    # 跳过 Craw 计算与 MD 报告（省每标签 3 次 LLM 调用），标签 confidence
    # 落 NULL（审核中心显示"暂无"）。开关开启时内部降级语义不变（计算失败
    # 保留 producer 原值）。
    closed_confidence_enabled: bool = True
    # 生成任务线程池大小；0 = 同步执行（测试与单步调试）
    generation_workers: int = 2

    # ---------- 阶段 3：审核后台（会话认证） ----------

    # 会话令牌 HMAC 密钥（TAGPLT_SESSION_SECRET）；默认值仅供开发/测试，
    # 生产必改（泄漏即可伪造任意用户登录态，README 环境变量表警告）
    session_secret: str = "dev-secret"
    # 用户账号配置文件（TAGPLT_USERS_FILE 可覆盖）：yaml 顶层列表，每条
    # username / password_hash / role——口令是哈希值（hash_password 产物，
    # 不是明文）。空 = 回落单管理员 admin（口令 admin_password）。换用户/
    # 改口令 = 改此文件后重启（无运行时建号 API，数据层重构 Task 11 配置化）
    users_file: str = ""
    # 回落单管理员的口令（TAGPLT_ADMIN_PASSWORD：进程 env 与 .env 均生效，
    # 进程 env 优先——pydantic-settings 口径）。users_file 配了多用户时本
    # 字段不参与（yaml 口令是哈希值）。repr=False：口令不进 Settings 的
    # repr（与 api key 字段同卫生口径）
    admin_password: str = Field(default="admin123", repr=False)

    # ---------- 日志 ----------

    # 根日志级别（TAGPLT_LOG_LEVEL 可覆盖）。生成流水线与过滤责任链的
    # 逐环节日志走 INFO；排查"标签怎么被丢的"时设 DEBUG 可看到传入明细
    log_level: str = "INFO"

    # ---------- 阶段 6：MovieTagGen 移植的开放式生成（2026-11） ----------
    # 喂给模型的输入模态（逗号分隔）：video=关键帧 / script=场景文本 /
    # dialogue=台词。默认三种全开（full）；关掉某项即对应消融变体，其余
    # 参数不动——这是 `eval/ablation.py` 的前提，别在这里顺手改别的默认值。
    mtg_modalities: str = "video,script,dialogue"
    # 每个场景取几张关键帧 / 全片最多几张（超出按场景轮转截断）
    mtg_frames_per_scene: int = 2
    mtg_max_frames: int = 24
    # 仅作全片级的缺省配额，任务显式 Top-N 与单目录上限优先。
    open_default_content_cap: int = Field(default=10, ge=1)
    open_default_content_per_dir: int = Field(default=2, ge=1)
    # 一次候选生成请求中的场景数、目标目录数和角色数（角色数仅作用于角色级生成）。
    mtg_scene_batch_size: OpenBatchSize = 1
    mtg_directory_batch_size: OpenBatchSize = 3
    mtg_character_batch_size: OpenBatchSize = 1
    # 生产评分是开放生成的必经阶段。
    mtg_judge_model: str = "Qwen3.8-27B"
    mtg_judge_temperature: float = 0.0
    # 开放任务显式开启且已配置所选后端密钥时使用这些搜索配置。
    mtg_web_memes_model: str = "Qwen3.8-27B"
    mtg_web_derived_search_budget: int = Field(default=5, ge=1, le=20)
    mtg_web_generic_search_budget: int = Field(default=5, ge=1, le=20)
    # 网络热梗搜索单次模型调用时限（秒）；搜索轮次由各自 budget 控制，不设总时限
    mtg_web_memes_timeout: float = Field(default=180.0, gt=0)
    # 开放生成在线相似影片参考检索默认参数（二阶段可选启用）
    open_film_references_top_k: int = Field(default=5, ge=1, le=20)
    open_film_references_min_similarity: float = Field(default=0.5, ge=-1.0, le=1.0)
    open_film_references_min_relevance: float = Field(default=0.8, ge=0.0, le=1.0)
    # 标签价值三方向权重（逗号分隔，顺序固定：内容呈现, 内容搜索, 内容推荐；
    # 开放生产和评审按标签挂载层级 content/scene/character 分别读取）
    tag_value_weights_content: str = "0.30,0.40,0.30"
    tag_value_weights_scene: str = "0.60,0.40,0.00"
    tag_value_weights_character: str = "0.60,0.40,0.00"
    # 默认不保存开放生成的请求和回答。仅在显式配置采样目录时按批采集。
    mtg_prompt_sample_dir: str = ""

    @property
    def database_engine_url(self) -> str:
        """实际建库 URL：`database_url` 优先，空则按 sqlite 文件路径构造。

        引擎工厂（capabilities/storage/engines.py）与应用装配（api 与
        alembic env）统一从这里取 URL——多库切换只需配 `database_url`，
        旧 `database_path` 口径经回落分支保持兼容。
        """
        if self.database_url:
            return self.database_url
        return f"sqlite:///{self.database_path}"

    @property
    def mtg_modality_set(self) -> frozenset[str]:
        """`mtg_modalities` → 模态集合（空/全空串回落 full，不让任务裸跑）。

        `services/eval/ablation.py` 的 `Variant` 会用同一套名字校验，非法值
        在这里就报错，而不是等流水线跑到一半才发现拼错了。
        """
        from tagplatform.services.eval.ablation import MODALITIES

        names = {part.strip().lower() for part in self.mtg_modalities.split(",")
                 if part.strip()}
        if not names:
            return frozenset(MODALITIES)
        unknown = names - set(MODALITIES)
        if unknown:
            raise ValueError(
                f"mtg_modalities 含未知模态 {sorted(unknown)}，"
                f"只支持 {list(MODALITIES)}")
        return frozenset(names)

    @property
    def closed_confidence_weight_values(self) -> tuple[float, float, float]:
        """`closed_confidence_weights` → 归一化三权重 (Ccons, Cver, Cmod)。

        与 `closed_evi_weight_values` 同款式：收口到 `parse_weight_triple`
        （延迟 import 镜像同文件 `tag_value_weights` 先例，避免 settings →
        closed → settings 顶层环），权重和为 0 视为配置错误，解析失败在
        首次取值时报错。
        """
        from tagplatform.services.generation.closed.run_config import (
            parse_weight_triple)

        return parse_weight_triple(
            self.closed_confidence_weights, "closed_confidence_weights")

    @property
    def tag_value_weights(self) -> dict[str, tuple[float, float, float]]:
        """标签价值三方向权重表（按标签种类 content/scene/character 归一化）。"""
        from tagplatform.services.tags.value_scoring import parse_direction_weights

        return {
            "content": parse_direction_weights(
                self.tag_value_weights_content, "tag_value_weights_content"),
            "scene": parse_direction_weights(
                self.tag_value_weights_scene, "tag_value_weights_scene"),
            "character": parse_direction_weights(
                self.tag_value_weights_character, "tag_value_weights_character"),
        }

    # ---------- 开放生成候选与库内标签对齐 ----------
    open_library_enabled: bool = True
    # 候选与库内最近标签的余弦达到阈值时交给 LLM 复核是否为同一概念。
    open_library_suspect_cosine: float = 0.75
    # 名字字符重合度（Jaccard）≥ 该值判"疑似重复"
    open_library_name_overlap: float = 0.40
    # 疑似对子交给 LLM 复核"是不是同一个概念"（一批一次调用）；
    # 复核通过才把候选替换成库内标准名，失败/关掉则不替换
    open_library_verify_enabled: bool = True
    # 复核调用的输出上限：推理模型在模棱两可的对子上会把思考写爆
    # （实测一次 27k tokens，任务从 4 分钟拖到 7 分钟），这里硬性兜底
    open_library_verify_max_tokens: int = 8192
    # 替换总开关：关掉则只标记不替换（回到"只标记"口径）
    open_library_replace_enabled: bool = True

    # ---------- 阶段 9：开放评测（2026-11） ----------
    # 评审模型三件套（spec §6）：独立评审端点。回落链：三键全空 = 回落主
    # LLM 设置（llm_model + llm_base_url_env/llm_api_key_env，当前即同模
    # 评审——同模时报告头固定渲染警示）；model 配了而两个 env 名空时，
    # 模型与 env 名逐键回落主端点。推理参数（temperature / max_tokens /
    # extra_body）与生产 Judge 完全一致。
    open_eval_review_model: str = "Qwen3.8-27B"
    open_eval_review_base_url_env: str = ""
    open_eval_review_api_key_env: str = ""
    open_eval_detailed_audit: bool = False
    # ---------- 阶段 10：通用工具调用能力（2026-12） ----------
    # 百度千帆联网搜索 API Key（格式 bce-v3/AK/SK，作为 Bearer token）。
    # 在千帆控制台「应用密钥」页面创建；空串 = 未配置，工具调用时返回错误提示
    baidu_search_api_key: str = Field(default="", repr=False)
    # 博查开放平台 API Key（Web Search 和 AI Search 共用）。
    bocha_search_api_key: str = Field(default="", repr=False)
    # 博查搜索默认模式（工具级开关）："web" = Web Search，
    # "ai" = 非流式 AI Search（检索结果附带生成答案，见 raw），
    # "both" = 双发（缺省）：打标链路每目录先 AI Search（提示词 =
    # 《片名》+目录名+目录描述）再 Web Search，AI 命中排在 web 命中前
    # （见 websearch producer._collect_hits）。工具实例只认 web/ai——
    # "both" 在聚合入口与工厂翻译成 "web"，AI 腿由 producer 直建
    # 工具单独发起；params 显式 mode 永远优先，热梗搜索链路显式钉死
    # mode="web" 不受影响。
    bocha_search_mode: str = "both"
    # 联网搜索站点限定（include）：多域以 | 或 , 分隔（如 1905.com|baike.baidu.com）。
    # 博查透传 include 字符串；百度 provider 按同一分隔符拆成 sites 列表。
    # 注意供应商索引差异：博查索引无 baidu.com 系页面，限定百度域会零命中。
    # 空串 = 不限定（默认，行为与未配置时一致）
    search_include_sites: str = ""
    # websearch 模式 LLM 内置工具入口（OpenAI 联网搜索）：JSON 数组随
    # extra_body 顶层合并进请求体，如 TAGPLT_WEBSEARCH_LLM_TOOLS=
    # [{"type":"web_search"}]。仅联网搜索生成链路生效；未配置/空 = 不附加
    # （零行为变化）。与外部搜索供应商检索（博查/百度）互补——模型侧
    # 自带联网能力时开启
    websearch_llm_tools: list[dict] | None = None
    # 豆瓣获奖页直查工具（v7 智能体增益腿，2026-12-24）：开启后 v7 工具表
    # 与 schema 恒注册 douban_awards——按届次直抓豆瓣整页获奖枚举，绕开
    # 搜索摘要截断（金球/欧洲电影节枚举页的摘要覆盖缺口）。无 key 依赖
    # （免密直连）；关闭 = v7 只注册搜索供应商工具（回到 2026-12-23 行
    # 为）。TAGPLT_DOUBAN_AWARDS_ENABLED 可覆盖
    douban_awards_enabled: bool = True
    # 企业内网 HTTP 代理地址（如 http://proxyhk.huawei.com:8080）。
    # 代理拦截 TLS 时需配合 http_verify_ssl=False；空串 = 直连
    http_proxy: str = ""
    # HTTP SSL 证书验证开关。代理拦截 TLS（企业内网常见）时需 False；
    # 生产外网环境应保持 True（TAGPLT_HTTP_VERIFY_SSL 可覆盖）
    http_verify_ssl: bool = True
    # HTTP 请求超时秒数（工具调用统一）
    http_timeout: float = 15.0

    # ---------- 数据层重构（2026-12）：统一输出根 ----------
    # 四域（generation / eval closed / open / websearch）任务产物的共同
    # 落盘根（TAGPLT_OUTPUT_ROOT 可覆盖），run 目录协议见
    # services/runs/protocol.py。原五个独立根/审计目录字段
    # （eval_output_root / open_eval_output_root /
    # websearch_eval_output_root / mtg_report_dir /
    # closed_confidence_report_dir）收敛为下方派生 property（同名替换，
    # eval 三服务取值点零改动）；mtg 审计与置信度报告目录不再走
    # Settings——由调用方传 `run_dir/audit`（无 run 目录时兜底
    # output_root/generation/audit，见 protocol.generation_audit_root）。
    output_root: str = "data/outputs"

    @property
    def generation_output_root(self) -> str:
        """生成 run 落盘根：`output_root/generation`。"""
        return str(Path(self.output_root) / "generation")

    @property
    def tag_import_output_root(self) -> str:
        """后台标签导入任务落盘根。"""
        return str(Path(self.output_root) / "imports")

    @property
    def eval_output_root(self) -> str:
        """闭环评测产物落盘根（评测代码唯一的写盘位置，DB 零写入红线）：
        `output_root/eval/closed`。"""
        return str(Path(self.output_root) / "eval" / "closed")

    @property
    def open_eval_output_root(self) -> str:
        """开放评测产物落盘根（评测代码唯一的写盘位置，DB 零写入红线）：
        `output_root/eval/open`。"""
        return str(Path(self.output_root) / "eval" / "open")

    @property
    def websearch_eval_output_root(self) -> str:
        """联网搜索评测产物落盘根（评测代码唯一的写盘位置，DB 零写入
        红线）：`output_root/eval/websearch`。"""
        return str(Path(self.output_root) / "eval" / "websearch")


@lru_cache
def get_settings() -> Settings:
    """返回全局单例 Settings（lru_cache 缓存，进程内只构造一次）。"""
    return Settings()
