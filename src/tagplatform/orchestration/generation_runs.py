"""生成 run 编排（创建/列表/详情/结果/产物）——orchestration/generation_runs 域。

数据层重构 Task 7 cutover：生成任务链（任务表 + /generation/tasks*）整
体退役，正典切 run 磁盘目录（T2 协议）。用例清单：

- `start_generation_run`   创建 run（校验 mode 注册/数据集存在性/资产
  清单 → 建目录写 running meta → executor.submit_run；同步模式
  （generation_workers=0）提交返回即终态，POST 响应回真实状态）
- `list_generation_runs`   run 列表（磁盘扫描 meta，目录名降序 = 最新
  在前；坏目录跳过——`list_runs_with_ids` 缺 run_id 回填目录名）
- `get_run_state`          run 详情（meta + progress 尾部 + open 审计）
- `get_run_results`        results.json 正典行（响应模型无任何审核字段）
- `get_run_file`           产物下载（resolve_run_file 白名单守卫）
- `delete_generation_run`  run 删除（整目录 rmtree；DB 零写入红线同评测删除）

错误映射（HTTP 语义集中本层，接入层只做协议转换）：mode 未知 422（detail
列可用 mode）、数据集不存在 422、空资产清单 422、资产不在数据集 404、
合批/热梗开关用于非 open 422、websearch 打标任务非 multi_turn 策略或
策略/工具组合非法 422（固定调用与对照臂仅联网评测可用）；读侧（详情/
列表/结果）对坏 run 目录一律
404 不 500（T2 读侧容错的编排层兑现）；文件白名单外/越界 404。删除侧
活跃 run（meta 可读且 running）409、不存在 404——meta 缺失/损坏的目录
可删（半途垃圾目录正是删除对象，评测 EvalService.delete 同款口径）。
"""

from __future__ import annotations

import json
import os
import re
import shutil
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated, Literal

from fastapi import HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Discriminator, Field, Tag, ValidationError, model_validator

from tagplatform.schemas.generation import OpenGenerationBatch, strip_removed_batch_keys
from tagplatform.services.content.dataset import DatasetReader
from tagplatform.services.eval.open_report import summarize_open_judge
from tagplatform.services.generation import GenerationPolicy, list_producers
from tagplatform.services.content.materials import scene_block
from tagplatform.services.content.rendering import ALL_MODALITIES
from tagplatform.services.generation.results import produced_tag_from_dict
from tagplatform.services.generation.websearch.strategy import (
    validate_websearch_policy,
)
from tagplatform.services.tags.library import try_load_library
from tagplatform.services.runs.protocol import (
    AUDIT_DIRNAME,
    _RUN_ID_RE,
    create_run_dir,
    list_runs_with_ids,
    read_meta,
    read_progress,
    read_results,
    resolve_run_file,
    write_meta,
)
from tagplatform.settings import Settings
from tagplatform.tasks import TaskExecutor
from tagplatform.tasks.runner import GenerationRunParams

__all__ = [
    "GenerationRunRequest",
    "GenerationRunResultOut",
    "RunCreatedOut",
    "delete_generation_run",
    "get_run_file",
    "get_run_results",
    "get_run_state",
    "list_generation_runs",
    "start_generation_run",
]


# ---------------------------------------------------------------- 请求/响应模型


class _GenerationRunInputs(BaseModel):
    """创建生成 run 请求：数据集根（缺省复用内容管理生效配置）+ 资产子集（None=全部）+ mode + 策略。

    assets 给空列表 → 422（显式子集不允许为空；全部资产走 None）；
    generation_batch / web_memes_enabled / web_memes_provider 仅 open 合法（编排层 422）。
    """

    dataset_root: str | None = None
    assets: list[str] | None = None
    generation_batch: OpenGenerationBatch | None = None
    web_memes_enabled: bool | None = None
    web_memes_provider: Literal["qianfan", "bocha"] | None = None
    film_references_enabled: bool | None = None

    @model_validator(mode="before")
    @classmethod
    def _drop_removed_batch_keys(cls, value):
        # characters 合批旋钮已移除（二期拍板 3）：旧载荷整键剔除而非 422
        return strip_removed_batch_keys(value)


