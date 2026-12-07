"""Rich tables for engines, events, standings, crosstables, games, and live workers."""

from __future__ import annotations

import datetime
from typing import Any

from rich import box
from rich.table import Table
from rich.text import Text

from ..catalog.engines import EngineHealthResult, EngineSpec
from ..compat.game_codec import termination_label
from ..models.league import LeagueSummary
from ..models.swiss import SwissSummary
from ..models.tournament import TournamentSummary
from .board_render import STATUS_STYLES, format_clock_ms, format_eval


def build_engines_table(specs: list[EngineSpec], title: str = "Katalog Engine Lucas Chess") -> Table:
    tbl = Table(title=title, box=box.ROUNDED, show_lines=False, header_style="bold cyan")
    tbl.add_column("#", justify="right", style="dim", width=4)
    tbl.add_column("Key", style="bold")
    tbl.add_column("Nama", style="bright_white")
    tbl.add_column("Elo", justify="right", style="yellow")
    tbl.add_column("Author", style="dim")
    tbl.add_column("Binary", style="dim")

    for i, spec in enumerate(specs, 1):
        tbl.add_row(
            str(i),
            spec.key,
            spec.name,
            str(spec.elo) if spec.elo else "-",
            spec.autor[:22],
            spec.path_exe,
        )
    return tbl


def build_health_table(results: list[EngineHealthResult]) -> Table:
    ok_n = sum(1 for r in results if r.ok)
    fail_n = len(results) - ok_n
    tbl = Table(
        title=f"Engine Health Check ({ok_n} OK / {fail_n} GAGAL)",
        box=box.ROUNDED,
        header_style="bold cyan",
    )
    tbl.add_column("Status", width=8)
    tbl.add_column("Key", style="bold")
    tbl.add_column("Nama")
    tbl.add_column("Elo", justify="right", style="yellow")
    tbl.add_column("Move", justify="center")
    tbl.add_column("Waktu", justify="right", style="dim")
    tbl.add_column("Detail")

    for r in results:
        st = Text("OK", style="bold green") if r.ok else Text("GAGAL", style="bold red")
        detail = "Siap digunakan" if r.ok else r.status
        tbl.add_row(
            st,
            r.key,
            r.name,
            str(r.elo) if r.elo else "-",
            r.bestmove or "-",
            f"{r.elapsed_ms:.0f} ms",
            Text(detail, style="dim" if r.ok else "red"),
        )
    return tbl


def build_events_table(
    tournaments: list[TournamentSummary],
    leagues: list[LeagueSummary],
    swisses: list[SwissSummary],
) -> Table:
    tbl = Table(
        title="Daftar Turnamen, Liga & Swiss (UserData)",
        box=box.ROUNDED,
        header_style="bold cyan",
    )
    tbl.add_column("Tipe", width=11)
    tbl.add_column("Nama", style="bold bright_white")
    tbl.add_column("Peserta", justify="right")
    tbl.add_column("Progress", justify="right")
    tbl.add_column("Detail", style="dim")
    tbl.add_column("Diubah", style="dim")

    for t in tournaments:
        total = t.num_queued + t.num_finished
        pct = (t.num_finished / total * 100.0) if total > 0 else 0.0
        dt = datetime.datetime.fromtimestamp(t.mtime).strftime("%Y-%m-%d %H:%M")
        tbl.add_row(
            Text("tournament", style="cyan"),
            t.name,
            str(t.num_engines),
            f"{t.num_finished}/{total} ({pct:.1f}%)",
            f"antrean: {t.num_queued}",
            dt,
        )

    for lg in leagues:
        pct = (lg.matches_done / lg.matches_total * 100.0) if lg.matches_total > 0 else 0.0
        dt = datetime.datetime.fromtimestamp(lg.mtime).strftime("%Y-%m-%d %H:%M")
        s_str = f"Season {lg.current_season + 1}" if lg.current_season is not None else "Belum mulai"
        tbl.add_row(
            Text("league", style="magenta"),
            lg.name,
            str(lg.num_opponents),
            f"{lg.matches_done}/{lg.matches_total} ({pct:.1f}%)" if lg.matches_total else "-",
            f"{lg.num_divisions} divisi • {s_str}",
            dt,
        )

    for sw in swisses:
        pct = (sw.matches_done / sw.matches_total * 100.0) if sw.matches_total > 0 else 0.0
        dt = datetime.datetime.fromtimestamp(sw.mtime).strftime("%Y-%m-%d %H:%M")
        tbl.add_row(
            Text("swiss", style="green"),
            sw.name,
            str(sw.num_opponents),
            f"{sw.matches_done}/{sw.matches_total} ({pct:.1f}%)" if sw.matches_total else "-",
            f"Ronde {sw.current_round}/{sw.max_rounds}",
            dt,
        )

    return tbl


