"""模型管理与牌谱分析（Mortal / libriichi）。"""

from __future__ import annotations

import json
import math
import threading
from pathlib import Path
from typing import Any

import torch

from .native import ROOT, load_engine_lib
from .mortal_model import load_model as _load_checkpoint

MODELS_DIR = ROOT / "models"

ACTION_NAMES = {
    "dahai": "打牌", "chi": "吃", "pon": "碰", "daiminkan": "明杠",
    "ankan": "暗杠", "kakan": "加杠", "reach": "立直",
    "hora": "和牌", "ryukyoku": "流局", "none": "跳过", "nukidora": "拔北",
}

MASKS_4P = [
    *[f"{n}m" for n in range(1, 10)],
    *[f"{n}p" for n in range(1, 10)],
    *[f"{n}s" for n in range(1, 10)],
    "E", "S", "W", "N", "P", "F", "C",
    "5mr", "5pr", "5sr",
    "reach", "chi_low", "chi_mid", "chi_high", "pon",
    "kan_select", "hora", "ryukyoku", "none",
]


def tile_label(code: str) -> str:
    mapping = {
        "E": "东", "S": "南", "W": "西", "N": "北",
        "P": "白", "F": "发", "C": "中",
        "5mr": "5万(赤)", "5pr": "5筒(赤)", "5sr": "5索(赤)",
        "reach": "立直", "chi_low": "吃(下)", "chi_mid": "吃(中)",
        "chi_high": "吃(上)", "pon": "碰", "kan_select": "杠",
        "hora": "和牌", "ryukyoku": "流局", "none": "跳过",
        "nukidora": "拔北", "?": "?",
    }
    if code in mapping:
        return mapping[code]
    return code


def _softmax(values: list[float]) -> list[float]:
    if not values:
        return []
    peak = max(values)
    exps = [math.exp(float(v) - peak) for v in values]
    total = sum(exps) or 1.0
    return [v / total for v in exps]


def ranked_options(meta: dict, limit: int = 5) -> list[dict]:
    mask_bits = int(meta.get("mask_bits", 0) or 0)
    qs = [float(x) for x in (meta.get("q_values") or [])]
    probs = _softmax(qs)
    out: list[dict] = []
    idx = 0
    for i in range(min(46, len(MASKS_4P))):
        if mask_bits & (1 << i):
            if idx < len(qs):
                code = MASKS_4P[i]
                out.append({
                    "code": code,
                    "label": tile_label(code),
                    "prob": probs[idx],
                    "q": qs[idx],
                })
            idx += 1
    out.sort(key=lambda x: x["prob"], reverse=True)
    return out[:limit]


# ---------------------------------------------------------------------------
# 模型目录
# ---------------------------------------------------------------------------

class ModelInfo:
    def __init__(self, path: Path):
        self.path = path
        self.name = path.stem
        self.size = path.stat().st_size
        state = torch.load(path, map_location="cpu", weights_only=False)
        cfg = state.get("config") or {}
        control = cfg.get("control") or {}
        resnet = cfg.get("resnet") or {}
        self.version = int(control.get("version", 0))
        self.channels = int(resnet.get("conv_channels", 0))
        self.blocks = int(resnet.get("num_blocks", 0))
        self.players = 3 if self.channels and path.name.lower() in (
            "mortal3.pth", "release3p.pth") else 4
        # 3P 模型的观测通道是 775，4P 是 1012；用权重形状兜底判断
        try:
            weight = state["mortal"]["encoder.net.0.weight"]
            if shape_channels(weight.shape[1]) == 3:
                self.players = 3
        except Exception:
            pass
        del state

    def as_dict(self) -> dict:
        return {
            "name": self.name,
            "file": self.path.name,
            "size_mb": round(self.size / 1024 / 1024, 1),
            "version": self.version,
            "channels": self.channels,
            "blocks": self.blocks,
            "players": self.players,
        }


def shape_channels(value: int) -> int:
    return 3 if value <= 800 else 4


_model_infos: dict[str, ModelInfo] = {}
_model_infos_lock = threading.Lock()


def list_models() -> list[dict]:
    with _model_infos_lock:
        for path in sorted(MODELS_DIR.glob("*.pth")):
            key = str(path.resolve())
            if key not in _model_infos:
                _model_infos[key] = ModelInfo(path)
        return [info.as_dict() for info in _model_infos.values()]


