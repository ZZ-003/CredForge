"""
应用工具函数
包含状态管理、结果格式化等通用功能
"""
import json
import logging
from pathlib import Path
from typing import Optional

from pydantic import BaseModel

from src.config.settings import settings
from src.graph.state import GraphState

logger = logging.getLogger("AppUtils")


def save_state_snapshot(
    state: GraphState, node_name: str, step_index: int, artifact_dir: Optional[Path] = None
) -> None:
    """
    保存当前状态快照供调试
    
    Args:
        state: 当前状态
        node_name: 节点名称
        step_index: 步骤索引
    """
    snap_dir = (artifact_dir if artifact_dir is not None else settings.LOG_PATH / settings.run_id) / "snapshots"
    snap_dir.mkdir(parents=True, exist_ok=True)
    snap_file = snap_dir / f"snapshot_{step_index}_{node_name}.json"
    try:
        snap_file.write_text(json.dumps(state, indent=2, default=str), encoding="utf-8")
    except Exception as e:
        logger.exception(f"Failed to write snapshot: {e}")
