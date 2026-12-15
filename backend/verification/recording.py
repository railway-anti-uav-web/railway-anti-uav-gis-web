"""保存一次批量演练的完整输入和输出，在独立世界中复跑，或按秒读取历史副本。"""

from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path

from backend.api.engine_routes import Scenario, run

from .compare import first_difference

FORMAT = "railway-replay-v1"


def _digest(data: dict) -> str:
    """用稳定的 JSON 字段顺序计算输入摘要，数组顺序保留同秒事件的先后关系。"""
    payload = json.dumps(data, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    return sha256(payload.encode("utf-8")).hexdigest()


def capture(data: dict) -> dict:
    """使用与批量接口相同的校验和计算入口。仅记录调用者提供的场景，不读取网页配置。"""
    spec = Scenario.model_validate(deepcopy(data))
    # 保留计划中未填写字段与显式 null 的区别，复跑时不能擅自补成另一种输入。
    inputs = spec.model_dump(mode="json", exclude_unset=True)
    return {"format": FORMAT, "input": inputs, "inputSha256": _digest(inputs), "result": run(spec)}


def _check(record: dict) -> dict:
    """拒绝错误版本或被改动的场景，避免把两个不同输入的输出差异当成模型差异。"""
    if not isinstance(record, dict) or record.get("format") != FORMAT:
        raise ValueError("无法识别演练记录版本")
    inputs, result = record.get("input"), record.get("result")
    if not isinstance(inputs, dict) or _digest(inputs) != record.get("inputSha256"):
        raise ValueError("初值或输入事件已变化，请重新记录该想定")
    if not isinstance(result, dict) or not isinstance(result.get("events"), list):
        raise ValueError("缺少演练结果或事件序列")
    return result


def verify(record: dict) -> dict | None:
    """重建独立演练，按原事件顺序计算。只回放输入，不将运行产生的日志再次作为输入。"""
    expected = _check(record)
    actual = run(Scenario.model_validate(deepcopy(record["input"])))
    return first_difference(expected, actual)


def snapshot_at(record: dict, second: int) -> dict:
    """只读指定秒的状态、该秒预测和上一整秒以来的事件。未申请的预测不插值或补算。"""
    result = _check(record)
    if type(second) is not int or second < 0:
        raise ValueError("查询时刻必须是非负整秒")
    frame = next((f for f in result["frames"] if f["worldSec"] == second), None)
    if frame is None:
        raise ValueError(f"没有第 {second} 秒记录")
    events = [e for e in result["events"] if second - 1 < e["at"] <= second]
    forecast = next((f for f in result.get("forecasts", []) if f["sourceSec"] == second), None)
    return deepcopy({"frame": frame, "events": events, "forecast": forecast})


def save(record: dict, path: Path) -> None:
    """用独占创建保护已有对照文件。生成前先检查可序列化性，防止写入无效浮点数。"""
    _check(record)
    content = json.dumps(record, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8") as handle:
        handle.write(content)


def load(path: Path) -> dict:
    """读取 UTF-8 本地记录并确认格式、输入摘要。不会执行文件中的任何脚本。"""
    record = json.loads(path.read_text(encoding="utf-8-sig"))
    _check(record)
    return record
