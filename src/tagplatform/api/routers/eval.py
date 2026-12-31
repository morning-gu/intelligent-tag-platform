"""评测 admin API 薄路由：闭环 `/api/v1/eval/closed`（21 端点）+ 开放
`/api/v1/eval/open`+ 联网搜索
`/api/v1/eval/websearch`（10 端点，produce 统计型），全部仅 admin。

接入层只做协议转换：请求模型声明校验（mode 词表外 / 类型不符 → 422 自动）
→ Depends 注入（admin 门槛 require_admin、ClosedEvalService /
OpenEvalService / WebSearchEvalService 单例、Settings）→ 调编排 → 返回。
闭环与联网搜索评测起跑使用三路径（数据层重构 Task 10：library_xlsx_path 必填、gt_path
显式优先（dataset 推导兜底——至少其一）、dataset_root 可空回落进程
override/settings；评测链零 DB，库来自磁盘 xlsx）。起跑校验序（三路径
422）、run 目录守卫（路径越界防拼接）、读侧容错（非原子写序窗口
不 500）与 θ 门校验全部在 tagplatform.orchestration.eval（用例清单见该
模块 docstring）；闭环服务层是 tagplatform.services.eval.service.
ClosedEvalService，开放服务层是 tagplatform.services.eval.open_service.
OpenEvalService，联网搜索服务层是 tagplatform.services.eval.
websearch_service.WebSearchEvalService（数据集扫描/干跑运行器/报告与
历史，DB 零写入）。错误映射随逻辑在编排层原样保留：三路径输入 422 →
未知 dataset（推导口径）→ 404、服务层 EvalValidationError → 400、
RunBusyError → 409（detail
含活跃 run_id——三形态起跑共用全形态合计 cap（eval_max_active_runs），
closed/open/websearch 活跃合计达上限同样 409）、θ 非法档 → 400 带合法值
清单。

开放评测从生效根目录扫描影片，单独切换目录时只更新开放评测。
联网搜索的 dataset 三别名继续与闭环共享 override 状态。
产物读侧分别走 settings.open_eval_output_root /
settings.websearch_eval_output_root。
"""

from typing import Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict, Field, model_validator

from tagplatform.api import (
    get_closed_eval,
    get_open_eval,
    get_settings_dep,
    get_websearch_eval,
)
from tagplatform.api.depends import require_admin
from tagplatform.services.auth.users import AuthUser
from tagplatform.orchestration import eval as eval_orch
from tagplatform.orchestration.eval import (
    CharacterDetailOut,
    CharacterSummaryOut,
    ClosedConfigDefaultsOut,
    DatasetInfoOut,
    DatasetRootOut,
    LibraryFilesOut,
    MovieDetailOut,
    MovieRefOut,
    MovieSummaryOut,
    OpenRunSummaryOut,
    RunConfigOut,
    RunCreatedOut,
    RunStateOut,
    OpenRunStateOut,
    RunSummaryOut,
    SceneDetailOut,
    SceneSummaryOut,
    WebSearchRunSummaryOut,
)
from tagplatform.schemas.generation import OpenGenerationBatch, strip_removed_batch_keys
from tagplatform.services.eval.open_service import DEFAULT_CONCURRENCY as OPEN_DEFAULT_CONCURRENCY
from tagplatform.services.generation.base import GenerationPolicy
from tagplatform.settings import Settings

router = APIRouter(prefix="/api/v1/eval/closed")
open_router = APIRouter(prefix="/api/v1/eval/open")
websearch_router = APIRouter(prefix="/api/v1/eval/websearch")


# ---------------------------------------------------------------- 请求模型


class MovieSelection(BaseModel):
    """选片请求：mode 三态+preset10（闭环策略化 T7：试点 30→10，拍板 10b
    ——preset30 保留为旧载荷/留痕兼容）/ all / custom 显式清单，ids 仅
    custom 需要（越权/为空由服务层校验 → 400）。"""

    mode: Literal["preset30", "preset10", "all", "custom"]
    ids: list[str] | None = None


class RecallStrategyIn(BaseModel, extra="forbid"):
    """召回策略条目（闭环策略化 2026-12-23）：type 六值词表（full /
    vector_global / vector_per_dir / llm_global / llm_per_dir /
    generate）；top_k 供向量/LLM 策略的 K（缺省 50——full/generate
    忽略）。"""

    type: Literal["full", "vector_global", "vector_per_dir", "llm_global",
                  "llm_per_dir", "generate"]
    top_k: int | None = Field(default=None, ge=1, le=200)
    # prompt 供 llm_global 腿选择提示词变体（弱模型提升实验 2026-12-29，
    # 缺省 default=REF 口径；emotion_synonym=情感氛围近义消歧——其余
    # 策略条目可携带不消费）
    prompt: Literal["default", "emotion_synonym"] | None = None


