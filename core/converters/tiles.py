"""牌编码转换：雀魂(MS) / MJAI / 天凤 tenhou.net/6。

雀魂: 1m-9m 1p-9p 1s-9s 1z-7z，赤五为 0m / 0p / 0s
MJAI: 1m-9m 1p-9p 1s-9s E S W N P F C，赤五为 5mr / 5pr / 5sr
天凤: 11-19 21-29 31-39 41-47，赤五 51 / 52 / 53，摸切 60
"""

from __future__ import annotations

# 雀魂 -> MJAI
MS_TO_MJAI = {
    "0m": "5mr", "0p": "5pr", "0s": "5sr",
    "1z": "E", "2z": "S", "3z": "W", "4z": "N",
    "5z": "P", "6z": "F", "7z": "C",
}
MJAI_TO_MS = {v: k for k, v in MS_TO_MJAI.items()}

# MJAI -> 天凤数字
_MJAI_TO_TENHOU = {
    **{f"{n}m": 10 + n for n in range(1, 10)},
    **{f"{n}p": 20 + n for n in range(1, 10)},
    **{f"{n}s": 30 + n for n in range(1, 10)},
    "E": 41, "S": 42, "W": 43, "N": 44, "P": 45, "F": 46, "C": 47,
    "5mr": 51, "5pr": 52, "5sr": 53,
}
# 赤五在排序/比较时按普通 5 处理
_RED_TO_BASE = {"5mr": "5m", "5pr": "5p", "5sr": "5s", 51: 15, 52: 25, 53: 35}


def ms_to_mjai(tile: str) -> str:
    """雀魂牌码 -> MJAI 牌码；无法识别时原样返回。"""
    tile = str(tile or "").strip()
    return MS_TO_MJAI.get(tile, tile)


def mjai_to_ms(tile: str) -> str:
    return MJAI_TO_MS.get(str(tile or ""), str(tile or ""))


def ms_to_tenhou(tile: str) -> int:
    """雀魂牌码 -> 天凤 JSON 两位数编码。"""
    return mjai_to_tenhou(ms_to_mjai(tile))


def mjai_to_tenhou(tile: str) -> int:
    """MJAI 牌码 -> 天凤 JSON 两位数编码；未知牌返回 0。"""
    return _MJAI_TO_TENHOU.get(str(tile or ""), 0)


def base_mjai(tile: str) -> str:
    """去掉赤宝牌标记，便于比较同种牌（5mr -> 5m）。"""
    return _RED_TO_BASE.get(str(tile or ""), str(tile or ""))


def tenhou_sort_key(num: int) -> int:
    """把赤五 51/52/53 排到对应 15/25/35 位置。"""
    return _RED_TO_BASE.get(num, num)


def is_valid_ms(tile: str) -> bool:
    t = str(tile or "")
    if t in MS_TO_MJAI:
        return True
    if len(t) == 2 and t[1] in "mpsz" and t[0] in "0123456789":
        if t[1] == "z":
            return t[0] in "1234567"
        return t[0] in "123456789"
    return False
