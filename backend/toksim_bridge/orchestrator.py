"""TokSim 联调后台作业编排器：异步执行多方案导出、上传、建任务、轮询、三方核对与结果回传。

核心约束：
1. 绝不阻塞实时监测锁：仅在提交作业瞬间通过 `capture_scene_from_monitor()` 做锁内深拷贝，
   后续所有文件 I/O、9288/8890 网络请求、状态轮询与结果映射均在独立后台守护线程完成。
2. 状态机清晰透明：每个方案依次经过 `exporting → uploading → creating_task → starting →
   running → collecting → completed / failed / cancelled`，并记录每一步耗时与具体中文错误。
3. 产物严格落盘仓库外：全部文件写入 `toksim_runs/<快照>/` 五级目录与 `job.json`，Demo 数据湖
   Silver 表 `toksim_jobs` 仅同步登记状态、任务号与目录路径。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
import json
from pathlib import Path
import shutil
from threading import Event, Lock, Thread
import time
from typing import Any, Callable
import uuid

from .client import TokSimClient, TokSimClientError
from .config_loader import TokSimConfig, load_toksim_config
from .manifest import write_manifest
from .output_paths import SnapshotRunLayout, build_snapshot_folder_name, create_snapshot_layout
from .result_mapper import (
    build_scheme_comparison,
    evaluate_result_freshness,
    map_toksim_result,
    write_compare_json,
    write_result_json,
)
from .scn_diff import compare_scn_roundtrip, write_diff_markdown
from .scn_writer import SchemeOverride, write_snapshot_scn
from .snapshot_model import SceneSnapshot

# TokSim 8890 任务状态码定义（对应 reinforcement_task_handler.py 的 TaskStatus 枚举）
_STATUS_FINISHED = {2, "2", "end", "ended", "finished", "已完成", "已结束"}
_STATUS_ERROR = {3, "3", "error", "failed", "运行错误"}

# 状态中文展示文案
_STAGE_LABELS = {
    "queued": "排队中",
    "exporting": "导出想定中",
    "uploading": "上传想定中",
    "creating_task": "克隆创建任务中",
    "starting": "启动推演中",
    "running": "TokSim 推演运行中",
    "collecting": "回传结果与三方核对中",
    "completed": "已完成",
    "failed": "失败",
    "cancelled": "已取消",
}


@dataclass
class _JobRecord:
    """内存中维护的单次多方案联调作业状态，支持线程安全查询与中途取消。"""

    job_id: str
    snapshot: SceneSnapshot
    layout: SnapshotRunLayout
    schemes: list[SchemeOverride]
    status: str = "queued"
    error: str = ""
    created_at: str = ""
    updated_at: str = ""
    finished_at: str = ""
    scheme_states: dict[str, dict[str, Any]] = field(default_factory=dict)
    results: dict[str, dict[str, Any]] = field(default_factory=dict)
    compare: dict[str, Any] | None = None
    cancel_event: Event = field(default_factory=Event)
    cleanup_on_cancel: bool = False


class TokSimJobOrchestrator:
    """管理 Demo → TokSim 多方案后台推演作业的提交、轮询、取消与新鲜度评估。"""

    def __init__(self, *,
                 config_loader: Callable[[], TokSimConfig] = load_toksim_config,
                 client_factory: Callable[[TokSimConfig], TokSimClient] | None = None,
                 poll_interval_sec: float = 1.5,
                 max_wait_sec: float = 180.0) -> None:
        """初始化作业编排器，允许测试注入自定义配置加载器、Mock 客户端工厂与轮询间隔。"""
        self._config_loader = config_loader
        self._client_factory = client_factory or (lambda cfg: TokSimClient(cfg))
        self._poll_interval = max(0.02, float(poll_interval_sec))
        self._max_wait_sec = max(5.0, float(max_wait_sec))
        self._lock = Lock()
        self._jobs: dict[str, _JobRecord] = {}
        self._order: list[str] = []

    @staticmethod
    def _now_iso() -> str:
        """返回带本地时区的秒级 ISO 时间戳。"""
        return datetime.now().astimezone().isoformat(timespec="seconds")

    def submit_job(self, snapshot: SceneSnapshot, schemes: list[SchemeOverride] | None = None, *,
                   lake: Any = None, config: TokSimConfig | None = None) -> dict[str, Any]:
        """接收全场快照与对照方案清单，立即返回作业 ID 并在独立后台线程驱动 TokSim 执行。"""
        cfg = config or self._config_loader()
        scheme_list = list(schemes) if schemes else [SchemeOverride(scheme_name="baseline")]
        job_id = f"ts-job-{uuid.uuid4().hex[:10]}"
        focus_label = f"{snapshot.identity.focus_target_id}{snapshot.identity.focus_flight_id or ''}"
        folder_name = build_snapshot_folder_name(
            snapshot.identity.source_clock,
            focus_label,
            suffix=job_id.split("-")[-1][:6],
        )
        layout = create_snapshot_layout(cfg.output_root, folder_name)
        now = self._now_iso()

        rec = _JobRecord(
            job_id=job_id,
            snapshot=snapshot,
            layout=layout,
            schemes=scheme_list,
            status="exporting",
            created_at=now,
            updated_at=now,
            scheme_states={
                ov.scheme_name: {
                    "schemeName": ov.scheme_name,
                    "speedUpRatio": ov.speed_up_ratio,
                    "status": "queued",
                    "statusLabel": _STAGE_LABELS["queued"],
                    "scnId": None,
                    "taskId": None,
                    "replayUrl": None,
                    "timings": {},
                    "diffPassed": None,
                    "diffCount": None,
                    "diffPath": None,
                    "resultPath": None,
                    "error": "",
                }
                for ov in scheme_list
            },
        )
        with self._lock:
            self._jobs[job_id] = rec
            self._order.insert(0, job_id)
            if len(self._order) > 50:
                old_id = self._order.pop()
                self._jobs.pop(old_id, None)

        self._persist_job(rec, lake=lake)

        worker = Thread(
            target=self._run_job_worker,
            args=(rec, cfg, lake),
            name=f"toksim-job-{job_id}",
            daemon=True,
        )
        worker.start()
        return self._serialize_job(rec, monitor_frame=None)

    def _run_job_worker(self, rec: _JobRecord, cfg: TokSimConfig, lake: Any) -> None:
        """后台工作线程：先写快照与对照清单，再依次为每个方案调用 TokSim 并回传三方核对与结果。"""
        # 1. 导出全部方案的 .scn 文件与统一 manifest.json（仓库外 toksim_runs）
        exported_paths: dict[str, Path] = {}
        try:
            t_exp0 = time.monotonic()
            for ov in rec.schemes:
                scn_file = write_snapshot_scn(rec.snapshot, rec.layout.exported_scn(ov.scheme_name), ov)
                exported_paths[ov.scheme_name] = scn_file
                rec.scheme_states[ov.scheme_name]["scnPath"] = str(scn_file)
            write_manifest(rec.snapshot, rec.layout.manifest_file(), schemes=rec.schemes)
            exp_sec = round(time.monotonic() - t_exp0, 3)

            # 同步登记快照元数据到 Demo 数据湖 Silver 层（不存大文件正文）
            if lake is not None:
                first_scn = exported_paths[rec.schemes[0].scheme_name]
                lake.save_toksim_snapshot(
                    snapshot_id=rec.snapshot.identity.snapshot_id,
                    session_id=rec.snapshot.identity.session_id,
                    source_sec=rec.snapshot.identity.source_sec,
                    source_clock=rec.snapshot.identity.source_clock,
                    focus_target_id=rec.snapshot.identity.focus_target_id,
                    focus_flight_id=rec.snapshot.identity.focus_flight_id,
                    drone_count=len(rec.snapshot.drones),
                    train_count=len(rec.snapshot.trains),
                    wind_speed=rec.snapshot.wind_speed,
                    wind_bearing=rec.snapshot.wind_bearing,
                    folder_path=str(rec.layout.root),
                    scn_path=str(first_scn),
                    manifest_path=str(rec.layout.manifest_file()),
                    meta={"jobId": rec.job_id, "schemes": [s.scheme_name for s in rec.schemes]},
                )
        except Exception as exc:  # noqa: BLE001
            self._fail_job(rec, f"导出快照失败：{exc}", lake=lake)
            return

        # 2. 逐个方案走通 9288 上传 → 8890 克隆建任务 → 启动 → 轮询 → 拉回三方核对与结果映射
        client = self._client_factory(cfg)
        try:
            any_failed = False
            for ov in rec.schemes:
                if rec.cancel_event.is_set():
                    self._mark_cancelled(rec, lake=lake)
                    return
                ok = self._execute_single_scheme(rec, ov, exported_paths[ov.scheme_name], exp_sec, cfg, client, lake)
                if not ok:
                    any_failed = True
                if rec.cancel_event.is_set():
                    self._mark_cancelled(rec, lake=lake)
                    return

            # 3. 所有方案跑完后汇总 compare.json
            completed_results = [
                rec.results[ov.scheme_name]
                for ov in rec.schemes
                if ov.scheme_name in rec.results
            ]
            if completed_results:
                rec.compare = build_scheme_comparison(completed_results)
                write_compare_json(rec.compare, rec.layout.compare_file())

            with self._lock:
                rec.status = "failed" if (any_failed and not completed_results) else "completed"
                if any_failed and completed_results:
                    rec.error = "部分方案推演失败，已完成方案结果可正常查看"
                rec.updated_at = self._now_iso()
                rec.finished_at = rec.updated_at
            self._persist_job(rec, lake=lake)
        except Exception as exc:  # noqa: BLE001
            self._fail_job(rec, f"后台推演编排异常：{exc}", lake=lake)
        finally:
            try:
                client.close()
            except Exception:  # noqa: BLE001
                pass

    def _execute_single_scheme(self, rec: _JobRecord, ov: SchemeOverride, scn_path: Path,
                               export_sec: float, cfg: TokSimConfig,
                               client: TokSimClient, lake: Any) -> bool:
        """在后台线程中顺序执行单个方案的上传、建模、启动、轮询、三方核对与结果映射。"""
        st = rec.scheme_states[ov.scheme_name]
        st["timings"]["exportSec"] = export_sec
        t_all0 = time.monotonic()

        def set_stage(stage: str) -> None:
            """更新当前方案与作业整体所处阶段，并立即落盘同步状态。"""
            with self._lock:
                st["status"] = stage
                st["statusLabel"] = _STAGE_LABELS.get(stage, stage)
                rec.status = stage
                rec.updated_at = self._now_iso()
            self._persist_job(rec, lake=lake)

        try:
            # A. 上传 .scn 到 9288
            set_stage("uploading")
            t0 = time.monotonic()
            stamp = int(time.time() * 1000) % 1000000
            scn_name = (
                f"Demo_{rec.snapshot.identity.source_clock.replace(':', '')}_"
                f"{rec.snapshot.identity.focus_target_id}_{ov.scheme_name}_{stamp}"
            )
            scn_id = client.upload_scn(
                scn_path,
                scn_name,
                description=f"快照 {rec.snapshot.identity.snapshot_id} 方案 {ov.scheme_name}",
            )
            st["scnId"] = scn_id
            st["timings"]["uploadSec"] = round(time.monotonic() - t0, 3)

            if rec.cancel_event.is_set():
                return False

            # B. 克隆模板任务创建新任务（显式透传方案倍速，None 时沿用模板任务默认倍速）
            set_stage("creating_task")
            t0 = time.monotonic()
            duration = rec.snapshot.identity.duration_sec if ov.duration_sec is None else int(ov.duration_sec)
            task_name = f"沙盘_{rec.snapshot.identity.focus_target_id}_{ov.scheme_name}_{stamp}"
            task_id = client.clone_task_from_template(
                scn_id,
                scn_name,
                task_name,
                duration_sec=duration,
                speed_up_ratio=ov.speed_up_ratio,
                description=f"Demo 作业 {rec.job_id} 方案 {ov.scheme_name}",
            )
            st["taskId"] = task_id
            st["replayUrl"] = client.build_replay_url(task_id)
            st["timings"]["createSec"] = round(time.monotonic() - t0, 3)

            if rec.cancel_event.is_set():
                return False

            # C. 启动推演任务
            set_stage("starting")
            t0 = time.monotonic()
            client.start_task(task_id)
            st["timings"]["startSec"] = round(time.monotonic() - t0, 3)

            # D. 轮询直到结束、运行错误、取消或超时（有限倍速持续推演自动放宽等待上限，避免误判超时）
            set_stage("running")
            t_run0 = time.monotonic()
            wait_limit = self._max_wait_sec
            if ov.speed_up_ratio is not None and 0.0 < float(ov.speed_up_ratio) < 1000.0:
                wait_limit = max(wait_limit, duration / float(ov.speed_up_ratio) + 60.0)
            deadline = t_run0 + wait_limit
            final_basic: dict[str, Any] = {}
            while True:
                if rec.cancel_event.is_set():
                    try:
                        client.end_task(task_id)
                    except TokSimClientError:
                        pass
                    return False
                basic = client.get_task_basic(task_id)
                final_basic = basic
                raw_status = basic.get("task_status")
                if raw_status in _STATUS_FINISHED:
                    break
                if raw_status in _STATUS_ERROR:
                    err_detail = str(basic.get("error_msg") or "TokSim 引擎报告运行错误（task_status=3）")
                    raise TokSimClientError("running", err_detail)
                if time.monotonic() >= deadline:
                    raise TokSimClientError("running", f"等待 TokSim 推演超时（超过 {self._max_wait_sec:.0f} 秒）")
                rec.cancel_event.wait(self._poll_interval)
            st["timings"]["runSec"] = round(time.monotonic() - t_run0, 3)

            # E. 拉回平台再导出 model.scn 与引擎第 0 秒 t0_state.json 做三方核对，并取回态势与评估
            set_stage("collecting")
            t0 = time.monotonic()
            diff_report = self._pull_and_verify_artifacts(rec, ov.scheme_name, scn_path, task_id, cfg)
            if diff_report is not None:
                st["diffPassed"] = bool(diff_report["passed"])
                st["diffCount"] = int(diff_report["diffCount"])
                st["diffPath"] = str(rec.layout.diff_report(ov.scheme_name))

            eval_detail = client.get_round_detail(task_id, round_number=1)
            session_id = final_basic.get("last_session_id")
            frames = client.fetch_all_situations(task_id, round_number=1, session_id=session_id)
            mapped = map_toksim_result(
                rec.snapshot,
                ov,
                frames,
                eval_detail,
                task_id=task_id,
                scn_id=scn_id,
                replay_url=st["replayUrl"] or "",
                diff_report=diff_report,
            )
            res_path = write_result_json(mapped, rec.layout.scheme_result(ov.scheme_name))
            st["resultPath"] = str(res_path)
            st["timings"]["collectSec"] = round(time.monotonic() - t0, 3)
            st["timings"]["totalSec"] = round(time.monotonic() - t_all0 + export_sec, 3)

            with self._lock:
                rec.results[ov.scheme_name] = mapped
                st["status"] = "completed"
                st["statusLabel"] = _STAGE_LABELS["completed"]
                rec.updated_at = self._now_iso()
            self._persist_job(rec, lake=lake)
            return True
        except Exception as exc:  # noqa: BLE001
            with self._lock:
                st["status"] = "failed"
                st["statusLabel"] = _STAGE_LABELS["failed"]
                st["error"] = str(exc)
                st["timings"]["totalSec"] = round(time.monotonic() - t_all0 + export_sec, 3)
                rec.error = str(exc)
                rec.updated_at = self._now_iso()
            self._persist_job(rec, lake=lake)
            return False

    @staticmethod
    def _pull_and_verify_artifacts(rec: _JobRecord, scheme_name: str, exported_scn: Path,
                                   task_id: str, cfg: TokSimConfig) -> dict[str, Any] | None:
        """若本机可访问 TokSim 任务运行目录，则及时取回 model.scn 与 t0_state.json 生成三方核对报告。"""
        if cfg.inference_execute_dir is None:
            return None
        task_exec = Path(cfg.inference_execute_dir) / task_id / "Toksim_Inference"
        plat_src = task_exec / "config" / "simulation" / "model.scn"
        t0_src = task_exec / "t0_state.json"
        if not plat_src.is_file():
            return None
        plat_dst = rec.layout.platform_scn(scheme_name)
        shutil.copy2(plat_src, plat_dst)
        t0_dst: Path | None = None
        if t0_src.is_file():
            t0_dst = rec.layout.engine_t0_file(scheme_name)
            shutil.copy2(t0_src, t0_dst)
        report = compare_scn_roundtrip(exported_scn, plat_dst, t0_dst)
        write_diff_markdown(report, rec.layout.diff_report(scheme_name), title=f"方案 {scheme_name} 三方核对报告")
        return report

    def _fail_job(self, rec: _JobRecord, message: str, *, lake: Any) -> None:
        """将作业置为失败并落盘失败原因，不影响实时监测服务运行。"""
        with self._lock:
            rec.status = "failed"
            rec.error = message
            rec.updated_at = self._now_iso()
            rec.finished_at = rec.updated_at
        self._persist_job(rec, lake=lake)

    def _mark_cancelled(self, rec: _JobRecord, *, lake: Any) -> None:
        """将作业置为已取消状态并更新持久化档案。"""
        with self._lock:
            rec.status = "cancelled"
            rec.updated_at = self._now_iso()
            rec.finished_at = rec.updated_at
            for st in rec.scheme_states.values():
                if st["status"] not in ("completed", "failed"):
                    st["status"] = "cancelled"
                    st["statusLabel"] = _STAGE_LABELS["cancelled"]
        self._persist_job(rec, lake=lake)

    def cancel_job(self, job_id: str, *, cleanup_remote: bool = True,
                   lake: Any = None, config: TokSimConfig | None = None) -> dict[str, Any]:
        """请求取消指定作业；对已创建的 TokSim 任务调用停止，并按需清理远端临时任务与想定。"""
        with self._lock:
            rec = self._jobs.get(job_id)
            if rec is None:
                raise KeyError(f"未找到联调作业：{job_id}")
            rec.cancel_event.set()
            rec.cleanup_on_cancel = cleanup_remote
            task_ids = [st["taskId"] for st in rec.scheme_states.values() if st.get("taskId")]
            scn_ids = [st["scnId"] for st in rec.scheme_states.values() if st.get("scnId")]

        cfg = config or self._config_loader()
        cleanup_notes: list[str] = []
        if task_ids or (cleanup_remote and scn_ids):
            client = self._client_factory(cfg)
            try:
                for tid in task_ids:
                    try:
                        client.end_task(tid)
                    except TokSimClientError as exc:
                        cleanup_notes.append(f"停止任务 {tid} 提示：{exc.detail}")
                    if cleanup_remote:
                        try:
                            client.delete_task(tid)
                        except TokSimClientError as exc:
                            cleanup_notes.append(f"清理任务 {tid} 提示：{exc.detail}")
                if cleanup_remote:
                    for sid in scn_ids:
                        try:
                            client.delete_scenario(sid)
                        except TokSimClientError as exc:
                            cleanup_notes.append(f"清理想定 {sid} 提示：{exc.detail}")
            finally:
                client.close()

        self._mark_cancelled(rec, lake=lake)
        payload = self._serialize_job(rec, monitor_frame=None)
        payload["cleanupNotes"] = cleanup_notes
        return payload

    def get_job(self, job_id: str, *, monitor_frame: dict[str, Any] | None = None) -> dict[str, Any]:
        """读取单个作业最新进度、各步耗时、对照结果及基于实时监测时钟的新鲜度/过期判定。"""
        with self._lock:
            rec = self._jobs.get(job_id)
            if rec is None:
                raise KeyError(f"未找到联调作业：{job_id}")
            return self._serialize_job(rec, monitor_frame=monitor_frame)

    def list_jobs(self, *, limit: int = 20, monitor_frame: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        """按最近提交倒序返回内存中的 TokSim 联调作业摘要列表。"""
        with self._lock:
            ids = self._order[: max(1, min(100, int(limit)))]
            return [self._serialize_job(self._jobs[jid], monitor_frame=monitor_frame) for jid in ids if jid in self._jobs]

    def _serialize_job(self, rec: _JobRecord, *, monitor_frame: dict[str, Any] | None) -> dict[str, Any]:
        """组装前端与接口所需的作业完整状态视图，附带各方案新鲜度与剩余倒计时。"""
        schemes_out: list[dict[str, Any]] = []
        primary_freshness: dict[str, Any] | None = None
        for ov in rec.schemes:
            st = dict(rec.scheme_states[ov.scheme_name])
            res = rec.results.get(ov.scheme_name)
            if res is not None:
                freshness = evaluate_result_freshness(res, rec.snapshot, monitor_frame)
                st["result"] = {
                    **{k: v for k, v in res.items() if k != "trail"},
                    "freshness": freshness,
                }
                if primary_freshness is None or ov.scheme_name == "baseline":
                    primary_freshness = freshness
            schemes_out.append(st)

        return {
            "jobId": rec.job_id,
            "snapshotId": rec.snapshot.identity.snapshot_id,
            "sessionId": rec.snapshot.identity.session_id,
            "sourceSec": rec.snapshot.identity.source_sec,
            "sourceClock": rec.snapshot.identity.source_clock,
            "focusTargetId": rec.snapshot.identity.focus_target_id,
            "focusFlightId": rec.snapshot.identity.focus_flight_id,
            "status": rec.status,
            "statusLabel": _STAGE_LABELS.get(rec.status, rec.status),
            "error": rec.error,
            "createdAt": rec.created_at,
            "updatedAt": rec.updated_at,
            "finishedAt": rec.finished_at,
            "folderPath": str(rec.layout.root),
            "jobFile": str(rec.layout.job_file),
            "schemes": schemes_out,
            "compare": rec.compare,
            "freshness": primary_freshness,
        }

    def _persist_job(self, rec: _JobRecord, *, lake: Any) -> None:
        """将作业元数据落盘至 `toksim_runs/<快照>/job.json` 并同步写入数据湖 Silver 表 `toksim_jobs`。"""
        with self._lock:
            payload = self._serialize_job(rec, monitor_frame=None)
            first_scheme = rec.schemes[0].scheme_name
            first_st = rec.scheme_states.get(first_scheme, {})
            scn_id = first_st.get("scnId")
            task_id = first_st.get("taskId")
            replay_url = first_st.get("replayUrl")
            timings = first_st.get("timings") or {}
            status = rec.status
            err = rec.error

        try:
            rec.layout.job_file.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError:
            pass

        if lake is not None:
            try:
                lake.upsert_toksim_job(
                    job_id=rec.job_id,
                    snapshot_id=rec.snapshot.identity.snapshot_id,
                    scheme_name=",".join(ov.scheme_name for ov in rec.schemes),
                    status=status,
                    scn_id=scn_id,
                    task_id=task_id,
                    replay_url=replay_url,
                    folder_path=str(rec.layout.root),
                    timings=timings,
                    error_msg=err,
                    result_summary=rec.compare,
                )
            except Exception:  # noqa: BLE001
                pass