class RankStrategyIn(BaseModel, extra="forbid"):
    """排序策略条目（闭环策略化 2026-12-23）：relevance_est 相关性估计
    （现 v5 打分链）/ llm_rank LLM 重排（带 reason）/ rerank_model 网关
    交叉编码器重排（Qwen3-Rerank-4B，连续分——rerank 腿 2026-12-24）。
    llm_rank 腿三参数（统一比较式重排腿 2026-12-25，仅该腿消费）：
    input_domain（gated=过门口径缺省 / pool=全召回池）、criterion
    （relevance=内容相关缺省 / audience=观众认可）、top_k（输出条数，
    缺省 20）。recall_order 召回序直通（2026-12-28 对照臂）：仅 type
    有效（多余参数服务层 400），须单独使用（组合/per_dir/挂载级在
    服务层校验五 400）。"""

    type: Literal["relevance_est", "llm_rank", "rerank_model", "recall_order"]
    input_domain: Literal["gated", "pool"] | None = None
    criterion: Literal["relevance", "audience"] | None = None
    top_k: int | None = Field(default=None, ge=1, le=50)


class ClosedRecallConfigRequest(BaseModel, extra="forbid"):
    """召回段 per-run 覆盖（v2 策略化，闭环策略化 2026-12-23）：全字段
    None=未覆盖（回落 settings 现值；0/false 是合法显式值）。
    `strategies` 缺省=质量档 [向量全局+LLM全局]（拍板 9）；v1 的
    recall_mode/generate_recall 两键已随策略清单退役（旧客户端 422——
    spec §6 预期破坏）。`frame_budget` 无界——0=纯文本不发帧、负值=旧
    v8 头/中/尾三帧对照臂，三种态都要能显式表达，故不加 ge。"""

    strategies: list[RecallStrategyIn] | None = Field(
        default=None, min_length=1, max_length=6)
    multiplier: int | None = Field(default=None, ge=1)
    per_dir_cap: int | None = Field(default=None, ge=0)
    batch_size: int | None = Field(default=None, ge=1)
    frame_budget: int | None = None


class FusionIn(BaseModel, extra="forbid"):
    """融合策略（加权融合 2026-12-26）：rrf=缺省名次融合（与省略同义，
    编排层归一 None——rrf 参数走 ranking.rrf_k）；weighted=加权分数融合
    （score=Σ w_i·s_i，Sf 为主分槽位），weights 键=参与排序策略、缺省
    不携带=服务端默认表（双腿 sf0.9/llm0.1、三腿 sf0.8/0.1/0.1）；
    和=1 与键集校验在 resolve_eval_config（400 带文案），weighted 需
    组合 relevance_est 且 ≥2 路排序策略（交叉校验四）。"""

    type: Literal["rrf", "weighted"]
    weights: dict[str, float] | None = None


class ClosedRankingConfigRequest(BaseModel, extra="forbid"):
    """排序段 per-run 覆盖（v2 策略化）：strategies 缺省=质量档
    [相关性估计+LLM排序]、retention 缺省 global（纯 top-M）、组内缺省
    RRF k=60；rerank_model 为 rerank 策略的网关模型名（缺省服务端回落）；
    权重为逗号串 "a,b,c"（服务端 parse_weight_triple 按和归一）；
    未填即不携带，服务端回落。fusion（加权融合 2026-12-26）缺省不携带
    =RRF。max_tags/selection_threshold/gate_threshold 数值域在此
    把关；两个权重串的「三非负数、和>0、NaN/Inf 拒收」在编排层经
    resolve_eval_config 校验（400 带字段名）。

    `inner_concurrency`（2027-01 全并行拍板）：片内标签级/锚点级共用的
    单一并发旋钮——producer 锚点池与 confidence 标签池同读一值；缺省
    None=未覆盖（回落 settings.closed_inner_concurrency）。"""

    strategies: list[RankStrategyIn] | None = Field(
        default=None, min_length=1, max_length=3)
    retention: Literal["global", "per_dir"] | None = None
    rrf_k: int | None = Field(default=None, ge=1)
    rerank_model: str | None = None
    fusion: FusionIn | None = None
    max_tags: int | None = Field(default=None, ge=0)
    selection_threshold: float | None = Field(default=None, ge=0, le=1)
    sf_weights: str | None = None
    gate_threshold: float | None = Field(default=None, ge=0, le=1)
    inner_concurrency: int | None = Field(default=None, ge=1)


class ClosedConfidenceConfigRequest(BaseModel, extra="forbid"):
    """置信度段 per-run 覆盖：enabled 映射 confidence_enabled（评测缺省
    False，不回落 settings 开关——D1）；weights 串同 sf/evi 在编排层
    校验（400 带字段名）。"""

    enabled: bool | None = None
    weights: str | None = None
    variance_tolerance: float | None = Field(default=None, gt=0)
    fusion_j: float | None = Field(default=None, ge=0, le=1)


class ClosedScorerConfigRequest(BaseModel, extra="forbid"):
    """scorer 组 per-run 覆盖（closed-scorer phase1/2，2026-12-15；Phase 5
    2026-12-16 起臂选择键退役）：v5 多腿平契约路径恒走（生产链与评测同
    路径，无臂可选）。本组仅余两键——`relevance_batch`、
    `scorer_evi_weights` 串（desc/dialogue/visual）同 sf/evi 在编排层经
    resolve_eval_config 校验（400 带字段名）；旧客户端发 `scorer` 键 →
    本模型 extra="forbid" 422（含 "v5" 等曾合法值——臂选择不再受理）。"""

    relevance_batch: int | None = Field(default=None, ge=1)
    scorer_evi_weights: str | None = None
    # relevance 腿提示词变体（弱模型提升实验 2026-12-29）：genre=题材
    # 类型目录附加判定细则（题材不互斥、明确成立即 4）
    relevance_prompt: Literal["default", "genre"] | None = None


