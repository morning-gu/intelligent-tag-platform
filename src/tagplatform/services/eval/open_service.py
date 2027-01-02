"""开放评测。评审只读最终挂载快照，重评不依赖数据集或标签库。"""

from __future__ import annotations

import asyncio
import hashlib
import json
import secrets
import shutil
import threading
from collections import Counter
from copy import deepcopy
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from time import perf_counter

from tagplatform.capabilities.llm.scheduling import check_cancelled, run_sync, scheduler
from tagplatform.capabilities.llm.timing import async_stage, elapsed_ms, timing_audit
from tagplatform.schemas import ContentJSON
from tagplatform.schemas.generation import OpenGenerationBatch
from tagplatform.services.content.dataset import DatasetReader
from tagplatform.services.content.rendering import ALL_MODALITIES
from tagplatform.services.generation.base import GenerationPolicy, GenerationSpec
from tagplatform.services.generation.open import OPEN_PIPELINE_VERSION
from tagplatform.services.generation.open.calls import GenerationRequestError
from tagplatform.services.generation.open.judge import JudgeError
from tagplatform.services.generation.open.pipeline import generate_async
from tagplatform.services.generation.open.keyframes import film_frame_parts
from tagplatform.services.generation.open.types import (
    ASSET_MEME_DIR_DESCRIPTION,
    FilmReference,
)
from tagplatform.services.tags.library_xlsx import library_from_xlsx

from .dataset import select_movies
from .film_references import load_dataset_reference_pool
from .open_report import _read_open_summary, assemble_open_report, write_open_report
from .open_review import make_review_client, review_calibre, review_async

DEFAULT_CONCURRENCY = 4
RETRY_PER_MOVIE = 2
ABORT_CONSECUTIVE = 5
ABORT_REVIEW_CONSECUTIVE = 5


class RunBusyError(RuntimeError):
    pass


class RunActiveError(RuntimeError):
    pass


class EvalValidationError(ValueError):
    pass


@dataclass
class OpenMovieResult:
    tt: str
    title: str
    ok: bool
    error: str | None
    hits: list
    new_words: list
    review_error: str | None = None
    elapsed_ms: int | None = None
    stage: str | None = None

    @classmethod
    def from_row(cls, row):
        return cls(**{k: row[k] for k in cls.__annotations__ if k in row})


@dataclass
class RunState:
    run_id: str
    status: str
    done: int
    total: int
    failed: int
    started_at: str
    error: str | None = None
    finished_at: str | None = None
    request_progress: dict | None = None


def _now():
    return datetime.now(timezone.utc).isoformat()


def _save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf8")
    tmp.replace(path)


def _load(path):
    try:
        return json.loads(path.read_text(encoding="utf8"))
    except (ValueError, OSError) as exc:
        raise EvalValidationError(f"缺少完整材料或结果不可读：{path.name}") from exc


def _judge_references(audit):
    verdicts = audit["judge"].get("verdicts", {})
    return {row["candidate_id"]: verdicts[row["candidate_id"]] for row in audit["accepted"]}


def _snapshot(audit, library, content, parts):
    refs = _judge_references(audit)
    data = dict(hits=[], new_words=[], content=content.model_dump(mode="json"), frame_parts=parts)
    char_names = {
        c.character_id: (c.name or "").strip()
        for c in content.content.characters
        if isinstance(c.character_id, str) and c.character_id.strip() and (c.name or "").strip()
    }
    sizes = {}
    for group in audit["clustering"].get("clusters", ()):
        cid = group["representative"]
        sizes[cid] = max(sizes.get(cid, 0), group.get("size", len(group["members"])))
    for mount in audit["accepted"]:
        cid = mount["candidate_id"]
        private = "web_derived" in mount["candidate_sources"]
        d = None if private else library.directory(mount["dir_id"])
        row = {
            k: mount[k]
            for k in (
                "candidate_id",
                "tag_id",
                "dir_id",
                "dir_path",
                "target_type",
                "target_id",
                "candidate_sources",
            )
        }
        row.update(
            name=mount["tag"],
            desc=mount["description"],
            dir_name="热梗" if private else d.dir_name,
            dir_description=ASSET_MEME_DIR_DESCRIPTION if private else d.description,
            judge_reference=refs[cid],
        )
        if mount.get("target_type") == "character":
            target_name = char_names.get(mount.get("target_id")) or mount.get("target_name")
            if target_name:
                row["target_name"] = target_name
        if cid in sizes:
            row["cluster_size"] = sizes[cid]
        data["hits" if mount["tag_id"] else "new_words"].append(row)
    return data


