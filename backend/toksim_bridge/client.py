"""TokSim 平台 HTTP 客户端：封装 9288 想定服务与 8890 任务平台的鉴权、上传、克隆、启停与回放拉取。

设计要点：
1. 服务账号登录并缓存 token；遇到 HTTP 401 或业务 code=401 时自动重新登录并重试一次，
   避免长时间运行后因令牌过期导致推演作业中断。
2. 所有网络请求均带明确超时与中文阶段错误（TokSimClientError），不吞异常、不阻塞实时监测锁。
3. 克隆模板任务模式：读取用户在 TokSim 网页端保存好的模板任务，保留红蓝智能体与评估模型绑定，
   仅替换新上传的想定 ID、任务名称与单局最大步数，避免硬编码长配置结构。
"""

from __future__ import annotations

import copy
import math
from pathlib import Path
from threading import Lock
from typing import Any

import httpx

from .config_loader import TokSimConfig

# 业务成功响应码（9288 与 8890 分别可能返回 0 或 200）
_OK_CODES = {0, 200}


class TokSimClientError(RuntimeError):
    """封装调用 TokSim 9288/8890 接口失败时的阶段标识、HTTP 状态码与可读中文说明。"""

    def __init__(self, stage: str, detail: str, *, status_code: int | None = None) -> None:
        """记录失败所属联调阶段与具体原因，方便前端和日志定位卡点。"""
        self.stage = stage
        self.detail = detail
        self.status_code = status_code
        super().__init__(f"[{stage}] {detail}")


