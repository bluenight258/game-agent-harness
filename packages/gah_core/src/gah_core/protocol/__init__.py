"""跨引擎共享精修协议规范 v1 加载入口。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

_PROTOCOL_JSON_PATH: Path = Path(__file__).resolve().parent / "refine_protocol_v1.json"

__all__ = ["load_refine_protocol"]


def load_refine_protocol() -> dict[str, Any]:
    """从包内 `refine_protocol_v1.json` 读取并返回全新的共享精修协议字典。"""
    return json.loads(_PROTOCOL_JSON_PATH.read_text(encoding="utf-8"))