class _StandardGenerationRunRequest(_GenerationRunInputs):
    mode: str = Field(json_schema_extra={"not": {"const": "open"}})
    policy: GenerationPolicy | None = None
    inner_concurrency: int | None = Field(default=None, ge=1)


class _OpenGenerationRunPolicy(BaseModel, extra="forbid"):
    dir_ids: list[str] = Field(default_factory=list)
    target_scopes: list[Literal["content", "scene", "character"]] | None = Field(
        default=None, min_length=1
    )
    min_confidence: float = 0.7
    allow_new_tags: bool = True
    catalog_hits_consume_quota: bool = True
    # 拍板 1/8：内容级 Top-N 只绑 content 级挂载，未设（None）回落现状 10/2；
    # dataclass 直通不做类型校验，None 合法
    max_tags: int | None = Field(default=None, ge=1)
    max_tags_per_dir: int = 0
    generation_batch: OpenGenerationBatch | None = None
    web_memes_enabled: bool | None = None
    web_memes_provider: Literal["qianfan", "bocha"] | None = None
    film_references_enabled: bool = False

    @model_validator(mode="before")
    @classmethod
    def _drop_removed_batch_keys(cls, value):
        # characters 合批旋钮已移除（二期拍板 3）：旧载荷整键剔除而非 422
        return strip_removed_batch_keys(value)


class _OpenGenerationRunRequest(_GenerationRunInputs):
    mode: Literal["open"]
    concurrency: int = Field(default=4, ge=1)
    policy: _OpenGenerationRunPolicy | None = None


def _generation_request_kind(payload: dict | _GenerationRunInputs) -> str:
    mode = payload.get("mode") if isinstance(payload, dict) else getattr(payload, "mode", None)
    return "open" if mode == "open" else "standard"


GenerationRunRequest = Annotated[
    Annotated[_OpenGenerationRunRequest, Tag("open")]
    | Annotated[_StandardGenerationRunRequest, Tag("standard")],
    Discriminator(_generation_request_kind),
]


class RunCreatedOut(BaseModel):
    """创建受理：run_id + 提交后状态（同步模式即真实终态，异步回 running）。"""

    run_id: str
    status: str


class GenerationRunResultOut(BaseModel):
    """results 端点单行：正典键集（produced_tag_to_dict 的行形态）。

    **无任何审核字段**——审核口径（review_status/reviewer_id/
    review_comment）在 pre_asset_tag 与 review 端点，本端点只透出生成
    产出正典。字段与 ProducedTag 一一对应（evidence 行 = Evidence 卡），
    结构上不给审核字段留容身之处（显式列字段而非裸 dict 透传）。
    """

    asset_id: str
    asset_name: str = ""
    origin: str
    tag_id: str | None = None
    tag_name: str
    candidate_type: str | None = None
    candidate_description: str | None = None
    relevance_score: float | None = None
    confidence: float | None = None
    evidence: list[dict] = []
    level: str = "film"
    dir_id: str | None = None
    dir_name: str | None = None
    dir_path: str | None = None
    target_type: str = "content"
    target_id: str | None = None
    target_name: str | None = None
    alias_name: str | None = None
    generation_reason: str | None = None
    applicability_reason: str | None = None
    evidence_scores: dict[str, int] | None = None
    candidate_sources: list[str] = []
    candidate_id: str | None = None


# files 端点白名单：三件套 + 报告名（静态）；llm_raw/<asset>.json 与
# audit/ 下报告为动态名，经正则单独守卫后并入白名单元组——
# resolve_run_file 仍做逐字命中 + 防穿越的最终守卫
_FILE_WHITELIST = ("report.json", "report.md", "meta.json",
                   "progress.jsonl", "results.json")
