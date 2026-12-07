"""Native Lucas Chess Swiss Tournament (.swiss) model compatible with Code.Swiss.Swiss."""

from __future__ import annotations

import collections
import math
import random
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..catalog.engines import EngineSpec
from ..compat.elo import fide_elo
from ..compat.game_codec import (
    RESULT_DRAW,
    RESULT_WIN_BLACK,
    RESULT_WIN_WHITE,
    GameRecord,
)
from ..compat.huella import huella, valid_filename
from ..compat.pickle_compat import dumps_lucas, loads_lucas
from ..compat.sql_store import DictSQL, integrity_check, list_tables
from ..paths import LucasPaths
from . import ENGINE_TYPE, HUMAN_TYPE, MatchTask

MIN_ELO = 10


def default_swiss_rounds(n_opponents: int) -> int:
    return math.ceil(math.log2(n_opponents)) if n_opponents > 0 else 0


def _swiss_opp_name(op_dic: dict[str, Any]) -> str:
    if op_dic.get("TYPE") == HUMAN_TYPE:
        inner = op_dic.get("ELEMENT") or {}
        return str(inner.get("NAME", "Human"))
    eng = loads_lucas(op_dic["ELEMENT"])
    if eng.get("_name"):
        return str(eng["_name"])
    ver = eng.get("version") or ""
    key = str(eng.get("key", ""))
    return f"{key.capitalize()} {ver}".strip() if ver else key.capitalize()


def _swiss_opp_elo(op_dic: dict[str, Any]) -> int:
    if op_dic.get("TYPE") == HUMAN_TYPE:
        inner = op_dic.get("ELEMENT") or {}
        return int(inner.get("ELO", 1200) or 1200)
    eng = loads_lucas(op_dic["ELEMENT"])
    return int(eng.get("elo", 0) or 0)


def _swiss_opp_engine(op_dic: dict[str, Any]) -> dict[str, Any] | None:
    if op_dic.get("TYPE") != ENGINE_TYPE:
        return None
    return loads_lucas(op_dic["ELEMENT"])


@dataclass
class SwissSummary:
    name: str
    path: Path
    mtime: float
    num_opponents: int
    max_rounds: int
    current_round: int
    matches_done: int
    matches_total: int


