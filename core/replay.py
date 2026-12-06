"""根据统一事件流重建每一手的桌面状态，供界面回放使用。"""

from __future__ import annotations

from typing import Any


def _base(tile: str) -> str:
    t = str(tile or "")
    return t[:-1] if t.endswith("r") and len(t) == 3 and t[0] == "5" else t


def _remove_tile(hand: list[str], tile: str) -> bool:
    base = _base(tile)
    for i, t in enumerate(hand):
        if _base(t) == base:
            hand.pop(i)
            return True
    return False


def _new_hand(tiles: list[str]) -> dict:
    tiles = list(tiles)
    drawn = ""
    if len(tiles) > 13:
        drawn = tiles[13]
        tiles = tiles[:13]
    return {
        "concealed": tiles,
        "drawn": drawn,
        "melds": [],
        "riichi": False,
        "riichi_accepted": False,
    }


def _clone(state: dict) -> dict:
    return {
        "scores": list(state["scores"]),
        "dora": list(state["dora"]),
        "remaining": state["remaining"],
        "hands": [
            {
                "concealed": list(h["concealed"]),
                "drawn": h["drawn"],
                "melds": [dict(m) for m in h["melds"]],
                "riichi": h["riichi"],
                "riichi_accepted": h["riichi_accepted"],
            }
            for h in state["hands"]
        ],
        "discards": [list(d) for d in state["discards"]],
        "result": state["result"],
    }


def _fold_drawn(h: dict) -> None:
    """把上一张摸牌并入暗牌。

    关键：摸到的牌被保留、而切掉的是手里另一张时，那张摸牌就属于暗牌。
    旧逻辑把它一直挂在 drawn 上，下一次摸牌直接覆盖，导致手牌越打越少。
    """
    if h.get("drawn"):
        h["concealed"].append(h["drawn"])
        h["drawn"] = ""


def apply_event(state: dict, event: dict) -> None:
    kind = str(event.get("type", ""))
    actor = int(event.get("actor", 0) or 0)
    hands = state["hands"]
    if not (0 <= actor < len(hands)) and kind not in ("dora", "hora", "ryukyoku"):
        return
    h = hands[actor] if 0 <= actor < len(hands) else None

    if kind == "tsumo":
        state["remaining"] = max(0, state["remaining"] - 1)
        if h is not None:
            # 任何残留的摸牌都必须先归位，否则会被新摸牌覆盖而丢牌。
            _fold_drawn(h)
            h["drawn"] = str(event.get("pai", ""))
    elif kind == "dahai":
        if h is None:
            return
        tile = str(event.get("pai", ""))
        drawn = h["drawn"]
        if drawn and (_base(drawn) == _base(tile) or event.get("tsumogiri")):
            # 切的就是刚摸的牌：只清掉 drawn，不能再从暗牌里删一张同名牌。
            h["drawn"] = ""
        else:
            # 切的是手里原有的牌 -> 摸牌留下，归入暗牌。
            if drawn:
                h["concealed"].append(drawn)
                h["drawn"] = ""
            _remove_tile(h["concealed"], tile)
        state["discards"][actor].append(tile)
    elif kind in ("chi", "pon", "daiminkan", "kan", "ankan", "kakan"):
        if h is None:
            return
        # 鸣牌发生在别人切牌之后，此时不应还有待处理的摸牌；兜底归位。
        _fold_drawn(h)
        consumed = list(event.get("consumed") or [])
        for tile in consumed:
            _remove_tile(h["concealed"], tile)
        target = int(event.get("target", -1))
        pai = str(event.get("pai", ""))
        if 0 <= target < 4 and pai:
            pile = state["discards"][target]
            for i in range(len(pile) - 1, -1, -1):
                if _base(pile[i]) == _base(pai):
                    pile.pop(i)
                    break
        h["melds"].append({
            "type": kind, "pai": pai, "consumed": consumed,
            "target": target, "actor": actor,
        })
    elif kind == "reach":
        if h is not None:
            h["riichi"] = True
    elif kind == "reach_accepted":
        if h is not None:
            h["riichi_accepted"] = True
            state["scores"][actor] -= 1000
    elif kind == "dora":
        state["dora"].append(str(event.get("dora_marker", "")))
    elif kind == "hora":
        state["result"] = {"kind": "hora", "actor": actor,
                           "target": int(event.get("target", actor))}
    elif kind == "ryukyoku":
        state["result"] = {"kind": "ryukyoku"}


def build_timeline(game: dict) -> list[dict]:
    """返回每个 ply 的快照；ply=-1 表示开局，其余与事件下标对应。"""
    timeline: list[dict] = []
    for ki, k in enumerate(game["kyokus"]):
        state = {
            "scores": list(k["scores"]),
            "dora": list(k["dora_markers"]),
            "remaining": 70,
            "hands": [_new_hand(h) for h in k["tehais"]],
            "discards": [[] for _ in range(4)],
            "result": None,
        }
        base = {
            "kyoku_index": ki,
            "label": k["label"],
            "oya": k["oya"],
            "ply": -1,
            "event": {"type": "start_kyoku"},
            **_clone(state),
        }
        timeline.append(base)
        for ei, event in enumerate(k["events"]):
            apply_event(state, event)
            timeline.append({
                "kyoku_index": ki,
                "label": k["label"],
                "oya": k["oya"],
                "ply": ei,
                "event": event,
                **_clone(state),
            })
    return timeline