#: llm_raw 文件名（资产 id 段）的安全形态（口径同执行器写侧守卫）
_LLM_RAW_NAME_RE = re.compile(r"^llm_raw/[A-Za-z0-9_-]{1,64}\.json$")
#: audit 报告文件名的安全形态（closed 置信度 MD / 开放生成审计 JSON——
#: 文件段不含路径分隔符，穿越由 resolve_run_file 兜底拦）
_AUDIT_NAME_RE = re.compile(r"^audit/[^/\\]+\.(json|md)$")
#: 详情端点 progress 尾部行数（全量增量行在 progress.jsonl 文件）
_PROGRESS_TAIL = 20


def _now_iso() -> str:
    """UTC ISO 时间戳（含微秒：历史按 started_at 精排需可分辨同秒 run）。"""
    return datetime.now(timezone.utc).isoformat()


def _run_root(settings: Settings) -> Path:
    """生成 run 落盘根（settings.generation_output_root）。"""
    return Path(settings.generation_output_root)


def _run_dir(settings: Settings, run_id: str) -> Path | None:
    """run 目录守卫：run_id 锚定形态校验 + 解析后必须仍在输出根内。

    run_id 先过 `_RUN_ID_RE.fullmatch`（T2 停靠项：消费时锚定——`..`、
    分隔符变体、绝对路径等形态外 id 直接 None → 404）；再按评测侧
    `_run_dir` 同款 resolve 防穿越。
    """
    if not _RUN_ID_RE.fullmatch(run_id):
        return None
    root = _run_root(settings)
    candidate = (root / run_id).resolve()
    try:
        candidate.relative_to(root.resolve())
    except ValueError:
        return None
    return candidate


def _run_dir_or_404(settings: Settings, run_id: str) -> Path:
    """run 目录守卫 + 存在性（坏 meta 一律 404，不 500）。"""
    run_dir = _run_dir(settings, run_id)
    if run_dir is None or read_meta(run_dir) is None:
        raise HTTPException(status_code=404,
                            detail=f"生成 run 不存在：{run_id!r}")
    return run_dir


# ---------------------------------------------------------------- 创建


def _resolve_assets(dataset_root: str, assets: list[str] | None) -> list[str]:
    """资产清单校验：数据集存在性 + 资产可用性（去重保序）。

    - 数据集根不存在/不是目录 → 422；
    - 数据集无可打标资产（data/ 缺失或全部坏目录）→ 422；
    - 显式 assets 空列表 → 422；子集里任一资产不在数据集（list_assets
      的可加载集合）→ 404（沿旧任务链未知资产口径）。
    """
    root = Path(dataset_root)
    if not root.is_dir():
        raise HTTPException(
            status_code=422,
            detail=f"数据集不存在或不可读：{dataset_root!r}")
    available = DatasetReader(root).list_assets()
    if not available:
        raise HTTPException(
            status_code=422,
            detail=f"数据集无可打标资产（data/<资产>/content.json 为空）："
                   f"{dataset_root!r}")
    if assets is None:
        return available
    if not assets:
        raise HTTPException(status_code=422,
                            detail="assets 不能为空列表（全部资产请传 null）")
    allowed = set(available)
    for asset_id in assets:
        if asset_id not in allowed:
            raise HTTPException(status_code=404,
                                detail=f"资产不在数据集中：{asset_id!r}")
    seen: set[str] = set()
    unique: list[str] = []
    for asset_id in assets:
        if asset_id not in seen:
            seen.add(asset_id)
            unique.append(asset_id)
    return unique


