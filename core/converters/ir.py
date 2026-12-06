"""归一化中间表示（IR）：雀魂 Record* 动作流 -> 四人麻将事件流。

只处理标准四人立直麻将（东风战 / 半庄战 / 西入）。检测到三人麻将特征
（3 名玩家、拔北、缺 tiles3）会抛 OnlyFourPlayer；血战到底等特殊玩法
会跳过无法映射的记录并留下 warning，而不是中断整份牌谱。

IR 事件采用 MJAI 命名，附加字段供天凤 emitter 使用；MJAI emitter 会剔除
附加字段。这样三种输出共用一份推导，避免 N×M 转换。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from dataclasses import dataclass
from .tiles import base_mjai, ms_to_mjai


class ConvertError(Exception):
    """输入牌谱无法转换。"""


class OnlyFourPlayer(ConvertError):
    """只支持标准四人麻将。"""


@dataclass
class RecordRef:
    """牌谱引用信息（本地工具不需要解析链接）。"""
    uuid: str = ""
    server_label: str = ""
    anonymous: bool = False
    view_seat: int = 0

BAKAZE = ("E", "S", "W")
_CPG_TYPES = {0: "chi", 1: "pon", 2: "daiminkan"}
_LIUJU_REASONS = {
    1: "九種九牌", 2: "四風連打", 3: "四槓散了",
    4: "四家立直", 5: "三家和了",
}


@dataclass
class Kyoku:
    bakaze: str
    kyoku: int
    honba: int
    kyotaku: int
    oya: int
    scores: list[int]
    dora_markers: list[str]
    ura_markers: list[str] = field(default_factory=list)
    tehais: list[list[str]] = field(default_factory=list)
    events: list[dict] = field(default_factory=list)
    result: dict | None = None
    result_scores: list[int] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def label(self) -> str:
        return f"{self.bakaze}{self.kyoku}局 {self.honba}本场"


@dataclass
class Game:
    ref: RecordRef
    head: dict
    accounts: list[dict]
    names: list[str]
    kyokus: list[Kyoku]
    version: int
    final_scores: list[int]
    warnings: list[str] = field(default_factory=list)
    view_seat: int = 0

    @property
    def event_count(self) -> int:
        return sum(len(k.events) for k in self.kyokus)


def _short(name: str) -> str:
    return str(name or "").rsplit(".", 1)[-1]


def _as_list(value) -> list:
    return value if isinstance(value, list) else []


def _as_int(value, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _tiles(d: dict, key: str) -> list[str]:
    return [ms_to_mjai(str(t)) for t in _as_list(d.get(key)) if str(t or "")]


def _extract_stream(native: dict) -> tuple[list[tuple[str, dict, dict]], int, str]:
    """返回 [(短消息名, data, user_input)]、version、来源类型。"""
    data = (native.get("data") or {}).get("data") or {}
    version = _as_int(data.get("version"))
    actions = _as_list(data.get("actions"))
    records = _as_list(data.get("records"))
    source = "actions" if actions else "records"

    entries: list[tuple[str, dict, dict]] = []
    pending_input: dict = {}
    for action in actions:
        if not isinstance(action, dict):
            continue
        if isinstance(action.get("user_input"), dict):
            pending_input = action["user_input"]
        result = action.get("result")
        if isinstance(result, dict) and result.get("name"):
            entries.append((_short(result["name"]), result.get("data") or {}, pending_input))
            pending_input = {}
        elif action.get("name"):
            entries.append((_short(action["name"]), action.get("data") or {}, pending_input))
            pending_input = {}
    if not entries:
        for record in records:
            if isinstance(record, dict) and record.get("name"):
                entries.append((_short(record["name"]), record.get("data") or {}, {}))
    return entries, version, source


def _detect_player_count(native: dict, entries) -> int:
    head = native.get("head") or {}
    accounts = _as_list(head.get("accounts"))
    if accounts:
        return len(accounts)
    for name, data, _ in entries:
        if name == "RecordNewRound":
            scores = _as_list(data.get("scores"))
            if scores:
                return len(scores)
            return 3 if "tiles3" not in data else 4
    return 4


class _Builder:
    def __init__(self, warnings: list[str]):
        self.warnings = warnings
        self.kyokus: list[Kyoku] = []
        self.cur: Kyoku | None = None
        self.doras: list[str] = []
        self.last_discard: tuple[int, str] | None = None
        self.discard_history: list[tuple[int, str]] = []
        self.last_tsumo: dict[int, str] = {}
        self.melds: dict[int, list[dict]] = {i: [] for i in range(4)}
        self.first_tsumo: dict = {}

    def warn(self, text: str) -> None:
        if text not in self.warnings:
            self.warnings.append(text)

    def sync_doras(self, raw) -> None:
        """雀魂在杠后给出「当前全部」宝牌指示；追加新增的并生成 dora 事件。"""
        incoming = [ms_to_mjai(str(t)) for t in _as_list(raw) if str(t or "")]
        if len(incoming) <= len(self.doras):
            return
        if self.cur is None:
            return
        for tile in incoming[len(self.doras):]:
            self.cur.events.append({"type": "dora", "dora_marker": tile})
        self.doras = incoming
        self.cur.dora_markers = list(incoming)

    def finish(self, result: dict, scores: list[int]) -> None:
        if self.cur is None:
            return
        self.cur.result = result
        self.cur.result_scores = list(scores)
        self.cur = None

    def new_round(self, d: dict) -> None:
        if self.cur is not None:
            # 上一局异常截断（牌谱不完整），补一个流局以免输出断裂
            self.warn("牌谱中有一局缺少结束记录，已按流局补全")
            self.finish({"kind": "ryukyoku", "reason": "记录不完整"},
                        list(self.cur.scores))

        scores_raw = _as_list(d.get("scores"))
        if len(scores_raw) == 3:
            raise OnlyFourPlayer("检测到三人麻将牌谱；本工具只处理四人麻将")
        scores = [_as_int(x, 25000) for x in scores_raw]
        while len(scores) < 4:
            scores.append(25000)
        scores = scores[:4]

        chang = _as_int(d.get("chang"))
        ju = _as_int(d.get("ju"))
        operation = d.get("operation") or {}
        oya = _as_int(operation.get("seat"), ju) if isinstance(operation, dict) else ju
        oya = max(0, min(3, oya))

        tiles = [_tiles(d, f"tiles{i}") for i in range(4)]
        first_tsumo = ""
        if len(tiles[oya]) >= 14:
            first_tsumo = tiles[oya][13]
            tiles[oya] = tiles[oya][:13]
        for i in range(4):
            tiles[i] = (tiles[i] + ["?"] * 13)[:13]

        initial = _as_list(d.get("doras")) or [str(d.get("dora") or "")]
        doras = [ms_to_mjai(str(t)) for t in initial if str(t or "")]

        self.cur = Kyoku(
            bakaze=BAKAZE[chang] if 0 <= chang < len(BAKAZE) else "E",
            kyoku=ju + 1,
            honba=_as_int(d.get("ben")),
            kyotaku=_as_int(d.get("liqibang")),
            oya=oya,
            scores=scores,
            dora_markers=list(doras),
            tehais=tiles,
        )
        self.kyokus.append(self.cur)
        self.doras = list(doras)
        self.last_discard = None
        self.discard_history = []
        self.last_tsumo = {}
        self.melds = {i: [] for i in range(4)}
        if first_tsumo:
            self.cur.events.append({"type": "tsumo", "actor": oya, "pai": first_tsumo})
            self.last_tsumo[oya] = first_tsumo
            self.first_tsumo = {"seat": oya, "pai": first_tsumo}

    def deal_tile(self, d: dict) -> None:
        if self.cur is None:
            return
        seat = _as_int(d.get("seat"))
        tile = ms_to_mjai(str(d.get("tile") or "")) or "?"
        self.cur.events.append({"type": "tsumo", "actor": seat, "pai": tile})
        self.last_tsumo[seat] = tile
        self.sync_doras(d.get("doras"))
        liqi = d.get("liqi")
        if isinstance(liqi, dict) and not liqi.get("failed"):
            # 立直成立（供托已放置）；若前面没发过 reach_accepted 则补一个
            if not any(e.get("type") == "reach_accepted" and e.get("actor") == _as_int(liqi.get("seat"))
                       for e in self.cur.events[-6:]):
                self.cur.events.append({"type": "reach_accepted",
                                        "actor": _as_int(liqi.get("seat"))})

    def discard_tile(self, d: dict, user_input: dict) -> None:
        if self.cur is None:
            return
        seat = _as_int(d.get("seat"))
        pai = ms_to_mjai(str(d.get("tile") or "")) or "?"
        declared = bool(d.get("is_liqi") or d.get("is_wliqi"))
        op = (user_input or {}).get("operation") or {}
        if not declared and isinstance(op, dict) and _as_int(op.get("seat"), -1) == seat:
            declared = bool(op.get("is_liqi"))

        tsumogiri = bool(d.get("moqie"))
        if not tsumogiri and isinstance(op, dict) and op.get("moqie"):
            tsumogiri = True
        drawn = self.last_tsumo.get(seat)
        if not tsumogiri and drawn and base_mjai(pai) == base_mjai(drawn):
            # 庄家开局第 14 张的 moqie 在部分导出里被写成 false，用牌面补齐
            tsumogiri = True

        if declared:
            self.cur.events.append({"type": "reach", "actor": seat})
        self.cur.events.append({
            "type": "dahai", "actor": seat, "pai": pai,
            "tsumogiri": tsumogiri, "riichi": declared,
            "wliqi": bool(d.get("is_wliqi")),
        })
        if declared:
            self.cur.events.append({"type": "reach_accepted", "actor": seat})
        self.last_discard = (seat, pai)
        self.discard_history.append((seat, pai))
        self.last_tsumo.pop(seat, None)
        self.first_tsumo = {}
        self.sync_doras(d.get("doras"))

    def chi_peng_gang(self, d: dict) -> None:
        if self.cur is None:
            return
        seat = _as_int(d.get("seat"))
        kind = _CPG_TYPES.get(_as_int(d.get("type"), -1))
        tiles = [ms_to_mjai(str(t)) for t in _as_list(d.get("tiles")) if str(t or "")]
        froms = [_as_int(x) for x in _as_list(d.get("froms"))]
        if not kind:
            self.warn(f"跳过无法映射的副露类型 type={d.get('type')}")
            return
        if not tiles:
            return

        called_idx = None
        for i, src in enumerate(froms):
            if src != seat:
                called_idx = i
                break
        if called_idx is None:
            called_idx = len(tiles) - 1
        pai = tiles[called_idx]
        target = froms[called_idx] if called_idx < len(froms) else (seat - 1) % 4
        consumed = [t for i, t in enumerate(tiles) if i != called_idx]
        if kind == "chi" and len(consumed) != 2:
            consumed = (consumed + [pai, pai])[:2]
        if kind == "pon" and len(consumed) != 2:
            consumed = (consumed + [pai, pai])[:2]
        if kind == "daiminkan" and len(consumed) != 3:
            consumed = (consumed + [pai, pai, pai])[:3]

        event = {"type": kind, "actor": seat, "target": target,
                 "pai": pai, "consumed": consumed}
        self.cur.events.append(event)
        self.melds[seat].append({"type": kind, "pai": pai})
        self.last_tsumo.pop(seat, None)
        self.sync_doras(d.get("doras"))

    def an_gang_add_gang(self, d: dict) -> None:
        if self.cur is None:
            return
        seat = _as_int(d.get("seat"))
        pai = ms_to_mjai(str(d.get("tiles") or "")) or "?"
        has_pon = any(m["type"] == "pon" and base_mjai(m["pai"]) == base_mjai(pai)
                      for m in self.melds[seat])
        kind = "kakan" if has_pon else "ankan"
        if kind == "ankan":
            event = {"type": "ankan", "actor": seat, "consumed": [pai] * 4}
        else:
            event = {"type": "kakan", "actor": seat, "pai": pai,
                     "consumed": [pai] * 3}
            self.melds[seat] = [m for m in self.melds[seat]
                                if not (m["type"] == "pon" and base_mjai(m["pai"]) == base_mjai(pai))]
        self.cur.events.append(event)
        self.melds[seat].append({"type": kind, "pai": pai})
        self.sync_doras(d.get("doras"))

    def hule(self, d: dict) -> None:
        if self.cur is None:
            return
        hules = [h for h in _as_list(d.get("hules")) if isinstance(h, dict)]
        delta = [_as_int(x) for x in _as_list(d.get("delta_scores"))]
        scores = [_as_int(x) for x in _as_list(d.get("scores"))]
        gameend = d.get("gameend") or {}
        if not scores and isinstance(gameend, dict):
            scores = [_as_int(x) for x in _as_list(gameend.get("scores"))]
        if not scores:
            old = [_as_int(x) for x in _as_list(d.get("old_scores"))]
            scores = [old[i] + (delta[i] if i < len(delta) else 0) for i in range(4)]

        winners = []
        for h in hules:
            actor = _as_int(h.get("seat"))
            zimo = bool(h.get("zimo"))
            hu_tile = ms_to_mjai(str(h.get("hu_tile") or "")) or (
                self.last_discard[1] if self.last_discard else "?"
            )
            if zimo:
                target = actor
            else:
                # 荣和：回溯最近一次打出和了牌的玩家，比单纯取最后一次打牌更稳
                target = self.last_discard[0] if self.last_discard else actor
                for src_seat, discarded in reversed(self.discard_history):
                    if src_seat != actor and base_mjai(discarded) == base_mjai(hu_tile):
                        target = src_seat
                        break
            event = {"type": "hora", "actor": actor, "target": target}
            if not zimo:
                event["pai"] = hu_tile
            self.cur.events.append(event)
            winners.append({
                "seat": actor, "zimo": zimo, "pai": hu_tile,
                "from": target,
                "fans": [f.get("name") for f in _as_list(h.get("fans"))
                         if isinstance(f, dict) and f.get("name")],
                "fu": _as_int(h.get("fu")),
                "point": _as_int(h.get("point_rong") or h.get("point_zimo_qin")),
                "qinjia": bool(h.get("qinjia")),
                "yiman": bool(h.get("yiman")),
                "hand": [ms_to_mjai(str(t)) for t in _as_list(h.get("hand"))],
            })
        self.finish({"kind": "hora", "winners": winners, "delta": delta}, scores)

    def no_tile(self, d: dict) -> None:
        if self.cur is None:
            return
        players = [p for p in _as_list(d.get("players")) if isinstance(p, dict)]
        score_rows = [s for s in _as_list(d.get("scores")) if isinstance(s, dict)]
        delta = [0, 0, 0, 0]
        for row in score_rows:
            row_delta = [_as_int(x) for x in _as_list(row.get("delta_scores"))]
            if len(row_delta) >= 4:
                # 一条记录就给出四家完整变化，直接采用，避免多条重复累加
                delta = row_delta[:4]
                break
            seat = _as_int(row.get("seat"), -1)
            if 0 <= seat < 4 and row_delta:
                delta[seat] = row_delta[seat] if len(row_delta) > seat else row_delta[0]
        scores = [self.cur.scores[i] + delta[i] for i in range(4)]
        tenpai = [bool(p.get("tingpai")) for p in players][:4]
        reason = "流局满贯" if d.get("liujumanguan") else "荒牌平局"
        self.cur.events.append({"type": "ryukyoku"})
        self.finish({"kind": "ryukyoku", "reason": reason,
                     "delta": delta, "tenpai": tenpai}, scores)

    def liu_ju(self, d: dict) -> None:
        if self.cur is None:
            return
        reason = _LIUJU_REASONS.get(_as_int(d.get("type")), "途中流局")
        self.cur.events.append({"type": "ryukyoku"})
        self.finish({"kind": "ryukyoku", "reason": reason,
                     "delta": [0, 0, 0, 0], "tenpai": []},
                    list(self.cur.scores))


def build_game(native: dict, ref: RecordRef) -> Game:
    """把原生牌谱 JSON 归一化为 Game。"""
    if not isinstance(native, dict):
        raise ConvertError("内部错误：牌谱 JSON 不是对象")
    head = native.get("head") or {}
    if not isinstance(head, dict):
        head = {}
    entries, version, _source = _extract_stream(native)
    if not entries:
        raise ConvertError("牌谱里没有可解析的 Record* 记录")

    player_count = _detect_player_count(native, entries)
    if player_count != 4:
        raise OnlyFourPlayer(
            f"检测到 {player_count} 人麻将牌谱；本工具只处理四人麻将"
        )
    if any(name == "RecordBaBei" for name, _, _ in entries):
        raise OnlyFourPlayer("检测到「拔北」记录（三人麻将）；本工具只处理四人麻将")

    accounts = [a for a in _as_list(head.get("accounts")) if isinstance(a, dict)]
    # 雀魂 head.accounts 的数组顺序不是座位顺序：每个 account 自带 seat 字段，
    # 必须按 seat 归位，否则南/北家的名字会互换，界面上就出现「手牌和玩家对不上」。
    names = ["" for _ in range(4)]
    used_seats: set[int] = set()
    for a in accounts:
        seat = _as_int(a.get("seat"), -1)
        if 0 <= seat < 4 and seat not in used_seats:
            names[seat] = str(a.get("nickname") or f"玩家{seat + 1}")
            used_seats.add(seat)
    for i in range(4):
        if not names[i]:
            names[i] = f"玩家{i + 1}"

    warnings: list[str] = []
    builder = _Builder(warnings)
    known = {
        "RecordNewRound", "RecordDealTile", "RecordDiscardTile",
        "RecordChiPengGang", "RecordAnGangAddGang", "RecordHule",
        "RecordNoTile", "RecordLiuJu",
    }
    for name, data, user_input in entries:
        if not isinstance(data, dict):
            continue
        if name == "RecordNewRound":
            builder.new_round(data)
        elif name == "RecordDealTile":
            builder.deal_tile(data)
        elif name == "RecordDiscardTile":
            builder.discard_tile(data, user_input)
        elif name == "RecordChiPengGang":
            builder.chi_peng_gang(data)
        elif name == "RecordAnGangAddGang":
            builder.an_gang_add_gang(data)
        elif name == "RecordHule":
            builder.hule(data)
        elif name == "RecordNoTile":
            builder.no_tile(data)
        elif name == "RecordLiuJu":
            builder.liu_ju(data)
        elif name.startswith("Record") and name not in known:
            if name not in ("RecordHuleXueZhanMid", "RecordHuleXueZhanEnd",
                            "RecordGangResult", "RecordGangResultEnd",
                            "RecordChangeTile", "RecordSelectGap",
                            "RecordNewCard", "RecordRevealTile",
                            "RecordUnveilTile", "RecordLockTile",
                            "RecordFillAwaitingTiles"):
                builder.warn(f"已跳过未识别记录 {name}")

    if builder.cur is not None:
        builder.warn("牌谱最后一局缺少结束记录，已按流局补全")
        builder.finish({"kind": "ryukyoku", "reason": "记录不完整"},
                       list(builder.cur.scores))
    if not builder.kyokus:
        raise ConvertError("牌谱里没有找到任何一局（RecordNewRound）")

    final = list(builder.kyokus[-1].result_scores) or [25000] * 4
    result = head.get("result") or {}
    if not final and isinstance(result, dict):
        players = _as_list(result.get("players"))
        if players:
            by_seat = {}
            for p in players:
                if isinstance(p, dict):
                    by_seat[_as_int(p.get("seat"), -1)] = _as_int(p.get("part_point_1"), 25000)
            if any(0 <= s < 4 for s in by_seat):
                final = [by_seat.get(s, 25000) for s in range(4)]
            else:
                final = [_as_int(p.get("part_point_1"), 25000) for p in players[:4]
                         if isinstance(p, dict)]
    while len(final) < 4:
        final.append(25000)

    return Game(
        ref=ref, head=head, accounts=accounts, names=names,
        kyokus=builder.kyokus, version=version,
        final_scores=final[:4], warnings=warnings,
    )


def game_summary(game: Game) -> dict:
    return {
        "uuid": game.ref.uuid,
        "server": game.ref.server_label,
        "anonymous": game.ref.anonymous,
        "version": game.version,
        "players": game.names,
        "view_seat": game.view_seat,
        "view_name": game.names[game.view_seat] if game.names else "",
        "kyoku_count": len(game.kyokus),
        "event_count": game.event_count,
        "final_scores": game.final_scores,
        "kyokus": [
            {"label": k.label, "oya": k.oya, "dora_markers": k.dora_markers,
             "result": (k.result or {}).get("kind"),
             "reason": (k.result or {}).get("reason"),
             "events": len(k.events)}
            for k in game.kyokus
        ],
        "warnings": game.warnings,
    }