def build_tournament_standings_table(
    rows: list[dict[str, Any]],
    title: str = "Klasemen Turnamen",
    top: int | None = None,
    compact: bool = False,
) -> Table:
    tbl = Table(title=title, box=box.ROUNDED, header_style="bold cyan")
    tbl.add_column("#", justify="right", style="dim", width=4)
    tbl.add_column("Engine", style="bold")
    if not compact:
        tbl.add_column("Elo", justify="right", style="yellow")
    tbl.add_column("Main", justify="right")
    tbl.add_column("Skor", justify="right", style="bold green")
    tbl.add_column("%", justify="right", style="cyan")
    tbl.add_column("M/S/K", justify="center")
    if not compact:
        tbl.add_column("Putih (M/S/K)", justify="center", style="dim")
        tbl.add_column("Hitam (M/S/K)", justify="center", style="dim")

    shown = rows[:top] if top else rows
    for idx, r in enumerate(shown, 1):
        rec = f"{r['win']}/{r['draw']}/{r['lost']}"
        if compact:
            tbl.add_row(
                str(idx),
                str(r["name"])[:22],
                str(r["games"]),
                f"{r['score']:.1f}",
                f"{r['pct']:.1f}",
                rec,
            )
        else:
            wrec = f"{r['win_white']}/{r['draw_white']}/{r['lost_white']}"
            brec = f"{r['win_black']}/{r['draw_black']}/{r['lost_black']}"
            tbl.add_row(
                str(idx),
                str(r["name"]),
                str(r["elo"]) if r["elo"] else "-",
                str(r["games"]),
                f"{r['score']:.1f}",
                f"{r['pct']:.1f}%",
                rec,
                wrec,
                brec,
            )
    return tbl


def build_league_standings_tables(
    divisions: list[list[dict[str, Any]]],
    title: str = "Klasemen Liga",
    migration: int = 0,
    compact: bool = False,
    division_names: list[str] | None = None,
    migrations: list[int] | None = None,
    show_weighted: bool = False,
) -> list[Table]:
    tables: list[Table] = []
    num_divs = len(divisions)
    migs = (
        list(migrations)
        if migrations is not None and len(migrations) == max(0, num_divs - 1)
        else [migration] * max(0, num_divs - 1)
    )
    for d_idx, rows in enumerate(divisions):
        div_label = (
            division_names[d_idx]
            if division_names and d_idx < len(division_names)
            else f"Divisi {d_idx + 1}"
        )
        promo_k = migs[d_idx - 1] if (num_divs > 1 and d_idx > 0 and d_idx - 1 < len(migs)) else 0
        releg_k = migs[d_idx] if (num_divs > 1 and d_idx < num_divs - 1 and d_idx < len(migs)) else 0

        zone_parts: list[str] = []
        if d_idx == 0:
            zone_parts.append("★ Juara")
        if promo_k > 0:
            zone_parts.append(f"▲ {promo_k} promosi")
        if releg_k > 0:
            zone_parts.append(f"▼ {releg_k} degradasi")
        zone_hint = f" ({', '.join(zone_parts)})" if zone_parts and not compact else ""

        tbl_title = f"{title} — {div_label}{zone_hint}" if title else f"{div_label}{zone_hint}"
        tbl = Table(
            title=tbl_title,
            box=box.ROUNDED,
            header_style="bold magenta",
        )
        tbl.add_column("#", justify="right", width=5)
        tbl.add_column("Engine", style="bold")
        tbl.add_column("Main", justify="right")
        tbl.add_column("Poin", justify="right", style="bold green")
        if show_weighted and not compact:
            tbl.add_column("Base", justify="right", style="dim")
        tbl.add_column("M/S/K", justify="center")
        tbl.add_column("Elo", justify="right", style="yellow")
        if not compact:
            tbl.add_column("ΔElo", justify="right")

        n = len(rows)
        for i, r in enumerate(rows):
            rank = r.get("ORDER", i + 1)
            rank_str = str(rank)
            rank_style = "dim"
            if d_idx == 0 and i == 0 and r.get("PL", 0) > 0:
                rank_str = f"★{rank}"
                rank_style = "bold yellow"
            if promo_k > 0 and i < promo_k:
                rank_str = f"▲{rank}"
                rank_style = "bold green"
            elif releg_k > 0 and i >= n - releg_k:
                rank_str = f"▼{rank}"
                rank_style = "bold red"

            delta = int(r["ACT_ELO"]) - int(r["INI_ELO"])
            delta_txt = Text(
                f"{delta:+d}" if delta != 0 else "0",
                style="green" if delta > 0 else ("red" if delta < 0 else "dim"),
            )
            rec = f"{r['WIN']}/{r['DRAW']}/{r['LOST']}"
            pts_str = f"{r['PTS']:.2f}" if show_weighted else f"{r['PTS']:.1f}"
            raw_pts = r.get("RAW_PTS", r["PTS"])

            if compact:
                tbl.add_row(
                    Text(rank_str, style=rank_style),
                    str(r["name"])[:22],
                    str(r["PL"]),
                    pts_str,
                    rec,
                    str(r["ACT_ELO"]),
                )
            else:
                cells: list[Any] = [
                    Text(rank_str, style=rank_style),
                    str(r["name"]),
                    str(r["PL"]),
                    pts_str,
                ]
                if show_weighted:
                    cells.append(f"{raw_pts:.1f}")
                cells.extend([rec, str(r["ACT_ELO"]), delta_txt])
                tbl.add_row(*cells)
        tables.append(tbl)
    return tables