class SwissModel:
    """Reads, creates, pairs, runs, and advances native Lucas Chess .swiss files."""

    def __init__(self, paths: LucasPaths, name_or_path: str | Path):
        self.paths = paths
        p = Path(name_or_path)
        if p.suffix.lower() == ".swiss" and p.is_absolute():
            self.path = p
            self.name = p.stem
        else:
            clean = name_or_path if isinstance(name_or_path, str) else name_or_path.stem
            if clean.lower().endswith(".swiss"):
                clean = clean[:-6]
            self.name = clean
            self.path = paths.folder_swisses() / f"{clean}.swiss"

    @classmethod
    def list_all(cls, paths: LucasPaths) -> list[SwissSummary]:
        folder = paths.folder_swisses()
        if not folder.is_dir():
            return []
        items: list[SwissSummary] = []
        for entry in folder.iterdir():
            if entry.is_file() and entry.name.lower().endswith(".swiss"):
                try:
                    m = cls(paths, entry)
                    cfg = m.get_config()
                    opps = cfg.get("SAVED_OPPONENTS") or []
                    max_r = int(cfg.get("NUM_MATCHDAYS") or 0) or default_swiss_rounds(len(opps))
                    cur_r, done, total = m.progress()
                    items.append(
                        SwissSummary(
                            name=entry.stem,
                            path=entry,
                            mtime=entry.stat().st_mtime,
                            num_opponents=len(opps),
                            max_rounds=max_r,
                            current_round=cur_r,
                            matches_done=done,
                            matches_total=total,
                        )
                    )
                except Exception:
                    continue
        items.sort(key=lambda x: x.mtime, reverse=True)
        return items

    @classmethod
    def create(
        cls,
        paths: LucasPaths,
        name: str,
        engines: list[EngineSpec],
        rounds: int = 0,
        minutes: float = 10.0,
        seconds_per_move: int = 0,
        score_win: float = 3.0,
        score_draw: float = 1.0,
        score_lost: float = 0.0,
        score_byes: float = 0.0,
        resign: int = 350,
        draw_min_ply: int = 80,
        draw_range: int = 10,
        book: str | None = None,
        book_rr: str = "au",
        book_depth: int = 0,
        move_evaluator: str = "stockfish",
        adjudicator_time: float = 5.0,
        overwrite: bool = False,
    ) -> "SwissModel":
        clean_name = valid_filename(name)
        if not clean_name:
            raise ValueError("Swiss tournament name cannot be empty")
        if len(engines) < 3:
            raise ValueError("Swiss tournament requires at least 3 engines")

        model = cls(paths, clean_name)
        if model.path.exists():
            if not overwrite:
                raise FileExistsError(f"Swiss '{clean_name}' already exists at {model.path}")
            model.path.unlink()
        wf = Path(f"{model.path}.work")
        if wf.exists():
            wf.unlink()

        sorted_engs = sorted(engines, key=lambda e: (e.elo, e.name.lower()))
        tiebreaks = list(range(len(sorted_engs)))
        random.shuffle(tiebreaks)

        saved_opponents: list[dict[str, Any]] = []
        for tb, spec in zip(tiebreaks, sorted_engs):
            saved_opponents.append(
                {
                    "TYPE": ENGINE_TYPE,
                    "XID": huella(),
                    "ELEMENT": dumps_lucas(spec.to_engine_dict()),
                    "TIEBREAK": tb,
                }
            )

        num_matchdays = int(rounds) if rounds and rounds > 0 else default_swiss_rounds(len(saved_opponents))
        data = {
            "RESIGN": int(resign),
            "SLOW_PIECES": False,
            "DRAW_MIN_PLY": int(draw_min_ply),
            "DRAW_RANGE": int(draw_range),
            "ADJUDICATOR_ACTIVE": True,
            "adjudicator": str(move_evaluator or "stockfish"),
            "ADJUDICATOR_TIME": float(adjudicator_time),
            "TIME_ENGINE_HUMAN": (15.0, 6),
            "TIME_ENGINE_ENGINE": (float(minutes), int(seconds_per_move)),
            "SAVED_OPPONENTS": saved_opponents,
            "CURRENT_NUM_SEASON": None,
            "SCORE_WIN": float(score_win),
            "SCORE_DRAW": float(score_draw),
            "SCORE_LOST": float(score_lost),
            "SCORE_BYES": float(score_byes),
            "NUM_MATCHDAYS": num_matchdays,
            "TIME_ADDED_HUMAN": 0.0,
            "BOOK": book,
            "BOOK_RR": str(book_rr or "au"),
            "BOOK_DEPTH": int(book_depth),
        }
        with DictSQL(model.path, "SWISS", readonly=False) as db:
            for k, v in data.items():
                db.set(k, v, commit=False)
            db.commit()
        return model

    def exists(self) -> bool:
        return self.path.is_file()

    def delete(self) -> None:
        if self.path.exists():
            self.path.unlink()
        wf = Path(f"{self.path}.work")
        if wf.exists():
            wf.unlink()

    def check_integrity(self) -> str:
        return integrity_check(self.path)

    def get_config(self) -> dict[str, Any]:
        with DictSQL(self.path, "SWISS", readonly=True) as db:
            return db.as_dictionary()

    def _save_config_keys(self, updates: dict[str, Any]) -> None:
        with DictSQL(self.path, "SWISS", readonly=False) as db:
            for k, v in updates.items():
                db.set(k, v, commit=False)
            db.commit()

    def opponents_by_xid(self) -> dict[str, dict[str, Any]]:
        cfg = self.get_config()
        return {str(o["XID"]): o for o in (cfg.get("SAVED_OPPONENTS") or [])}

    def max_rounds(self) -> int:
        cfg = self.get_config()
        n = int(cfg.get("NUM_MATCHDAYS") or 0)
        return n if n > 0 else default_swiss_rounds(len(cfg.get("SAVED_OPPONENTS") or []))

    def _compute_state(
        self, season_num: int
    ) -> tuple[dict[str, dict[str, Any]], list[list[dict[str, Any]]], dict[str, int]]:
        cfg = self.get_config()
        opp_map = self.opponents_by_xid()
        score_win = float(cfg.get("SCORE_WIN", 3.0))
        score_draw = float(cfg.get("SCORE_DRAW", 1.0))
        score_lost = float(cfg.get("SCORE_LOST", 0.0))
        score_byes = float(cfg.get("SCORE_BYES", 0.0))

        with DictSQL(self.path, f"SEASON_{season_num}", readonly=True) as dbs:
            li_matchdays: list[list[dict[str, Any]]] = dbs.get("LI_MATCHSDAYS") or []
            dic_init_elos: dict[str, int] = dbs.get("DIC_INIT_ELOS") or {}

        state: dict[str, dict[str, Any]] = {}
        for xid, op in opp_map.items():
            ini_elo = int(dic_init_elos.get(xid, _swiss_opp_elo(op)))
            state[xid] = {
                "XID": xid,
                "name": _swiss_opp_name(op),
                "TIEBREAK": int(op.get("TIEBREAK", 0)),
                "INI_ELO": ini_elo,
                "ACT_ELO": ini_elo,
                "PLW": 0,
                "PLB": 0,
                "byes": 0,
                "li_win": [],
                "li_draw": [],
                "li_lost": [],
                "last_side": None,
            }

        for day in li_matchdays:
            played_in_day: set[str] = set()
            for m in day:
                xw = str(m["XID_WHITE"])
                xb = str(m["XID_BLACK"])
                played_in_day.add(xw)
                played_in_day.add(xb)
                res = m.get("RESULT")
                if not res or xw not in state or xb not in state:
                    continue
                sw, sb = state[xw], state[xb]
                sw["PLW"] += 1
                sb["PLB"] += 1
                sw["last_side"] = True
                sb["last_side"] = False
                if res == RESULT_WIN_WHITE:
                    sw["li_win"].append(xb)
                    sb["li_lost"].append(xw)
                    rw, rb = 1, -1
                elif res == RESULT_WIN_BLACK:
                    sw["li_lost"].append(xb)
                    sb["li_win"].append(xw)
                    rw, rb = -1, 1
                elif res == RESULT_DRAW:
                    sw["li_draw"].append(xb)
                    sb["li_draw"].append(xw)
                    rw, rb = 0, 0
                else:
                    continue
                ew_old, eb_old = sw["ACT_ELO"], sb["ACT_ELO"]
                sw["ACT_ELO"] = max(MIN_ELO, ew_old + fide_elo(ew_old, eb_old, rw))
                sb["ACT_ELO"] = max(MIN_ELO, eb_old + fide_elo(eb_old, ew_old, rb))
            for xid, st in state.items():
                if xid not in played_in_day:
                    st["byes"] += 1

        for st in state.values():
            st["PL"] = st["PLW"] + st["PLB"]
            st["WIN"] = len(st["li_win"])
            st["DRAW"] = len(st["li_draw"])
            st["LOST"] = len(st["li_lost"])
            st["PTS"] = (
                st["WIN"] * score_win
                + st["DRAW"] * score_draw
                + st["LOST"] * score_lost
                + st["byes"] * score_byes
            )

        # Sonneborn-Berger / Buchholz style tiebreak matching Opponent.key_order
        for st in state.values():
            sb_score = sum(state[o]["PTS"] for o in st["li_win"] if o in state) + 0.5 * sum(
                state[o]["PTS"] for o in st["li_draw"] if o in state
            )
            st["SB"] = sb_score

        return state, li_matchdays, dic_init_elos

    def _generate_next_matchday(
        self,
        state: dict[str, dict[str, Any]],
        existing_matchdays: list[list[dict[str, Any]]],
    ) -> list[dict[str, Any]]:
        """Generate Swiss pairings avoiding rematches and balancing colors."""
        played_pairs: set[frozenset[str]] = set()
        for day in existing_matchdays:
            for m in day:
                played_pairs.add(frozenset((str(m["XID_WHITE"]), str(m["XID_BLACK"]))))

        players = list(state.values())
        if not existing_matchdays:
            # Round 1: sort by Elo descending, pair top half vs bottom half (or adjacent with slight shuffle within ties)
            players.sort(key=lambda p: (p["ACT_ELO"], p["TIEBREAK"]), reverse=True)
        else:
            players.sort(
                key=lambda p: (p["PTS"], p["SB"], p["WIN"], p["ACT_ELO"], p["TIEBREAK"]),
                reverse=True,
            )

        # Assign bye if odd number of participants (prefer lowest-ranked with fewest byes)
        active = list(players)
        if len(active) % 2 == 1:
            bye_candidates = sorted(
                active, key=lambda p: (p["byes"], p["PTS"], p["ACT_ELO"])
            )
            bye_player = bye_candidates[0]
            active = [p for p in active if p["XID"] != bye_player["XID"]]

        # Backtracking Swiss pairing that avoids rematches when possible
        used: set[str] = set()
        paired: list[tuple[dict[str, Any], dict[str, Any]]] = []

        def backtrack(rem: list[dict[str, Any]], allow_rematch: bool) -> bool:
            if not rem:
                return True
            p1 = rem[0]
            rest = rem[1:]
            # In Round 1, prefer top-half vs bottom-half split
            if not existing_matchdays:
                half = len(rem) // 2
                order = list(range(half - 1, len(rest))) + list(range(0, max(0, half - 1)))
            else:
                order = list(range(len(rest)))
            for idx in order:
                p2 = rest[idx]
                if not allow_rematch and frozenset((p1["XID"], p2["XID"])) in played_pairs:
                    continue
                paired.append((p1, p2))
                next_rem = rest[:idx] + rest[idx + 1 :]
                if backtrack(next_rem, allow_rematch):
                    return True
                paired.pop()
            return False

        if not backtrack(active, allow_rematch=False):
            paired.clear()
            backtrack(active, allow_rematch=True)

        matches: list[dict[str, Any]] = []
        for p1, p2 in paired:
            # Balance White vs Black counts
            diff1 = p1["PLW"] - p1["PLB"]
            diff2 = p2["PLW"] - p2["PLB"]
            if diff1 < diff2:
                w, b = p1, p2
            elif diff2 < diff1:
                w, b = p2, p1
            elif p1["last_side"] is False and p2["last_side"] is not False:
                w, b = p1, p2
            elif p2["last_side"] is False and p1["last_side"] is not False:
                w, b = p2, p1
            else:
                w, b = (p1, p2) if random.random() < 0.5 else (p2, p1)
            matches.append(
                {
                    "XID": huella(),
                    "XID_WHITE": w["XID"],
                    "XID_BLACK": b["XID"],
                    "RESULT": None,
                }
            )
        return matches

    def ensure_current_season(self) -> int:
        cfg = self.get_config()
        cur = cfg.get("CURRENT_NUM_SEASON")
        if cur is not None and f"SEASON_{cur}" in list_tables(self.path):
            # Ensure at least Round 1 exists
            with DictSQL(self.path, f"SEASON_{cur}", readonly=False) as dbs:
                days = dbs.get("LI_MATCHSDAYS") or []
                if not days:
                    state, _, _ = self._compute_state(int(cur))
                    days = [self._generate_next_matchday(state, [])]
                    dbs.set("LI_MATCHSDAYS", days, commit=True)
            return int(cur)

        opp_map = self.opponents_by_xid()
        dic_init_elos = {xid: _swiss_opp_elo(op) for xid, op in opp_map.items()}
        with DictSQL(self.path, "SEASON_0", readonly=False) as dbs:
            dbs.set("CURRENT_JOURNEY", 0, commit=False)
            dbs.set("STOP_WORK_JOURNEY", False, commit=False)
            dbs.set("DIC_INIT_ELOS", dic_init_elos, commit=False)
            dbs.set("LI_MATCHSDAYS", [], commit=False)
            dbs.commit()

        state, _, _ = self._compute_state(0)
        round1 = self._generate_next_matchday(state, [])
        with DictSQL(self.path, "SEASON_0", readonly=False) as dbs:
            dbs.set("LI_MATCHSDAYS", [round1], commit=True)
        self._save_config_keys({"CURRENT_NUM_SEASON": 0})
        return 0

    def progress(self) -> tuple[int, int, int]:
        cfg = self.get_config()
        cur_s = cfg.get("CURRENT_NUM_SEASON")
        if cur_s is None or f"SEASON_{cur_s}" not in list_tables(self.path):
            return 0, 0, 0
        with DictSQL(self.path, f"SEASON_{cur_s}", readonly=True) as dbs:
            days = dbs.get("LI_MATCHSDAYS") or []
        done = sum(1 for d in days for m in d if m.get("RESULT") is not None)
        total = sum(len(d) for d in days)
        return len(days), done, total

    def standings(self, season_num: int | None = None) -> list[dict[str, Any]]:
        cfg = self.get_config()
        s_num = cfg.get("CURRENT_NUM_SEASON") if season_num is None else season_num
        opp_map = self.opponents_by_xid()
        if s_num is None or f"SEASON_{s_num}" not in list_tables(self.path):
            rows = [
                {
                    "ORDER": i + 1,
                    "XID": xid,
                    "name": _swiss_opp_name(op),
                    "PL": 0,
                    "PLW": 0,
                    "PLB": 0,
                    "PTS": 0.0,
                    "WIN": 0,
                    "DRAW": 0,
                    "LOST": 0,
                    "SB": 0.0,
                    "INI_ELO": _swiss_opp_elo(op),
                    "ACT_ELO": _swiss_opp_elo(op),
                }
                for i, (xid, op) in enumerate(
                    sorted(opp_map.items(), key=lambda kv: -_swiss_opp_elo(kv[1]))
                )
            ]
            return rows

        state, _, _ = self._compute_state(int(s_num))
        rows = list(state.values())
        rows.sort(
            key=lambda p: (p["PTS"], p["SB"], p["WIN"], p["ACT_ELO"], p["TIEBREAK"]),
            reverse=True,
        )
        for idx, r in enumerate(rows, 1):
            r["ORDER"] = idx
        return rows

    def crosstable(self, season_num: int | None = None) -> tuple[list[str], dict[tuple[str, str], list[str]]]:
        cfg = self.get_config()
        s_num = cfg.get("CURRENT_NUM_SEASON") if season_num is None else season_num
        if s_num is None or f"SEASON_{s_num}" not in list_tables(self.path):
            return [], {}
        opp_map = self.opponents_by_xid()
        rows = self.standings(int(s_num))
        ordered_xids = [r["XID"] for r in rows]
        name_map = {xid: _swiss_opp_name(opp_map[xid]) for xid in ordered_xids if xid in opp_map}
        names = [name_map[xid] for xid in ordered_xids if xid in name_map]
        _, days, _ = self._compute_state(int(s_num))
        mat: dict[tuple[str, str], list[str]] = collections.defaultdict(list)
        for day in days:
            for m in day:
                res = m.get("RESULT")
                xw, xb = str(m["XID_WHITE"]), str(m["XID_BLACK"])
                if not res or xw not in name_map or xb not in name_map:
                    continue
                nw, nb = name_map[xw], name_map[xb]
                if res == RESULT_WIN_WHITE:
                    mat[(nw, nb)].append("1")
                    mat[(nb, nw)].append("0")
                elif res == RESULT_WIN_BLACK:
                    mat[(nw, nb)].append("0")
                    mat[(nb, nw)].append("1")
                elif res == RESULT_DRAW:
                    mat[(nw, nb)].append("½")
                    mat[(nb, nw)].append("½")
        return names, dict(mat)

    def pending_tasks(self) -> list[MatchTask]:
        s_num = self.ensure_current_season()
        cfg = self.get_config()
        opp_map = self.opponents_by_xid()
        with DictSQL(self.path, f"SEASON_{s_num}", readonly=True) as dbs:
            days: list[list[dict[str, Any]]] = dbs.get("LI_MATCHSDAYS") or []
        if not days:
            return []
        last_idx = len(days) - 1
        time_ee = cfg.get("TIME_ENGINE_ENGINE") or (3.0, 0)
        minutes, inc = float(time_ee[0]), float(time_ee[1])
        book_val = cfg.get("BOOK")
        if book_val in ("", "-", "*"):
            book_val = None

        tasks: list[MatchTask] = []
        for m in days[last_idx]:
            if m.get("RESULT") is not None:
                continue
            ow = opp_map.get(str(m["XID_WHITE"]))
            ob = opp_map.get(str(m["XID_BLACK"]))
            if not ow or not ob:
                continue
            ew = _swiss_opp_engine(ow)
            eb = _swiss_opp_engine(ob)
            if ew is None or eb is None:
                continue
            tasks.append(
                MatchTask(
                    kind="swiss",
                    event_name=self.name,
                    match_id=str(m["XID"]),
                    white_id=str(m["XID_WHITE"]),
                    black_id=str(m["XID_BLACK"]),
                    white_name=_swiss_opp_name(ow),
                    black_name=_swiss_opp_name(ob),
                    white_elo=_swiss_opp_elo(ow),
                    black_elo=_swiss_opp_elo(ob),
                    white_engine=ew,
                    black_engine=eb,
                    minutes=minutes,
                    seconds_per_move=inc,
                    book_path=book_val,
                    book_rr=str(cfg.get("BOOK_RR") or "au"),
                    book_depth=int(cfg.get("BOOK_DEPTH", 0) or 0),
                    resign=int(cfg.get("RESIGN", 350) or 0),
                    draw_min_ply=int(cfg.get("DRAW_MIN_PLY", 80) or 0),
                    draw_range=int(cfg.get("DRAW_RANGE", 10) or 0),
                    adjudicator_active=(int(cfg.get("RESIGN", 0) or 0) > 0 or int(cfg.get("DRAW_RANGE", 0) or 0) > 0),
                    move_evaluator=str(cfg.get("adjudicator") or "stockfish"),
                    adjudicator_time=float(cfg.get("ADJUDICATOR_TIME", 5.0) or 5.0),
                    round_label=f"R{last_idx + 1}/{self.max_rounds()}",
                )
            )
        return tasks

    def record_game_done(self, match_id: str, game_record: GameRecord) -> bool:
        s_num = self.ensure_current_season()
        table = f"SEASON_{s_num}"
        with DictSQL(self.path, table, readonly=False) as dbs:
            days = dbs.get("LI_MATCHSDAYS") or []
            found = False
            for day in days:
                for m in day:
                    if str(m.get("XID")) == match_id:
                        m["RESULT"] = game_record.result
                        found = True
                        break
                if found:
                    break
            if not found:
                return False
            dbs.set(match_id, game_record.to_lucas_bytes(), commit=False)
            dbs.set("LI_MATCHSDAYS", days, commit=False)
            dbs.commit()
        return True

    def advance_if_ready(self) -> tuple[bool, str]:
        """Generate the next Swiss round if current round has finished and rounds remain."""
        s_num = self.ensure_current_season()
        if self.pending_tasks():
            return False, "Current Swiss round still has pending matches"
        state, days, _ = self._compute_state(s_num)
        max_r = self.max_rounds()
        if len(days) >= max_r:
            return False, f"Swiss tournament completed ({len(days)}/{max_r} rounds)"
        next_day = self._generate_next_matchday(state, days)
        days.append(next_day)
        with DictSQL(self.path, f"SEASON_{s_num}", readonly=False) as dbs:
            dbs.set("LI_MATCHSDAYS", days, commit=False)
            dbs.set("CURRENT_JOURNEY", len(days) - 1, commit=False)
            dbs.commit()
        return True, f"Generated Swiss Round {len(days)}/{max_r} ({len(next_day)} matches)"

    def finished_games_summary(self, season_num: int | None = None, limit: int | None = None) -> list[dict[str, Any]]:
        cfg = self.get_config()
        s_num = cfg.get("CURRENT_NUM_SEASON") if season_num is None else season_num
        if s_num is None or f"SEASON_{s_num}" not in list_tables(self.path):
            return []
        opp_map = self.opponents_by_xid()
        _, days, _ = self._compute_state(int(s_num))
        items: list[dict[str, Any]] = []
        with DictSQL(self.path, f"SEASON_{s_num}", readonly=True) as dbs:
            idx = 0
            for j_idx, day in enumerate(days):
                for m in day:
                    if not m.get("RESULT"):
                        continue
                    idx += 1
                    xid = str(m["XID"])
                    blob = dbs.get(xid)
                    term, plies, opening = "UN", 0, ""
                    if isinstance(blob, (bytes, memoryview)):
                        try:
                            gr = GameRecord.from_lucas_bytes(bytes(blob))
                            term = gr.termination
                            plies = len(gr.moves)
                            opening = gr.tag_dict().get("Opening", "")
                        except Exception:
                            pass
                    items.append(
                        {
                            "index": idx,
                            "xid": xid,
                            "round": f"R{j_idx + 1}",
                            "white": _swiss_opp_name(opp_map[str(m["XID_WHITE"])]),
                            "black": _swiss_opp_name(opp_map[str(m["XID_BLACK"])]),
                            "result": m["RESULT"],
                            "termination": term,
                            "plies": plies,
                            "opening": opening,
                        }
                    )
        items.reverse()
        return items[:limit] if limit is not None else items

    def load_finished_game(self, one_based_index: int, season_num: int | None = None) -> GameRecord:
        cfg = self.get_config()
        s_num = cfg.get("CURRENT_NUM_SEASON") if season_num is None else season_num
        if s_num is None:
            raise ValueError("Swiss tournament has no seasons yet")
        items = list(reversed(self.finished_games_summary(int(s_num))))
        if one_based_index < 1 or one_based_index > len(items):
            raise IndexError(f"Game #{one_based_index} out of range (1..{len(items)})")
        xid = items[one_based_index - 1]["xid"]
        with DictSQL(self.path, f"SEASON_{s_num}", readonly=True) as dbs:
            blob = dbs.get(xid)
        if not blob:
            raise ValueError(f"No saved game blob for match {xid}")
        return GameRecord.from_lucas_bytes(bytes(blob))

    def export_pgn(self, out_path: str | Path, season_num: int | None = None) -> int:
        cfg = self.get_config()
        s_num = cfg.get("CURRENT_NUM_SEASON") if season_num is None else season_num
        if s_num is None:
            return 0
        items = list(reversed(self.finished_games_summary(int(s_num))))
        out = Path(out_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        count = 0
        with DictSQL(self.path, f"SEASON_{s_num}", readonly=True) as dbs, out.open("w", encoding="utf-8") as f:
            for item in items:
                blob = dbs.get(item["xid"])
                if not blob:
                    continue
                gr = GameRecord.from_lucas_bytes(bytes(blob))
                f.write(gr.to_pgn())
                f.write("\n\n")
                count += 1
        return count
