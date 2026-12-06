"""把三类牌谱 JSON 解析为统一的 Game 结构。

输入格式:
  * mjson   MJAI NDJSON（每行一个事件）
  * native  雀魂原生 JSON（head + data.data.actions / records）
  * tenhou6 天凤 tenhou.net/6 JSON（每局 17 槽数组）

输出 Game 使用 MJAI 事件命名，便于直接喂给 libriichi 的 Bot。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .converters.ir import RecordRef, build_game
from .converters.tiles import mjai_to_tenhou, ms_to_mjai

WINDS = ("E", "S", "W", "N")


class ParseError(ValueError):
    pass


# ---------------------------------------------------------------------------
# 公共工具
# ---------------------------------------------------------------------------

def detect_format(obj: Any, filename: str = "") -> str:
    name = (filename or "").lower()
    if isinstance(obj, list) or (name.endswith(".mjson")):
        return "mjson"
    if isinstance(obj, dict):
        if "log" in obj and isinstance(obj.get("log"), list):
            return "tenhou6"
        data = obj.get("data")
        if isinstance(data, dict) and isinstance(data.get("data"), dict):
            inner = data["data"]
            if "actions" in inner or "records" in inner:
                return "native"
        if "actions" in obj or "records" in obj:
            return "native"
    raise ParseError("无法识别牌谱格式（需要 mjson / native / tenhou6）")


def _short(name: str) -> str:
    return str(name or "").rsplit(".", 1)[-1]


def _as_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _clean_event(e: dict) -> dict:
    return {k: v for k, v in e.items() if v is not None}


# ---------------------------------------------------------------------------
# MJAI NDJSON
# ---------------------------------------------------------------------------

def parse_mjson(text: str) -> dict:
    events: list[dict] = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            events.append(json.loads(line))
        except json.JSONDecodeError as exc:
            raise ParseError(f"mjson 第 {len(events) + 1} 行不是合法 JSON: {exc}") from exc
    if not events:
        raise ParseError("mjson 文件为空")

    names = ["玩家1", "玩家2", "玩家3", "玩家4"]
    final_scores: list[int] = []
    kyokus: list[dict] = []
    cur: dict | None = None

    for e in events:
        kind = e.get("type")
        if kind == "start_game":
            ns = e.get("names")
            if isinstance(ns, list) and ns:
                names = [str(n) for n in ns[:4]]
                while len(names) < 4:
                    names.append(f"玩家{len(names) + 1}")
        elif kind == "start_kyoku":
            cur = {
                "label": f"{e.get('bakaze', 'E')}{_as_int(e.get('kyoku'), 1)}局 "
                         f"{_as_int(e.get('honba'))}本场",
                "bakaze": str(e.get("bakaze", "E")),
                "kyoku": _as_int(e.get("kyoku"), 1),
                "honba": _as_int(e.get("honba")),
                "kyotaku": _as_int(e.get("kyotaku")),
                "oya": _as_int(e.get("oya")),
                "scores": [int(x) for x in (e.get("scores") or [25000] * 4)][:4],
                "dora_markers": [str(e.get("dora_marker", "?"))] if e.get("dora_marker") else [],
                "tehais": [[str(t) for t in h] for h in (e.get("tehais") or [[]] * 4)][:4],
                "events": [],
                "result": None,
            }
            kyokus.append(cur)
        elif kind == "end_kyoku":
            cur = None
        elif kind == "end_game":
            final_scores = [int(x) for x in (e.get("scores") or [])][:4]
        elif cur is not None:
            cur["events"].append(_clean_event(e))

    if not kyokus:
        raise ParseError("mjson 中没有 start_kyoku / 对局记录")
    if not final_scores and kyokus[-1]["scores"]:
        final_scores = list(kyokus[-1]["scores"])

    return {
        "source": "mjson",
        "source_label": "MJAI (.mjson)",
        "players": names,
        "kyokus": kyokus,
        "final_scores": final_scores,
        "meta": {"event_count": sum(len(k["events"]) for k in kyokus)},
    }


# ---------------------------------------------------------------------------
# 雀魂原生 JSON
# ---------------------------------------------------------------------------

def parse_native(obj: dict) -> dict:
    head = obj.get("head") if isinstance(obj.get("head"), dict) else {}
    game = build_game(obj, RecordRef(uuid=str(head.get("uuid") or "")))
    kyokus: list[dict] = []
    for k in game.kyokus:
        evs: list[dict] = []
        for e in k.events:
            clean = dict(e)
            clean.pop("riichi", None)
            clean.pop("wliqi", None)
            evs.append(_clean_event(clean))
        kyokus.append({
            "label": k.label,
            "bakaze": k.bakaze,
            "kyoku": k.kyoku,
            "honba": k.honba,
            "kyotaku": k.kyotaku,
            "oya": k.oya,
            "scores": list(k.scores),
            "dora_markers": list(k.dora_markers),
            "tehais": [list(h) for h in k.tehais],
            "events": evs,
            "result": k.result,
        })
    return {
        "source": "native",
        "source_label": "雀魂原生 JSON",
        "players": list(game.names),
        "kyokus": kyokus,
        "final_scores": list(game.final_scores),
        "meta": {
            "uuid": str(head.get("uuid") or ""),
            "version": game.version,
            "event_count": sum(len(k["events"]) for k in kyokus),
            "warnings": list(game.warnings),
        },
    }


# ---------------------------------------------------------------------------
# 天凤 tenhou.net/6 JSON
# ---------------------------------------------------------------------------

_TENHOU_TO_MJAI: dict[int, str] = {}
for _n in range(1, 10):
    _TENHOU_TO_MJAI[10 + _n] = f"{_n}m"
    _TENHOU_TO_MJAI[20 + _n] = f"{_n}p"
    _TENHOU_TO_MJAI[30 + _n] = f"{_n}s"
for _i, _w in enumerate("ESWN"):
    _TENHOU_TO_MJAI[41 + _i] = _w
_TENHOU_TO_MJAI[45] = "P"
_TENHOU_TO_MJAI[46] = "F"
_TENHOU_TO_MJAI[47] = "C"
_TENHOU_TO_MJAI[51] = "5mr"
_TENHOU_TO_MJAI[52] = "5pr"
_TENHOU_TO_MJAI[53] = "5sr"


def tenhou_to_mjai(value: Any) -> str:
    if isinstance(value, str):
        value = _as_int(value, 0)
    return _TENHOU_TO_MJAI.get(int(value), "?")


def _parse_naki(code: str) -> dict | None:
    """解析天凤副露字符串，返回七种 MJAI 副露事件之一。

    天凤的标记字母嵌在牌码中间而非固定前缀，例如：
      chi      c{pai}{c0}{c1}
      pon      {c0}p{pai}{c1}  （p 的位置表示来自哪家）
      daiminkan {c0}m{pai}{c1}{c2}
      ankan    {c0}{c1}{c2}a{c3}
      kakan    {c0}{c1}k{c2}{pai}
    必须按字母出现的位置切分，否则副露会全部解析失败，进而使推理引擎的
    手牌状态与实际牌谱脱节并触发原生层崩溃。
    """
    if not isinstance(code, str) or len(code) < 5:
        return None
    if code[0] == "c":
        chunks = [code[i:i + 2] for i in range(1, len(code), 2)]
        if len(chunks) < 3:
            return None
        return {"type": "chi", "pai": tenhou_to_mjai(chunks[0]),
                "consumed": [tenhou_to_mjai(c) for c in chunks[1:3]], "rel": 3}
    for marker_char, kind in (("p", "pon"), ("m", "daiminkan"),
                              ("a", "ankan"), ("k", "kakan")):
        marker = code.find(marker_char)
        if marker < 0:
            continue
        filtered = code[:marker] + code[marker + 1:]
        chunks = [filtered[i:i + 2] for i in range(0, len(filtered), 2)]
        if kind == "ankan":
            if len(chunks) < 4:
                return None
            return {"type": "ankan", "consumed": [tenhou_to_mjai(c) for c in chunks[:4]]}
        if kind == "kakan":
            if len(chunks) < 4:
                return None
            return {"type": "kakan", "pai": tenhou_to_mjai(chunks[3]),
                    "consumed": [tenhou_to_mjai(c) for c in chunks[:3]]}
        called_index = marker // 2
        if called_index >= len(chunks):
            return None
        consumed = [c for i, c in enumerate(chunks) if i != called_index]
        need = 2 if kind == "pon" else 3
        if len(consumed) < need:
            return None
        return {"type": kind, "pai": tenhou_to_mjai(chunks[called_index]),
                "consumed": [tenhou_to_mjai(c) for c in consumed[:need]],
                "rel": 3 - called_index}
    return None


def _reconstruct_kyoku(slot: list) -> dict:
    if len(slot) < 17:
        raise ParseError(f"天凤牌谱局槽位不足 17 个（实际 {len(slot)}）")
    round_info = slot[0] if isinstance(slot[0], list) else [0, 0, 0]
    round_no = _as_int(round_info[0]) if len(round_info) > 0 else 0
    honba = _as_int(round_info[1]) if len(round_info) > 1 else 0
    kyotaku = _as_int(round_info[2]) if len(round_info) > 2 else 0
    bakaze = WINDS[min(3, round_no // 4)]
    kyoku = round_no % 4 + 1
    oya = round_no % 4
    scores = [_as_int(x, 25000) for x in (slot[1] if isinstance(slot[1], list) else [])][:4]
    while len(scores) < 4:
        scores.append(25000)
    dora_markers = [tenhou_to_mjai(x) for x in (slot[2] if isinstance(slot[2], list) else [])]

    hands: list[list[str]] = []
    draws: list[list[Any]] = []
    discards: list[list[Any]] = []
    for i in range(4):
        base = 4 + i * 3
        hands.append([tenhou_to_mjai(x) for x in (slot[base] if isinstance(slot[base], list) else [])])
        draws.append(list(slot[base + 1]) if isinstance(slot[base + 1], list) else [])
        discards.append(list(slot[base + 2]) if isinstance(slot[base + 2], list) else [])

    events: list[dict] = []
    draw_ptr = [0] * 4
    discard_ptr = [0] * 4
    last_drawn = [""] * 4
    cur = oya

    while any(draw_ptr[p] < len(draws[p]) for p in range(4)):
        guard = 0
        while draw_ptr[cur] >= len(draws[cur]) and guard < 8:
            cur = (cur + 1) % 4
            guard += 1
        if draw_ptr[cur] >= len(draws[cur]):
            break
        p = cur
        entry = draws[p][draw_ptr[p]]
        draw_ptr[p] += 1
        next_seat = (p + 1) % 4
        meld = _parse_naki(entry) if isinstance(entry, str) else None
        if meld:
            ev = {k: v for k, v in meld.items() if k != "rel"}
            ev["actor"] = p
            if meld["type"] in ("chi", "pon", "daiminkan"):
                ev["target"] = (p + meld["rel"]) % 4
                next_seat = (ev["target"] + 1) % 4
            events.append(ev)
            last_drawn[p] = ""
        else:
            tile = tenhou_to_mjai(entry)
            if tile != "?":
                last_drawn[p] = tile
                events.append({"type": "tsumo", "actor": p, "pai": tile})

        if discard_ptr[p] < len(discards[p]):
            d = discards[p][discard_ptr[p]]
            discard_ptr[p] += 1
            text = str(d)
            if text not in ("0", "", "None"):
                riichi = text.startswith("r")
                body = text[1:] if riichi else text
                tsumogiri = body in ("60", "r60")
                tile = last_drawn[p] if tsumogiri else tenhou_to_mjai(body)
                if riichi:
                    events.append({"type": "reach", "actor": p})
                if tile and tile != "?":
                    events.append({"type": "dahai", "actor": p, "pai": tile,
                                   "tsumogiri": tsumogiri})
                    if riichi:
                        events.append({"type": "reach_accepted", "actor": p})
                last_drawn[p] = ""
        cur = next_seat

    result_raw = slot[16] if isinstance(slot[16], list) else []
    result = None
    if result_raw:
        kind = str(result_raw[0])
        delta = [_as_int(x) for x in (result_raw[1] if isinstance(result_raw[1], list) else [])][:4]
        while len(delta) < 4:
            delta.append(0)
        if kind == "和了":
            winners = []
            for row in result_raw[2:]:
                if not isinstance(row, list) or len(row) < 4:
                    continue
                winners.append({"seat": _as_int(row[0]), "from": _as_int(row[1]),
                                "text": str(row[3]), "fans": [str(x) for x in row[4:]]})
            result = {"kind": "hora", "delta": delta, "winners": winners}
            for w in winners:
                target = w["from"] if w["from"] != w["seat"] else w["seat"]
                ev = {"type": "hora", "actor": w["seat"], "target": target}
                if target != w["seat"]:
                    ev["pai"] = "?"
                events.append(ev)
        else:
            result = {"kind": "ryukyoku", "reason": kind or "流局", "delta": delta}
            events.append({"type": "ryukyoku"})

    return {
        "label": f"{bakaze}{kyoku}局 {honba}本场",
        "bakaze": bakaze,
        "kyoku": kyoku,
        "honba": honba,
        "kyotaku": kyotaku,
        "oya": oya,
        "scores": scores,
        "dora_markers": dora_markers,
        "tehais": hands,
        "events": events,
        "result": result,
    }


def parse_tenhou6(obj: dict) -> dict:
    logs = obj.get("log")
    if not isinstance(logs, list) or not logs:
        raise ParseError("tenhou6 文件中没有 log 数组")
    kyokus = [_reconstruct_kyoku(slot) for slot in logs if isinstance(slot, list)]
    if not kyokus:
        raise ParseError("tenhou6 文件中没有可解析的对局")
    raw_names = obj.get("name") if isinstance(obj.get("name"), list) else []
    names = [str(x) for x in raw_names[:4]]
    while len(names) < 4:
        names.append(f"玩家{len(names) + 1}")
    last = kyokus[-1]["scores"]
    return {
        "source": "tenhou6",
        "source_label": "天凤 tenhou.net/6 JSON",
        "players": names,
        "kyokus": kyokus,
        "final_scores": list(last),
        "meta": {"event_count": sum(len(k["events"]) for k in kyokus)},
    }


# ---------------------------------------------------------------------------
# 入口
# ---------------------------------------------------------------------------

def load_game(path: str | Path, text: str | None = None) -> dict:
    p = Path(path)
    raw = text if text is not None else p.read_text(encoding="utf-8-sig")
    if p.name.lower().endswith(".mjson"):
        return parse_mjson(raw)
    try:
        obj = json.loads(raw)
    except json.JSONDecodeError:
        # mjson 是 NDJSON，整段不是合法 JSON，按行解析
        return parse_mjson(raw)
    fmt = detect_format(obj, p.name)
    if fmt == "mjson":
        return parse_mjson(raw)
    if fmt == "native":
        return parse_native(obj)
    return parse_tenhou6(obj)