def _merge_policy(body: GenerationRunRequest,
                  settings: Settings) -> GenerationPolicy | None:
    """合成开放任务的策略，顶层合批、热梗和参考片配置优先于策略字段。"""
    if isinstance(body, _OpenGenerationRunRequest):
        policy = body.policy or _OpenGenerationRunPolicy()
        web_memes_enabled = (body.web_memes_enabled if body.web_memes_enabled is not None
                             else policy.web_memes_enabled)
        web_memes_provider = body.web_memes_provider or policy.web_memes_provider
        film_references_enabled = (
            body.film_references_enabled
            if body.film_references_enabled is not None
            else policy.film_references_enabled
        )
        if web_memes_enabled and web_memes_provider is None:
            raise HTTPException(status_code=422, detail="开启网络热梗搜索时请选择搜索引擎")
        return GenerationPolicy(
            **policy.model_dump(
                exclude={
                    "generation_batch",
                    "web_memes_enabled",
                    "web_memes_provider",
                    "film_references_enabled",
                }
            ),
            generation_batch=(body.generation_batch or policy.generation_batch
                              or OpenGenerationBatch.from_settings(settings)),
            web_memes_enabled=web_memes_enabled is True,
            web_memes_provider=web_memes_provider if web_memes_enabled else None,
            film_references_enabled=film_references_enabled is True,
        )

    policy = body.policy
    if body.web_memes_enabled is not None or (policy and policy.web_memes_enabled is not None):
        raise HTTPException(status_code=422,
                            detail="网络热梗搜索开关只适用于开放生成")
    if body.web_memes_provider is not None or (policy and policy.web_memes_provider is not None):
        raise HTTPException(status_code=422,
                            detail="网络热梗搜索引擎只适用于开放生成")
    if body.film_references_enabled is not None or (policy and policy.film_references_enabled):
        raise HTTPException(status_code=422,
                            detail="相似影片参考开关只适用于开放生成")
    if body.generation_batch is not None or (policy and policy.generation_batch is not None):
        raise HTTPException(status_code=422,
                            detail="合批配置仅适用于开放生成")
    # 联网任务策略门：打标任务仅支持多轮调用策略（其余取值即 422；
    # 固定调用对照臂走联网评测）。
    if (body.mode == "websearch" and policy is not None
            and policy.websearch_strategy != "multi_turn"):
        raise HTTPException(
            status_code=422,
            detail="打标任务仅支持多轮调用策略")
    # 联网任务的策略/工具组合校验（词表与个数）：422
    if body.mode == "websearch" and policy is not None:
        try:
            validate_websearch_policy(policy.websearch_strategy,
                                      policy.search_tools)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
    return policy


