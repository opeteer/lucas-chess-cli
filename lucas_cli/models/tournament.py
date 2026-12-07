"""Native Lucas Chess Tournament (.mvm) model compatible with Code.Tournaments.Tournament."""

from __future__ import annotations

import collections
import datetime
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..catalog.engines import EngineSpec
from ..compat.game_codec import (
    RESULT_DRAW,
    RESULT_WIN_BLACK,
    RESULT_WIN_WHITE,
    GameRecord,
    format_time_control_label,
)
from ..compat.huella import huella, valid_filename
from ..compat.sql_store import DictSQL, ListSQL, integrity_check
from ..paths import LucasPaths
from . import MatchTask


def circle_round_robin_pairs(items: list[str], rounds: int = 1) -> list[tuple[str, str]]:
    """Generate double round-robin (White, Black) pairs using the circle method.

    Matches Lucas Chess WTournament convention where 1 round = each pair plays twice
    (once as White, once as Black).
    """
    n = len(items)
    if n < 2:
        return []
    players: list[str | None] = list(items)
    if n % 2 == 1:
        players.append(None)
    m = len(players)
    leg1: list[tuple[str, str]] = []
    ring = list(players)
    for rnd in range(m - 1):
        for i in range(m // 2):
            a = ring[i]
            b = ring[m - 1 - i]
            if a is not None and b is not None:
                if (rnd + i) % 2 == 0:
                    leg1.append((a, b))
                else:
                    leg1.append((b, a))
        ring = [ring[0]] + [ring[-1]] + ring[1:-1]
    leg2 = [(b, a) for (a, b) in leg1]
    single_round = leg1 + leg2
    out: list[tuple[str, str]] = []
    for _ in range(max(1, rounds)):
        out.extend(single_round)
    return out


@dataclass
class TournamentSummary:
    name: str
    path: Path
    mtime: float
    num_engines: int
    num_queued: int
    num_finished: int


class TournamentModel:
    """Reads, creates, modifies, and updates native Lucas Chess .mvm files."""

    def __init__(self, paths: LucasPaths, name_or_path: str | Path):
        self.paths = paths
        p = Path(name_or_path)
        if p.suffix.lower() == ".mvm" and p.is_absolute():
            self.path = p
            self.name = p.stem
        else:
            clean = name_or_path if isinstance(name_or_path, str) else name_or_path.stem
            if clean.lower().endswith(".mvm"):
                clean = clean[:-4]
            self.name = clean
            self.path = paths.folder_tournaments() / f"{clean}.mvm"

    @classmethod
    def list_all(cls, paths: LucasPaths) -> list[TournamentSummary]:
        folder = paths.folder_tournaments()
        if not folder.is_dir():
            return []
        items: list[TournamentSummary] = []
        for entry in folder.iterdir():
            if entry.is_file() and entry.name.lower().endswith(".mvm"):
                try:
                    with DictSQL(entry, "engines", readonly=True) as dbe:
                        n_eng = len(dbe)
                    with ListSQL(entry, "games_queued", readonly=True) as dbq:
                        n_q = len(dbq)
                    with ListSQL(entry, "games_finished", readonly=True) as dbf:
                        n_f = len(dbf)
                    st = entry.stat()
                    items.append(
                        TournamentSummary(
                            name=entry.stem,
                            path=entry,
                            mtime=st.st_mtime,
                            num_engines=n_eng,
                            num_queued=n_q,
                            num_finished=n_f,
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
        minutes: float = 3.0,
        seconds_per_move: float = 0.0,
        rounds: int = 1,
        resign: int = 350,
        draw_min_ply: int = 80,
        draw_range: int = 10,
        norman: bool = False,
        fen: str = "",
        book: str = "",
        book_depth: int = 0,
        adjudicator_active: bool = False,
        move_evaluator: str = "stockfish",
        adjudicator_time: float = 5.0,
        overwrite: bool = False,
        target_score: float = 0.0,
        match_format: str = "",
    ) -> "TournamentModel":
        clean_name = valid_filename(name)
        if not clean_name:
            raise ValueError("Tournament name cannot be empty")
        if len(engines) < 2:
            raise ValueError("Tournament requires at least 2 engines")

        model = cls(paths, clean_name)
        if model.path.exists():
            if not overwrite:
                raise FileExistsError(f"Tournament '{clean_name}' already exists at {model.path}")
            model.path.unlink()

        with DictSQL(model.path, "config", readonly=False) as dbc:
            dbc.set("resign", int(resign), commit=False)
            dbc.set("drawminply", int(draw_min_ply), commit=False)
            dbc.set("drawrange", int(draw_range), commit=False)
            dbc.set("slow_pieces", False, commit=False)
            dbc.set("norman", bool(norman), commit=False)
            dbc.set("fen", str(fen or ""), commit=False)
            dbc.set("book", str(book or ""), commit=False)
            dbc.set("bookdepth", int(book_depth), commit=False)
            dbc.set("adjudicator_active", bool(adjudicator_active), commit=False)
            dbc.set("move_evaluator", str(move_evaluator or "stockfish"), commit=False)
            dbc.set("adjudicator_time", float(adjudicator_time), commit=False)
            if target_score and target_score > 0:
                dbc.set("target_score", float(target_score), commit=False)
            if match_format:
                dbc.set("match_format", str(match_format), commit=False)
                dbc.set("tiebreak_stage", 0, commit=False)
                dbc.set("tiebreak_rapid", (15.0, 10.0), commit=False)
                dbc.set("tiebreak_blitz", (3.0, 2.0), commit=False)
            dbc.set("last_change", datetime.datetime.now(), commit=False)
            dbc.commit()

        huellas: list[str] = []
        used: set[str] = set()
        with DictSQL(model.path, "engines", readonly=False) as dbe:
            for spec in engines:
                h = huella()
                while h in used:
                    h = huella()
                used.add(h)
                dbe.set(h, spec.to_tournament_engine_dict(h), commit=False)
                huellas.append(h)
            dbe.commit()

        with ListSQL(model.path, "games_queued", readonly=False) as dbq:
            for hw, hb in circle_round_robin_pairs(huellas, rounds=rounds):
                gm = {
                    "id_game": huella(),
                    "hwhite": hw,
                    "hblack": hb,
                    "game_save": None,
                    "minutos": float(minutes),
                    "seconds_per_move": float(seconds_per_move),
                    "result": None,
                    "date": None,
                    "termination": None,
                    "elo_white": 0,
                    "elo_black": 0,
                    "worker": None,
                }
                dbq.append(gm, commit=False)
            dbq.commit()

        # Ensure games_finished table exists
        with ListSQL(model.path, "games_finished", readonly=False):
            pass

        return model

    def exists(self) -> bool:
        return self.path.is_file()

    def delete(self) -> None:
        if self.path.exists():
            self.path.unlink()
        tmp_ticket = self.paths.folder_tmp() / self.path.name
        if tmp_ticket.exists():
            tmp_ticket.unlink()

    def check_integrity(self) -> str:
        return integrity_check(self.path)

    def get_config(self) -> dict[str, Any]:
        defaults: dict[str, Any] = {
            "resign": 350,
            "drawminply": 80,
            "drawrange": 10,
            "slow_pieces": False,
            "norman": False,
            "fen": "",
            "book": "",
            "bookdepth": 0,
            "adjudicator_active": False,
            "move_evaluator": "stockfish",
            "adjudicator_time": 5.0,
            "last_change": None,
        }
        with DictSQL(self.path, "config", readonly=True) as dbc:
            stored = dbc.as_dictionary()
        defaults.update(stored)
        return defaults

    def set_config(self, **kwargs: Any) -> None:
        with DictSQL(self.path, "config", readonly=False) as dbc:
            for k, v in kwargs.items():
                dbc.set(k, v, commit=False)
            dbc.set("last_change", datetime.datetime.now(), commit=False)
            dbc.commit()

    def engines_dict(self) -> dict[str, dict[str, Any]]:
        with DictSQL(self.path, "engines", readonly=True) as dbe:
            return dbe.as_dictionary()

    def list_engines(self) -> list[dict[str, Any]]:
        return list(self.engines_dict().values())

    def add_engine(self, spec: EngineSpec) -> str:
        with DictSQL(self.path, "engines", readonly=False) as dbe:
            existing = set(dbe.keys())
            h = huella()
            while h in existing:
                h = huella()
            dbe.set(h, spec.to_tournament_engine_dict(h), commit=True)
        self.set_config()
        return h

    def remove_engines_by_name_or_key(self, targets: list[str]) -> list[str]:
        """Remove engines matching name/key/huella along with their queued & finished games."""
        norm = {t.strip().lower() for t in targets if t.strip()}
        removed_names: list[str] = []
        removed_huellas: set[str] = set()

        with DictSQL(self.path, "engines", readonly=False) as dbe:
            all_eng = dbe.as_dictionary()
            for h, ed in all_eng.items():
                candidates = {
                    h.lower(),
                    str(ed.get("key", "")).lower(),
                    str(ed.get("menu", "")).lower(),
                    str(ed.get("_name") or "").lower(),
                }
                if candidates & norm:
                    removed_huellas.add(h)
                    removed_names.append(str(ed.get("key", h)))
            if not removed_huellas:
                return []

            # Remove queued games involving removed engines
            with ListSQL(self.path, "games_queued", readonly=False) as dbq:
                for rowid, gd in dbq.get_all():
                    if gd.get("hwhite") in removed_huellas or gd.get("hblack") in removed_huellas:
                        dbq.delete_by_rowid(rowid, commit=False)
                dbq.commit()

            # Remove finished games involving removed engines and clean opponent W/D/L refs
            removed_game_ids: set[str] = set()
            with ListSQL(self.path, "games_finished", readonly=False) as dbf:
                for rowid, gd in dbf.get_all():
                    if gd.get("hwhite") in removed_huellas or gd.get("hblack") in removed_huellas:
                        removed_game_ids.add(str(gd.get("id_game", "")))
                        dbf.delete_by_rowid(rowid, commit=False)
                dbf.commit()

            for h in removed_huellas:
                del dbe[h]
            dbe.commit()

        self.rebuild_engine_stats()
        self.set_config()
        return removed_names

    def rebuild_engine_stats(self) -> None:
        """Recompute win/draw/lost opponent-huella lists for all engines from games_finished."""
        with DictSQL(self.path, "engines", readonly=False) as dbe:
            all_eng = dbe.as_dictionary()
            for ed in all_eng.values():
                for field_name in (
                    "win_white", "win_black", "draw_white",
                    "draw_black", "lost_white", "lost_black",
                ):
                    ed[field_name] = []

            with ListSQL(self.path, "games_finished", readonly=True) as dbf:
                for _, gd in dbf.get_all():
                    hw = str(gd.get("hwhite", ""))
                    hb = str(gd.get("hblack", ""))
                    res = str(gd.get("result") or "")
                    ew = all_eng.get(hw)
                    eb = all_eng.get(hb)
                    if ew is None or eb is None:
                        continue
                    if res == RESULT_WIN_WHITE:
                        ew["win_white"].append(hb)
                        eb["lost_black"].append(hw)
                    elif res == RESULT_WIN_BLACK:
                        ew["lost_white"].append(hb)
                        eb["win_black"].append(hw)
                    elif res == RESULT_DRAW:
                        ew["draw_white"].append(hb)
                        eb["draw_black"].append(hw)

            for h, ed in all_eng.items():
                dbe.set(h, ed, commit=False)
            dbe.commit()

    def regenerate_queued_games(
        self,
        rounds: int = 1,
        minutes: float = 3.0,
        seconds_per_move: float = 0.0,
        clear_existing: bool = True,
    ) -> int:
        eng_dic = self.engines_dict()
        huellas = [
            h
            for h, _ in sorted(
                eng_dic.items(), key=lambda kv: str(kv[1].get("key", "")).lower()
            )
        ]
        pairs = circle_round_robin_pairs(huellas, rounds=rounds)
        with ListSQL(self.path, "games_queued", readonly=False) as dbq:
            if clear_existing:
                dbq.delete_all(commit=False)
            for hw, hb in pairs:
                gm = {
                    "id_game": huella(),
                    "hwhite": hw,
                    "hblack": hb,
                    "game_save": None,
                    "minutos": float(minutes),
                    "seconds_per_move": float(seconds_per_move),
                    "result": None,
                    "date": None,
                    "termination": None,
                    "elo_white": 0,
                    "elo_black": 0,
                    "worker": None,
                }
                dbq.append(gm, commit=False)
            dbq.commit()
        self.set_config()
        return len(pairs)

    def counts(self) -> tuple[int, int, int]:
        with DictSQL(self.path, "engines", readonly=True) as dbe:
            ne = len(dbe)
        with ListSQL(self.path, "games_queued", readonly=True) as dbq:
            nq = len(dbq)
        with ListSQL(self.path, "games_finished", readonly=True) as dbf:
            nf = len(dbf)
        return ne, nq, nf

    def match_status(self) -> dict[str, Any] | None:
        """Return match-play status for 2-player target-score / WCC matches."""
        cfg = self.get_config()
        target = float(cfg.get("target_score") or 0.0)
        if target <= 0:
            return None
        rows = self.standings()
        if len(rows) != 2:
            return None
        stage = int(cfg.get("tiebreak_stage") or 0)
        if stage == 0:
            stage_label = "Classical"
        elif stage == 1:
            stage_label = "Tiebreak Rapid (15+10)"
        else:
            stage_label = f"Tiebreak Blitz #{stage - 1} (3+2)"
        leader, trailer = rows[0], rows[1]
        decided = leader["score"] >= target - 1e-9
        return {
            "target_score": target,
            "match_format": str(cfg.get("match_format") or "match"),
            "stage": stage,
            "stage_label": stage_label,
            "decided": decided,
            "winner": leader["name"] if decided else None,
            "leader": leader,
            "trailer": trailer,
        }

    def advance_if_ready(self) -> tuple[bool, str]:
        """Handle WCC match clinch cleanup or automatic FIDE Rapid/Blitz tiebreak scheduling."""
        ms = self.match_status()
        if ms is None:
            return False, ""
        if ms["decided"]:
            with ListSQL(self.path, "games_queued", readonly=False) as dbq:
                if len(dbq) > 0:
                    dbq.delete_all(commit=True)
            l, t = ms["leader"], ms["trailer"]
            return False, f"CHAMPION: {l['name']} menang {l['score']:.1f} - {t['score']:.1f} (target {ms['target_score']:.1f})"

        _, nq, _ = self.counts()
        if nq > 0:
            return False, "Match still has queued games"

        if ms["match_format"] != "wcc":
            return False, "Match finished"

        # Tied after all scheduled games -> schedule official FIDE tiebreak!
        cfg = self.get_config()
        stage = int(cfg.get("tiebreak_stage") or 0)
        eng_dic = self.engines_dict()
        huellas = list(eng_dic.keys())
        if len(huellas) != 2:
            return False, "Invalid participant count for tiebreak"

        cur_score = float(ms["leader"]["score"])
        if stage == 0:
            # 4 Rapid games (15+10), first to +2.5 wins
            r_min, r_inc = cfg.get("tiebreak_rapid") or (15.0, 10.0)
            pairs = circle_round_robin_pairs(huellas, rounds=2)  # 4 games alternating colors
            new_stage = 1
            new_target = cur_score + 2.5
            label = f"Skor imbang {cur_score:.1f}-{cur_score:.1f}! Memulai FIDE Rapid Tiebreak (4 game, {int(r_min)}+{int(r_inc)}, target {new_target:.1f})"
        else:
            # 2 Blitz games (3+2) mini-match, first to +1.5 wins
            r_min, r_inc = cfg.get("tiebreak_blitz") or (3.0, 2.0)
            pairs = circle_round_robin_pairs(huellas, rounds=1)  # 2 games alternating colors
            new_stage = stage + 1
            new_target = cur_score + 1.5
            label = f"Masih imbang {cur_score:.1f}-{cur_score:.1f}! Memulai FIDE Blitz Tiebreak #{stage} (2 game, {int(r_min)}+{int(r_inc)}, target {new_target:.1f})"

        with ListSQL(self.path, "games_queued", readonly=False) as dbq:
            for hw, hb in pairs:
                dbq.append(
                    {
                        "id_game": huella(),
                        "hwhite": hw,
                        "hblack": hb,
                        "game_save": None,
                        "minutos": float(r_min),
                        "seconds_per_move": float(r_inc),
                        "result": None,
                        "date": None,
                        "termination": None,
                        "elo_white": 0,
                        "elo_black": 0,
                        "worker": None,
                    },
                    commit=False,
                )
            dbq.commit()

        self.set_config(tiebreak_stage=new_stage, target_score=new_target)
        return True, label

    def pending_tasks(self) -> list[MatchTask]:
        ms = self.match_status()
        if ms is not None and ms["decided"]:
            return []
        cfg = self.get_config()
        eng_dic = self.engines_dict()
        book_val = cfg.get("book") or ""
        if book_val in ("", "-", "*"):
            book_val = None
        _, nq, nf = self.counts()
        total_games = nf + nq
        tasks: list[MatchTask] = []
        with ListSQL(self.path, "games_queued", readonly=True) as dbq:
            for offset, (_, gd) in enumerate(dbq.get_all(), 1):
                hw = gd.get("hwhite")
                hb = gd.get("hblack")
                ew = eng_dic.get(hw)
                eb = eng_dic.get(hb)
                if not ew or not eb:
                    continue
                round_lbl = ""
                if ms is not None:
                    round_lbl = f"Game {nf + offset}/{total_games} ({ms['stage_label']})"
                tasks.append(
                    MatchTask(
                        kind="tournament",
                        event_name=self.name,
                        match_id=str(gd["id_game"]),
                        white_id=str(hw),
                        black_id=str(hb),
                        white_name=str(ew.get("key", hw)),
                        black_name=str(eb.get("key", hb)),
                        white_elo=int(ew.get("elo", 0) or 0),
                        black_elo=int(eb.get("elo", 0) or 0),
                        white_engine=ew,
                        black_engine=eb,
                        minutes=float(gd.get("minutos", 3.0) or 3.0),
                        seconds_per_move=float(gd.get("seconds_per_move", 0.0) or 0.0),
                        initial_fen=str(cfg.get("fen") or ""),
                        norman=bool(cfg.get("norman", False)),
                        book_path=book_val,
                        book_rr="au",
                        book_depth=int(cfg.get("bookdepth", 0) or 0),
                        resign=int(cfg.get("resign", 350) or 0),
                        draw_min_ply=int(cfg.get("drawminply", 80) or 0),
                        draw_range=int(cfg.get("drawrange", 10) or 0),
                        adjudicator_active=bool(cfg.get("adjudicator_active", False)),
                        move_evaluator=str(cfg.get("move_evaluator") or "stockfish"),
                        adjudicator_time=float(cfg.get("adjudicator_time", 5.0) or 5.0),
                        round_label=round_lbl,
                    )
                )
        return tasks

    def record_game_done(self, match_id: str, game_record: GameRecord) -> bool:
        """Move match from games_queued to games_finished and update engine stats."""
        queued_rowid: int | None = None
        queued_gd: dict[str, Any] | None = None

        with ListSQL(self.path, "games_queued", readonly=False) as dbq:
            for rowid, gd in dbq.get_all():
                if gd.get("id_game") == match_id:
                    queued_rowid = rowid
                    queued_gd = gd
                    break
            if queued_rowid is None or queued_gd is None:
                return False

            queued_gd["game_save"] = game_record.to_lucas_bytes()
            queued_gd["result"] = game_record.result
            queued_gd["termination"] = game_record.termination
            queued_gd["date"] = datetime.datetime.now()

            with ListSQL(self.path, "games_finished", readonly=False) as dbf:
                dbf.append(queued_gd, commit=True)
            dbq.delete_by_rowid(queued_rowid, commit=True)

        hw = str(queued_gd["hwhite"])
        hb = str(queued_gd["hblack"])
        res = game_record.result

        with DictSQL(self.path, "engines", readonly=False) as dbe:
            ew = dbe.get(hw)
            eb = dbe.get(hb)
            if ew is not None:
                if res == RESULT_WIN_WHITE:
                    ew.setdefault("win_white", []).append(hb)
                elif res == RESULT_WIN_BLACK:
                    ew.setdefault("lost_white", []).append(hb)
                elif res == RESULT_DRAW:
                    ew.setdefault("draw_white", []).append(hb)
                dbe.set(hw, ew, commit=False)
            if eb is not None:
                if res == RESULT_WIN_BLACK:
                    eb.setdefault("win_black", []).append(hw)
                elif res == RESULT_WIN_WHITE:
                    eb.setdefault("lost_black", []).append(hw)
                elif res == RESULT_DRAW:
                    eb.setdefault("draw_black", []).append(hw)
                dbe.set(hb, eb, commit=False)
            dbe.commit()

        self.set_config()
        # If this is a target-score / WCC match and someone clinched the title, drop remaining dead-rubber queue
        ms = self.match_status()
        if ms is not None and ms["decided"]:
            with ListSQL(self.path, "games_queued", readonly=False) as dbq:
                if len(dbq) > 0:
                    dbq.delete_all(commit=True)
        return True

    def standings(self) -> list[dict[str, Any]]:
        eng_dic = self.engines_dict()
        rows: list[dict[str, Any]] = []
        for h, ed in eng_dic.items():
            ww = len(ed.get("win_white") or [])
            wb = len(ed.get("win_black") or [])
            dw = len(ed.get("draw_white") or [])
            db = len(ed.get("draw_black") or [])
            lw = len(ed.get("lost_white") or [])
            lb = len(ed.get("lost_black") or [])
            games = ww + wb + dw + db + lw + lb
            pts = (ww + wb) + 0.5 * (dw + db)
            pct = (pts / games * 100.0) if games > 0 else 0.0
            rows.append(
                {
                    "huella": h,
                    "name": str(ed.get("key", h)),
                    "elo": int(ed.get("elo", 0) or 0),
                    "games": games,
                    "score": pts,
                    "pct": pct,
                    "win": ww + wb,
                    "draw": dw + db,
                    "lost": lw + lb,
                    "win_white": ww,
                    "draw_white": dw,
                    "lost_white": lw,
                    "win_black": wb,
                    "draw_black": db,
                    "lost_black": lb,
                }
            )
        rows.sort(key=lambda r: (r["score"], r["pct"], r["win"], r["elo"]), reverse=True)
        return rows

    def crosstable(self) -> tuple[list[str], dict[tuple[str, str], list[str]]]:
        eng_dic = self.engines_dict()
        ordered = [r["huella"] for r in self.standings()]
        names = [str(eng_dic[h].get("key", h)) for h in ordered]
        matrix: dict[tuple[str, str], list[str]] = collections.defaultdict(list)
        with ListSQL(self.path, "games_finished", readonly=True) as dbf:
            for _, gd in dbf.get_all():
                hw = str(gd.get("hwhite", ""))
                hb = str(gd.get("hblack", ""))
                res = str(gd.get("result") or "*")
                if res == RESULT_WIN_WHITE:
                    matrix[(hw, hb)].append("1")
                    matrix[(hb, hw)].append("0")
                elif res == RESULT_WIN_BLACK:
                    matrix[(hw, hb)].append("0")
                    matrix[(hb, hw)].append("1")
                elif res == RESULT_DRAW:
                    matrix[(hw, hb)].append("½")
                    matrix[(hb, hw)].append("½")
        # Re-index matrix by engine display name for UI convenience
        name_map = {h: str(eng_dic[h].get("key", h)) for h in ordered}
        named_matrix: dict[tuple[str, str], list[str]] = {}
        for (a, b), vals in matrix.items():
            if a in name_map and b in name_map:
                named_matrix[(name_map[a], name_map[b])] = vals
        return names, named_matrix

    def finished_games_summary(self, limit: int | None = None, reverse: bool = True) -> list[dict[str, Any]]:
        eng_dic = self.engines_dict()
        items: list[dict[str, Any]] = []
        with ListSQL(self.path, "games_finished", readonly=True) as dbf:
            all_rows = dbf.get_all()
        total = len(all_rows)
        indexed = list(enumerate(all_rows, 1))
        if reverse:
            indexed.reverse()
        if limit is not None:
            indexed = indexed[:limit]
        for idx, (rowid, gd) in indexed:
            wn = str(eng_dic.get(gd.get("hwhite"), {}).get("key", gd.get("hwhite")))
            bn = str(eng_dic.get(gd.get("hblack"), {}).get("key", gd.get("hblack")))
            term = gd.get("termination")
            plies = 0
            opening = ""
            if gd.get("game_save"):
                try:
                    gr = GameRecord.from_lucas_bytes(gd["game_save"])
                    term = gr.termination
                    plies = len(gr.moves)
                    opening = gr.tag_dict().get("Opening", "")
                except Exception:
                    pass
            items.append(
                {
                    "index": idx,
                    "total": total,
                    "rowid": rowid,
                    "id_game": gd.get("id_game"),
                    "white": wn,
                    "black": bn,
                    "result": gd.get("result") or "*",
                    "termination": term or "UN",
                    "plies": plies,
                    "time": format_time_control_label(
                        float(gd.get("minutos", 0) or 0),
                        float(gd.get("seconds_per_move", 0) or 0),
                    ),
                    "opening": opening,
                }
            )
        return items

    def load_finished_game(self, one_based_index: int) -> GameRecord:
        with ListSQL(self.path, "games_finished", readonly=True) as dbf:
            all_rows = dbf.get_all()
        if one_based_index < 1 or one_based_index > len(all_rows):
            raise IndexError(f"Game #{one_based_index} out of range (1..{len(all_rows)})")
        gd = all_rows[one_based_index - 1][1]
        if not gd.get("game_save"):
            raise ValueError(f"Game #{one_based_index} has no saved moves")
        return GameRecord.from_lucas_bytes(gd["game_save"])

    def termination_stats(self) -> tuple[dict[str, int], dict[str, int]]:
        results: collections.Counter[str] = collections.Counter()
        terms: collections.Counter[str] = collections.Counter()
        with ListSQL(self.path, "games_finished", readonly=True) as dbf:
            for _, gd in dbf.get_all():
                if gd.get("game_save"):
                    try:
                        gr = GameRecord.from_lucas_bytes(gd["game_save"])
                        results[gr.result] += 1
                        terms[gr.termination] += 1
                        continue
                    except Exception:
                        pass
                results[str(gd.get("result") or "*")] += 1
                terms[str(gd.get("termination") or "UN")] += 1
        return dict(results), dict(terms)

    def export_pgn(self, out_path: str | Path) -> int:
        out = Path(out_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        count = 0
        with ListSQL(self.path, "games_finished", readonly=True) as dbf:
            rows = dbf.get_all()
        with out.open("w", encoding="utf-8") as f:
            for _, gd in rows:
                if not gd.get("game_save"):
                    continue
                gr = GameRecord.from_lucas_bytes(gd["game_save"])
                f.write(gr.to_pgn())
                f.write("\n\n")
                count += 1
        return count