class ModelManager:
    """按路径缓存已加载的模型，避免每次切换重复读权重。"""

    def __init__(self):
        self._cache: dict[str, Any] = {}
        self._lock = threading.Lock()

    def get(self, filename: str):
        if not filename.lower().endswith(".pth"):
            filename += ".pth"
        path = (MODELS_DIR / filename).resolve()
        if not path.is_file():
            raise FileNotFoundError(f"模型不存在：{filename}")
        key = str(path)
        with self._lock:
            if key not in self._cache:
                self._cache[key] = _load_checkpoint(path, use_gpu=False)
            return self._cache[key]


MANAGER = ModelManager()


# ---------------------------------------------------------------------------
# 事件流构造
# ---------------------------------------------------------------------------

def _tile_key(tile: str) -> str:
    t = str(tile or "")
    return t[:-1] if len(t) == 3 and t[0] == "5" and t.endswith("r") else t


def _valid_consumption(hand: dict[str, int], tiles: list[str]) -> bool:
    need: dict[str, int] = {}
    for tile in tiles:
        key = _tile_key(tile)
        need[key] = need.get(key, 0) + 1
    return all(hand.get(key, 0) >= count for key, count in need.items())


def build_mjai_stream(game: dict, seat: int) -> list[dict]:
    """把全知牌谱改写成指定座位的单视角 MJAI 事件流。

    示例牌谱里存在自相矛盾的副露（如手里只有两张东却记录暗杠四张东），
    libriichi 遇到这种事件会抛异常，更糟的是在后续 can_act 时触发 Rust panic
    导致整个进程退出。这里先用全知手牌做一致性过滤，只丢弃针对分析座位
    的非法动作，保证推理引擎看到的是自洽的事件流。
    """
    stream: list[dict] = [{
        "type": "start_game",
        "id": seat,
        "names": list(game["players"]),
    }]
    for k in game["kyokus"]:
        tehais = [["?"] * 13 for _ in range(4)]
        if 0 <= seat < 4:
            tehais[seat] = list(k["tehais"][seat])
        stream.append({
            "type": "start_kyoku",
            "bakaze": k["bakaze"],
            "kyoku": k["kyoku"],
            "honba": k["honba"],
            "kyotaku": k["kyotaku"],
            "oya": k["oya"],
            "scores": list(k["scores"]),
            "dora_marker": k["dora_markers"][0] if k["dora_markers"] else "?",
            "tehais": tehais,
        })
        hand: dict[str, int] = {}
        melds: dict[str, int] = {}
        for tile in k["tehais"][seat]:
            key = _tile_key(tile)
            hand[key] = hand.get(key, 0) + 1
        for e in k["events"]:
            event = dict(e)
            actor = int(event.get("actor", -1))
            kind = event.get("type")
            if actor == seat:
                if kind == "tsumo":
                    key = _tile_key(event.get("pai", ""))
                    hand[key] = hand.get(key, 0) + 1
                elif kind == "dahai":
                    key = _tile_key(event.get("pai", ""))
                    if hand.get(key, 0) <= 0:
                        continue
                    hand[key] -= 1
                elif kind in ("chi", "pon", "daiminkan", "ankan", "kakan"):
                    consumed = list(event.get("consumed") or [])
                    pool = melds if kind == "kakan" else hand
                    if consumed and not _valid_consumption(pool, consumed):
                        continue
                    for tile in consumed:
                        key = _tile_key(tile)
                        pool[key] = pool.get(key, 0) - 1
                    for tile in (list(event.get("consumed") or []) +
                                 [event.get("pai", "")]):
                        key = _tile_key(tile)
                        if key:
                            melds[key] = melds.get(key, 0) + 1
            if kind == "tsumo" and actor != seat:
                event["pai"] = "?"
            stream.append(event)
        stream.append({"type": "end_kyoku"})
    stream.append({"type": "end_game", "scores": list(game["final_scores"])})
    return stream


def is_decision(event: dict, seat: int) -> bool:
    kind = event.get("type")
    actor = int(event.get("actor", -1))
    if kind == "tsumo":
        return actor == seat
    if kind in ("dahai", "chi", "pon", "daiminkan", "ankan", "kakan"):
        return actor != seat
    return False


def _base(tile: str) -> str:
    t = str(tile or "")
    return t[:-1] if len(t) == 3 and t[0] == "5" and t.endswith("r") else t


def actual_move(events: list[dict], index: int, seat: int) -> dict | None:
    """寻找决策点之后该座位真正采取的动作。"""
    for j in range(index + 1, min(index + 40, len(events))):
        e = events[j]
        if int(e.get("actor", -1)) != seat:
            continue
        kind = e.get("type")
        if kind == "tsumo":
            return {"type": "none", "text": "跳过", "tile": "", "event_index": j}
        if kind in ("dahai", "chi", "pon", "daiminkan", "ankan", "kakan",
                    "reach", "hora", "ryukyoku", "nukidora"):
            tile = str(e.get("pai", ""))
            text = ACTION_NAMES.get(kind, kind)
            if tile:
                text += " " + tile_label(tile)
            return {"type": kind, "text": text, "tile": tile, "event_index": j}
    return None