def start_generation_run(session, executor: TaskExecutor,
                         body: GenerationRunRequest, *,
                         settings: Settings,
                         default_dataset_root: str | None = None) -> RunCreatedOut:
    """创建生成 run 并提交执行（校验全过才建目录，零部分创建）。

    校验序：mode 注册（422 列可用 mode）→ 策略定形（合批/热梗仅 open，
    422）→ 数据集存在性与资产清单（422/404；请求未传 dataset_root 时
    默认采用内容管理当前生效根）。随后在 generation_output_root 下建
    run 目录（create_run_dir）、写 running 骨架 meta、executor.submit_run。
    """
    if body.mode not in list_producers():
        raise HTTPException(
            status_code=422,
            detail=f"未知 mode: {body.mode}（可用: "
                   f"{', '.join(list_producers())}）")
    policy = _merge_policy(body, settings)
    dataset_root = (
        (body.dataset_root or "").strip()
        or (default_dataset_root or "").strip()
    )
    if not dataset_root:
        raise HTTPException(
            status_code=422,
            detail="未配置数据集根目录，请先在内容管理页设置数据集根")
    assets = _resolve_assets(dataset_root, body.assets)
    reader = DatasetReader(dataset_root)
    asset_names = {aid: reader.asset_name(aid) for aid in assets}

    run_id, run_dir = create_run_dir(_run_root(settings))
    if isinstance(body, _OpenGenerationRunRequest):
        policy_meta = _OpenGenerationRunPolicy.model_validate(
            policy, from_attributes=True).model_dump(mode="json")
    else:
        policy_meta = json.loads(json.dumps(asdict(policy), default=str)) if policy is not None else None
    meta_payload: dict = {
        "run_id": run_id,
        "status": "running",
        "mode": body.mode,
        "dataset_root": dataset_root,
        "assets": assets,
        "asset_names": asset_names,
        "policy": policy_meta,
        "total": len(assets),
        "done": 0,
        "failed": 0,
        "started_at": _now_iso(),
    }
    if isinstance(body, _OpenGenerationRunRequest):
        meta_payload["concurrency"] = body.concurrency
    else:
        # closed 片内并发（锚点级）起跑快照：任务详情头部展示 + 留痕。
        # 请求显式值优先（2027-01 全并行拍板：内容打标每次起跑可配），
        # 未传回落 settings 现值
        meta_payload["closed_inner_concurrency"] = (
            body.inner_concurrency
            if body.inner_concurrency is not None
            else settings.closed_inner_concurrency)
    if len(assets) == 1:
        meta_payload["asset_id"] = assets[0]
        meta_payload["asset_name"] = asset_names[assets[0]]
    write_meta(run_dir, meta_payload)

    executor.submit_run(run_dir, GenerationRunParams(
        dataset_root=dataset_root, asset_ids=assets, mode=body.mode,
        policy=policy, concurrency=meta_payload.get("concurrency", 4),
        # 片内并发仅 closed 有意义；open 请求模型无该字段（None →
        # 装配链不注入 closed_config）
        inner_concurrency=(None if isinstance(body, _OpenGenerationRunRequest)
                           else body.inner_concurrency)))

    # 同步模式（workers=0）：submit 返回即执行完——重读 meta 回真实状态；
    # 异步模式 meta 尚为 running（受理态），实际终态经 GET 轮询
    status = "running"
    meta = read_meta(run_dir)
    if meta is not None and isinstance(meta.get("status"), str):
        status = meta["status"]
    return RunCreatedOut(run_id=run_id, status=status)


# ---------------------------------------------------------------- 读侧


def _enrich_meta_identity(run_dir: Path, meta: dict) -> dict:
    """补全任务对应的影片标识（asset_id/asset_name）与产出计数，兼容旧 run。"""
    assets = meta.get("assets")
    if not meta.get("asset_id") and isinstance(assets, list) and assets:
        meta["asset_id"] = assets[0]
    asset_id = meta.get("asset_id")
    if asset_id and not meta.get("asset_name"):
        asset_names = meta.get("asset_names")
        if isinstance(asset_names, dict) and asset_names.get(asset_id):
            meta["asset_name"] = asset_names[asset_id]
        else:
            for row in read_results(run_dir):
                if isinstance(row, dict) and row.get("asset_id") == asset_id and row.get("asset_name"):
                    meta["asset_name"] = str(row["asset_name"])
                    break
            if not meta.get("asset_name"):
                root = meta.get("dataset_root")
                if isinstance(root, str) and root:
                    try:
                        meta["asset_name"] = DatasetReader(root).asset_name(str(asset_id))
                    except OSError:
                        pass
    if meta.get("produced") is None and meta.get("status") != "running":
        progress = read_progress(run_dir)
        if progress:
            meta["produced"] = sum(int(row.get("produced") or 0) for row in progress)
            if meta.get("elapsed_ms") is None:
                elapsed = sum(int(row.get("elapsed_ms") or 0) for row in progress)
                if elapsed > 0:
                    meta["elapsed_ms"] = elapsed
    return meta


def list_generation_runs(settings: Settings) -> list[dict]:
    """run 列表：磁盘扫描 meta（目录名降序 = 最新在前；坏目录跳过，
    meta 缺 run_id 回填目录名——list_runs_with_ids 的消费侧裁定）。"""
    root = _run_root(settings)
    runs = list_runs_with_ids(root)
    for meta in runs:
        run_id = meta.get("run_id")
        if isinstance(run_id, str):
            _enrich_meta_identity(root / run_id, meta)
    return runs


