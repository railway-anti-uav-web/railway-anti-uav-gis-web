"""统一管理仓库外联调产物目录（toksim_runs/<快照目录>/），保证代码仓库与推演文件彻底分离。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
import re


def _safe_token(text: str, fallback: str = "item") -> str:
    """将文件名片段清洗为 Windows 安全的纯字符标记，避免冒号或斜杠导致建目录失败。"""
    cleaned = re.sub(r"[^0-9A-Za-z_\-\u4e00-\u9fff]+", "_", (text or "").strip())
    cleaned = cleaned.strip("_")
    return cleaned or fallback


@dataclass(frozen=True)
class SnapshotRunLayout:
    """单次快照联调在仓库外对应的 5 层标准目录布局与常用文件路径访问器。"""

    root: Path
    exported_dir: Path
    platform_dir: Path
    engine_t0_dir: Path
    diff_dir: Path
    result_dir: Path
    job_file: Path

    def ensure_dirs(self) -> "SnapshotRunLayout":
        """一次性建好 01_exported 至 05_result 全部五层子目录。"""
        for folder in (
            self.root,
            self.exported_dir,
            self.platform_dir,
            self.engine_t0_dir,
            self.diff_dir,
            self.result_dir,
        ):
            folder.mkdir(parents=True, exist_ok=True)
        return self

    def exported_scn(self, scheme: str = "baseline") -> Path:
        """返回指定方案导出的原始 .scn 文件路径（位于 01_exported/）。"""
        return self.exported_dir / f"{_safe_token(scheme, 'baseline')}.scn"

    def manifest_file(self) -> Path:
        """返回快照第 0 秒标准期望清单路径（位于 01_exported/manifest.json）。"""
        return self.exported_dir / "manifest.json"

    def platform_scn(self, scheme: str = "baseline") -> Path:
        """返回从 TokSim 任务运行目录取回的平台再导出 model.scn 路径（位于 02_platform/）。"""
        return self.platform_dir / f"{_safe_token(scheme, 'baseline')}_model.scn"

    def engine_t0_file(self, scheme: str = "baseline") -> Path:
        """返回从 TokSim 任务运行目录取回的引擎第 0 秒实际状态文件路径（位于 03_engine_t0/）。"""
        return self.engine_t0_dir / f"{_safe_token(scheme, 'baseline')}_t0.json"

    def diff_report(self, scheme: str = "baseline") -> Path:
        """返回三方字段核对 Markdown 报告路径（位于 04_diff/）。"""
        return self.diff_dir / f"{_safe_token(scheme, 'baseline')}_diff.md"

    def scheme_result(self, scheme: str = "baseline") -> Path:
        """返回单个方案回传结果 JSON 路径（位于 05_result/）。"""
        return self.result_dir / f"{_safe_token(scheme, 'baseline')}_result.json"

    def compare_file(self) -> Path:
        """返回多方案综合对比结果 JSON 路径（位于 05_result/compare.json）。"""
        return self.result_dir / "compare.json"


def build_snapshot_folder_name(source_clock: str, focus_label: str, *,
                               date_str: str | None = None, suffix: str = "") -> str:
    """按 `YYYYMMDD-HHMMSS_<关注目标>[_<短后缀>]` 生成人类可读的快照产物目录名。"""
    day = date_str or datetime.now().astimezone().strftime("%Y%m%d")
    clock_digits = re.sub(r"[^0-9]", "", source_clock or "") or "000000"
    focus_part = _safe_token(focus_label, "scene")
    base = f"{day}-{clock_digits}_{focus_part}"
    if suffix:
        return f"{base}_{_safe_token(suffix, 'id')}"
    return base


def create_snapshot_layout(output_root: Path | str, folder_name: str) -> SnapshotRunLayout:
    """在指定产物根目录下构建并初始化一次快照的 5 层目录结构。"""
    root = Path(output_root) / _safe_token(folder_name, "snapshot")
    layout = SnapshotRunLayout(
        root=root,
        exported_dir=root / "01_exported",
        platform_dir=root / "02_platform",
        engine_t0_dir=root / "03_engine_t0",
        diff_dir=root / "04_diff",
        result_dir=root / "05_result",
        job_file=root / "job.json",
    )
    return layout.ensure_dirs()