class StartRunRequest(BaseModel):
    """起跑请求（三路径输入，数据层重构 Task 10）：

    - `library_xlsx_path`：标签库 xlsx 文件路径（**必填**——评测链零 DB，
      库装配唯一来源；文件不存在/解析失败 → 422 带明细）；
    - `gt_path`：gt 文件路径（显式优先；与 `dataset` 至少其一——兼容口径
      「起跑时至少有 gt_path 或 dataset 之一」：老调用只传 dataset 时按
      `root/gt/{dataset}.csv` 推导；都给时以 gt_path 为准，dataset 降级
      为 id 标签）；
    - `dataset_root`：数据集根（可空 = 回落进程 override / settings；
      请求字段是优先级最高的第三个覆盖入口，一次性不持久化）；
    - `input_modality`（消融档位，2027-01）：三选一 plot（剧情）/
      plot_dialogue（剧情+台词）/ plot_dialogue_frame（全量=缺省，
      现行为）；非法值 pydantic 422。

    concurrency 缺省 None → 服务端默认（DEFAULT_CONCURRENCY）。自定义
    θ/K 档位已退役（报告重设计 2026-12-01——用户 spec「启动阈值：档位
    只设置三档」，档位全局固定；携带 thetas/ks 的旧客户端负载被忽略
    不报错）。per-run 起跑配置（closed-run-config 2026-12）：recall/
    ranking/confidence 三分组可选覆盖（组内 extra=forbid，全字段
    None=未覆盖）；scorer 第四组（closed-scorer phase1/2，2026-12-15）
    仅余 relevance_batch / scorer_evi_weights 两键（Phase 5 起臂选择键
    退役——v5 恒走）。顶层 target_scopes（scope-unification 2026-12，
    粒度选择）：三值词表 list（缺省 None=全三级 content/scene/
    character，与开放侧 OpenRunPolicyRequest 同词表），词表外值/空
    list → 422。顶层 `strategy`（打标策略）：pipeline（多腿打分，缺省
    ——省略与显式 null 同未覆盖；direct 整库直选已于 2026-12-29 退役移出
    词表，词表外 → 422）。"""

    dataset: str | None = None
    movies: MovieSelection
    concurrency: int | None = None
    library_xlsx_path: str = Field(min_length=1)
    gt_path: str | None = None
    dataset_root: str | None = None
    recall: ClosedRecallConfigRequest | None = None
    ranking: ClosedRankingConfigRequest | None = None
    confidence: ClosedConfidenceConfigRequest | None = None
    scorer: ClosedScorerConfigRequest | None = None
    target_scopes: list[Literal["content", "scene", "character"]] | None = Field(
        default=None, min_length=1
    )
    strategy: Literal["pipeline"] | None = None
    input_modality: Literal["plot", "plot_dialogue",
                            "plot_dialogue_frame"] = "plot_dialogue_frame"


class OpenRunPolicyRequest(BaseModel, extra="forbid"):
    """开放评测沿用生产任务表单支持的策略字段。"""

    dir_ids: list[str] | None = None
    target_scopes: list[Literal["content", "scene", "character"]] | None = Field(
        default=None, min_length=1
    )
    catalog_hits_consume_quota: bool | None = None
    min_confidence: float | None = None
    # 拍板 9 与生产开放任务表单对齐：内容级 Top-N 只绑 content 级挂载，
    # 未设回落现状 10/2（GenerationPolicy dataclass 直通，None 合法）
    max_tags: int | None = Field(default=None, ge=1)


class StartOpenRunRequest(BaseModel):
    """从数据集根目录选片，支持为本次评测指定影片模态。"""

    model_config = ConfigDict(extra="forbid")

    movies: MovieSelection
    modalities: list[Literal["video", "script", "dialogue"]] | None = Field(
        default=None, min_length=1)
    concurrency: int | None = None
    policy: OpenRunPolicyRequest | None = None
    generation_batch: OpenGenerationBatch | None = None
    web_memes_enabled: bool | None = None
    web_memes_provider: Literal["qianfan", "bocha"] | None = None
    film_references_enabled: bool | None = None
    film_references_dataset_root: str | None = None
    library_xlsx_path: str = Field(min_length=1)
    dataset_root: str | None = None

    @model_validator(mode="before")
    @classmethod
    def _drop_removed_batch_keys(cls, value):
        # characters 合批旋钮已移除（二期拍板 3）：旧载荷整键剔除而非 422
        return strip_removed_batch_keys(value)

    @model_validator(mode="after")
    def validate_web_memes_provider(self) -> "StartOpenRunRequest":
        if self.web_memes_enabled and self.web_memes_provider is None:
            raise ValueError("开启网络热梗搜索时请选择搜索引擎")
        return self

    def start_options(self) -> dict:
        # exclude_none 滤掉未设的 max_tags 后，dataclass 默认（None=未设）
        # 兜底——不会把缺省当成显式值参与开放侧 Top-N 派生
        policy_fields = self.policy.model_dump(exclude_none=True) if self.policy else {}
        ref_enabled = self.film_references_enabled is True
        ref_root = (
            (self.film_references_dataset_root or "").strip() or None
            if ref_enabled
            else None
        )
        return {
            "policy": GenerationPolicy(
                **policy_fields,
                web_memes_enabled=self.web_memes_enabled,
                web_memes_provider=self.web_memes_provider,
                film_references_enabled=ref_enabled,
                film_references_dataset_root=ref_root,
            ),
            "modalities": self.modalities,
            "generation_batch": self.generation_batch,
            "concurrency": self.concurrency if self.concurrency is not None else OPEN_DEFAULT_CONCURRENCY,
        }