def _read_mode_json_audits(run_dir: Path, meta: dict, expected_mode: str) -> dict[str, dict] | None:
    """读取 `run_dir/audit/*.json` 中指定模式的逐资产结构化审计字典。"""
    if meta.get("mode") != expected_mode:
        return None
    audits: dict[str, dict] = {}
    try:
        entries = sorted((run_dir / AUDIT_DIRNAME).glob("*.json"))
    except OSError:
        return None
    for path in entries:
        try:
            audit = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(audit, dict) and audit.get("asset_id") == path.stem:
            if audit.get("mode") in (None, expected_mode):
                audits[path.stem] = audit
    return audits or None


def _closed_run_scene_text(run_dir: Path, meta: dict) -> dict[str, dict[str, str]]:
    """从任务固定的数据集根读取闭环结果引用的场景全文。"""
    root = meta.get("dataset_root")
    if not isinstance(root, str) or not root:
        return {}
    by_asset: dict[str, set[str]] = {}
    for row in read_results(run_dir):
        if not isinstance(row, dict):
            continue
        aid = row.get("asset_id")
        if not isinstance(aid, str) or not aid:
            continue
        for ev in row.get("evidence") or []:
            if isinstance(ev, dict) and isinstance(ev.get("scene_id"), str) and not ev.get("url"):
                by_asset.setdefault(aid, set()).add(ev["scene_id"])
    if not by_asset:
        return {}
    reader = DatasetReader(root)
    texts: dict[str, dict[str, str]] = {}
    for asset_id, scene_ids in by_asset.items():
        if asset_id in {".", ".."} or not re.fullmatch(r"[^/\\:]+", asset_id):
            continue
        try:
            content = reader.load(asset_id)
        except (OSError, ValueError):
            continue
        texts[asset_id] = {
            scene.scene_id: scene_block(scene, ALL_MODALITIES)
            for scene in content.content.scenes if scene.scene_id in scene_ids
        }
    return texts


def _read_open_run_audit(run_dir: Path, meta: dict) -> dict[str, dict] | None:
    """只聚合当前版本、属于本次运行且与文件名一致的逐片审计。"""
    from tagplatform.services.generation.open import OPEN_PIPELINE_VERSION

    if meta.get("mode") != "open" or meta.get("status") not in (
        "running",
        "cancelled",
        "succeeded",
        "failed",
    ):
        return None
    started = meta.get("started_at")
    started_ts: float | None = None
    if isinstance(started, str):
        try:
            started_ts = datetime.fromisoformat(started).timestamp()
        except ValueError:
            # T7 停放项（终审必修候选）：坏 run 不 500——畸形 started_at
            # 按"无起点"处理（mtime 陈旧守卫失活），详情照常返回
            started_ts = None
    audits: dict[str, dict] = {}
    try:
        entries = sorted((run_dir / AUDIT_DIRNAME).glob("*.json"))
    except OSError:
        return None
    for path in entries:
        try:
            with path.open(encoding="utf-8") as source:
                if (started_ts is not None
                        and os.fstat(source.fileno()).st_mtime < started_ts):
                    continue
                audit = json.load(source)
        except (OSError, ValueError):
            continue
        if (isinstance(audit, dict)
                and audit.get("version") == OPEN_PIPELINE_VERSION
                and audit.get("asset_id") == path.stem):
            audits[path.stem] = audit
    return audits or None