class OpenEvalService:
    def __init__(self, llm, embedder, settings, *, dataset_root_owner=None, busy_probe=None):
        self.settings = settings
        self.dataset_root_owner = dataset_root_owner
        self.dataset_root_override = None
        self.busy_probe = busy_probe
        self._llm, self._embedder = llm, embedder
        self._review_client = make_review_client(settings, llm)
        self._lock = threading.RLock()
        self._runs = {}
        self._events = {}
        self._active = ()
        self._reading = Counter()

    @property
    def root(self):
        return Path(self.settings.open_eval_output_root)

    @property
    def effective_root(self):
        if self.dataset_root_override is not None:
            return self.dataset_root_override
        return (
            self.dataset_root_owner.effective_root
            if self.dataset_root_owner
            else self.settings.dataset_root
        )

    def _path(self, rid):
        path = (self.root / rid).resolve()
        if not rid.startswith("run-") or path.parent != self.root.resolve() or path.name != rid:
            raise EvalValidationError("非法运行标识")
        return path

    def active_run_ids_lockless(self):
        return self._active

    def active_run_ids(self):
        with self._lock:
            return self._active

    def get(self, run_id):
        with self._lock:
            return replace(self._runs[run_id]) if run_id in self._runs else None

    def cancel(self, run_id):
        with self._lock:
            event = self._events.get(run_id)
            if not event or event.is_set():
                return False
            event.set()
            return True

    def delete(self, run_id):
        try:
            path = self._path(run_id)
        except EvalValidationError:
            return False
        with self._lock:
            if run_id in self._active or self._reading[run_id]:
                raise RunActiveError("运行中不可删除")
            if not path.is_dir():
                return False
            shutil.rmtree(path)
            self._runs.pop(run_id, None)
            return True

    def history(self):
        rows = []
        for path in self.root.glob("run-*/meta.json"):
            try:
                meta = _load(path)
            except EvalValidationError:
                continue
            if not isinstance(meta, dict):
                continue
            rid = path.parent.name
            row = {k: meta.get(k) for k in RunState.__annotations__}
            if state := self.get(rid):
                row.update(asdict(state))
            elif row["status"] == "running":
                row["status"] = "interrupted"
            row.update(_read_open_summary(path.parent), run_id=rid, dataset_id=None,
                       source_run_id=meta.get("source_run_id"))
            rows.append(row)
        return sorted(rows, key=lambda x: x["started_at"] or "", reverse=True)

    def _reserve(self, rid):
        if rid in self._active or self._reading[rid]:
            raise EvalValidationError("run 运行中")
        peers = self.busy_probe() if self.busy_probe else ()
        if len(self._active) + len(peers) >= self.settings.eval_max_active_runs:
            raise RunBusyError(
                f"并发评测 run 已达上限 {self.settings.eval_max_active_runs}，"
                + ", ".join(self._active + peers)
            )
        self._active += (rid,)

    def _release(self, rid):
        self._active = tuple(x for x in self._active if x != rid)
        self._events.pop(rid, None)

    def _id(self):
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        return f"run-{stamp}-{secrets.token_hex(4)}"

    def _models(self):
        return dict(
            llm_model=getattr(self._llm, "model", ""),
            embedding_model=getattr(self._embedder, "name", ""),
            review=review_calibre(self.settings, self._llm, self._review_client),
            prompt=dict(mode="open", version=OPEN_PIPELINE_VERSION),
        )

    def start(
        self,
        movies,
        *,
        concurrency=DEFAULT_CONCURRENCY,
        library=None,
        dataset_root=None,
        library_xlsx_path=None,
        library_xlsx_md5=None,
        modalities=None,
        policy=None,
        generation_batch=None,
        wait=False,
        film_references: dict[str, tuple[FilmReference, ...]] | None = None,
    ):
        if library is None:
            raise EvalValidationError("标签库未就绪")
        root = str(dataset_root or self.effective_root)
        try:
            ids = list(
                select_movies(
                    DatasetReader(root).list_assets(), movies.get("mode"), movies.get("ids")
                )
            )
        except ValueError as exc:
            raise EvalValidationError(str(exc)) from exc
        if not ids or concurrency < 1:
            raise EvalValidationError("评测影片集为空或并发数无效")
        active = sorted(self.settings.mtg_modality_set if modalities is None else set(modalities))
        if not active or not set(active) <= ALL_MODALITIES:
            raise EvalValidationError("请至少选择一种影片模态，不能含未知模态")
        policy = policy or GenerationPolicy()
        unknown = [d for d in policy.dir_ids if library.directory(d) is None]
        if unknown:
            raise EvalValidationError(f"当前工作簿找不到目录 ID：{unknown}。请重新选择目录")
        if policy.target_scopes is not None:
            valid_scopes = {"content", "scene", "character"}
            if not policy.target_scopes or not set(policy.target_scopes) <= valid_scopes:
                raise EvalValidationError("请至少选择一种合法的标签目录级别（全片、场景、角色）")
        if policy.web_memes_enabled and policy.web_memes_provider not in ("qianfan", "bocha"):
            raise EvalValidationError("开启网络热梗搜索时请选择搜索引擎")
        ref_enabled = bool(film_references) or policy.film_references_enabled
        ref_root = None
        if policy.film_references_enabled and not film_references:
            ref_root = (policy.film_references_dataset_root or "").strip() or root
            ref_path = Path(ref_root)
            if not ref_path.is_dir() or not (ref_path / "data").is_dir():
                raise EvalValidationError(f"相似影片参考池数据集不存在或缺少 data 子目录：{ref_root}")
            if not any(p.is_file() for p in (ref_path / "gt").glob("*.csv")):
                raise EvalValidationError(f"相似影片参考池缺少 gt/*.csv 标签相关性文件：{ref_root}")
        batch = OpenGenerationBatch.from_value(generation_batch, self.settings)
        rid = self._id()
        refs = {
            tt: [asdict(f) for f in fs] for tt, fs in (film_references or {}).items() if tt in ids
        }
        meta = dict(
            run_id=rid,
            started_at=_now(),
            dataset_root=root,
            movies=dict(mode=movies["mode"], ids=ids),
            modalities=active,
            concurrency=concurrency,
            total=len(ids),
            **self._models(),
            library=dict(
                version=library.version,
                n_dirs=len(library.dirs()),
                n_tags=len(library.tags()),
                xlsx_path=library_xlsx_path,
                xlsx_md5=library_xlsx_md5,
            ),
            policy={k: v for k, v in asdict(policy).items() if k != "generation_batch"},
            generation_batch=asdict(batch),
            detailed_audit=self.settings.open_eval_detailed_audit,
            llm_max_inflight=self.settings.llm_max_inflight,
            film_references_enabled=ref_enabled,
            film_references_dataset_root=ref_root,
            film_references=refs,
            web_memes_enabled=policy.web_memes_enabled is True,
            web_memes_provider=policy.web_memes_provider,
        )
        self._launch(meta, library, {}, wait)
        return rid

    def _launch(self, meta, library, results, wait, *, reserved=False):
        rid = meta["run_id"]
        directory = self._path(rid)
        with self._lock:
            if not reserved:
                self._reserve(rid)
            try:
                state = RunState(rid, "running", len(results), meta["total"],
                                 sum(not row.ok for row in results.values()), meta["started_at"])
                if not reserved:
                    directory.mkdir(parents=True)
                if meta.get("retries"):
                    archive = directory / "retries" / f"attempt-{len(meta['retries'])}"
                    archive.mkdir(parents=True)
                    for name in (
                        "meta.json",
                        "report.json",
                        "raw_results.json",
                        "report.md",
                        "metrics.csv",
                        "live.json",
                    ):
                        if (directory / name).is_file():
                            shutil.copy2(directory / name, archive / name)
                self._runs[rid] = state
                event = self._events[rid] = threading.Event()
                meta.update(asdict(state))
                _save(
                    directory / "live.json",
                    assemble_open_report(results.values(), meta, audit_dir=directory / "audit"),
                )
                _save(directory / "meta.json", meta)
                if meta.get("retries"):
                    for name in ("report.json", "report.md", "metrics.csv", "raw_results.json"):
                        (directory / name).unlink(missing_ok=True)
                thread = threading.Thread(
                    target=self._worker, args=(state, meta, library, results, event), daemon=True
                )
                thread.start()
            except Exception:
                self._release(rid)
                self._runs.pop(rid, None)
                raise
            initial = replace(state)
        if wait:
            thread.join()
            return self.get(rid)
        return initial

    def _worker(self, state, meta, library, results, event):
        path = self._path(state.run_id)
        ids = meta["movies"]["ids"]
        pending = [tt for tt in ids if tt not in results]
        started = perf_counter()
        live_rows = dict(results)
        audit_cache = {}

        def publish(row):
            # 同一事件循环内串行发布，不在请求线程中读写报告。
            live_rows[row.tt] = row
            audit_cache.pop(row.tt, None)
            live = [live_rows[i] for i in ids if i in live_rows]
            _save(
                path / "live.json",
                assemble_open_report(live, meta, audit_dir=path / "audit", audit_cache=audit_cache),
            )

        fails = reviews = 0
        status, error = "succeeded", None
        try:
            reference_pool = None
            if not meta.get("source_run_id") and meta.get("film_references_enabled") and not meta.get("film_references"):
                ref_root = meta.get("film_references_dataset_root") or meta["dataset_root"]
                same_dataset = Path(ref_root).resolve() == Path(meta["dataset_root"]).resolve()
                reference_pool = load_dataset_reference_pool(
                    ref_root,
                    library,
                    self._embedder,
                    exclude_ids=ids if same_dataset else (),
                    min_relevance=self.settings.open_film_references_min_relevance,
                )
            async def movie(tt):
                try:
                    if meta.get("source_run_id"):
                        data = await asyncio.to_thread(_load, path / "produced" / f"{tt}.json")
                        return await self._review(tt, data, meta, path, perf_counter(), publish)
                    return await self._run_movie(tt, meta, library, path, publish, reference_pool)
                except Exception as exc:
                    return OpenMovieResult(tt, tt, False, str(exc), [], [])

            def completed(tt, row):
                nonlocal fails, reviews, status, error
                results[tt] = row
                publish(row)
                fails = 0 if row.ok else fails + 1
                reviews = reviews + 1 if row.review_error else 0
                if fails >= ABORT_CONSECUTIVE or reviews >= ABORT_REVIEW_CONSECUTIVE:
                    status, error = "aborted", "连续多片生成或评审失败"
                    event.set()
                with self._lock:
                    state.done += 1
                    state.failed += int(not row.ok)
                with (path / "progress.jsonl").open("a", encoding="utf8") as log:
                    log.write(json.dumps(asdict(row), ensure_ascii=False) + "\n")

            def progress(snapshot):
                with self._lock:
                    state.request_progress = deepcopy(snapshot)

            async def run():
                await scheduler().map(pending, movie, completed)

            run_sync(run(), meta["concurrency"], stop=event, progress=progress, run_id=state.run_id)
            with self._lock:
                self._events.pop(state.run_id, None)
            if event.is_set() and not error:
                status = "cancelled"
            ordered = [live_rows[i] for i in ids if i in live_rows]
            meta["elapsed_ms"] = elapsed_ms(started)
            meta.update(asdict(state), status=status, error=error, finished_at=_now())
            self._finish(path, ordered, meta)
        except Exception as exc:
            status, error = "failed", str(exc)
            meta.update(asdict(state), status=status, error=error, finished_at=_now())
            _save(path / "meta.json", meta)
        finally:
            with self._lock:
                state.status, state.error, state.finished_at = (
                    status,
                    error,
                    meta.get("finished_at"),
                )
                self._release(state.run_id)

    @staticmethod
    def _finish(path, rows, meta):
        _save(path / "raw_results.json", [asdict(r) for r in rows])
        write_open_report(path, assemble_open_report(rows, meta, audit_dir=path / "audit"))
        _save(path / "meta.json", meta)

    async def _run_movie(self, tt, meta, library, path, publish, reference_pool=None):
        started = perf_counter()
        reader = DatasetReader(meta["dataset_root"])
        batch = OpenGenerationBatch.from_value(meta.get("generation_batch"), self.settings)
        config = self.settings.model_copy(
            update=dict(
                mtg_modalities=",".join(meta["modalities"]),
                mtg_scene_batch_size=batch.scenes,
                mtg_directory_batch_size=batch.directories,
            )
        )
        attempts = []
        audit_path = path / "audit" / f"{tt}.json"
        for attempt in range(1 + RETRY_PER_MOVIE):
            try:
                check_cancelled()
                content = await asyncio.to_thread(reader.load, tt)
                check_cancelled()
                spec = GenerationSpec(
                    tt,
                    tt,
                    content,
                    GenerationPolicy(**meta["policy"]),
                    "",
                    f"{meta['run_id']}:{tt}:retry{len(meta.get('retries', []))}:attempt{attempt}",
                    library=library,
                    asset_dir=reader.asset_dir(tt),
                    film_references=tuple(
                        FilmReference(**f) for f in meta["film_references"].get(tt, ())
                    ),
                    reference_pool=reference_pool,
                )
                def _publish_candidates(_audit):
                    publish(
                        OpenMovieResult(
                            tt,
                            content.asset.title,
                            True,
                            None,
                            [],
                            [],
                            elapsed_ms=elapsed_ms(started),
                            stage="judging",
                        )
                    )

                await generate_async(
                    spec,
                    self._llm,
                    self._embedder,
                    settings=config,
                    report_dir=path / "audit",
                    on_candidates_ready=_publish_candidates,
                )
                check_cancelled()
                audit = _load(audit_path)
                data = _snapshot(
                    audit, library, content, film_frame_parts(content, spec.frames_by_scene)
                )
                await asyncio.to_thread(_save, path / "produced" / f"{tt}.json", data)
                check_cancelled()
                break
            except Exception as exc:
                attempts.append(dict(attempt=attempt, error=f"{type(exc).__name__}: {exc}"))
                if isinstance(exc, (JudgeError, GenerationRequestError)):
                    return OpenMovieResult(tt, tt, False, str(exc), [], [], elapsed_ms=elapsed_ms(started))
        else:
            return OpenMovieResult(
                tt, tt, False, attempts[-1]["error"], [], [], elapsed_ms=elapsed_ms(started)
            )
        if attempts:
            _save(audit_path, dict(audit, generation_attempts=attempts))
        return await self._review(tt, data, meta, path, started, publish)

    async def _review(self, tt, data, meta, path, started, publish=None):
        content = ContentJSON.model_validate(data["content"])
        scheduler().describe(title=content.asset.title, stage="review")
        groups = [[dict(row, review=None) for row in data[k]] for k in ("hits", "new_words")]
        result = OpenMovieResult(tt, content.asset.title, True, None, *groups)
        for hit in result.hits:
            hit["tag_name"] = hit["name"]
        rows = result.hits + result.new_words
        trace = {"error": None}
        if rows and publish:
            publish(
                replace(
                    result,
                    stage="reviewing",
                    hits=[r.copy() for r in result.hits],
                    new_words=[r.copy() for r in result.new_words],
                )
            )
        if rows:
            try:
                with timing_audit(detailed=self.settings.open_eval_detailed_audit) as timing:
                    trace["timing"] = timing
                    answers = await async_stage(
                        "independent_review",
                        review_async,
                        self._review_client,
                        content,
                        rows,
                        run_id=f"{meta['run_id']}:{tt}:retry{len(meta.get('retries', []))}",
                        modalities=meta["modalities"],
                        frame_parts=data["frame_parts"],
                        trace=trace,
                        value_weights=meta["review"]["weights"],
                    )
                for row, answer in zip(rows, answers, strict=True):
                    row["review"] = answer
            except asyncio.CancelledError:
                trace["error"] = "评审已取消"
                raise
            except Exception as exc:
                result.review_error = trace["error"] = str(exc)
            finally:
                _save(path / "review" / f"{tt}.json", trace)
        result.elapsed_ms = elapsed_ms(started)
        return result

    def rereview(self, run_id, *, wait=True):
        source = self._path(run_id)
        launched = False
        created = None
        rid = self._id()
        with self._lock:
            if run_id in self._active:
                raise EvalValidationError("原运行尚未结束")
            self._reserve(rid)
            self._reading[run_id] += 1
        try:
            meta = _load(source / "meta.json")
            if meta["status"] == "running" or meta["prompt"]["version"] != OPEN_PIPELINE_VERSION:
                raise EvalValidationError("需要已结束的新版运行")
            meta.update(
                run_id=rid, source_run_id=run_id, started_at=_now(), review=self._models()["review"]
            )
            originals = [row for row in _load(source / "raw_results.json")
                         if row.get("stage") in (None, "reviewing")]
            ready = [row for row in originals if row["ok"]]
            if not ready:
                raise EvalValidationError("没有可重评的最终挂载快照")
            for row in ready:
                if not (source / "produced" / f"{row['tt']}.json").is_file():
                    raise EvalValidationError("缺少重评快照")
            path = self._path(rid)
            path.mkdir()
            created = path
            for folder in ("produced", "audit"):
                if (source / folder).is_dir():
                    shutil.copytree(source / folder, path / folder)
            meta.pop("retries", None)
            meta["movies"]["ids"] = [row["tt"] for row in originals]
            meta["elapsed_ms"] = None
            meta["total"] = len(meta["movies"]["ids"])
            meta.setdefault("concurrency", DEFAULT_CONCURRENCY)
            results = {row["tt"]: OpenMovieResult.from_row(row) for row in originals if not row["ok"]}
            state = self._launch(meta, None, results, wait, reserved=True)
            launched = True
            if not wait:
                return dict(run_id=rid, source_run_id=run_id, status="running")
            if state.status == "failed":
                raise EvalValidationError(state.error)
            rows = list(results.values())
            return dict(
                run_id=rid,
                source_run_id=run_id,
                reviewed=sum(bool(r.hits or r.new_words) for r in rows),
                review_failed=sum(bool(r.review_error) for r in rows),
            )
        except (KeyError, TypeError) as exc:
            raise EvalValidationError("重评快照缺少必要字段") from exc
        finally:
            try:
                if not launched and created is not None:
                    shutil.rmtree(created)
            finally:
                with self._lock:
                    self._reading[run_id] -= 1
                    if not launched:
                        self._release(rid)

    def retry(self, run_id, *, wait=False):
        path = self._path(run_id)
        # 从读取原报告起保留运行，避免校验期间目录被删除或另一次重试改写。
        with self._lock:
            self._reserve(run_id)
        try:
            meta, library, keep = self._prepare_retry(path)
        except BaseException:
            with self._lock:
                self._release(run_id)
            raise
        return self._launch(meta, library, keep, wait, reserved=True)

    def _prepare_retry(self, path):
        meta = _load(path / "meta.json")
        if meta.get("run_id") != path.name:
            raise EvalValidationError("运行标识与目录不符")
        # 入场即拒（策略字段改名 2026-12）：改名前保存的 run 策略里是旧
        # 字段，逐片重建时才抛 TypeError——准备阶段先反解一次，在改写
        # 任何文件之前转校验错误
        try:
            GenerationPolicy(**meta["policy"])
        except TypeError as exc:
            raise EvalValidationError(
                "该 run 保存于策略字段改名之前，无法重试——请重新起跑") from exc
        if meta.get("source_run_id"):
            raise EvalValidationError("重评任务不支持重新生成")
        meta.get("review", {}).pop("max_concurrent_requests", None)
        if any(meta.get(k) != v for k, v in self._models().items()):
            raise EvalValidationError("模型已变更或评审口径不符")
        try:
            data = Path(meta["library"]["xlsx_path"]).read_bytes()
            if hashlib.md5(data).hexdigest() != meta["library"]["xlsx_md5"]:
                raise EvalValidationError("库文件已变更")
            library = library_from_xlsx(data)
        except (OSError, TypeError, KeyError) as exc:
            raise EvalValidationError("缺少原标签库或指纹") from exc
        if not Path(meta["dataset_root"]).is_dir():
            raise EvalValidationError("数据集根不存在")
        if (path / "raw_results.json").exists():
            rows = _load(path / "raw_results.json")
        else:
            rows = _load(path / "live.json")["movies"]
        keep = {
            r["tt"]: OpenMovieResult.from_row(r)
            for r in rows
            if r["ok"] and not r.get("review_pending") and not r.get("stage")
        }
        scope = [i for i in meta["movies"]["ids"] if i not in keep]
        if not scope:
            raise EvalValidationError("没有可重试的影片")
        failed = sum(not r["ok"] for r in rows)
        retries = meta.setdefault("retries", [])
        retries.append(
            dict(
                attempt=len(retries) + 1,
                scope=scope,
                started_at=_now(),
                n_failed_then=failed,
                n_pending_then=len(scope) - failed,
            )
        )
        meta.update(started_at=_now(), elapsed_ms=None)
        return meta, library, keep
