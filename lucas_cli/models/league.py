"""Native Lucas Chess League (.league) model compatible with Code.Leagues.Leagues."""

from __future__ import annotations

import collections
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

DEFAULT_ELO_WEIGHTING: dict[str, Any] = {
    "enabled": True,
    "scale": 400.0,
    "underdog_bonus": 0.50,
    "favorite_discount": 0.25,
    "underdog_loss_max": 0.10,
}


def compute_weighted_match_points(
    player_elo: int,
    opponent_elo: int,
    outcome: int,
    score_win: float,
    score_draw: float,
    score_lost: float,
    weighting: dict[str, Any] | None,
) -> float:
    """Compute opponent-strength-weighted points for a single match.

    outcome: +1 = win, 0 = draw, -1 = loss.
    When enabled:
    - Equal Elo (delta = 0): exact base points (3 / 1 / 0).
    - Lower Elo vs Higher Elo (delta > 0, underdog):
        Win/Draw multiplied by (1 + underdog_bonus * min(1, delta / scale)) -> up to 1.50x (4.50 / 1.50).
        Loss gets small resilience credit underdog_loss_max * min(1, delta / scale) -> up to +0.10.
    - Higher Elo vs Lower Elo (delta < 0, favorite):
        Win/Draw multiplied by (1 - favorite_discount * min(1, |delta| / scale)) -> down to 0.75x (2.25 / 0.75).
        Loss stays at base score_lost (0.00).
    """
    base = score_win if outcome == 1 else (score_draw if outcome == 0 else score_lost)
    if not weighting or not weighting.get("enabled"):
        return float(base)

    scale = max(50.0, float(weighting.get("scale", 400.0)))
    u_bonus = float(weighting.get("underdog_bonus", 0.50))
    f_disc = float(weighting.get("favorite_discount", 0.25))
    u_loss_max = float(weighting.get("underdog_loss_max", 0.10))

    delta = float(opponent_elo) - float(player_elo)
    gap = min(1.0, abs(delta) / scale)

    if outcome in (1, 0):
        mult = (1.0 + u_bonus * gap) if delta >= 0 else (1.0 - f_disc * gap)
        return round(float(base) * mult, 4)

    if delta > 0 and u_loss_max > 0.0:
        if base > 0.0:
            return round(float(base) * (1.0 + u_bonus * gap), 4)
        return round(u_loss_max * gap, 4)
    return float(base)