def build_swiss_standings_table(
    rows: list[dict[str, Any]],
    title: str = "Klasemen Swiss",
    top: int | None = None,
    compact: bool = False,
) -> Table:
    tbl = Table(title=title, box=box.ROUNDED, header_style="bold green")
    tbl.add_column("#", justify="right", style="dim", width=4)
    tbl.add_column("Engine", style="bold")
    tbl.add_column("Main", justify="right")
    tbl.add_column("Poin", justify="right", style="bold green")
    tbl.add_column("M/S/K", justify="center")
    tbl.add_column("SB", justify="right", style="cyan")
    tbl.add_column("Elo", justify="right", style="yellow")
    if not compact:
        tbl.add_column("ΔElo", justify="right")

    shown = rows[:top] if top else rows
    for idx, r in enumerate(shown, 1):
        delta = int(r["ACT_ELO"]) - int(r["INI_ELO"])
        delta_txt = Text(
            f"{delta:+d}" if delta != 0 else "0",
            style="green" if delta > 0 else ("red" if delta < 0 else "dim"),
        )
        rec = f"{r['WIN']}/{r['DRAW']}/{r['LOST']}"
        if compact:
            tbl.add_row(
                str(idx),
                str(r["name"])[:20],
                str(r["PL"]),
                f"{r['PTS']:.1f}",
                rec,
                f"{r['SB']:.1f}",
                str(r["ACT_ELO"]),
            )
        else:
            tbl.add_row(
                str(idx),
                str(r["name"]),
                str(r["PL"]),
                f"{r['PTS']:.1f}",
                rec,
                f"{r['SB']:.1f}",
                str(r["ACT_ELO"]),
                delta_txt,
            )
    return tbl


def build_crosstable(
    names: list[str],
    matrix: dict[tuple[str, str], list[str]],
    title: str = "Crosstable",
    max_players: int = 16,
) -> Table:
    shown = names[:max_players]
    suffix = f" (top {max_players} dari {len(names)})" if len(names) > max_players else ""
    tbl = Table(title=f"{title}{suffix}", box=box.SIMPLE_HEAD, header_style="bold cyan")
    tbl.add_column("#", justify="right", style="dim", width=3)
    tbl.add_column("Engine", style="bold", max_width=20)
    for idx in range(1, len(shown) + 1):
        tbl.add_column(str(idx), justify="center", min_width=3)

    for i, row_name in enumerate(shown, 1):
        cells: list[Any] = [str(i), row_name[:20]]
        for col_name in shown:
            if row_name == col_name:
                cells.append(Text("·", style="dim"))
            else:
                vals = matrix.get((row_name, col_name))
                if not vals:
                    cells.append(Text("-", style="dim"))
                else:
                    s = "".join(vals)
                    cells.append(s)
        tbl.add_row(*cells)
    return tbl


