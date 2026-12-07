"""Standalone unit tests for lucas-chess-cli (no external Lucas Chess binaries required)."""

from __future__ import annotations

import shutil
import tempfile
import time
import unittest
from pathlib import Path

from lucas_cli.catalog.engines import EngineSpec
from lucas_cli.catalog.installer import _safe_extract_tar, engines_installed
from lucas_cli.compat.elo import fide_elo
from lucas_cli.compat.game_codec import (
    RESULT_DRAW,
    RESULT_WIN_BLACK,
    RESULT_WIN_WHITE,
    TERMINATION_MATE,
    EngineEvalInfo,
    GameRecord,
    MoveRecord,
)
from lucas_cli.compat.huella import huella, valid_filename
from lucas_cli.compat.pickle_compat import OpcionUCI, dumps_lucas, loads_lucas
from lucas_cli.compat.sql_store import DictSQL, ListSQL, integrity_check
from lucas_cli.models.league import (
    DEFAULT_ELO_WEIGHTING,
    LeagueModel,
    compute_weighted_match_points,
)
from lucas_cli.models.swiss import SwissModel
from lucas_cli.models.tournament import TournamentModel, circle_round_robin_pairs
from lucas_cli.paths import LucasPaths
from lucas_cli.runner.clock import GameClock
from lucas_cli.ui.board_render import (
    PIECE_SPRITES,
    choose_board_layout,
    render_board_text,
    render_worker_panel,
)


def _dummy_specs(n: int) -> list[EngineSpec]:
    specs: list[EngineSpec] = []
    for i in range(n):
        specs.append(
            EngineSpec(
                key=f"bot_{i+1}",
                version="1.0",
                _name=f"Bot {i+1}",
                elo=3000 - i * 80,
                path_exe=f"OS/linux/Engines/bot_{i+1}/bot",
            )
        )
    return specs


