"""TokSim 联调桥接包导出入口：只声明公开符号，不在此处编写业务逻辑。"""

from .client import TokSimClient, TokSimClientError
from .config_loader import TokSimConfig, load_toksim_config
from .manifest import build_manifest, write_manifest
from .orchestrator import TokSimJobOrchestrator
from .output_paths import SnapshotRunLayout, build_snapshot_folder_name, create_snapshot_layout
from .result_mapper import (
    build_scheme_comparison,
    evaluate_result_freshness,
    map_toksim_result,
    write_compare_json,
    write_result_json,
)
from .scn_diff import compare_scn_roundtrip, parse_scn_file, write_diff_markdown
from .scn_writer import SchemeOverride, render_snapshot_scn, write_snapshot_scn
from .snapshot_model import (
    DroneSnapshot,
    ProjectionSpec,
    RailwaySectionSnapshot,
    SceneSnapshot,
    SnapshotIdentity,
    StationSnapshot,
    TrainSnapshot,
)

__all__ = [
    "DroneSnapshot",
    "ProjectionSpec",
    "RailwaySectionSnapshot",
    "SceneSnapshot",
    "SchemeOverride",
    "SnapshotIdentity",
    "SnapshotRunLayout",
    "StationSnapshot",
    "TokSimClient",
    "TokSimClientError",
    "TokSimConfig",
    "TokSimJobOrchestrator",
    "TrainSnapshot",
    "build_manifest",
    "build_scheme_comparison",
    "build_snapshot_folder_name",
    "compare_scn_roundtrip",
    "create_snapshot_layout",
    "evaluate_result_freshness",
    "load_toksim_config",
    "map_toksim_result",
    "parse_scn_file",
    "render_snapshot_scn",
    "write_compare_json",
    "write_diff_markdown",
    "write_manifest",
    "write_result_json",
    "write_snapshot_scn",
]
