"""配置层：全局 Settings 与缓存读取。

分层红线：本模块不得 import fastapi（设计文档 §9.4）。
环境变量前缀 `TAGPLT_`（如 `TAGPLT_DATABASE_PATH`）。
"""

from functools import lru_cache
from pathlib import Path
from typing import Annotated

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


OpenBatchSize = Annotated[int, Field(ge=1, le=16)]
DEFAULT_WEB_MEME_SEARCH_BUDGET = 10


class Settings(BaseSettings):
    """平台全局配置。

    后续任务统一经 `get_settings()` 取配置；测试可直接构造
    `Settings(database_path=":memory:")` 覆盖默认值。
    """

    model_config = SettingsConfigDict(env_prefix="TAGPLT_", env_file=".env",
                                     extra="ignore")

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
    llm_model: str = "qwen3.7-plus"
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
    closed_evi_weights: str = "0.3,0.3,0.4"
    # ---------- 阶段 2.5：closed 产出的置信度计算（2026-12） ----------
    # 置信度 Craw = w1·Ccons + w2·Cver + w3·Cmod（评分一致性 / 证据可验性 /
    # 跨模态一致性）。逗号分隔，顺序固定 (Ccons, Cver, Cmod)，权重和归一化
    #（TAGPLT_CLOSED_CONFIDENCE_WEIGHTS 可覆盖，"45,30,25" 与 "0.45,0.30,0.25" 等价）
    closed_confidence_weights: str = "0.45,0.30,0.25"
    # Ccons 的波动容忍参数 b：Ccons = exp(−As/b)（As = 三次 Sevi 融合分的总体方差）
    closed_confidence_variance_tolerance: float = 0.2
    # Cmod 的融合系数 j：Cmod = j·Cs + (1−j)·(1−Cc)
    closed_confidence_fusion_j: float = 0.5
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

    # ---------- 阶段 5：上传即生成资产（2026-11） ----------

    # 数据集根目录（MovieNet）；上传文件名命中后从这里取标注与关键帧
    dataset_root: str = "/cache/MovieNet"
    # 已备好的"影片资产目录"根：每部片一个子目录，内含 content.json 与
    # frames/（scene_XXX_frame_N.jpg）。这是"直接注册资产"入口的来源，
    # 与上传视频那条路并行存在（TAGPLT_MOVIE_ASSET_ROOT 可覆盖）。
    # 说明：目录布局按 2026-11 的现有布局写死，改布局只需改这里。
    movie_asset_root: str = "/cache/h50065879/movie_asset/movie_asset"
    # 目录导入的额外帧根（逗号分隔）：配置根与它的父目录之外，再补几个位置。
    # 生成任务找关键帧时会按 asset_id 在这些根下面自动反查目录。
    movie_asset_extra_roots: str = ""
    # 每场景抽几张关键帧喂多模态模型
    asset_frames: int = 3
    # 场景级并发（生成资产的模型调用）
    asset_workers: int = 4
    # 默认保留场景内全部字幕；显式配置时可为资产构建指定每场条数。
    asset_dialogue_limit: int | None = None
    # 是否让模型推断数据集没有的字段（中文描述/氛围/事件/说话人/剧情时间地点）。
    # False = 只填数据集事实，一次模型调用都不发。
    asset_infer: bool = True

    # ---------- 阶段 6：MovieTagGen 移植的开放式生成（2026-11） ----------
    # 喂给模型的输入模态（逗号分隔）：video=关键帧 / script=场景文本 /
    # dialogue=台词。默认三种全开（full）；关掉某项即对应消融变体，其余
    # 参数不动——这是 `eval/ablation.py` 的前提，别在这里顺手改别的默认值。
    mtg_modalities: str = "video,script,dialogue"
    # 每个场景取几张关键帧 / 全片最多几张（超出按场景轮转截断）
    mtg_frames_per_scene: int = 2
    mtg_max_frames: int = 24
    # 一次候选生成请求中的场景数和目标目录数。
    mtg_scene_batch_size: OpenBatchSize = 1
    mtg_directory_batch_size: OpenBatchSize = 1
    # judge：模型与开关（关掉则不过滤）
    mtg_judge_model: str = "deepseek-v4.1-flash"
    mtg_judge_enabled: bool = True
    mtg_judge_temperature: float = 0.0
    # 开放任务显式开启且已配置所选后端密钥时使用这些搜索配置。
    mtg_web_memes_model: str = "deepseek-v4.1-flash"
    mtg_web_memes_search_budget: int = Field(default=DEFAULT_WEB_MEME_SEARCH_BUDGET, ge=1, le=20)
    mtg_web_memes_timeout: float = Field(default=180.0, gt=0)
    # 标签价值三方向权重（逗号分隔，顺序固定：内容呈现, 内容搜索, 内容推荐；
    # 运行时自动归一化，按标签种类 content/scene/character 分别取值，
    # Judge 过滤与开放评测评审共用同一组配置）
    tag_value_weights_content: str = "0.30,0.40,0.30"
    tag_value_weights_scene: str = "0.50,0.40,0.10"
    tag_value_weights_character: str = "0.55,0.30,0.15"
    # 平台开放生成按批采集提示词样本；空字符串可关闭。
    mtg_prompt_sample_dir: str = "docs/open-tag-prompts"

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
    def closed_evi_weight_values(self) -> tuple[float, float, float]:
        """`closed_evi_weights` → 归一化三模态权重 (content, scene, frame)。

        权重和为 0 视为配置错误（无从归一化）；解析失败在启动/首次取值时
        就报错，不让任务跑到一半才发现写错了。
        """
        try:
            raw = [float(part) for part in self.closed_evi_weights.split(",")
                   if part.strip()]
        except ValueError as exc:
            raise ValueError(
                f"closed_evi_weights 无法解析: {self.closed_evi_weights!r}") from exc
        if len(raw) != 3 or any(w < 0 for w in raw) or sum(raw) <= 0:
            raise ValueError(
                "closed_evi_weights 需为三个非负数（content,scene,frame），"
                f"当前: {self.closed_evi_weights!r}")
        total = sum(raw)
        return (raw[0] / total, raw[1] / total, raw[2] / total)

    @property
    def closed_confidence_weight_values(self) -> tuple[float, float, float]:
        """`closed_confidence_weights` → 归一化三权重 (Ccons, Cver, Cmod)。

        与 `closed_evi_weight_values` 同款式：权重和为 0 视为配置错误，
        解析失败在首次取值时报错，不让任务跑到一半才发现写错了。
        """
        try:
            raw = [float(part)
                   for part in self.closed_confidence_weights.split(",")
                   if part.strip()]
        except ValueError as exc:
            raise ValueError(
                "closed_confidence_weights 无法解析: "
                f"{self.closed_confidence_weights!r}") from exc
        if len(raw) != 3 or any(w < 0 for w in raw) or sum(raw) <= 0:
            raise ValueError(
                "closed_confidence_weights 需为三个非负数"
                f"（Ccons,Cver,Cmod），当前: {self.closed_confidence_weights!r}")
        total = sum(raw)
        return (raw[0] / total, raw[1] / total, raw[2] / total)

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

    # ---------- 阶段 7：用标签库提升开放生成质量（2026-11） ----------
    # 总开关：关掉 = 回到"不看库"的旧行为（提示不注入、分档不做、排序不含分档）
    open_library_enabled: bool = True
    # 生成前注入的库内标签个数（只给名字）
    open_library_hint_enabled: bool = True
    open_library_hint_count: int = 30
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

    # ---------- 阶段 8：闭环评测（2026-11） ----------
    # MovieTags 基准数据集根（gt/*.csv 三列 movieId,tagId,relevance +
    # data/<ttID>/content.json），全程只读。不支持前端提交任意路径
    # （防误指）——换数据集根 = 改 .env（TAGPLT_EVAL_DATASET_ROOT）。
    eval_dataset_root: str = "/cache/MovieTags"

    # ---------- 阶段 9：开放评测（2026-11） ----------
    # 评审模型三件套（spec §6）：独立评审端点。回落链：三键全空 = 回落主
    # LLM 设置（llm_model + llm_base_url_env/llm_api_key_env，当前即同模
    # 评审——同模时报告头固定渲染警示）；model 配了而两个 env 名空时，
    # 模型与 env 名逐键回落主端点，评审参数始终单独生效。
    open_eval_review_model: str = ""
    open_eval_review_base_url_env: str = ""
    open_eval_review_api_key_env: str = ""
    # 评审模型推理强度（extra_body.reasoning_effort）：glm-5.3-flash 始终思考、
    # 默认推理量极大会撞 max_tokens 截断致漏判，low 档推理几百 token 即完整
    # 输出。空串 = 不携带（模型不支持该字段时设空）。
    open_eval_review_reasoning_effort: str = "low"
    open_eval_review_max_tokens: int = Field(default=8192, gt=0)
    open_eval_review_concurrency: int = Field(default=4, gt=0)
    open_eval_detailed_audit: bool = False
    # ---------- 阶段 10：通用工具调用能力（2026-12） ----------
    # 百度千帆联网搜索 API Key（格式 bce-v3/AK/SK，作为 Bearer token）。
    # 在千帆控制台「应用密钥」页面创建；空串 = 未配置，工具调用时返回错误提示
    baidu_search_api_key: str = Field(default="", repr=False)
    # 博查开放平台 API Key（Web Search 和 AI Search 共用）。
    bocha_search_api_key: str = Field(default="", repr=False)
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