class TestCompatAndModels(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="lucas_cli_unit_"))
        self.paths = LucasPaths(root_dir=self.tmp, userdata_dir=self.tmp / "UserData")

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_huella_and_valid_filename(self) -> None:
        h1 = huella()
        h2 = huella()
        self.assertEqual(len(h1), 22)
        self.assertNotEqual(h1, h2)
        self.assertEqual(valid_filename("Tour: 1/2?"), "Tour_ 1_2_")

    def test_fide_elo_symmetry(self) -> None:
        gain = fide_elo(2000, 2000, 1)
        loss = fide_elo(2000, 2000, -1)
        self.assertGreater(gain, 0)
        self.assertEqual(gain, -loss)
        self.assertEqual(fide_elo(2000, 2000, 0), 0)

    def test_pickle_opcion_uci_roundtrip(self) -> None:
        op = OpcionUCI.parse_uci_line("option name Hash type spin default 16 min 1 max 4096")
        self.assertIsNotNone(op)
        blob = dumps_lucas(op)
        restored = loads_lucas(blob)
        self.assertEqual(restored.name, "Hash")
        self.assertEqual(restored.default, 16)
        self.assertEqual(restored.maximo, 4096)

    def test_sql_store_and_game_codec(self) -> None:
        db_file = self.tmp / "test.sqlite"
        with DictSQL(db_file, "cfg", readonly=False) as d:
            d.set("k", {"a": [1, 2, 3]})
        with DictSQL(db_file, "cfg", readonly=True) as d:
            self.assertEqual(d.get("k"), {"a": [1, 2, 3]})
        with ListSQL(db_file, "lst", readonly=False) as lst:
            lst.append({"m": 1})
        self.assertEqual(integrity_check(db_file), "ok")

        ev = EngineEvalInfo(engine_name="Bot 1", is_white=True, score_cp=35, depth=12)
        rec = GameRecord(
            moves=[
                MoveRecord("e2e4", time_ms=100, clock_ms=59900, eval_info=ev),
                MoveRecord("e7e5", time_ms=120, clock_ms=59880),
            ],
            result=RESULT_WIN_WHITE,
            termination=TERMINATION_MATE,
        )
        rec.build_standard_tags("UnitEvent", "Bot 1", "Bot 2", 2500, 2400, "60")
        raw = rec.to_lucas_bytes()
        decoded = GameRecord.from_lucas_bytes(raw)
        self.assertEqual(decoded.result, RESULT_WIN_WHITE)
        self.assertEqual([m.uci for m in decoded.moves], ["e2e4", "e7e5"])
        self.assertIn("1. e4", decoded.to_pgn())

        # Also test black win result preserved
        g_black = GameRecord(
            moves=[MoveRecord("e2e4", 10, 59990), MoveRecord("e7e5", 10, 59990)],
            result=RESULT_WIN_BLACK,
            termination=TERMINATION_MATE,
        )
        g_black.build_standard_tags("UnitEvent", "Bot 1", "Bot 2", 2500, 2400, "60")
        self.assertEqual(GameRecord.from_lucas_bytes(g_black.to_lucas_bytes()).result, RESULT_WIN_BLACK)

    def test_tournament_create_record_and_remove_engine(self) -> None:
        specs = _dummy_specs(4)
        self.assertEqual(len(circle_round_robin_pairs(["a", "b", "c", "d"], rounds=1)), 12)
        m = TournamentModel.create(self.paths, "Cup1", specs, minutes=1.0, rounds=1)
        self.assertEqual(m.counts(), (4, 12, 0))

        tasks = m.pending_tasks()
        g = GameRecord(
            moves=[MoveRecord("e2e4", 50, 59950), MoveRecord("e7e5", 50, 59950)],
            result=RESULT_WIN_WHITE,
            termination=TERMINATION_MATE,
        )
        g.build_standard_tags("Cup1", tasks[0].white_name, tasks[0].black_name, 3000, 2900, "60")
        self.assertTrue(m.record_game_done(tasks[0].match_id, g))
        self.assertEqual(m.counts(), (4, 11, 1))

        removed = m.remove_engines_by_name_or_key([tasks[0].white_name])
        self.assertEqual(len(removed), 1)
        ne, nq, nf = m.counts()
        self.assertEqual(ne, 3)
        self.assertEqual(nf, 0)
        self.assertEqual(nq, 6)

    def test_league_weighted_points_and_custom_migration(self) -> None:
        self.assertEqual(
            compute_weighted_match_points(2900, 3300, 1, 3, 1, 0, DEFAULT_ELO_WEIGHTING),
            4.5,
        )
        self.assertEqual(
            compute_weighted_match_points(3300, 2900, 1, 3, 1, 0, DEFAULT_ELO_WEIGHTING),
            2.25,
        )
        self.assertEqual(
            compute_weighted_match_points(2900, 3300, -1, 3, 1, 0, DEFAULT_ELO_WEIGHTING),
            0.1,
        )

        specs = _dummy_specs(12)
        lg = LeagueModel.create(
            self.paths,
            "TestLeague",
            specs,
            divisions=3,
            division_names=["Premier League", "First League", "Second League"],
            division_sizes=[3, 4],
            migrations=[1, 2],
            minutes=1.0,
            elo_weighting=dict(DEFAULT_ELO_WEIGHTING),
            continuous_seasons=True,
            init_season=True,
        )
        panels = lg.standings(0)
        self.assertEqual([len(p) for p in panels], [3, 4, 5])
        msg = lg.create_next_season()
        self.assertIn("Season 2", msg)
        panels2 = lg.standings(1)
        self.assertEqual([len(p) for p in panels2], [3, 4, 5])

    def test_swiss_pairings_no_rematch_in_4_player_event(self) -> None:
        specs = _dummy_specs(4)
        sw = SwissModel.create(self.paths, "Swiss1", specs, rounds=2, minutes=1.0)
        for rnd in range(2):
            tasks = sw.pending_tasks()
            self.assertEqual(len(tasks), 2)
            for t in tasks:
                g = GameRecord(
                    moves=[MoveRecord("d2d4", 20, 59980)],
                    result=RESULT_DRAW,
                    termination=TERMINATION_MATE,
                )
                g.build_standard_tags("Swiss1", t.white_name, t.black_name, t.white_elo, t.black_elo, "60")
                sw.record_game_done(t.match_id, g)
            if rnd == 0:
                adv, _ = sw.advance_if_ready()
                self.assertTrue(adv)
        self.assertEqual(sw.progress(), (2, 4, 4))

    def test_clock_true_pause_freezes_time(self) -> None:
        clk = GameClock(minutes=1.0, increment_sec=0.0)
        clk.start_turn(True)
        time.sleep(0.06)
        clk.pause()
        w1, b1 = clk.snapshot()
        time.sleep(0.12)
        w2, b2 = clk.snapshot()
        self.assertAlmostEqual(w1, w2, delta=0.5)
        self.assertAlmostEqual(b1, b2, delta=0.5)
        clk.resume()
        time.sleep(0.05)
        elapsed, _, _ = clk.stop_turn(True, apply_increment=False)
        self.assertLess(elapsed, 170.0)

    def test_board_render_unicode_and_ascii(self) -> None:
        u = render_board_text("", last_move_uci="e2e4", ascii_mode=False).plain
        a = render_board_text("", last_move_uci="e2e4", ascii_mode=True).plain
        self.assertIn("♔", u)
        self.assertIn("K", a)

        # Auto-scaling chooses larger square sizes on spacious panels and side-by-side when wide
        self.assertEqual(choose_board_layout(40, 20)[:2], (3, 1))
        self.assertEqual(choose_board_layout(68, 36)[:2], (7, 3))
        self.assertEqual(choose_board_layout(103, 47), (9, 4, False))
        self.assertEqual(choose_board_layout(130, 44), (9, 4, True))
        # Large board renders expected height (8 * cell_h + 1 file row) and 2x2 quadrant HD sprites
        for (cw, ch), sprites in PIECE_SPRITES.items():
            self.assertEqual(set(sprites.keys()), {"P", "R", "N", "B", "Q", "K"})
            for rows in sprites.values():
                self.assertEqual(len(rows), ch * 2)
                for row in rows:
                    self.assertEqual(len(row), cw * 2)
        big = render_board_text("", cell_w=9, cell_h=4).plain.splitlines()
        self.assertEqual(len(big), 33)
        self.assertTrue(any(ch in "\n".join(big) for ch in ("▀", "▄", "▙", "▟", "▛", "▜")))
        panel = render_worker_panel(
            {
                "worker_id": 1,
                "status": "PLAYING",
                "match_id": "m1",
                "white_name": "WhiteBot",
                "black_name": "BlackBot",
                "fen": "",
                "ply": 2,
                "moves_san": ["e4", "e5"],
            },
            panel_width=103,
            panel_height=47,
        )
        self.assertIsNotNone(panel)

    def test_installer_safe_extract_and_marker_check(self) -> None:
        import tarfile

        eng_dir = self.tmp / "bin" / "OS" / "linux" / "Engines"
        self.assertFalse(engines_installed(eng_dir))

        payload_src = self.tmp / "payload"
        for rel in (
            "bin/OS/linux/Engines/stockfish/stockfish-linux-x86-64-universal",
            "bin/OS/linux/Engines/maia/Lc0-0.27.0",
            "bin/OS/linux/Engines/alouette/alouette64",
        ):
            fp = payload_src / rel
            fp.parent.mkdir(parents=True, exist_ok=True)
            fp.write_bytes(b"#!/bin/sh\necho ok\n")
            fp.chmod(0o755)

        bundle = self.tmp / "engines.tar.gz"
        with tarfile.open(bundle, "w:gz") as tf:
            tf.add(payload_src / "bin", arcname="bin")

        dest = self.tmp / "extracted"
        dest.mkdir()
        extracted = _safe_extract_tar(bundle, dest)
        self.assertEqual(extracted, 3)
        self.assertTrue(engines_installed(dest / "bin" / "OS" / "linux" / "Engines"))

    def test_wcc_match_clinch_and_fide_tiebreaks(self) -> None:
        specs = _dummy_specs(2)
        # 1. Clinch early at 7.5 points clears remaining dead-rubber queue
        wcc1 = TournamentModel.create(
            self.paths, "WCC_Clinch", specs, minutes=120.0, seconds_per_move=30.0,
            rounds=7, target_score=7.5, match_format="wcc",
        )
        self.assertEqual(wcc1.counts(), (2, 14, 0))
        for _ in range(8):
            tasks = wcc1.pending_tasks()
            if not tasks:
                break
            t = tasks[0]
            res = RESULT_WIN_WHITE if t.white_name == "Bot 1" else RESULT_WIN_BLACK
            g = GameRecord(moves=[MoveRecord("e2e4", 10, 1000)], result=res, termination=TERMINATION_MATE)
            g.build_standard_tags("WCC_Clinch", t.white_name, t.black_name, 3000, 2900, "7200+30")
            wcc1.record_game_done(t.match_id, g)
        ms = wcc1.match_status()
        assert ms is not None
        self.assertTrue(ms["decided"])
        self.assertEqual(ms["winner"], "Bot 1")
        self.assertEqual(wcc1.counts()[1], 0)  # remaining 6 dead-rubber games cleared

        # 2. Tied 7.0 - 7.0 after 14 classical -> 4 Rapid (15+10) -> still tied -> 2 Blitz (3+2)
        wcc2 = TournamentModel.create(
            self.paths, "WCC_Tiebreak", specs, minutes=120.0, seconds_per_move=30.0,
            rounds=7, target_score=7.5, match_format="wcc",
        )
        for _ in range(14):
            t = wcc2.pending_tasks()[0]
            g = GameRecord(moves=[MoveRecord("d2d4", 10, 1000)], result=RESULT_DRAW, termination=TERMINATION_MATE)
            g.build_standard_tags("WCC_Tiebreak", t.white_name, t.black_name, 3000, 2900, "7200+30")
            wcc2.record_game_done(t.match_id, g)
        adv, info = wcc2.advance_if_ready()
        self.assertTrue(adv)
        self.assertIn("Rapid", info)
        rapid_tasks = wcc2.pending_tasks()
        self.assertEqual(len(rapid_tasks), 4)
        self.assertEqual((rapid_tasks[0].minutes, rapid_tasks[0].seconds_per_move), (15.0, 10.0))
        for _ in range(4):
            t = wcc2.pending_tasks()[0]
            g = GameRecord(moves=[MoveRecord("c2c4", 10, 1000)], result=RESULT_DRAW, termination=TERMINATION_MATE)
            g.build_standard_tags("WCC_Tiebreak", t.white_name, t.black_name, 3000, 2900, "900+10")
            wcc2.record_game_done(t.match_id, g)
        adv2, info2 = wcc2.advance_if_ready()
        self.assertTrue(adv2)
        self.assertIn("Blitz", info2)
        blitz_tasks = wcc2.pending_tasks()
        self.assertEqual(len(blitz_tasks), 2)
        self.assertEqual((blitz_tasks[0].minutes, blitz_tasks[0].seconds_per_move), (3.0, 2.0))


if __name__ == "__main__":
    unittest.main()