class WebSearchRunPolicyRequest(BaseModel):
    """联网搜索评测策略：目录/标签上限/置信度阈值沿用生产配置，表单放开
    搜索供应商与流程开关——`websearch_flow`（v7 function calling 智能体 |
    v6 新流程 | v5 旧流程对照基线）、`websearch_keyword_source`（custom
    定制关键字 | generated 生成关键字，仅 v6 生效，v7 检索词由模型自主
    决定）。`search_providers` 是 v7 的供应商多选（bocha/baidu/wikipedia/
    douban 任意组合，tools 并列下发；v5/v6 取第一家单发）；空列表拒绝
    （至少选一家）。"""

    search_provider: Literal["bocha", "baidu", "wikipedia"] | None = None
    search_providers: (
        list[Literal["bocha", "baidu", "wikipedia", "douban"]] | None
    ) = None
    websearch_flow: Literal["v5", "v6", "v7"] | None = None
    websearch_keyword_source: Literal["custom", "generated"] | None = None

    @model_validator(mode="after")
    def _reject_empty_providers(self) -> "WebSearchRunPolicyRequest":
        if self.search_providers is not None and not self.search_providers:
            raise ValueError("search_providers 不能为空：至少选择一家搜索供应商")
        return self


class StartWebSearchRunRequest(BaseModel):
    """联网搜索评测起跑请求（三路径输入同闭环，Task 10；无
    generation_batch——该字段开放侧为评审对齐生产批次快照用，联网搜索
    无评审对齐诉求）。"""

    dataset: str | None = None
    movies: MovieSelection
    concurrency: int | None = None
    policy: WebSearchRunPolicyRequest | None = None
    library_xlsx_path: str = Field(min_length=1)
    gt_path: str | None = None
    dataset_root: str | None = None


class SetDatasetRootRequest(BaseModel):
    """设置数据集根请求：非空字符串（空串 → 422 形状拒绝）；
    目录存在/扫描出有效数据集由编排层校验（不过 → 400 带原因）。"""

    root: str = Field(min_length=1)


# ---------------------------------------------------------------- 端点


@router.get("/dataset-root", response_model=DatasetRootOut)
def get_dataset_root(
    _admin: AuthUser = Depends(require_admin),
    service=Depends(get_closed_eval),
) -> DatasetRootOut:
    """当前生效的数据集根（override ?? .env 默认）与是否默认。"""
    return eval_orch.get_dataset_root(service)


@router.post("/dataset-root", response_model=DatasetRootOut)
def set_dataset_root(
    payload: SetDatasetRootRequest,
    _admin: AuthUser = Depends(require_admin),
    service=Depends(get_closed_eval),
) -> DatasetRootOut:
    """设置数据集根（进程内 override，重启回落 .env 默认）。"""
    return eval_orch.set_dataset_root(service, payload.root)


@router.get("/datasets", response_model=list[DatasetInfoOut])
def list_datasets(
    _admin: AuthUser = Depends(require_admin),
    service=Depends(get_closed_eval),
) -> list[DatasetInfoOut]:
    """可评数据集列表（畸形 gt 已在扫描层跳过；数据集=gt 文件，零库依赖）。"""
    return eval_orch.list_datasets(service)


@router.get("/datasets/{dataset_id}/movies", response_model=list[MovieRefOut])
def list_dataset_movies(
    dataset_id: str,
    _admin: AuthUser = Depends(require_admin),
    service=Depends(get_closed_eval),
) -> list[MovieRefOut]:
    """数据集的 usable 影片清单（选片列表用）；未知 dataset → 404。"""
    return eval_orch.list_dataset_movies(service, dataset_id)


@router.post("/runs", response_model=RunCreatedOut)
def start_run(
    payload: StartRunRequest,
    _admin: AuthUser = Depends(require_admin),
    service=Depends(get_closed_eval),
) -> RunCreatedOut:
    """起跑（错误映射集中处）：输入路径 422（三路径校验 + target_scopes /
    strategy 词表）→ 未知 dataset 404 → 校验失败 400（含 per-run 配置语义
    ——权重串等在编排层经 resolve_eval_config 把关）→ busy 409。分组配置
    模型原样透传编排（closed-run-config 2026-12 + closed-scorer phase1/2
    scorer 组）；target_scopes / strategy 顶层直传（scope-unification
    2026-12；直选已退役，词表仅 pipeline）。"""
    return eval_orch.create_eval_run(
        service, payload.dataset, payload.movies.model_dump(),
        payload.concurrency,
        library_xlsx_path=payload.library_xlsx_path,
        gt_path=payload.gt_path, dataset_root=payload.dataset_root,
        recall=payload.recall, ranking=payload.ranking,
        confidence=payload.confidence, scorer=payload.scorer,
        target_scopes=payload.target_scopes,
        strategy=payload.strategy,
        input_modality=payload.input_modality)