def _open_run_scene_text(meta: dict, audits: dict[str, dict]) -> dict[str, dict[str, str]]:
    """从任务固定的数据集根读取产出标签引用的场景全文。"""
    root = meta.get("dataset_root")
    if not isinstance(root, str) or not root:
        return {}
    reader = DatasetReader(root)
    texts: dict[str, dict[str, str]] = {}
    asset_ids = meta.get("assets") or []
    for asset_id, audit in audits.items():
        if (asset_id not in asset_ids or asset_id in {".", ".."}
                or not re.fullmatch(r"[^/\\:]+", asset_id)):
            continue
        accepted = audit.get("accepted")
        if not isinstance(accepted, list):
            continue
        scene_ids = {
            scene_id
            for row in accepted
            if isinstance(row, dict) and isinstance(row.get("evidence"), list)
            for scene_id in row["evidence"]
            if isinstance(scene_id, str)
        }
        scene_ids.update(
            row["target_id"]
            for row in accepted
            if isinstance(row, dict)
            and row.get("target_type") == "scene"
            and isinstance(row.get("target_id"), str)
        )
        if not scene_ids:
            continue
        try:
            content = reader.load(asset_id)
        except (OSError, ValueError):
            continue
        texts[asset_id] = {
            scene.scene_id: scene_block(scene, ALL_MODALITIES)
            for scene in content.content.scenes if scene.scene_id in scene_ids
        }
    return texts


def get_run_state(run_id: str, settings: Settings) -> dict:
    """run 详情：meta + progress 尾部（`_PROGRESS_TAIL` 行）+ 按模式聚合审计。

    坏 run 目录（meta 缺失/坏 JSON）与形态外 run_id → 404 不 500（T2
    读侧容错的编排层兑现）。
    """
    run_dir = _run_dir_or_404(settings, run_id)
    meta = read_meta(run_dir) or {}
    state = dict(meta)
    state.setdefault("run_id", run_dir.name)
    _enrich_meta_identity(run_dir, state)
    state["progress"] = read_progress(run_dir)[-_PROGRESS_TAIL:]
    mode = meta.get("mode")
    if mode == "open":
        audit = _read_open_run_audit(run_dir, meta)
        if audit is not None:
            state["audit"] = audit
            state["judge"] = summarize_open_judge(audit.values())
            state["scene_text"] = _open_run_scene_text(meta, audit)
    elif mode == "closed":
        closed_audit = _read_mode_json_audits(run_dir, meta, "closed")
        if closed_audit is not None:
            state["closed_audit"] = closed_audit
        try:
            md_files = sorted((run_dir / AUDIT_DIRNAME).glob("*.md"))
        except OSError:
            md_files = []
        if md_files:
            state["closed_report_files"] = [f"{AUDIT_DIRNAME}/{p.name}" for p in md_files]
        try:
            raw_files = sorted((run_dir / "llm_raw").glob("*.json"))
        except OSError:
            raw_files = []
        if raw_files:
            state["llm_raw_files"] = [f"llm_raw/{p.name}" for p in raw_files]
        scene_text = _closed_run_scene_text(run_dir, meta)
        if scene_text:
            state["scene_text"] = scene_text
    elif mode == "websearch":
        ws_audit = _read_mode_json_audits(run_dir, meta, "websearch")
        if ws_audit is not None:
            state["websearch_audit"] = ws_audit
    return state