def action_summary(reaction: dict, max_options: int = 5) -> dict:
    kind = str(reaction.get("type", "none"))
    pai = str(reaction.get("pai", ""))
    text = ACTION_NAMES.get(kind, kind)
    if kind in ("dahai", "chi", "pon", "daiminkan", "ankan", "kakan"):
        text += " " + tile_label(pai) if pai else ""
    elif kind == "reach":
        follow = reaction.get("reach_dahai") or {}
        tile = str(follow.get("pai", ""))
        text += " · 切 " + tile_label(tile) if tile else ""
    elif kind == "hora":
        text += "（自摸）" if reaction.get("actor") == reaction.get("target") else "（荣和）"

    meta = reaction.get("meta") or {}
    options = ranked_options(meta, max_options)
    top = options[0] if options else None
    return {
        "type": kind,
        "pai": pai,
        "text": text,
        "options": options,
        "top_code": top["code"] if top else "",
        "top_label": top["label"] if top else "",
    }


def _matches(ai_type: str, ai_tile: str, actual: dict | None) -> bool:
    if not actual:
        return ai_type == "none"
    if ai_type == "reach" and actual["type"] == "dahai":
        ai_type = "dahai"
    if actual["type"] == "reach":
        actual_type = "dahai"
    else:
        actual_type = actual["type"]
    if ai_type != actual_type:
        return False
    if ai_type in ("dahai", "chi", "pon", "daiminkan", "ankan", "kakan", "nukidora"):
        return bool(ai_tile) and bool(actual["tile"]) and _base(ai_tile) == _base(actual["tile"])
    return True


# ---------------------------------------------------------------------------
# 分析
# ---------------------------------------------------------------------------

def analyze(game: dict, seat: int, model_name: str, max_options: int = 5) -> dict:
    obj = MANAGER.get(model_name)
    lib = load_engine_lib(False)
    bot = lib.mjai.Bot(obj, seat)
    stream = build_mjai_stream(game, seat)

    decisions: list[dict] = []
    errors: list[str] = []
    ignore_next_reach = False
    kyoku_index = 0
    ply = -1
    hand_start = 0
    for idx, event in enumerate(stream):
        if event.get("type") == "start_kyoku":
            kyoku_index += 1
            ply = -1
        elif event.get("type") in ("tsumo", "dahai", "chi", "pon", "daiminkan",
                                   "ankan", "kakan", "reach", "reach_accepted",
                                   "dora", "hora", "ryukyoku"):
            ply += 1

        ev = dict(event)
        can_act = is_decision(ev, seat)
        ev["can_act"] = can_act
        try:
            raw = bot.react(json.dumps(ev, ensure_ascii=False))
        except Exception as exc:
            if len(errors) < 12:
                errors.append(f"第 {idx} 步 {ev.get('type')}：{str(exc).splitlines()[0][:120]}")
            continue
        if not raw:
            continue
        try:
            reaction = json.loads(raw)
        except json.JSONDecodeError:
            continue

        if ignore_next_reach:
            ignore_next_reach = False
            if reaction.get("type") == "reach" and int(reaction.get("actor", -1)) == seat:
                continue
        if reaction.get("type") == "reach" and int(reaction.get("actor", -1)) == seat:
            try:
                follow = bot.react(json.dumps({"type": "reach", "actor": seat}))
                if follow:
                    reaction["reach_dahai"] = json.loads(follow)
            except Exception:
                pass
            ignore_next_reach = True

        if not can_act:
            continue
        adv = action_summary(reaction, max_options)
        ai_tile = adv["pai"]
        if adv["type"] == "reach":
            ai_tile = str((reaction.get("reach_dahai") or {}).get("pai", ""))
        actual = actual_move(stream, idx, seat)
        decisions.append({
            "kyoku_index": max(0, kyoku_index - 1),
            "ply": ply,
            "kyoku": game["kyokus"][max(0, kyoku_index - 1)]["label"],
            "trigger": ev.get("type"),
            "advice": adv,
            "actual": actual,
            "matched": _matches(adv["type"], ai_tile, actual),
        })

    matched = sum(1 for d in decisions if d["matched"])
    return {
        "model": model_name,
        "seat": seat,
        "decisions": decisions,
        "decision_count": len(decisions),
        "matched_count": matched,
        "match_rate": matched / len(decisions) if decisions else 0.0,
        "errors": errors,
    }