def build_games_table(
    games: list[dict[str, Any]],
    kind: str,
    title: str = "Daftar Partai Selesai",
    selected_idx: int | None = None,
    compact: bool = False,
) -> Table:
    tbl = Table(title=title, box=box.ROUNDED, header_style="bold cyan")
    tbl.add_column("#", justify="right", style="dim", width=5)
    if kind in ("league", "swiss") and not compact:
        tbl.add_column("Ronde", style="dim")
    tbl.add_column("Putih", style="bright_white")
    tbl.add_column("Hitam", style="bright_white")
    tbl.add_column("Hasil", justify="center", style="bold")
    tbl.add_column("Ply", justify="right", style="dim")
    if not compact:
        tbl.add_column("Akhir", style="dim")
        tbl.add_column("Opening", style="italic cyan", max_width=28)

    for pos, g in enumerate(games):
        is_sel = selected_idx is not None and pos == selected_idx
        row_style = "reverse" if is_sel else None
        res = str(g.get("result") or "*")
        res_style = "bold green" if res == "1-0" else ("bold red" if res == "0-1" else "bold yellow")
        prefix = "▶ " if is_sel else ""
        row_cells: list[Any] = [f"{prefix}{g['index']}"]
        if kind in ("league", "swiss") and not compact:
            rnd = " ".join(x for x in (g.get("division", ""), g.get("round", "")) if x)
            row_cells.append(rnd)
        w_n = str(g.get("white", ""))
        b_n = str(g.get("black", ""))
        row_cells.extend(
            [
                w_n[:18] if compact else w_n,
                b_n[:18] if compact else b_n,
                Text(res, style=res_style),
                str(g.get("plies", 0)),
            ]
        )
        if not compact:
            row_cells.append(termination_label(str(g.get("termination") or "UN")))
            row_cells.append(str(g.get("opening") or ""))
        tbl.add_row(*row_cells, style=row_style)
    return tbl


def build_termination_table(results: dict[str, int], terms: dict[str, int]) -> Table:
    tbl = Table(title="Ringkasan Hasil & Terminasi", box=box.ROUNDED, header_style="bold cyan")
    tbl.add_column("Kategori", style="bold")
    tbl.add_column("Jumlah", justify="right", style="yellow")

    total = sum(results.values()) or 1
    for k in ("1-0", "1/2-1/2", "0-1"):
        v = results.get(k, 0)
        tbl.add_row(f"Hasil {k}", f"{v} ({v / total * 100:.1f}%)")
    tbl.add_section()
    for code, cnt in sorted(terms.items(), key=lambda kv: -kv[1]):
        tbl.add_row(f"{termination_label(code)} ({code})", str(cnt))
    return tbl


def build_workers_table(
    workers: list[dict[str, Any]],
    selected_wid: int | None = None,
    compact: bool = False,
) -> Table:
    tbl = Table(box=box.SIMPLE_HEAD, header_style="bold cyan", expand=True)
    tbl.add_column("W#", justify="right", width=4)
    tbl.add_column("Status", width=10)
    tbl.add_column("Matchup")
    tbl.add_column("Ply", justify="right", width=4)
    tbl.add_column("Eval", justify="right", width=6)
    if not compact:
        tbl.add_column("Jam W / B", justify="right", width=15)

    for w in workers:
        wid = int(w.get("worker_id", 0))
        is_sel = selected_wid is not None and wid == selected_wid
        status = str(w.get("status", "IDLE"))
        st_short = "GRACEFUL" if status == "GRACEFUL_PAUSING" else status
        st_txt = Text(st_short, style=STATUS_STYLES.get(status, "white"))

        wn = str(w.get("white_name") or "")
        bn = str(w.get("black_name") or "")
        if wn and bn:
            max_n = 12 if compact else 16
            matchup = f"{wn[:max_n]} vs {bn[:max_n]}"
        else:
            matchup = str(w.get("note") or "-")

        ply = str(w.get("ply", 0)) if wn else "-"
        ev_s = format_eval(int(w.get("eval_cp") or 0), int(w.get("eval_mate") or 0)) if wn else "-"
        prefix = "▶" if is_sel else " "
        cells: list[Any] = [f"{prefix}{wid}", st_txt, matchup, ply, ev_s]
        if not compact:
            clks = (
                f"{format_clock_ms(w.get('white_ms', 0))} / {format_clock_ms(w.get('black_ms', 0))}"
                if wn
                else "-"
            )
            cells.append(clks)
        tbl.add_row(*cells, style="on color(236)" if is_sel else None)
    return tbl