@router.get("/library-files", response_model=LibraryFilesOut)
def list_library_files(
    dataset_root: str | None = None,
    _admin: AuthUser = Depends(require_admin),
    service=Depends(get_closed_eval),
) -> LibraryFilesOut:
    """数据集根下顶层标签库 xlsx 枚举（闭环策略化 T7，标签库下拉数据源，
    spec §9.1 拍板 10a）：root 解析 = 参数 ?? 进程 override ?? settings；
    不存在/非目录 → 400；只列顶层（不递归）、按文件名排序、仅基名。"""
    return eval_orch.list_library_files(service, dataset_root)


@router.get("/config-defaults", response_model=ClosedConfigDefaultsOut)
def get_closed_config_defaults(
    _admin: AuthUser = Depends(require_admin),
    service=Depends(get_closed_eval),
) -> ClosedConfigDefaultsOut:
    """评测起跑配置缺省值（closed-run-config 2026-12）：17 键 flat（键名
    同起跑请求字段，含 scorer 组两键与顶层打标策略 strategy），与实际
    起跑解析同源（resolve_eval_config），展示值与生效值不漂移。"""
    return eval_orch.get_closed_config_defaults(service)


@router.get("/runs", response_model=list[RunSummaryOut])
def list_runs(
    _admin: AuthUser = Depends(require_admin),
    service=Depends(get_closed_eval),
) -> list[RunSummaryOut]:
    """历史 run 摘要（磁盘扫描，started_at 降序；摘要档无 → None）。"""
    return eval_orch.list_eval_runs(service)


@router.get("/runs/{run_id}", response_model=RunStateOut)
def get_run(
    run_id: str,
    _admin: AuthUser = Depends(require_admin),
    service=Depends(get_closed_eval),
) -> RunStateOut:
    """run 进度详情（注册表优先；磁盘历史兜底；两处都没有 → 404）。"""
    return eval_orch.get_eval_run(service, run_id)


@router.post("/runs/{run_id}/cancel")
def cancel_run(
    run_id: str,
    _admin: AuthUser = Depends(require_admin),
    service=Depends(get_closed_eval),
) -> dict:
    """请求取消 → {ok}（幂等意图，重复取消不报错）。"""
    return eval_orch.cancel_eval_run(service, run_id)


@router.post("/runs/{run_id}/retry", response_model=RunStateOut)
def retry_run(
    run_id: str,
    _admin: AuthUser = Depends(require_admin),
    service=Depends(get_closed_eval),
) -> RunStateOut:
    """失败用例原地重试：失败片与未跑余量片重跑、成功片结转（409 上限/
    400 守卫明细，对齐 rereview 映射）。"""
    return eval_orch.retry_eval_run(service, run_id)


@router.delete("/runs/{run_id}")
def delete_run(
    run_id: str,
    _admin: AuthUser = Depends(require_admin),
    service=Depends(get_closed_eval),
) -> dict:
    """删除终态 run（磁盘产物 + 进程内注册表）→ {ok: true}。"""
    return eval_orch.delete_eval_run(service, run_id)


@router.get("/runs/{run_id}/report")
def get_run_report(
    run_id: str,
    _admin: AuthUser = Depends(require_admin),
    settings: Settings = Depends(get_settings_dep),
) -> dict:
    """报告 JSON（report.json 原样透出）：无报告/截断 → 404。"""
    return eval_orch.get_run_report(settings, run_id)


@router.get("/runs/{run_id}/files/{name}")
def get_run_file(
    run_id: str,
    name: str,
    _admin: AuthUser = Depends(require_admin),
    settings: Settings = Depends(get_settings_dep),
):
    """产物下载（白名单五件套；report.json 走 /report 端点）。"""
    return eval_orch.get_run_file(settings, run_id, name)


@router.get("/runs/{run_id}/movies", response_model=MovieSummaryOut)
def get_run_movies(
    run_id: str,
    k: int | None = Query(
        None, description="指标深度 K（须为档位 10/15/20；缺省=10）"),
    theta1: float | None = Query(
        None, description="θ1 门（须为三档 0.2/0.5/0.8 且 <θ2；缺省=0.2）"),
    theta2: float | None = Query(
        None, description="θ2 门（同三档；缺省=0.8，n_relevant 跟此门）"),
    n: int | None = Query(
        None, description="GT 名次窗倍数 N（须为 1/2/3；缺省=3）"),
    _admin: AuthUser = Depends(require_admin),
    settings: Settings = Depends(get_settings_dep),
    service=Depends(get_closed_eval),
) -> MovieSummaryOut:
    """run 的逐片摘要（badcase 视图主表）：读盘现算，门参四参可拆
    （gt∩库相关集按当前标签库——service.current_library）。"""
    return eval_orch.get_run_movies(service, settings, run_id, k, theta1,
                                    theta2, n)


@router.get("/runs/{run_id}/movies/{tt}", response_model=MovieDetailOut)
def get_run_movie_detail(
    run_id: str,
    tt: str,
    k: int | None = Query(
        None, description="指标深度 K（须为档位 10/15/20；缺省=10）"),
    theta1: float | None = Query(
        None, description="θ1 门（双 hit 的 hit_theta1 按此门）"),
    theta2: float | None = Query(
        None, description="θ2 门（misses 的 miss_theta2 按此门）"),
    n: int | None = Query(
        None, description="GT 名次窗倍数 N（hit_n/miss_n 按此窗）"),
    _admin: AuthUser = Depends(require_admin),
    settings: Settings = Depends(get_settings_dep),
    service=Depends(get_closed_eval),
) -> MovieDetailOut:
    """单片明细（摘要行展开懒加载）：计分清单 + 空间外 + 漏检三表
    （misses 名称回填按当前标签库——service.current_library）。"""
    return eval_orch.get_run_movie_detail(service, settings, run_id, tt,
                                          k, theta1, theta2, n)