class TokSimClient:
    """线程安全的 TokSim 9288/8890 HTTP 客户端，支持自动鉴权刷新与可注入测试传输层。"""

    def __init__(self, config: TokSimConfig, *, transport: httpx.BaseTransport | None = None) -> None:
        """按联调配置初始化底层 httpx 客户端，可选注入 MockTransport 用于离线单测。"""
        self.config = config
        self._token: str | None = None
        self._token_lock = Lock()
        self._http = httpx.Client(timeout=config.request_timeout_sec, transport=transport)

    def close(self) -> None:
        """关闭底层 HTTP 连接池，释放套接字资源。"""
        self._http.close()

    def __enter__(self) -> TokSimClient:
        """支持 with 上下文自动管理客户端连接。"""
        return self

    def __exit__(self, *_exc) -> None:
        """退出 with 上下文时自动关闭连接池。"""
        self.close()

    def _auth_headers(self, token: str) -> dict[str, str]:
        """构造 9288 与 8890 共同认可的鉴权请求头（同时携带 access_token 与 Authorization）。"""
        return {"access_token": token, "Authorization": token}

    def login(self, *, force: bool = False) -> str:
        """登录 TokSim 9288 认证中心并缓存 access_token；force=True 时强制刷新令牌。"""
        with self._token_lock:
            if self._token and not force:
                return self._token
            url = f"{self.config.scenario_service_base_url}/casia/userauth/user/login"
            try:
                resp = self._http.post(
                    url,
                    json={
                        "username": self.config.username,
                        "password": self.config.password,
                        "code": "",
                    },
                )
            except httpx.HTTPError as exc:
                raise TokSimClientError("login", f"无法连接 TokSim 登录服务 ({url})：{exc}") from exc

            if resp.status_code >= 400:
                raise TokSimClientError("login", f"登录接口返回 HTTP {resp.status_code}：{resp.text[:200]}", status_code=resp.status_code)
            payload = self._safe_json(resp, "login")
            if payload.get("code") not in _OK_CODES:
                raise TokSimClientError("login", f"TokSim 登录失败：{payload.get('msg') or payload}")
            data = payload.get("data")
            token = (
                data.get("access_token") or data.get("token")
                if isinstance(data, dict)
                else (str(data) if data else "")
            )
            if not token:
                raise TokSimClientError("login", f"登录成功但响应未包含 access_token：{payload}")
            self._token = str(token)
            return self._token

    @staticmethod
    def _safe_json(resp: httpx.Response, stage: str) -> dict[str, Any]:
        """解析接口 JSON 响应并在非 JSON 报文时给出清晰错误提示。"""
        try:
            body = resp.json()
        except ValueError as exc:
            raise TokSimClientError(
                stage,
                f"接口未返回合法 JSON（HTTP {resp.status_code}）：{resp.text[:200]}",
                status_code=resp.status_code,
            ) from exc
        if not isinstance(body, dict):
            raise TokSimClientError(stage, f"接口响应结构异常：{type(body).__name__}", status_code=resp.status_code)
        return body

    def _request_json(self, stage: str, method: str, url: str, *,
                      json_body: Any = None, params: dict[str, Any] | None = None,
                      data: dict[str, Any] | None = None,
                      files: dict[str, Any] | None = None) -> dict[str, Any]:
        """统一执行带鉴权的 HTTP 请求：遇到 HTTP 401 或业务 code=401 自动重新登录重试一次。"""
        for attempt in range(2):
            token = self.login(force=(attempt == 1))
            headers = self._auth_headers(token)
            try:
                resp = self._http.request(
                    method,
                    url,
                    headers=headers,
                    json=json_body,
                    params=params,
                    data=data,
                    files=files,
                )
            except httpx.HTTPError as exc:
                raise TokSimClientError(stage, f"请求 TokSim 失败 ({method} {url})：{exc}") from exc

            # 若遇 401 未授权，首次尝试自动刷新 token 重试；二次仍失败则报错
            if resp.status_code == 401:
                if attempt == 0:
                    continue
                raise TokSimClientError(stage, "TokSim 鉴权失败（401），请检查账号密码或服务状态", status_code=401)
            if resp.status_code >= 400:
                raise TokSimClientError(
                    stage,
                    f"TokSim 接口返回 HTTP {resp.status_code}：{resp.text[:240]}",
                    status_code=resp.status_code,
                )

            payload = self._safe_json(resp, stage)
            code = payload.get("code")
            if code == 401 and attempt == 0:
                continue
            if code is not None and code not in _OK_CODES:
                raise TokSimClientError(stage, f"TokSim 业务失败（code={code}）：{payload.get('msg') or payload}")
            return payload
        raise TokSimClientError(stage, "鉴权重试后仍未成功")

    # ------------------------------------------------------------------ 9288 想定服务接口

    def upload_scn(self, scn_path: Path | str, scn_name: str, *, description: str = "") -> str:
        """上传 GB2312 `.scn` 文件到 9288 想定库，解析入库后返回新生成的 `scn_id`。"""
        path = Path(scn_path)
        if not path.is_file():
            raise TokSimClientError("upload_scn", f"待上传想定文件不存在：{path}")
        if not self.config.project_id:
            raise TokSimClientError("upload_scn", "未配置 TokSim project_id，请在 toksim.local.json 中填写")

        url = f"{self.config.scenario_service_base_url}/casia/scenario/manage/saveUploadScenario"
        raw_bytes = path.read_bytes()
        # 使用字节元组上传，支持 401 自动重试时重复发送文件内容
        payload = self._request_json(
            "upload_scn",
            "POST",
            url,
            data={
                "scnName": scn_name,
                "description": description or f"Demo 自动联调上传（{scn_name}）",
                "type": "false",
                "pId": self.config.project_id,
                "imagePath": "",
            },
            files={"files": (path.name, raw_bytes, "application/xml")},
        )
        data = payload.get("data")
        scn_id = data.get("id") if isinstance(data, dict) else (str(data) if data else "")
        if not scn_id:
            raise TokSimClientError("upload_scn", f"上传想定成功但未返回想定 ID：{payload}")
        return str(scn_id)

    def get_scenario(self, scn_id: str) -> dict[str, Any]:
        """按想定 ID 查询 9288 想定基本信息。"""
        url = f"{self.config.scenario_service_base_url}/casia/scenario/manage/getScenario/{scn_id}"
        payload = self._request_json("get_scenario", "GET", url)
        return payload.get("data") or {}

    def delete_scenario(self, scn_id: str) -> bool:
        """清理 Demo 自动联调上传的临时想定，防止 TokSim 想定列表堆积。"""
        url = f"{self.config.scenario_service_base_url}/casia/scenario/manage/deleteMulScenario"
        self._request_json("delete_scenario", "DELETE", url, json_body={"ids": [scn_id]})
        return True

    # ------------------------------------------------------------------ 8890 任务平台接口

    def get_task(self, task_id: str) -> dict[str, Any]:
        """按任务 ID 读取完整任务配置（包含 sim_config / agent_config / eval_config / inference_config）。"""
        url = f"{self.config.task_platform_base_url}/toksim/reinforcement/task/get/{task_id}"
        payload = self._request_json("get_task", "GET", url)
        data = payload.get("data")
        if not isinstance(data, dict) or not data.get("task_id"):
            raise TokSimClientError("get_task", f"未找到指定的 TokSim 任务（task_id={task_id}），请核对模板任务 ID")
        return data

    def get_task_basic(self, task_id: str) -> dict[str, Any]:
        """快路径查询任务运行状态（0=已创建, 1=运行中, 2=已结束, 3=运行错误, 4=已暂停）。"""
        url = f"{self.config.task_platform_base_url}/toksim/reinforcement/task/basic/{task_id}"
        payload = self._request_json("get_task_basic", "GET", url)
        data = payload.get("data")
        if not isinstance(data, dict):
            raise TokSimClientError("get_task_basic", f"查询任务状态失败，未返回任务信息（task_id={task_id}）")
        return data

    @staticmethod
    def _normalize_speed_up_ratio(speed_up_ratio: float | int) -> int | float:
        """校验并规范化 TokSim 推演倍速：0 表示不限速快算，正数表示指定倍速，拒绝负数与非有限值。"""
        if isinstance(speed_up_ratio, bool) or not isinstance(speed_up_ratio, (int, float)):
            raise TokSimClientError("clone_task", f"推演倍速必须为非负数值，收到：{speed_up_ratio!r}")
        val = float(speed_up_ratio)
        if not math.isfinite(val) or val < 0.0:
            raise TokSimClientError("clone_task", f"推演倍速不能为负数或无效数值，收到：{speed_up_ratio!r}")
        if val == 0.0:
            return 0
        return int(val) if val.is_integer() else val

    def clone_task_from_template(self, scn_id: str, scn_name: str, task_name: str, *,
                                 duration_sec: int = 120,
                                 speed_up_ratio: float | None = None,
                                 description: str = "") -> str:
        """读取模板任务配置，保留智能体与评估模型绑定，仅替换想定、任务名、最大步数与可选倍速。

        当显式传入 `speed_up_ratio` 时：
        - `0` 写入 `sim_config.speed_up_ratio = 0`，供引擎以不限速快算模式运行；
        - 正数（如 `1`）写入对应倍速，供持续推演按实时或指定倍速推进；
        - 传 `None`（默认）时保留模板任务原有倍速不变，确保向后兼容。
        """
        tpl_id = self.config.template_task_id
        if not tpl_id:
            raise TokSimClientError("clone_task", "未配置 template_task_id，请先在 toksim.local.json 中填写模板任务 ID")

        tpl = self.get_task(tpl_id)
        sim_cfg = copy.deepcopy(tpl.get("sim_config") or {})
        sim_cfg.pop("engine_name", None)
        sim_cfg["scenarios"] = [
            {
                "id": scn_id,
                "name": scn_name,
                "description": description or f"Demo 自动联调快照想定 {scn_name}",
            }
        ]
        sim_cfg["max_step"] = int(duration_sec)
        if speed_up_ratio is not None:
            sim_cfg["speed_up_ratio"] = self._normalize_speed_up_ratio(speed_up_ratio)

        body: dict[str, Any] = {
            "project_id": self.config.project_id or tpl.get("project_id") or "",
            "task_name": task_name,
            "task_describe": description or f"由 Demo 自动克隆模板任务创建（想定：{scn_name}）",
            "task_mode": tpl.get("task_mode") or "Inference",
            "task_tag": tpl.get("task_tag") or "",
            "agent_config": copy.deepcopy(tpl.get("agent_config") or {"red": [], "blue": []}),
            "sim_config": sim_cfg,
            "inference_config": copy.deepcopy(tpl.get("inference_config") or {}),
            "data_collections": copy.deepcopy(tpl.get("data_collections") or {}),
            "eval_config": copy.deepcopy(tpl.get("eval_config") or {}),
        }
        if tpl.get("situation_config") is not None:
            body["situation_config"] = copy.deepcopy(tpl["situation_config"])
        if tpl.get("entity_behavior_config") is not None:
            body["entity_behavior_config"] = copy.deepcopy(tpl["entity_behavior_config"])

        url = f"{self.config.task_platform_base_url}/toksim/reinforcement/task/create"
        payload = self._request_json("create_task", "POST", url, json_body=body)
        data = payload.get("data")
        task_id = data.get("task_id") if isinstance(data, dict) else (str(data) if data else "")
        if not task_id:
            raise TokSimClientError("create_task", f"创建推演任务成功但未返回 task_id：{payload}")
        return str(task_id)

    def start_task(self, task_id: str) -> bool:
        """启动指定的 TokSim 推演任务。"""
        url = f"{self.config.task_platform_base_url}/toksim/reinforcement/task/start/{task_id}"
        self._request_json("start_task", "POST", url)
        return True

    def end_task(self, task_id: str) -> bool:
        """主动终止正在运行的 TokSim 推演任务。"""
        url = f"{self.config.task_platform_base_url}/toksim/reinforcement/task/end/{task_id}"
        self._request_json("end_task", "POST", url)
        return True

    def delete_task(self, task_id: str) -> bool:
        """删除临时创建的 TokSim 推演任务，保持项目任务列表整洁。"""
        url = f"{self.config.task_platform_base_url}/toksim/reinforcement/task/delete"
        self._request_json("delete_task", "POST", url, json_body={"task_ids": [task_id]})
        return True

    def get_round_statics(self, task_id: str) -> dict[str, Any]:
        """查询任务的各局完成/运行/错误数量统计。"""
        url = f"{self.config.task_platform_base_url}/toksim/task/process_eval/round_statics"
        payload = self._request_json("round_statics", "POST", url, json_body={"task_id": task_id})
        return payload.get("data") or {}

    def get_round_detail(self, task_id: str, round_number: int = 1) -> dict[str, Any]:
        """查询单局完整过程与评估结果（包含 task_process_data_eval）。"""
        url = f"{self.config.task_platform_base_url}/toksim/task/process_eval/round/detail"
        payload = self._request_json(
            "round_detail",
            "POST",
            url,
            json_body={"task_id": task_id, "round_number": int(round_number)},
        )
        return payload.get("data") or {}

    def fetch_all_situations(self, task_id: str, round_number: int = 1, *,
                             session_id: str | None = None,
                             page_size: int = 40,
                             max_pages: int = 40) -> list[dict[str, Any]]:
        """按游标分页拉取整局全部态势帧（all.obj_list），按 simul_time 去重并升序返回。"""
        url = f"{self.config.task_platform_base_url}/toksim/task/situation/search"
        cursor: float | str = 0
        frames_by_time: dict[float, dict[str, Any]] = {}

        for _ in range(max_pages):
            req_body: dict[str, Any] = {
                "task_id": task_id,
                "round_number": int(round_number),
                "start_time": cursor,
                "limit": int(page_size),
            }
            if session_id:
                req_body["session_id"] = session_id
            payload = self._request_json("situation_search", "POST", url, json_body=req_body)
            data = payload.get("data") or {}
            batch = data.get("all") or []
            if not batch:
                break
            for frame in batch:
                t_val = float(frame.get("simul_time", 0.0))
                frames_by_time[t_val] = frame
            meta = data.get("meta") or {}
            if not meta.get("has_more"):
                break
            next_cursor = meta.get("next_cursor")
            if next_cursor is None or str(next_cursor) == str(cursor):
                break
            try:
                cursor = float(next_cursor) + 1e-6
            except (TypeError, ValueError):
                cursor = next_cursor

        return [frames_by_time[t] for t in sorted(frames_by_time)]

    def build_replay_url(self, task_id: str) -> str:
        """拼装 TokSim 网页端推演详情/回放页面地址，供 Demo 前端一键跳转查看三维回放。"""
        base = self.config.frontend_base_url.rstrip("/")
        pid = self.config.project_id
        if pid:
            return f"{base}/my-project/{pid}/deduct/view?id={task_id}"
        return f"{base}/dashboard"