def _create_league_journeys(paths: LucasPaths, num_opponents: int) -> list[list[tuple[int, int]]]:
    """Build single Round-Robin journeys using Resources/IntFiles/RoundRobin.sqlite."""
    if num_opponents < 2:
        return []
    rr_path = paths.path_resource("IntFiles", "RoundRobin.sqlite")
    if 3 <= num_opponents <= 128 and rr_path.is_file():
        with DictSQL(rr_path, "Data", readonly=True) as db:
            entry = db.get(str(num_opponents))
        if isinstance(entry, dict) and entry.get("LI_JOURNEYS"):
            return entry["LI_JOURNEYS"]

    # Fallback circle method for N=2 or N>128
    players: list[int | None] = list(range(num_opponents))
    if num_opponents % 2 == 1:
        players.append(None)
    m = len(players)
    ring = list(players)
    journeys: list[list[tuple[int, int]]] = []
    for rnd in range(m - 1):
        day: list[tuple[int, int]] = []
        for i in range(m // 2):
            a = ring[i]
            b = ring[m - 1 - i]
            if a is not None and b is not None:
                day.append((a, b) if (rnd + i) % 2 == 0 else (b, a))
        journeys.append(day)
        ring = [ring[0]] + [ring[-1]] + ring[1:-1]
    return journeys


def _opponent_name(op_dic: dict[str, Any]) -> str:
    if op_dic.get("TYPE") == HUMAN_TYPE:
        inner = op_dic.get("OPPONENT") or {}
        return str(inner.get("NAME", "Human"))
    eng = loads_lucas(op_dic["OPPONENT"])
    if eng.get("_name"):
        return str(eng["_name"])
    ver = eng.get("version") or ""
    key = str(eng.get("key", ""))
    return f"{key.capitalize()} {ver}".strip() if ver else key.capitalize()


def _opponent_elo(op_dic: dict[str, Any]) -> int:
    if op_dic.get("TYPE") == HUMAN_TYPE:
        inner = op_dic.get("OPPONENT") or {}
        return int(inner.get("ELO", 1200) or 1200)
    eng = loads_lucas(op_dic["OPPONENT"])
    return int(eng.get("elo", 0) or 0)


def _opponent_engine_dict(op_dic: dict[str, Any]) -> dict[str, Any] | None:
    if op_dic.get("TYPE") != ENGINE_TYPE:
        return None
    return loads_lucas(op_dic["OPPONENT"])


@dataclass
class LeagueSummary:
    name: str
    path: Path
    mtime: float
    num_opponents: int
    num_divisions: int
    current_season: int | None
    matches_done: int
    matches_total: int


class LeagueModel:
    """Reads, creates, runs, and advances native Lucas Chess .league files."""

    def __init__(self, paths: LucasPaths, name_or_path: str | Path):
        self.paths = paths
        p = Path(name_or_path)
        if p.suffix.lower() == ".league" and p.is_absolute():
            self.path = p
            self.name = p.stem
        else:
            clean = name_or_path if isinstance(name_or_path, str) else name_or_path.stem
            if clean.lower().endswith(".league"):
                clean = clean[:-7]
            self.name = clean
            self.path = paths.folder_leagues() / f"{clean}.league"

    @classmethod
    def list_all(cls, paths: LucasPaths) -> list[LeagueSummary]:
        folder = paths.folder_leagues()
        if not folder.is_dir():
            return []
        items: list[LeagueSummary] = []
        for entry in folder.iterdir():
            if entry.is_file() and entry.name.lower().endswith(".league"):
                try:
                    m = cls(paths, entry)
                    cfg = m.get_config()
                    opps = cfg.get("SAVED_OPPONENTS") or []
                    divs = len({int(o.get("INITIALDIVISION", 0)) for o in opps}) if opps else 0
                    cur_s = cfg.get("CURRENT_NUM_SEASON")
                    done, total = m.season_progress(cur_s) if cur_s is not None else (0, 0)
                    items.append(
                        LeagueSummary(
                            name=entry.stem,
                            path=entry,
                            mtime=entry.stat().st_mtime,
                            num_opponents=len(opps),
                            num_divisions=divs,
                            current_season=cur_s,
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
        divisions: int = 1,
        migration: int = 2,
        minutes: float = 3.0,
        seconds_per_move: int = 0,
        score_win: float = 3.0,
        score_draw: float = 1.0,
        score_lost: float = 0.0,
        resign: int = 350,
        draw_min_ply: int = 80,
        draw_range: int = 10,
        book: str | None = None,
        book_rr: str = "au",
        book_depth: int = 0,
        move_evaluator: str = "stockfish",
        adjudicator_time: float = 5.0,
        overwrite: bool = False,
        division_names: list[str] | None = None,
        division_sizes: list[int] | None = None,
        migrations: list[int] | None = None,
        elo_weighting: dict[str, Any] | None = None,
        continuous_seasons: bool = False,
        init_season: bool = False,
    ) -> "LeagueModel":
        clean_name = valid_filename(name)
        if not clean_name:
            raise ValueError("League name cannot be empty")
        divisions = max(1, min(20, int(divisions)))
        if len(engines) < divisions * 3:
            if divisions == 1 and len(engines) >= 3:
                pass
            else:
                raise ValueError(
                    f"League with {divisions} division(s) needs at least {divisions * 3} engines (got {len(engines)})"
                )

        model = cls(paths, clean_name)
        if model.path.exists():
            if not overwrite:
                raise FileExistsError(f"League '{clean_name}' already exists at {model.path}")
            model.path.unlink()
        work_file = Path(f"{model.path}.work")
        if work_file.exists():
            work_file.unlink()

        # Sort strongest first and distribute across divisions (0 = highest division)
        sorted_engs = sorted(engines, key=lambda e: (-e.elo, e.name.lower()))
        if division_sizes is not None:
            sizes = [int(x) for x in division_sizes]
            if len(sizes) == divisions - 1:
                rem = len(sorted_engs) - sum(sizes)
                if rem < 3:
                    raise ValueError(
                        f"Sisa bot untuk divisi terakhir ({rem}) kurang dari 3 (total={len(sorted_engs)}, sizes={sizes})"
                    )
                sizes.append(rem)
            elif len(sizes) != divisions:
                raise ValueError(
                    f"division_sizes harus berisi {divisions} (atau {divisions - 1}) angka, didapat {sizes}"
                )
            if sum(sizes) != len(sorted_engs):
                raise ValueError(
                    f"Total division_sizes ({sum(sizes)}) tidak sama dengan jumlah engine ({len(sorted_engs)})"
                )
            if any(sz < 3 for sz in sizes):
                raise ValueError(f"Setiap divisi minimal berisi 3 engine (got {sizes})")
        else:
            per_div_base = len(sorted_engs) // divisions
            extra = len(sorted_engs) % divisions
            sizes = [per_div_base + (1 if d < extra else 0) for d in range(divisions)]

        saved_opponents: list[dict[str, Any]] = []
        idx = 0
        for div_idx, count in enumerate(sizes):
            for _ in range(count):
                spec = sorted_engs[idx]
                idx += 1
                saved_opponents.append(
                    {
                        "TYPE": ENGINE_TYPE,
                        "XID": huella(),
                        "OPPONENT": dumps_lucas(spec.to_engine_dict()),
                        "INITIALDIVISION": div_idx,
                    }
                )

        # Validate per-boundary migration counts
        div_sizes = collections.Counter(o["INITIALDIVISION"] for o in saved_opponents)
        if migrations is not None and divisions > 1:
            if len(migrations) != divisions - 1:
                raise ValueError(
                    f"migrations harus berisi {divisions - 1} nilai untuk {divisions} divisi (got {migrations})"
                )
            safe_migrations = [
                max(0, min(int(migrations[d]), div_sizes[d] // 2, div_sizes[d + 1] // 2))
                for d in range(divisions - 1)
            ]
            safe_migration = safe_migrations[0] if safe_migrations else 0
        else:
            min_div_size = min(div_sizes.values())
            safe_migration = min(int(migration), max(0, min_div_size // 2)) if divisions > 1 else 0
            safe_migrations = [safe_migration] * max(0, divisions - 1)

        clean_div_names: list[str] | None = None
        if division_names is not None:
            if len(division_names) != divisions:
                raise ValueError(
                    f"division_names harus berisi {divisions} nama (got {len(division_names)})"
                )
            clean_div_names = [str(n).strip() for n in division_names]

        data: dict[str, Any] = {
            "RESIGN": int(resign),
            "SLOW_PIECES": False,
            "DRAW_MIN_PLY": int(draw_min_ply),
            "DRAW_RANGE": int(draw_range),
            "adjudicator": str(move_evaluator or "stockfish"),
            "ADJUDICATOR_TIME": float(adjudicator_time),
            "TIME_ENGINE_HUMAN": (15.0, 6),
            "TIME_ENGINE_ENGINE": (float(minutes), int(seconds_per_move)),
            "MIGRATION": int(safe_migration),
            "SAVED_OPPONENTS": saved_opponents,
            "CURRENT_NUM_SEASON": None,
            "SCORE_WIN": float(score_win),
            "SCORE_DRAW": float(score_draw),
            "SCORE_LOST": float(score_lost),
            "TIME_ADDED_HUMAN": 0.0,
            "BOOK": book,
            "BOOK_RR": str(book_rr or "au"),
            "BOOK_DEPTH": int(book_depth),
        }
        if clean_div_names is not None:
            data["CUSTOM_DIVISION_NAMES"] = clean_div_names
        if division_sizes is not None:
            data["CUSTOM_DIVISION_SIZES"] = sizes
        if migrations is not None and divisions > 1:
            data["CUSTOM_MIGRATIONS"] = safe_migrations
        if elo_weighting is not None:
            data["CUSTOM_ELO_WEIGHTING"] = dict(elo_weighting)
        if continuous_seasons:
            data["CONTINUOUS_SEASONS"] = True

        with DictSQL(model.path, "LEAGUE", readonly=False) as db:
            for k, v in data.items():
                db.set(k, v, commit=False)
            db.commit()

        if init_season:
            model.ensure_current_season()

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
        with DictSQL(self.path, "LEAGUE", readonly=True) as db:
            return db.as_dictionary()

    def _save_config_keys(self, updates: dict[str, Any]) -> None:
        with DictSQL(self.path, "LEAGUE", readonly=False) as db:
            for k, v in updates.items():
                db.set(k, v, commit=False)
            db.commit()

    def opponents_by_xid(self) -> dict[str, dict[str, Any]]:
        cfg = self.get_config()
        return {str(o["XID"]): o for o in (cfg.get("SAVED_OPPONENTS") or [])}

    def division_names(self, num_divs: int | None = None, cfg: dict[str, Any] | None = None) -> list[str]:
        c = cfg if cfg is not None else self.get_config()
        custom = c.get("CUSTOM_DIVISION_NAMES")
        if num_divs is None:
            opps = c.get("SAVED_OPPONENTS") or []
            num_divs = len({int(o.get("INITIALDIVISION", 0)) for o in opps}) if opps else (len(custom) if custom else 0)
        if isinstance(custom, list) and len(custom) >= num_divs:
            return [str(custom[i]) for i in range(num_divs)]
        return [f"Divisi {i + 1}" for i in range(num_divs)]

    def migrations_list(self, num_divs: int, cfg: dict[str, Any] | None = None) -> list[int]:
        if num_divs <= 1:
            return []
        c = cfg if cfg is not None else self.get_config()
        custom = c.get("CUSTOM_MIGRATIONS")
        if isinstance(custom, list) and len(custom) == num_divs - 1:
            return [int(x) for x in custom]
        base = int(c.get("MIGRATION", 0) or 0)
        return [base] * (num_divs - 1)

    def elo_weighting_config(self, cfg: dict[str, Any] | None = None) -> dict[str, Any] | None:
        c = cfg if cfg is not None else self.get_config()
        w = c.get("CUSTOM_ELO_WEIGHTING")
        if isinstance(w, dict) and w.get("enabled"):
            return w
        return None

    def list_seasons(self) -> list[int]:
        nums = []
        for t in list_tables(self.path):
            if t.startswith("SEASON_"):
                try:
                    nums.append(int(t[7:]))
                except ValueError:
                    pass
        return sorted(nums)

    def _build_division_dict(self, dic_elo_opponents: dict[str, int]) -> dict[str, Any]:
        xids = list(dic_elo_opponents.keys())
        random.shuffle(xids)
        dic_tiebreak = {xid: i for i, xid in enumerate(xids)}
        journeys = _create_league_journeys(self.paths, len(xids))
        li_matchdays: list[list[dict[str, Any]]] = []
        for day in journeys:
            day_matches = []
            for w_idx, b_idx in day:
                day_matches.append(
                    {
                        "XID": huella(),
                        "XID_WHITE": xids[w_idx],
                        "XID_BLACK": xids[b_idx],
                        "RESULT": None,
                    }
                )
            li_matchdays.append(day_matches)
        return {
            "DIC_ELO_OPPONENTS": dict(dic_elo_opponents),
            "DIC_TIEBREAK": dic_tiebreak,
            "LI_MATCHDAYS": li_matchdays,
        }

    def ensure_current_season(self) -> int:
        cfg = self.get_config()
        cur = cfg.get("CURRENT_NUM_SEASON")
        if cur is not None and f"SEASON_{cur}" in list_tables(self.path):
            return int(cur)

        # Create SEASON_0
        opps = cfg.get("SAVED_OPPONENTS") or []
        by_div: dict[int, dict[str, int]] = collections.defaultdict(dict)
        for o in opps:
            div_i = int(o.get("INITIALDIVISION", 0))
            by_div[div_i][str(o["XID"])] = _opponent_elo(o)

        li_divisions = [
            self._build_division_dict(by_div[d]) for d in sorted(by_div.keys())
        ]
        with DictSQL(self.path, "SEASON_0", readonly=False) as dbs:
            dbs.set("CURRENT_JOURNEY", 0, commit=False)
            dbs.set("STOP_WORK_JOURNEY", False, commit=False)
            dbs.set("LI_SAVED_DIVISIONS", li_divisions, commit=False)
            dbs.commit()
        self._save_config_keys({"CURRENT_NUM_SEASON": 0})
        return 0

    def _read_season_data(self, season_num: int) -> dict[str, Any]:
        with DictSQL(self.path, f"SEASON_{season_num}", readonly=True) as dbs:
            return {
                "CURRENT_JOURNEY": int(dbs.get("CURRENT_JOURNEY", 0) or 0),
                "STOP_WORK_JOURNEY": bool(dbs.get("STOP_WORK_JOURNEY", False)),
                "LI_SAVED_DIVISIONS": dbs.get("LI_SAVED_DIVISIONS") or [],
            }

    def season_progress(self, season_num: int | None = None) -> tuple[int, int]:
        cfg = self.get_config()
        s_num = cfg.get("CURRENT_NUM_SEASON") if season_num is None else season_num
        if s_num is None or f"SEASON_{s_num}" not in list_tables(self.path):
            return 0, 0
        sdata = self._read_season_data(int(s_num))
        done = 0
        total = 0
        for div in sdata["LI_SAVED_DIVISIONS"]:
            for day in div.get("LI_MATCHDAYS") or []:
                for m in day:
                    total += 1
                    if m.get("RESULT") is not None:
                        done += 1
        return done, total

    def _compute_division_panel(
        self, div_data: dict[str, Any], cfg: dict[str, Any], opp_map: dict[str, dict[str, Any]]
    ) -> list[dict[str, Any]]:
        score_win = float(cfg.get("SCORE_WIN", 3.0))
        score_draw = float(cfg.get("SCORE_DRAW", 1.0))
        score_lost = float(cfg.get("SCORE_LOST", 0.0))
        weighting = self.elo_weighting_config(cfg)

        dic_elo_init: dict[str, int] = div_data.get("DIC_ELO_OPPONENTS") or {}
        dic_tb: dict[str, int] = div_data.get("DIC_TIEBREAK") or {}
        panel: dict[str, dict[str, Any]] = {}
        for xid, ini_elo in dic_elo_init.items():
            op = opp_map.get(xid)
            panel[xid] = {
                "XID": xid,
                "name": _opponent_name(op) if op else xid,
                "PL": 0,
                "PTS": 0.0,
                "RAW_PTS": 0.0,
                "WIN": 0,
                "DRAW": 0,
                "LOST": 0,
                "TB": int(dic_tb.get(xid, 0)),
                "INI_ELO": int(ini_elo),
                "ACT_ELO": int(ini_elo),
            }

        for day in div_data.get("LI_MATCHDAYS") or []:
            for m in day:
                res = m.get("RESULT")
                if not res:
                    continue
                xw = str(m["XID_WHITE"])
                xb = str(m["XID_BLACK"])
                if xw not in panel or xb not in panel:
                    continue
                pw = panel[xw]
                pb = panel[xb]
                ew_old = pw["ACT_ELO"]
                eb_old = pb["ACT_ELO"]
                pw["PL"] += 1
                pb["PL"] += 1
                if res == RESULT_WIN_WHITE:
                    pw["WIN"] += 1
                    pb["LOST"] += 1
                    pw["RAW_PTS"] += score_win
                    pb["RAW_PTS"] += score_lost
                    rw, rb = 1, -1
                elif res == RESULT_WIN_BLACK:
                    pw["LOST"] += 1
                    pb["WIN"] += 1
                    pw["RAW_PTS"] += score_lost
                    pb["RAW_PTS"] += score_win
                    rw, rb = -1, 1
                elif res == RESULT_DRAW:
                    pw["DRAW"] += 1
                    pb["DRAW"] += 1
                    pw["RAW_PTS"] += score_draw
                    pb["RAW_PTS"] += score_draw
                    rw, rb = 0, 0
                else:
                    continue
                pw["PTS"] += compute_weighted_match_points(
                    ew_old, eb_old, rw, score_win, score_draw, score_lost, weighting
                )
                pb["PTS"] += compute_weighted_match_points(
                    eb_old, ew_old, rb, score_win, score_draw, score_lost, weighting
                )
                pw["ACT_ELO"] = max(MIN_ELO, ew_old + fide_elo(ew_old, eb_old, rw))
                pb["ACT_ELO"] = max(MIN_ELO, eb_old + fide_elo(eb_old, ew_old, rb))

        rows = list(panel.values())
        rows.sort(
            key=lambda x: (
                round(x["PTS"], 4),
                x["WIN"],
                round(x["RAW_PTS"], 4),
                x["ACT_ELO"] - x["INI_ELO"],
                x["TB"],
            ),
            reverse=True,
        )
        for idx, r in enumerate(rows, 1):
            r["ORDER"] = idx
        return rows

    def standings(self, season_num: int | None = None) -> list[list[dict[str, Any]]]:
        cfg = self.get_config()
        s_num = cfg.get("CURRENT_NUM_SEASON") if season_num is None else season_num
        opp_map = self.opponents_by_xid()
        if s_num is None or f"SEASON_{s_num}" not in list_tables(self.path):
            # Preview initial divisions before season 0 starts
            by_div: dict[int, dict[str, int]] = collections.defaultdict(dict)
            for xid, o in opp_map.items():
                by_div[int(o.get("INITIALDIVISION", 0))][xid] = _opponent_elo(o)
            out = []
            for d in sorted(by_div.keys()):
                rows = [
                    {
                        "ORDER": i + 1,
                        "XID": xid,
                        "name": _opponent_name(opp_map[xid]),
                        "PL": 0,
                        "PTS": 0.0,
                        "RAW_PTS": 0.0,
                        "WIN": 0,
                        "DRAW": 0,
                        "LOST": 0,
                        "TB": 0,
                        "INI_ELO": elo,
                        "ACT_ELO": elo,
                    }
                    for i, (xid, elo) in enumerate(
                        sorted(by_div[d].items(), key=lambda kv: -kv[1])
                    )
                ]
                out.append(rows)
            return out

        sdata = self._read_season_data(int(s_num))
        return [
            self._compute_division_panel(div, cfg, opp_map)
            for div in sdata["LI_SAVED_DIVISIONS"]
        ]

    def crosstables(self, season_num: int | None = None) -> list[tuple[list[str], dict[tuple[str, str], list[str]]]]:
        cfg = self.get_config()
        s_num = cfg.get("CURRENT_NUM_SEASON") if season_num is None else season_num
        if s_num is None or f"SEASON_{s_num}" not in list_tables(self.path):
            return []
        opp_map = self.opponents_by_xid()
        sdata = self._read_season_data(int(s_num))
        panels = self.standings(int(s_num))
        out = []
        for div_idx, div in enumerate(sdata["LI_SAVED_DIVISIONS"]):
            ordered_xids = [r["XID"] for r in panels[div_idx]]
            name_map = {xid: _opponent_name(opp_map[xid]) for xid in ordered_xids if xid in opp_map}
            names = [name_map[xid] for xid in ordered_xids if xid in name_map]
            mat: dict[tuple[str, str], list[str]] = collections.defaultdict(list)
            for day in div.get("LI_MATCHDAYS") or []:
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
            out.append((names, dict(mat)))
        return out

    def pending_tasks(self, current_journey_only: bool = True) -> list[MatchTask]:
        s_num = self.ensure_current_season()
        cfg = self.get_config()
        opp_map = self.opponents_by_xid()
        sdata = self._read_season_data(s_num)
        cur_j = sdata["CURRENT_JOURNEY"]
        time_ee = cfg.get("TIME_ENGINE_ENGINE") or (3.0, 0)
        minutes, inc = float(time_ee[0]), float(time_ee[1])
        book_val = cfg.get("BOOK")
        if book_val in ("", "-", "*"):
            book_val = None

        div_names = self.division_names(len(sdata["LI_SAVED_DIVISIONS"]), cfg)
        tasks: list[MatchTask] = []
        for div_idx, div in enumerate(sdata["LI_SAVED_DIVISIONS"]):
            matchdays = div.get("LI_MATCHDAYS") or []
            j_range = [cur_j] if current_journey_only else list(range(len(matchdays)))
            for j in j_range:
                if j >= len(matchdays):
                    continue
                for m in matchdays[j]:
                    if m.get("RESULT") is not None:
                        continue
                    ow = opp_map.get(str(m["XID_WHITE"]))
                    ob = opp_map.get(str(m["XID_BLACK"]))
                    if not ow or not ob:
                        continue
                    ew = _opponent_engine_dict(ow)
                    eb = _opponent_engine_dict(ob)
                    if ew is None or eb is None:
                        continue  # Skip human matches in headless bot runner
                    tasks.append(
                        MatchTask(
                            kind="league",
                            event_name=f"{self.name} S{s_num + 1}",
                            match_id=str(m["XID"]),
                            white_id=str(m["XID_WHITE"]),
                            black_id=str(m["XID_BLACK"]),
                            white_name=_opponent_name(ow),
                            black_name=_opponent_name(ob),
                            white_elo=_opponent_elo(ow),
                            black_elo=_opponent_elo(ob),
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
                            round_label=f"R{j + 1}",
                            division_label=div_names[div_idx],
                        )
                    )
        return tasks

    def record_game_done(self, match_id: str, game_record: GameRecord) -> bool:
        s_num = self.ensure_current_season()
        table = f"SEASON_{s_num}"
        with DictSQL(self.path, table, readonly=False) as dbs:
            li_divs = dbs.get("LI_SAVED_DIVISIONS") or []
            found = False
            for div in li_divs:
                for day in div.get("LI_MATCHDAYS") or []:
                    for m in day:
                        if str(m.get("XID")) == match_id:
                            m["RESULT"] = game_record.result
                            found = True
                            break
                    if found:
                        break
                if found:
                    break
            if not found:
                return False
            dbs.set(match_id, game_record.to_lucas_bytes(), commit=False)
            dbs.set("LI_SAVED_DIVISIONS", li_divs, commit=False)
            dbs.commit()
        return True

    def advance_if_ready(self, auto_new_season: bool = False) -> tuple[bool, str]:
        """Advance current journey when done, and optionally create next season with migration."""
        s_num = self.ensure_current_season()
        table = f"SEASON_{s_num}"
        sdata = self._read_season_data(s_num)
        li_divs = sdata["LI_SAVED_DIVISIONS"]
        cur_j = sdata["CURRENT_JOURNEY"]
        max_j = max((len(d.get("LI_MATCHDAYS") or []) for d in li_divs), default=0)

        # Check if current journey still has pending engine matches
        if self.pending_tasks(current_journey_only=True):
            return False, f"Season {s_num + 1} Round {cur_j + 1} still in progress"

        # Find next journey with pending matches
        for next_j in range(cur_j + 1, max_j):
            with DictSQL(self.path, table, readonly=False) as dbs:
                dbs.set("CURRENT_JOURNEY", next_j, commit=True)
            if self.pending_tasks(current_journey_only=True):
                return True, f"Advanced to Season {s_num + 1} Round {next_j + 1}/{max_j}"

        # Entire season finished!
        if not auto_new_season:
            return False, f"Season {s_num + 1} completed"

        return True, self.create_next_season()

    def create_next_season(self) -> str:
        """Create the next league season applying per-boundary promotion/relegation migration."""
        cfg = self.get_config()
        prev_num = self.ensure_current_season()
        panels = self.standings(prev_num)
        num_divs = len(panels)
        migs = self.migrations_list(num_divs, cfg)

        # Prepare new division Elo rosters
        new_div_rosters: list[dict[str, int]] = [
            {r["XID"]: r["ACT_ELO"] for r in panel} for panel in panels
        ]
        if num_divs > 1:
            for d in range(num_divs - 1):
                mig_k = migs[d] if d < len(migs) else 0
                if mig_k <= 0:
                    continue
                # Bottom `k` from div d swap with top `k` from div d+1
                k = min(mig_k, len(panels[d]) // 2, len(panels[d + 1]) // 2)
                relegated = [r["XID"] for r in panels[d][-k:]] if k > 0 else []
                promoted = [r["XID"] for r in panels[d + 1][:k]] if k > 0 else []
                for xid in relegated:
                    if xid in new_div_rosters[d]:
                        elo = new_div_rosters[d].pop(xid)
                        new_div_rosters[d + 1][xid] = elo
                for xid in promoted:
                    if xid in new_div_rosters[d + 1]:
                        elo = new_div_rosters[d + 1].pop(xid)
                        new_div_rosters[d][xid] = elo

        next_num = prev_num + 1
        li_divs = [self._build_division_dict(roster) for roster in new_div_rosters]
        with DictSQL(self.path, f"SEASON_{next_num}", readonly=False) as dbs:
            dbs.set("CURRENT_JOURNEY", 0, commit=False)
            dbs.set("STOP_WORK_JOURNEY", False, commit=False)
            dbs.set("LI_SAVED_DIVISIONS", li_divs, commit=False)
            dbs.commit()
        self._save_config_keys({"CURRENT_NUM_SEASON": next_num})
        return f"Created Season {next_num + 1} (with promotion/relegation)"

    def finished_games_summary(self, season_num: int | None = None, limit: int | None = None) -> list[dict[str, Any]]:
        cfg = self.get_config()
        s_num = cfg.get("CURRENT_NUM_SEASON") if season_num is None else season_num
        if s_num is None or f"SEASON_{s_num}" not in list_tables(self.path):
            return []
        opp_map = self.opponents_by_xid()
        sdata = self._read_season_data(int(s_num))
        items: list[dict[str, Any]] = []
        div_names = self.division_names(len(sdata["LI_SAVED_DIVISIONS"]), cfg)
        with DictSQL(self.path, f"SEASON_{s_num}", readonly=True) as dbs:
            idx = 0
            for div_idx, div in enumerate(sdata["LI_SAVED_DIVISIONS"]):
                for j_idx, day in enumerate(div.get("LI_MATCHDAYS") or []):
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
                                "division": div_names[div_idx],
                                "round": f"R{j_idx + 1}",
                                "white": _opponent_name(opp_map[str(m["XID_WHITE"])]),
                                "black": _opponent_name(opp_map[str(m["XID_BLACK"])]),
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
            raise ValueError("League has no seasons yet")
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