@router.get("/runs/{run_id}/movies/{tt}/llm-raw")
def get_run_movie_raw_file(
    run_id: str,
    tt: str,
    _admin: AuthUser = Depends(require_admin),
    settings: Settings = Depends(get_settings_dep),
):
    """单片 LLM 原始输出下载（llm_raw/{tt}.json；三重守卫 404，FileResponse
    直下——不进 raw_results、不进 API 载荷）。"""
    return eval_orch.get_run_movie_raw_file(settings, run_id, tt)


# -------------------------------------------- 场景读侧端点（scene Phase 3b）


@router.get("/runs/{run_id}/scenes", response_model=SceneSummaryOut)
def get_run_scenes(
    run_id: str,
    theta: float | None = Query(
        None, description="θ 门（场景档位 0.5/0.8/1.0；缺省=0.8 主格）"),
    _admin: AuthUser = Depends(require_admin),
    settings: Settings = Depends(get_settings_dep),
    service=Depends(get_closed_eval),
) -> SceneSummaryOut:
    """run 的场景摘要（badcase 场景视图主表，spec §5.2）：逐片逐场景四
    指标行（P/R/nDCG/Hit@K），θ 档可拆；仅场景级 run（content run →
    400「该 run 不是场景级评测」）。"""
    return eval_orch.get_run_scenes(service, settings, run_id, theta)


@router.get("/runs/{run_id}/movies/{tt}/scenes/{scene_id}",
            response_model=SceneDetailOut)
def get_run_scene_detail(
    run_id: str,
    tt: str,
    scene_id: str,
    _admin: AuthUser = Depends(require_admin),
    settings: Settings = Depends(get_settings_dep),
    service=Depends(get_closed_eval),
) -> SceneDetailOut:
    """场景明细（badcase 场景视图抽屉懒加载，spec §5.3）：场景元信息
    （meta.dataset.root 现读 content.json）+ Top-K 产出 + 漏检（复合键
    lost_at）+ 空间外 + 场景过滤 trace；未知 tt/scene → 404。"""
    return eval_orch.get_run_scene_detail(service, settings, run_id, tt,
                                          scene_id)


# -------------------------------------- 角色读侧端点（character-closed-eval Task 5）


@router.get("/runs/{run_id}/characters", response_model=CharacterSummaryOut)
def get_run_characters(
    run_id: str,
    theta: float | None = Query(
        None, description="θ 门（挂载档位 0.5/0.8/1.0；缺省=0.8 主格）"),
    _admin: AuthUser = Depends(require_admin),
    settings: Settings = Depends(get_settings_dep),
    service=Depends(get_closed_eval),
) -> CharacterSummaryOut:
    """run 的角色摘要（badcase 角色视图主表，spec §5.2）：逐片逐角色四
    指标行（P/R/nDCG/Hit@K），θ 档可拆；仅角色级 run（content/scene run →
    400「该 run 不是角色级评测」）。"""
    return eval_orch.get_run_characters(service, settings, run_id, theta)


@router.get("/runs/{run_id}/movies/{tt}/characters/{character_id}",
            response_model=CharacterDetailOut)
def get_run_character_detail(
    run_id: str,
    tt: str,
    character_id: str,
    _admin: AuthUser = Depends(require_admin),
    settings: Settings = Depends(get_settings_dep),
    service=Depends(get_closed_eval),
) -> CharacterDetailOut:
    """角色明细（badcase 角色视图抽屉懒加载，spec §5.3）：角色元信息
    （meta.dataset.root 现读 content.json）+ Top-K 产出 + 漏检（复合键
    lost_at）+ 空间外 + 角色过滤 trace；未知 tt/character → 404。"""
    return eval_orch.get_run_character_detail(service, settings, run_id, tt,
                                              character_id)


@router.get("/runs/{run_id}/config", response_model=RunConfigOut)
def get_run_config(
    run_id: str,
    _admin: AuthUser = Depends(require_admin),
    settings: Settings = Depends(get_settings_dep),
) -> RunConfigOut:
    """run 起跑生效配置回读（closed-run-config 2026-12）：meta.json 的
    config 键原样（起跑一次定格的三分组生效值全集）；老 run / 缺失 /
    截断 / 非 dict → config null（读侧容错，不 500）。结构化读走本
    JSON 端点，文件端点（/files/meta.json）只供下载。"""
    return eval_orch.get_run_config(settings, run_id)


# ---------------------------------------------------------------- 开放评测端点（open-eval Task 6）
#
@open_router.get("/dataset-root", response_model=DatasetRootOut)
def open_get_dataset_root(
    _admin: AuthUser = Depends(require_admin),
    service=Depends(get_open_eval),
) -> DatasetRootOut:
    return eval_orch.get_open_dataset_root(service)


@open_router.post("/dataset-root", response_model=DatasetRootOut)
def open_set_dataset_root(
    payload: SetDatasetRootRequest,
    _admin: AuthUser = Depends(require_admin),
    service=Depends(get_open_eval),
) -> DatasetRootOut:
    return eval_orch.set_open_dataset_root(service, payload.root)