def get_run_results(run_id: str,
                    settings: Settings) -> list[GenerationRunResultOut]:
    """run 正典结果：results.json 透传（缺/坏文件 → 空列表，不 500）。

    响应模型 `GenerationRunResultOut` 逐字段列出正典键——审核字段无
    容身之处（结构保证而非约定）。附带由标签库解析出的 dir_name/dir_path
    便于前端直接展示目录名称/路径而非裸 ID。
    """
    run_dir = _run_dir_or_404(settings, run_id)
    library = try_load_library()
    # 兜底：若库已变动，从 run 自己的 audit/*.json 读取历史目录路径映射
    audit_dir_paths: dict[str, str] = {}
    try:
        for path in sorted((run_dir / AUDIT_DIRNAME).glob("*.json")):
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if isinstance(payload, dict) and isinstance(payload.get("directory_paths"), dict):
                for k, v in payload["directory_paths"].items():
                    if isinstance(k, str) and isinstance(v, str):
                        audit_dir_paths[k] = v
    except OSError:
        pass

    rows: list[GenerationRunResultOut] = []
    for row in read_results(run_dir):
        if not isinstance(row, dict):
            continue
        asset_id, asset_name, tag = produced_tag_from_dict(row)
        dir_name: str | None = None
        dir_path: str | None = None
        if "web_derived" in tag.candidate_sources:
            dir_name = dir_path = "热梗"
        elif tag.dir_id:
            if library is not None:
                directory = library.directory(tag.dir_id)
                if directory is not None:
                    dir_name = directory.dir_name
                path_parts = library.path_of(tag.dir_id)
                if path_parts:
                    dir_path = "/".join(path_parts)
            if dir_path is None and tag.dir_id in audit_dir_paths:
                dir_path = audit_dir_paths[tag.dir_id]
                if dir_name is None:
                    dir_name = dir_path.rsplit("/", 1)[-1]
        try:
            rows.append(GenerationRunResultOut(
                asset_id=asset_id, asset_name=asset_name,
                origin=tag.origin, tag_id=tag.tag_id, tag_name=tag.tag_name,
                candidate_type=tag.candidate_type,
                candidate_description=tag.candidate_description,
                relevance_score=tag.relevance_score,
                confidence=tag.confidence,
                evidence=[asdict(item) for item in tag.evidence],
                level=tag.level, dir_id=tag.dir_id,
                dir_name=dir_name, dir_path=dir_path,
                target_type=tag.target_type, target_id=tag.target_id,
                target_name=tag.target_name,
                alias_name=tag.alias_name,
                generation_reason=tag.generation_reason,
                applicability_reason=tag.applicability_reason,
                evidence_scores=tag.evidence_scores,
                candidate_sources=list(tag.candidate_sources),
                candidate_id=row.get("candidate_id"),
            ))
        except ValidationError:
            continue  # 行级容错：坏行跳过，不让单个畸形行打 500
    return rows


def get_run_file(settings: Settings, run_id: str, name: str) -> FileResponse:
    """run 产物下载：白名单（三件套 + 报告 + llm_raw/<资产>.json +
    audit/ 报告）守卫；白名单外/越界/文件缺失 → 404。

    动态名（llm_raw 资产文件、audit 报告）先过正则再并入白名单元组，
    `resolve_run_file` 做逐字命中 + 防穿越的最终守卫（白名单外形态一律
    拒绝——tmp 残留、空名、`..` 变体）。
    """
    whitelist = _FILE_WHITELIST
    if _LLM_RAW_NAME_RE.fullmatch(name) or _AUDIT_NAME_RE.fullmatch(name):
        whitelist = _FILE_WHITELIST + (name,)
    run_dir = _run_dir_or_404(settings, run_id)
    try:
        path = resolve_run_file(run_dir, name, whitelist)
    except ValueError:
        raise HTTPException(
            status_code=404,
            detail=f"生成 run 产物不存在：{name!r}") from None
    if not path.is_file():
        raise HTTPException(status_code=404,
                            detail=f"生成 run 产物不存在：{name!r}")
    return FileResponse(path, filename=Path(name).name)


def delete_generation_run(settings: Settings, run_id: str) -> dict:
    """删除生成 run（磁盘目录整删；DB 零写入红线同评测删除）。meta 可读
    且 status==running → 409（活跃）；meta 缺失/损坏 → 可删（半途垃圾目录
    正是删除要清理的对象，评测 EvalService.delete 同款口径）。"""
    run_dir = _run_dir(settings, run_id)
    if run_dir is None or not run_dir.is_dir():
        raise HTTPException(status_code=404, detail=f"生成 run 不存在：{run_id!r}")
    meta = read_meta(run_dir)
    if meta is not None and meta.get("status") == "running":
        raise HTTPException(status_code=409,
                            detail=f"生成 run 进行中，不可删除：{run_id!r}")
    shutil.rmtree(run_dir)
    return {"ok": True}
