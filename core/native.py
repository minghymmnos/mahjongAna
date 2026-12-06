"""加载随工具附带的 libriichi 原生推理引擎。"""

from __future__ import annotations

import sys
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VENDOR_DIR = ROOT / "vendor"


@lru_cache(maxsize=2)
def load_engine_lib(three_player: bool = False):
    """返回 libriichi 模块（四人）或 libriichi3p 模块（三人，若存在）。"""
    vendor = str(VENDOR_DIR)
    if vendor not in sys.path:
        sys.path.insert(0, vendor)
    name = "libriichi3p" if three_player else "libriichi"
    if name in sys.modules:
        return sys.modules[name]
    return __import__(name)