@open_router.get("/movies", response_model=list[MovieRefOut])
def open_list_movies(
    dataset_root: str | None = None,
    _admin: AuthUser = Depends(require_admin),
    service=Depends(get_open_eval),
) -> list[MovieRefOut]:
    return eval_orch.list_open_movies(service, dataset_root)


@open_router.get("/directories")
def open_list_directories(library_xlsx_path: str, _admin: AuthUser = Depends(require_admin)) -> list[dict[str, str]]:
    return eval_orch.open_directory_options(library_xlsx_path)


@open_router.post("/runs", response_model=RunCreatedOut)
def open_start_run(
    payload: StartOpenRunRequest,
    _admin: AuthUser = Depends(require_admin),
    service=Depends(get_open_eval),
) -> RunCreatedOut:
    """开放评测起跑。路径校验失败返回 422，选片校验失败返回 400。"""
    return eval_orch.create_open_run(
        service, payload.movies.model_dump(),
        **payload.start_options(),
        library_xlsx_path=payload.library_xlsx_path,
        dataset_root=payload.dataset_root)


@open_router.get("/runs", response_model=list[OpenRunSummaryOut])
def open_list_runs(
    _admin: AuthUser = Depends(require_admin),
    service=Depends(get_open_eval),
) -> list[OpenRunSummaryOut]:
    """开放评测历史 run 摘要（磁盘扫描，started_at 降序；摘要五键无报告
    → None）。"""
    return eval_orch.list_open_runs(service)


@open_router.get("/runs/{run_id}", response_model=OpenRunStateOut)
def open_get_run(
    run_id: str,
    _admin: AuthUser = Depends(require_admin),
    service=Depends(get_open_eval),
) -> OpenRunStateOut:
    """开放评测 run 进度详情（注册表优先；磁盘历史兜底；两处都没有 → 404）。"""
    return eval_orch.get_open_run(service, run_id)


@open_router.post("/runs/{run_id}/cancel")
def open_cancel_run(
    run_id: str,
    _admin: AuthUser = Depends(require_admin),
    service=Depends(get_open_eval),
) -> dict:
    """请求取消 → {ok}（幂等意图，重复取消不报错）。"""
    return eval_orch.cancel_open_run(service, run_id)


@open_router.post("/runs/{run_id}/retry", response_model=RunStateOut)
def open_retry_run(
    run_id: str,
    _admin: AuthUser = Depends(require_admin),
    service=Depends(get_open_eval),
) -> RunStateOut:
    """失败用例原地重试（D5：只重跑 produce 失败片；409 上限/400 守卫
    明细，对齐 rereview 映射）。"""
    return eval_orch.retry_open_run(service, run_id)


@open_router.post("/runs/{run_id}/rereview")
def open_rereview_run(
    run_id: str,
    wait: bool = True,
    _admin: AuthUser = Depends(require_admin),
    service=Depends(get_open_eval),
) -> dict:
    """复用产出和材料快照，创建独立的重评报告。"""
    return eval_orch.rereview_open_run(service, run_id, wait=wait)


@open_router.delete("/runs/{run_id}")
def open_delete_run(
    run_id: str,
    _admin: AuthUser = Depends(require_admin),
    service=Depends(get_open_eval),
) -> dict:
    """删除终态 open run（磁盘产物 + 进程内注册表）→ {ok: true}。"""
    return eval_orch.delete_open_run(service, run_id)


@open_router.get("/runs/{run_id}/report")
def open_get_run_report(
    run_id: str,
    _admin: AuthUser = Depends(require_admin),
    settings: Settings = Depends(get_settings_dep),
) -> dict:
    """开放评测报告 JSON（report.json 原样透出）：无报告/截断 → 404。"""
    return eval_orch.get_open_run_report(settings, run_id)


@open_router.get("/runs/{run_id}/movies/{tt}/diagnostics")
def open_get_movie_diagnostics(
    run_id: str,
    tt: str,
    _admin: AuthUser = Depends(require_admin),
    settings: Settings = Depends(get_settings_dep),
) -> dict:
    """单片诊断（展开时懒加载）：生产审计 + 评审原始响应；都没有 → 404。"""
    return eval_orch.get_open_movie_diagnostics(settings, run_id, tt)


@open_router.get("/runs/{run_id}/files/{name}")
def open_get_run_file(
    run_id: str,
    name: str,
    _admin: AuthUser = Depends(require_admin),
    settings: Settings = Depends(get_settings_dep),
):
    """开放评测产物下载（白名单五件套；report.json 走 /report 端点）。"""
    return eval_orch.get_open_run_file(settings, run_id, name)


# ---------------------------------------------------------------- 联网搜索评测端点
#
# 与 open 端点族同款三段：dataset-root 两别名 Depends(get_closed_eval) 直调
# 闭环编排（override 状态一处写入多端可见）；datasets/movies 两端点走联网
# 数据集编排（只收联网格式真值——与闭环列表互不可见）；runs 族 Depends(
# get_websearch_eval)；产物读侧走 settings.websearch_eval_output_root。
# 无 rereview/diagnostics 端点——produce 统计型无评审段。


