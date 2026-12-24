"""加载 Demo 连接本地 TokSim 平台的配置（优先读不入库的 toksim.local.json，缺失时回退示例模板）。"""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CONFIG_DIR = ROOT / "backend" / "config"
LOCAL_CONFIG_PATH = CONFIG_DIR / "toksim.local.json"
EXAMPLE_CONFIG_PATH = CONFIG_DIR / "toksim.example.json"
DEFAULT_OUTPUT_ROOT = Path(r"D:\铁路反无\toksim_runs")


@dataclass(frozen=True)
class TokSimConfig:
    """保存 TokSim 想定服务、任务平台、前端回放地址、登录凭证、模板任务与运行目录的配置对象。"""

    scenario_service_base_url: str = "http://127.0.0.1:3231/model-api"
    task_platform_base_url: str = "http://127.0.0.1:3231/train-api"
    frontend_base_url: str = "http://127.0.0.1:3231"
    username: str = "admin"
    password: str = "admin"
    project_id: str = ""
    engine_id: str = "uav_railway"
    template_task_id: str = ""
    template_task_name: str = "Demo联调_模板任务（勿启动）"
    output_root: Path = DEFAULT_OUTPUT_ROOT
    inference_execute_dir: Path | None = None
    request_timeout_sec: float = 30.0


def load_toksim_config(path: Path | str | None = None) -> TokSimConfig:
    """按“显式路径 > 环境变量 > toksim.local.json > toksim.example.json”顺序读取联调配置。"""
    env_path = os.environ.get("TOKSIM_CONFIG_PATH")
    if path is not None:
        selected = Path(path)
    elif env_path:
        selected = Path(env_path)
    elif LOCAL_CONFIG_PATH.is_file():
        selected = LOCAL_CONFIG_PATH
    elif EXAMPLE_CONFIG_PATH.is_file():
        selected = EXAMPLE_CONFIG_PATH
    else:
        selected = None

    raw: dict = {}
    if selected is not None and selected.is_file():
        raw = json.loads(selected.read_text(encoding="utf-8"))

    # 允许通过环境变量覆盖产物根目录与执行目录，方便自动化测试隔离写入临时文件夹
    output_root_str = os.environ.get("TOKSIM_OUTPUT_ROOT") or str(raw.get("output_root") or DEFAULT_OUTPUT_ROOT)
    exec_dir_raw = os.environ.get("TOKSIM_INFERENCE_EXECUTE_DIR") or str(raw.get("inference_execute_dir") or "").strip()
    return TokSimConfig(
        scenario_service_base_url=str(raw.get("scenario_service_base_url") or "http://127.0.0.1:3231/model-api").rstrip("/"),
        task_platform_base_url=str(raw.get("task_platform_base_url") or "http://127.0.0.1:3231/train-api").rstrip("/"),
        frontend_base_url=str(raw.get("frontend_base_url") or "http://127.0.0.1:3231").rstrip("/"),
        username=str(raw.get("username") or "admin"),
        password=str(raw.get("password") or "admin"),
        project_id=str(raw.get("project_id") or ""),
        engine_id=str(raw.get("engine_id") or "uav_railway"),
        template_task_id=str(raw.get("template_task_id") or ""),
        template_task_name=str(raw.get("template_task_name") or "Demo联调_模板任务（勿启动）"),
        output_root=Path(output_root_str),
        inference_execute_dir=Path(exec_dir_raw) if exec_dir_raw else None,
        request_timeout_sec=float(raw.get("request_timeout_sec") or 30.0),
    )