@websearch_router.get("/dataset-root", response_model=DatasetRootOut)
def websearch_get_dataset_root(
    _admin: AuthUser = Depends(require_admin),
    service=Depends(get_closed_eval),
) -> DatasetRootOut:
    """当前生效的数据集根（override ?? .env 默认）与是否默认。"""
    return eval_orch.get_dataset_root(service)


@websearch_router.post("/dataset-root", response_model=DatasetRootOut)
def websearch_set_dataset_root(
    payload: SetDatasetRootRequest,
    _admin: AuthUser = Depends(require_admin),
    service=Depends(get_closed_eval),
) -> DatasetRootOut:
    """设置数据集根（进程内 override，重启回落 .env 默认）。"""
    return eval_orch.set_dataset_root(service, payload.root)


@websearch_router.get("/datasets", response_model=list[DatasetInfoOut])
def websearch_list_datasets(
    _admin: AuthUser = Depends(require_admin),
    service=Depends(get_closed_eval),
) -> list[DatasetInfoOut]:
    """可评数据集列表（联网格式真值 movieId,dirName,tagName 三列的 gt 文件
    ——闭环格式文件在扫描层判无效自动跳过，与闭环列表互不可见）。"""
    return eval_orch.list_websearch_datasets(service)


@websearch_router.get("/datasets/{dataset_id}/movies",
                      response_model=list[MovieRefOut])
def websearch_list_dataset_movies(
    dataset_id: str,
    _admin: AuthUser = Depends(require_admin),
    service=Depends(get_closed_eval),
) -> list[MovieRefOut]:
    """联网数据集的 usable 影片清单（选片列表用）；未知 dataset → 404。"""
    return eval_orch.list_websearch_dataset_movies(service, dataset_id)


@websearch_router.post("/runs", response_model=RunCreatedOut)
def websearch_start_run(
    payload: StartWebSearchRunRequest,
    _admin: AuthUser = Depends(require_admin),
    service=Depends(get_websearch_eval),
) -> RunCreatedOut:
    """联网搜索评测起跑：输入路径 422（三路径校验）→ 未知 dataset 404 →
    校验失败 400 → busy 409（全形态合计 cap——closed/open 活跃合计达上限
    时 detail 带活跃 run_id）。"""
    policy = (GenerationPolicy(**payload.policy.model_dump(exclude_none=True))
              if payload.policy is not None else None)
    return eval_orch.create_websearch_run(
        service, payload.dataset, payload.movies.model_dump(),
        payload.concurrency, policy=policy,
        library_xlsx_path=payload.library_xlsx_path,
        gt_path=payload.gt_path, dataset_root=payload.dataset_root)


@websearch_router.get("/runs", response_model=list[WebSearchRunSummaryOut])
def websearch_list_runs(
    _admin: AuthUser = Depends(require_admin),
    service=Depends(get_websearch_eval),
) -> list[WebSearchRunSummaryOut]:
    """联网搜索评测历史 run 摘要（磁盘扫描，started_at 降序；摘要五键
    无报告 → None）。"""
    return eval_orch.list_websearch_runs(service)


@websearch_router.get("/runs/{run_id}", response_model=RunStateOut)
def websearch_get_run(
    run_id: str,
    _admin: AuthUser = Depends(require_admin),
    service=Depends(get_websearch_eval),
) -> RunStateOut:
    """联网搜索评测 run 进度详情（注册表优先；磁盘历史兜底；两处都没
    有 → 404）。"""
    return eval_orch.get_websearch_run(service, run_id)


@websearch_router.post("/runs/{run_id}/cancel")
def websearch_cancel_run(
    run_id: str,
    _admin: AuthUser = Depends(require_admin),
    service=Depends(get_websearch_eval),
) -> dict:
    """请求取消 → {ok}（幂等意图，重复取消不报错）。"""
    return eval_orch.cancel_websearch_run(service, run_id)


@websearch_router.post("/runs/{run_id}/retry", response_model=RunStateOut)
def websearch_retry_run(
    run_id: str,
    _admin: AuthUser = Depends(require_admin),
    service=Depends(get_websearch_eval),
) -> RunStateOut:
    """失败用例原地重试（409 上限/400 守卫明细，对齐 rereview 映射）。"""
    return eval_orch.retry_websearch_run(service, run_id)


@websearch_router.delete("/runs/{run_id}")
def websearch_delete_run(
    run_id: str,
    _admin: AuthUser = Depends(require_admin),
    service=Depends(get_websearch_eval),
) -> dict:
    """删除终态 websearch run（磁盘产物 + 进程内注册表）→ {ok: true}。"""
    return eval_orch.delete_websearch_run(service, run_id)


@websearch_router.get("/runs/{run_id}/report")
def websearch_get_run_report(
    run_id: str,
    _admin: AuthUser = Depends(require_admin),
    settings: Settings = Depends(get_settings_dep),
) -> dict:
    """联网搜索评测报告 JSON（report.json 原样透出）：无报告/截断 →
    404。"""
    return eval_orch.get_websearch_run_report(settings, run_id)


@websearch_router.get("/runs/{run_id}/files/{name}")
def websearch_get_run_file(
    run_id: str,
    name: str,
    _admin: AuthUser = Depends(require_admin),
    settings: Settings = Depends(get_settings_dep),
):
    """联网搜索评测产物下载（白名单五件套；report.json 走 /report 端点）。"""
    return eval_orch.get_websearch_run_file(settings, run_id, name)
