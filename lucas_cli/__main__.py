"""CLI entrypoint for lucas-cli (headless native Lucas Chess R6 tournament manager)."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path
from typing import Any

from rich import box
from rich.console import Console
from rich.panel import Panel
from rich.progress import BarColumn, DownloadColumn, Progress, TextColumn, TransferSpeedColumn
from rich.prompt import Confirm
from rich.table import Table

from . import __version__
from .catalog.engines import EngineCatalog, EngineSpec
from .catalog.installer import (
    DEFAULT_ENGINE_RELEASE_URL,
    engines_installed,
    install_engines_bundle,
)
from .compat.game_codec import format_time_control_label
from .models.league import DEFAULT_ELO_WEIGHTING, LeagueModel
from .models.swiss import SwissModel
from .models.tournament import TournamentModel
from .paths import LucasPaths
from .runner.ipc import IPCClient, run_daemon_main, spawn_detached_daemon
from .runner.orchestrator import TournamentOrchestrator
from .ui.replay import run_replay
from .ui.tables import (
    build_crosstable,
    build_engines_table,
    build_events_table,
    build_games_table,
    build_health_table,
    build_league_standings_tables,
    build_swiss_standings_table,
    build_termination_table,
    build_tournament_standings_table,
    build_workers_table,
)
from .ui.tui import (
    parse_time_control,
    run_interactive_menu,
    run_live_board,
    run_live_dashboard,
)


def _filter_healthy(
    cat: EngineCatalog, specs: list[EngineSpec], con: Console, timeout: float = 2.5
) -> list[EngineSpec]:
    with con.status(f"Menguji {len(specs)} engine (--skip-broken)..."):
        results = cat.check_all(specs, timeout=timeout)
    ok_keys = {r.key for r in results if r.ok}
    broken = [r for r in results if not r.ok]
    if broken:
        con.print(
            f"[yellow]Melewati {len(broken)} engine bermasalah:[/yellow] "
            + ", ".join(f"{r.name} ({r.status})" for r in broken)
        )
    return [s for s in specs if s.key in ok_keys]


def _load_model(paths: LucasPaths, kind: str, name: str) -> Any:
    k = kind.lower()
    if k == "tournament":
        m: Any = TournamentModel(paths, name)
    elif k == "league":
        m = LeagueModel(paths, name)
    elif k == "swiss":
        m = SwissModel(paths, name)
    else:
        raise ValueError(f"Unsupported kind: {kind}")
    if not m.exists():
        raise FileNotFoundError(f"{k} '{name}' tidak ditemukan ({m.path})")
    return m


# ---------------------------------------------------------------------------
# Command handlers
# ---------------------------------------------------------------------------

def cmd_setup_engines(args: argparse.Namespace, paths: LucasPaths, con: Console) -> int:
    if engines_installed(paths.engines_dir) and not args.force:
        con.print(f"[green]Engine biner sudah terpasang di {paths.engines_dir}[/green]")
        con.print("[dim]Gunakan --force untuk mengunduh dan mengekstrak ulang.[/dim]")
        return 0

    sha_url = f"{args.url}.sha256" if not args.no_sha else None
    con.print(f"[cyan]Mengunduh paket engine Linux x86_64 dari:[/cyan]\n  {args.url}")
    with Progress(
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        DownloadColumn(),
        TransferSpeedColumn(),
        console=con,
    ) as prog:
        tid = prog.add_task("Mengunduh paket engine...", total=None)

        def _on_prog(done: int, total: int) -> None:
            if total > 0:
                prog.update(tid, total=total, completed=done)
            else:
                prog.update(tid, completed=done)

        changed, msg = install_engines_bundle(
            paths.root,
            url=args.url,
            sha256_url=sha_url,
            force=args.force,
            progress_cb=_on_prog,
        )
    color = "green" if changed else "yellow"
    con.print(f"[{color}]{msg}[/{color}]")
    return 0


def cmd_engines(args: argparse.Namespace, paths: LucasPaths, con: Console) -> int:
    cat = EngineCatalog(paths)
    if args.engines_cmd == "list":
        specs = cat.list_sorted(by=args.sort)
        con.print(build_engines_table(specs, title=f"Katalog Engine Internal ({len(specs)} engine)"))
        return 0

    if args.engines_cmd == "check":
        if args.engines:
            specs = cat.resolve_selection(args.engines)
        else:
            specs = cat.list_sorted(by="name")
        with con.status(f"Menguji {len(specs)} engine (UCI + 50ms search)..."):
            results = cat.check_all(specs, timeout=args.timeout, max_workers=args.workers)
        con.print(build_health_table(results))
        failed = [r for r in results if not r.ok]
        if failed:
            con.print(
                f"\n[yellow]{len(failed)} engine gagal pada CPU/server ini.[/yellow] "
                "Gunakan flag [cyan]--skip-broken[/cyan] saat membuat turnamen/liga/swiss."
            )
        return 0
    return 1


def cmd_list(args: argparse.Namespace, paths: LucasPaths, con: Console) -> int:
    filt = args.filter
    tours = TournamentModel.list_all(paths) if filt in ("all", "tournaments", "tournament") else []
    leagues = LeagueModel.list_all(paths) if filt in ("all", "leagues", "league") else []
    swisses = SwissModel.list_all(paths) if filt in ("all", "swiss") else []
    if not (tours or leagues or swisses):
        con.print(f"[yellow]Tidak ada data ditemukan di {paths.userdata}[/yellow]")
        return 0
    con.print(build_events_table(tours, leagues, swisses))
    return 0


def cmd_info(args: argparse.Namespace, paths: LucasPaths, con: Console) -> int:
    model = _load_model(paths, args.kind, args.name)
    tbl = Table(title=f"Detail {args.kind.upper()}: {model.name}", box=box.ROUNDED, show_header=False)
    tbl.add_column("Field", style="bold cyan", width=22)
    tbl.add_column("Value")
    tbl.add_row("File", str(model.path))
    tbl.add_row("SQLite Integrity", model.check_integrity())

    if args.kind == "tournament":
        ne, nq, nf = model.counts()
        cfg = model.get_config()
        ms = model.match_status()
        tbl.add_row("Jumlah Engine", str(ne))
        if ms is not None:
            l, t = ms["leader"], ms["trailer"]
            fmt = "FIDE World Chess Championship (14 Klasik + Tiebreak Rapid/Blitz)" if ms["match_format"] == "wcc" else "Match Play"
            tbl.add_row("Format Match", fmt)
            tbl.add_row("Babak Saat Ini", ms["stage_label"])
            tbl.add_row("Target Menang", f"{ms['target_score']:.1f} poin")
            status_str = (
                f"[bold yellow]★ JUARA: {ms['winner']}[/bold yellow] ({l['score']:.1f} – {t['score']:.1f})"
                if ms["decided"]
                else f"{l['name']} {l['score']:.1f} – {t['score']:.1f} {t['name']}"
            )
            tbl.add_row("Skor Match", status_str)
        tbl.add_row("Partai Selesai / Total", f"{nf} / {nf + nq} (antrean: {nq})")
        pending_sample = model.pending_tasks()
        if pending_sample:
            tc_lbl = format_time_control_label(pending_sample[0].minutes, pending_sample[0].seconds_per_move)
            tbl.add_row("Kontrol Waktu", f"{tc_lbl} ({pending_sample[0].minutes:g} menit + {pending_sample[0].seconds_per_move:g} detik/langkah)")
        tbl.add_row("Resign / Draw", f"resign={cfg['resign']} cp, draw ply>={cfg['drawminply']} ±{cfg['drawrange']} cp")
        tbl.add_row("Norman / FEN", f"norman={cfg['norman']}, fen={cfg['fen'] or '-'}")
        tbl.add_row("Book", f"{cfg['book'] or '-'} (depth={cfg['bookdepth']})")
    elif args.kind == "league":
        cfg = model.get_config()
        opps = cfg.get("SAVED_OPPONENTS") or []
        divs = len({int(o.get("INITIALDIVISION", 0)) for o in opps}) if opps else 0
        div_names = model.division_names(divs, cfg)
        migs = model.migrations_list(divs, cfg)
        cur_s = cfg.get("CURRENT_NUM_SEASON")
        done, total = model.season_progress()
        tc = cfg.get("TIME_ENGINE_ENGINE") or (3.0, 0)
        div_counts = [sum(1 for o in opps if int(o.get("INITIALDIVISION", 0)) == d) for d in range(divs)]
        div_desc = " | ".join(f"{div_names[d]} ({div_counts[d]})" for d in range(divs))
        mig_desc = ", ".join(
            f"{div_names[d]}↔{div_names[d + 1]}: {migs[d]}" for d in range(len(migs))
        ) if migs else "-"
        tbl.add_row("Peserta / Divisi", f"{len(opps)} engine — {div_desc}")
        tbl.add_row("Promosi / Degradasi", mig_desc)
        tbl.add_row("Musim Berkelanjutan", "Ya (otomatis lanjut musim baru)" if cfg.get("CONTINUOUS_SEASONS") else "Manual (--auto-new-season / next-season)")
        tbl.add_row("Season Aktif", str(cur_s + 1) if cur_s is not None else "Belum dimulai")
        tbl.add_row("Progress Season", f"{done} / {total}")
        tbl.add_row("Kontrol Waktu", format_time_control_label(float(tc[0]), float(tc[1])))
        tbl.add_row("Skor Dasar (M/S/K)", f"{cfg.get('SCORE_WIN')}/{cfg.get('SCORE_DRAW')}/{cfg.get('SCORE_LOST')}")
        w_cfg = model.elo_weighting_config(cfg)
        if w_cfg:
            tbl.add_row(
                "Pembobotan Elo",
                f"AKTIF (skala={w_cfg.get('scale', 400):.0f}, underdog ×1.00..×{1 + float(w_cfg.get('underdog_bonus', 0.5)):.2f}, "
                f"favorit ×{1 - float(w_cfg.get('favorite_discount', 0.25)):.2f}..×1.00, "
                f"kompensasi kalah underdog maks +{float(w_cfg.get('underdog_loss_max', 0.1)):.2f})",
            )
    else:
        cfg = model.get_config()
        opps = cfg.get("SAVED_OPPONENTS") or []
        cur_r, done, total = model.progress()
        tc = cfg.get("TIME_ENGINE_ENGINE") or (10.0, 0)
        tbl.add_row("Peserta", str(len(opps)))
        tbl.add_row("Ronde", f"{cur_r} / {model.max_rounds()}")
        tbl.add_row("Progress Partai", f"{done} / {total}")
        tbl.add_row("Kontrol Waktu", format_time_control_label(float(tc[0]), float(tc[1])))
        tbl.add_row("Skor (M/S/K)", f"{cfg.get('SCORE_WIN')}/{cfg.get('SCORE_DRAW')}/{cfg.get('SCORE_LOST')}")

    con.print(tbl)
    return 0


def cmd_create(args: argparse.Namespace, paths: LucasPaths, con: Console) -> int:
    cat = EngineCatalog(paths)
    specs = cat.resolve_selection(args.engines)
    if args.skip_broken:
        specs = _filter_healthy(cat, specs, con)

    mins, inc = parse_time_control(args.time)

    if args.create_kind == "tournament":
        rounds = args.rounds
        target_score = float(args.target_score or 0.0)
        match_format = ""
        resign = args.resign
        draw_min_ply = args.draw_min_ply
        draw_range = args.draw_range

        if args.wcc:
            if len(specs) != 2:
                raise ValueError("Format World Chess Championship (--wcc) memerlukan tepat 2 engine")
            match_format = "wcc"
            if target_score <= 0:
                target_score = 7.5
            if rounds == 1:
                rounds = 7  # 7 x 2 = 14 classical games
            if args.time == "3+0":
                mins, inc = 120.0, 30.0
            if resign == 350:
                resign = 500
            if draw_min_ply == 80:
                draw_min_ply = 120
            if draw_range == 10:
                draw_range = 5

        m = TournamentModel.create(
            paths=paths,
            name=args.name,
            engines=specs,
            minutes=mins,
            seconds_per_move=inc,
            rounds=rounds,
            resign=resign,
            draw_min_ply=draw_min_ply,
            draw_range=draw_range,
            norman=args.norman,
            fen=args.fen or "",
            book=args.book or "",
            book_depth=args.book_depth,
            overwrite=args.overwrite,
            target_score=target_score,
            match_format=match_format,
        )
        ne, nq, _ = m.counts()
        con.print(f"[green]Turnamen '{m.name}' berhasil dibuat![/green]")
        con.print(f"  File   : {m.path}")
        extra_wcc = f" | Target Menang: {target_score:.1f} poin" if target_score > 0 else ""
        con.print(
            f"  Peserta: {ne} engine | Antrean: {nq} partai | "
            f"Waktu: {mins:g}+{inc:g} ({format_time_control_label(mins, inc)}){extra_wcc}"
        )
        return 0

    if args.create_kind == "league":
        div_names = (
            [x.strip() for x in args.division_names.split(",") if x.strip()]
            if args.division_names
            else None
        )
        div_sizes = (
            [int(x.strip()) for x in args.division_sizes.split(",") if x.strip()]
            if args.division_sizes
            else None
        )
        migs = (
            [int(x.strip()) for x in args.migrations.split(",") if x.strip()]
            if args.migrations
            else None
        )
        elo_w = dict(DEFAULT_ELO_WEIGHTING) if args.elo_weighted else None
        m_lg = LeagueModel.create(
            paths=paths,
            name=args.name,
            engines=specs,
            divisions=args.divisions,
            migration=args.migration,
            minutes=mins,
            seconds_per_move=int(inc),
            score_win=args.score_win,
            score_draw=args.score_draw,
            score_lost=args.score_lost,
            resign=args.resign,
            draw_min_ply=args.draw_min_ply,
            draw_range=args.draw_range,
            book=args.book,
            book_depth=args.book_depth,
            overwrite=args.overwrite,
            division_names=div_names,
            division_sizes=div_sizes,
            migrations=migs,
            elo_weighting=elo_w,
            continuous_seasons=args.continuous,
            init_season=args.init_season,
        )
        con.print(f"[green]Liga '{m_lg.name}' berhasil dibuat![/green]")
        con.print(
            f"  File   : {m_lg.path}\n"
            f"  Peserta: {len(specs)} engine dalam {args.divisions} divisi | Waktu: {format_time_control_label(mins, inc)}"
        )
        return 0

    if args.create_kind == "swiss":
        m_sw = SwissModel.create(
            paths=paths,
            name=args.name,
            engines=specs,
            rounds=args.rounds,
            minutes=mins,
            seconds_per_move=int(inc),
            score_win=args.score_win,
            score_draw=args.score_draw,
            score_lost=args.score_lost,
            resign=args.resign,
            draw_min_ply=args.draw_min_ply,
            draw_range=args.draw_range,
            book=args.book,
            book_depth=args.book_depth,
            overwrite=args.overwrite,
        )
        con.print(f"[green]Swiss '{m_sw.name}' berhasil dibuat![/green]")
        con.print(
            f"  File   : {m_sw.path}\n"
            f"  Peserta: {len(specs)} engine | Ronde: {m_sw.max_rounds()} | Waktu: {format_time_control_label(mins, inc)}"
        )
        return 0

    return 1


def cmd_edit(args: argparse.Namespace, paths: LucasPaths, con: Console) -> int:
    model = TournamentModel(paths, args.name)
    if not model.exists():
        raise FileNotFoundError(f"Tournament '{args.name}' tidak ditemukan ({model.path})")

    changed = False
    if args.remove_engines:
        targets = [x.strip() for x in args.remove_engines.split(",") if x.strip()]
        removed = model.remove_engines_by_name_or_key(targets)
        if removed:
            con.print(f"[yellow]Dihapus dari turnamen:[/yellow] {', '.join(removed)}")
            changed = True
        else:
            con.print("[dim]Tidak ada engine yang cocok untuk dihapus.[/dim]")

    if args.add_engines:
        cat = EngineCatalog(paths)
        specs = cat.resolve_selection(args.add_engines)
        for sp in specs:
            model.add_engine(sp)
        con.print(f"[green]Ditambahkan {len(specs)} engine:[/green] {', '.join(s.name for s in specs)}")
        changed = True

    cfg_updates: dict[str, Any] = {}
    if args.resign is not None:
        cfg_updates["resign"] = args.resign
    if args.draw_min_ply is not None:
        cfg_updates["drawminply"] = args.draw_min_ply
    if args.draw_range is not None:
        cfg_updates["drawrange"] = args.draw_range
    if cfg_updates:
        model.set_config(**cfg_updates)
        con.print(f"[green]Konfigurasi diperbarui:[/green] {cfg_updates}")
        changed = True

    if args.regen_games:
        mins, inc = parse_time_control(args.time)
        n_created = model.regenerate_queued_games(
            rounds=args.rounds, minutes=mins, seconds_per_move=inc, clear_existing=True
        )
        con.print(f"[green]Antrean dibuat ulang:[/green] {n_created} partai ({format_time_control_label(mins, inc)})")
        changed = True

    if not changed:
        con.print("[yellow]Tidak ada perubahan yang diminta.[/yellow]")
    ne, nq, nf = model.counts()
    con.print(f"Status sekarang: {ne} engine | {nf} selesai | {nq} antrean")
    return 0


def cmd_delete(args: argparse.Namespace, paths: LucasPaths, con: Console) -> int:
    model = _load_model(paths, args.kind, args.name)
    if not args.yes:
        if not sys.stdin.isatty():
            con.print("[red]Gunakan --yes untuk menghapus dalam mode non-interaktif.[/red]")
            return 1
        if not Confirm.ask(f"Yakin menghapus {args.kind} '{model.name}' ({model.path})?", default=False):
            con.print("Dibatalkan.")
            return 0
    model.delete()
    con.print(f"[green]{args.kind} '{model.name}' dihapus.[/green]")
    return 0


def cmd_start(args: argparse.Namespace, paths: LucasPaths, con: Console) -> int:
    # Ensure target and engine binaries exist before spawning
    _load_model(paths, args.kind, args.name)
    if not engines_installed(paths.engines_dir):
        con.print(f"[red]Engine biner belum terpasang di {paths.engines_dir}[/red]")
        con.print("Jalankan dulu: [cyan]./lucas-cli.sh setup-engines[/cyan] (atau [cyan]./setup-engines.sh[/cyan])")
        return 1

    if args.daemon:
        pid = spawn_detached_daemon(
            paths=paths,
            kind=args.kind,
            name=args.name,
            workers=args.workers,
            auto_new_season=args.auto_new_season,
        )
        con.print(f"[green]Daemon lucas-cli berjalan di background (PID {pid})[/green]")
        con.print(f"  Event  : {args.kind} '{args.name}' ({args.workers} worker)")
        con.print(f"  Log    : {paths.daemon_log_path()}")
        con.print("  Pantau : [cyan]./lucas-cli.sh watch[/cyan] atau [cyan]./lucas-cli.sh status[/cyan]")
        con.print("  Jeda   : [yellow]./lucas-cli.sh pause --all[/yellow] | [yellow]./lucas-cli.sh resume --all[/yellow]")
        return 0

    orch = TournamentOrchestrator(
        paths=paths,
        kind=args.kind,
        name=args.name,
        num_workers=args.workers,
        auto_new_season=args.auto_new_season,
    )
    if args.no_tui:
        con.print(f"[cyan]Menjalankan {args.kind} '{args.name}' ({args.workers} worker, mode --no-tui)...[/cyan]")
        asyncio.run(orch.run())
        snap = orch.get_snapshot(include_standings=False)
        c = snap["counts"]
        con.print(
            f"[green]Selesai![/green] Progress: {c['finished']}/{c['total']} partai "
            f"(diselesaikan sesi ini: {snap['completed_this_run']})."
        )
        return 0
    return run_live_dashboard(
        paths=paths,
        orchestrator=orch,
        ascii_mode=args.ascii,
        flipped=args.flip,
        console=con,
    )


def cmd_daemon_control(args: argparse.Namespace, paths: LucasPaths, con: Console) -> int:
    client = IPCClient(paths)
    if not client.is_running():
        con.print("[yellow]Tidak ada daemon lucas-cli yang sedang berjalan.[/yellow]")
        return 1

    if args.command == "pause":
        wid = None if args.all else args.worker
        resp = client.request({"cmd": "pause", "worker_id": wid, "graceful": args.graceful})
    elif args.command == "resume":
        wid = None if args.all else args.worker
        resp = client.request({"cmd": "resume", "worker_id": wid})
    elif args.command == "stop":
        resp = client.request({"cmd": "stop", "graceful": args.graceful})
    else:
        return 1

    if resp.get("ok"):
        con.print(f"[green]{resp.get('message', 'OK')}[/green]")
        return 0
    con.print(f"[red]{resp.get('error', 'Gagal')}[/red]")
    return 1


def cmd_status(args: argparse.Namespace, paths: LucasPaths, con: Console) -> int:
    client = IPCClient(paths)
    if not client.is_running():
        if args.json:
            print(json.dumps({"running": False}))
        else:
            con.print("[yellow]Status: Tidak ada daemon lucas-cli yang sedang berjalan.[/yellow]")
        return 0

    resp = client.request({"cmd": "snapshot", "include_standings": args.standings})
    if not resp.get("ok"):
        con.print(f"[red]{resp.get('error')}[/red]")
        return 1

    snap = resp["data"]
    if args.json:
        print(json.dumps({"running": True, **snap}, indent=2))
        return 0

    c = snap["counts"]
    finished, total, queued = c.get("finished", 0), c.get("total", 0), c.get("queued", 0)
    pct = (finished / total * 100.0) if total > 0 else 0.0
    rate = float(snap.get("rate_per_hour", 0.0))
    summary = (
        f"[bold cyan]{snap['kind'].upper()}[/bold cyan] [bold]{snap['name']}[/bold]\n"
        f"Progress: [green]{finished}/{total} ({pct:.1f}%)[/green] | Antrean: {queued} | "
        f"Sesi ini: {snap['completed_this_run']} | Rate: {rate:.1f} game/jam"
    )
    con.print(Panel(summary, title="Daemon lucas-cli AKTIF", border_style="green", box=box.ROUNDED))
    con.print(build_workers_table(snap.get("workers") or []))
    return 0


def cmd_standings(args: argparse.Namespace, paths: LucasPaths, con: Console) -> int:
    model = _load_model(paths, args.kind, args.name)
    if args.kind == "tournament":
        ne, nq, nf = model.counts()
        ms = model.match_status()
        if ms is not None:
            l, t = ms["leader"], ms["trailer"]
            banner = (
                f"[bold yellow]★ WORLD CHESS CHAMPION: {ms['winner']}[/bold yellow]\n"
                if ms["decided"]
                else f"[bold cyan]{ms['stage_label']}[/bold cyan] • Target Menang: [bold green]{ms['target_score']:.1f} poin[/bold green]\n"
            )
            banner += (
                f"[bold bright_white]{l['name']}[/bold bright_white]  "
                f"[bold green]{l['score']:.1f}[/bold green]  —  "
                f"[bold green]{t['score']:.1f}[/bold green]  "
                f"[bold bright_white]{t['name']}[/bold bright_white]"
            )
            con.print(Panel(banner, title=f"[bold yellow]{model.name}[/bold yellow]", border_style="yellow", box=box.ROUNDED))
        title = f"Klasemen Turnamen '{model.name}' ({nf}/{nf + nq} selesai, {ne} engine)"
        con.print(build_tournament_standings_table(model.standings(), title=title, top=args.top))
        if args.crosstable:
            names, mat = model.crosstable()
            con.print(build_crosstable(names, mat, title=f"Crosstable '{model.name}'"))
        res_c, term_c = model.termination_stats()
        if sum(res_c.values()) > 0:
            con.print(build_termination_table(res_c, term_c))
        return 0

    if args.kind == "league":
        cfg = model.get_config()
        mig = int(cfg.get("MIGRATION", 0) or 0)
        divs = model.standings(args.season)
        div_names = model.division_names(len(divs), cfg)
        migs = model.migrations_list(len(divs), cfg)
        weighted = model.elo_weighting_config(cfg) is not None
        done, total = model.season_progress(args.season)
        s_lbl = (args.season + 1) if args.season is not None else (
            (cfg.get("CURRENT_NUM_SEASON") + 1) if cfg.get("CURRENT_NUM_SEASON") is not None else 1
        )
        for tbl in build_league_standings_tables(
            divs,
            title=f"Liga '{model.name}' Season {s_lbl} ({done}/{total})",
            migration=mig,
            division_names=div_names,
            migrations=migs,
            show_weighted=weighted,
        ):
            con.print(tbl)
        if args.crosstable:
            for idx, (names, mat) in enumerate(model.crosstables(args.season)):
                d_lbl = div_names[idx] if idx < len(div_names) else f"Divisi {idx + 1}"
                con.print(build_crosstable(names, mat, title=f"Crosstable '{model.name}' — {d_lbl}"))
        return 0

    if args.kind == "swiss":
        cur_r, done, total = model.progress()
        title = f"Klasemen Swiss '{model.name}' (Ronde {cur_r}/{model.max_rounds()}, {done}/{total} partai)"
        con.print(build_swiss_standings_table(model.standings(args.season), title=title, top=args.top))
        if args.crosstable:
            names, mat = model.crosstable(args.season)
            if names:
                con.print(build_crosstable(names, mat, title=f"Crosstable '{model.name}'"))
        return 0

    return 1


def cmd_games(args: argparse.Namespace, paths: LucasPaths, con: Console) -> int:
    model = _load_model(paths, args.kind, args.name)
    if args.kind == "tournament":
        games = model.finished_games_summary(limit=args.limit)
    else:
        games = model.finished_games_summary(season_num=args.season, limit=args.limit)
    if not games:
        con.print(f"[yellow]Belum ada partai selesai di {args.kind} '{model.name}'.[/yellow]")
        return 0
    con.print(build_games_table(games, args.kind, title=f"Partai Selesai — {model.name} (maks {args.limit})"))
    return 0


def cmd_replay(args: argparse.Namespace, paths: LucasPaths, con: Console) -> int:
    model = _load_model(paths, args.kind, args.name)
    if args.kind == "tournament":
        gr = model.load_finished_game(args.game)
    else:
        gr = model.load_finished_game(args.game, season_num=args.season)
    run_replay(
        gr,
        console=con,
        start_ply=args.ply,
        flipped=args.flip,
        ascii_mode=args.ascii,
        non_interactive=args.once,
    )
    return 0


def cmd_export_pgn(args: argparse.Namespace, paths: LucasPaths, con: Console) -> int:
    model = _load_model(paths, args.kind, args.name)
    if args.kind == "tournament":
        count = model.export_pgn(args.out)
    else:
        count = model.export_pgn(args.out, season_num=args.season)
    con.print(f"[green]Diekspor {count} partai ke {Path(args.out).resolve()}[/green]")
    return 0


def cmd_next_season(args: argparse.Namespace, paths: LucasPaths, con: Console) -> int:
    model = LeagueModel(paths, args.name)
    if not model.exists():
        raise FileNotFoundError(f"League '{args.name}' tidak ditemukan ({model.path})")
    msg = model.create_next_season()
    con.print(f"[green]{msg}[/green]")
    return 0


# ---------------------------------------------------------------------------
# Argument parser
# ---------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="lucas-cli",
        description="Headless CLI & Live TUI untuk Lucas Chess R6 (kompatibel penuh .mvm/.league/.swiss)",
    )
    p.add_argument("--version", action="version", version=f"lucas-cli {__version__}")
    p.add_argument("--userdata", help="Override direktori UserData (default: LUCASCHESS_HOME / UserData)")
    p.add_argument("--root", help="Override direktori instalasi LucasChessR (default: LUCASCHESS_ROOT / auto-detect)")

    sub = p.add_subparsers(dest="command", metavar="COMMAND")

    # tui
    p_tui = sub.add_parser("tui", help="Buka Interactive Terminal Menu atau attach ke daemon aktif")
    p_tui.add_argument("--ascii", action="store_true", help="Gunakan bidak ASCII (KQRBNPkqrbnp)")

    # watch
    p_watch = sub.add_parser("watch", help="Buka Live TUI Dashboard yang terhubung ke daemon berjalan")
    p_watch.add_argument("--worker", type=int, default=1, help="Worker awal yang ditampilkan")
    p_watch.add_argument("--ascii", action="store_true", help="Gunakan bidak ASCII")
    p_watch.add_argument("--flip", action="store_true", help="Balik perspektif papan (Hitam di bawah)")

    # board
    p_board = sub.add_parser("board", help="Tampilkan papan catur langsung dari salah satu worker")
    p_board.add_argument("worker_id", nargs="?", type=int, default=1, help="Nomor worker (default: 1)")
    p_board.add_argument("--ascii", action="store_true", help="Gunakan bidak ASCII")
    p_board.add_argument("--flip", action="store_true", help="Balik papan")
    p_board.add_argument("--once", action="store_true", help="Cetak 1 snapshot lalu keluar")

    # engines
    p_eng = sub.add_parser("engines", help="Katalog & uji kesehatan engine internal Lucas Chess")
    eng_sub = p_eng.add_subparsers(dest="engines_cmd", required=True)
    p_el = eng_sub.add_parser("list", help="Tampilkan seluruh engine internal")
    p_el.add_argument("--sort", choices=["elo", "name"], default="elo")
    p_ec = eng_sub.add_parser("check", help="Uji UCI + 50ms search untuk mendeteksi engine SIGILL/crash")
    p_ec.add_argument("--engines", help="Subset engine untuk diuji (mis. 'top:10' atau 'stockfish,weiss')")
    p_ec.add_argument("--timeout", type=float, default=2.5, help="Timeout per engine (detik)")
    p_ec.add_argument("--workers", type=int, default=6, help="Jumlah pengujian paralel")

    # list
    p_ls = sub.add_parser("list", help="Daftar semua turnamen, liga, dan swiss")
    p_ls.add_argument("filter", nargs="?", choices=["all", "tournaments", "leagues", "swiss"], default="all")

    # info
    p_info = sub.add_parser("info", help="Detail konfigurasi & integritas file event")
    p_info.add_argument("kind", choices=["tournament", "league", "swiss"])
    p_info.add_argument("name")

    # create
    p_cr = sub.add_parser("create", help="Buat turnamen (.mvm), liga (.league), atau swiss (.swiss) baru")
    cr_sub = p_cr.add_subparsers(dest="create_kind", required=True)

    def _add_common_create(sp: argparse.ArgumentParser, default_time: str) -> None:
        sp.add_argument("name", help="Nama event")
        sp.add_argument("--engines", required=True, help="Seleksi engine: 'all', 'top:N', 'elo:A-B', atau koma")
        sp.add_argument("--time", default=default_time, help=f"Kontrol waktu menit+inc (default: {default_time})")
        sp.add_argument("--resign", type=int, default=350, help="Batas centipawn resign adjudication (0=mati)")
        sp.add_argument("--draw-min-ply", type=int, default=80, help="Ply minimum draw adjudication")
        sp.add_argument("--draw-range", type=int, default=10, help="Rentang centipawn draw adjudication (0=mati)")
        sp.add_argument("--book", help="Path buku pembukaan Polyglot (.bin)")
        sp.add_argument("--book-depth", type=int, default=0, help="Batas kedalaman ply buku (0=tanpa batas)")
        sp.add_argument("--skip-broken", action="store_true", help="Uji & lewati engine yang crash di CPU ini")
        sp.add_argument("--overwrite", action="store_true", help="Timpa jika file sudah ada")

    p_ct = cr_sub.add_parser("tournament", help="Buat Turnamen Round-Robin (.mvm)")
    _add_common_create(p_ct, "3+0")
    p_ct.add_argument("--rounds", type=int, default=1, help="Jumlah putaran double round-robin (default: 1)")
    p_ct.add_argument("--target-score", type=float, default=0.0, help="Target poin menang untuk match 2-pemain (mis. 7.5)")
    p_ct.add_argument("--wcc", action="store_true", help="Format resmi FIDE World Chess Championship (14 klasik 120+30, target 7.5, tiebreak Rapid/Blitz)")
    p_ct.add_argument("--norman", action="store_true", help="Gunakan pembukaan acak Norman (40H-Openings.epd)")
    p_ct.add_argument("--fen", help="FEN posisi awal tetap")

    p_cl = cr_sub.add_parser("league", help="Buat Liga Multi-Divisi (.league)")
    _add_common_create(p_cl, "3+0")
    p_cl.add_argument("--divisions", type=int, default=1, help="Jumlah divisi (default: 1)")
    p_cl.add_argument("--division-names", help="Nama tiap divisi dari tertinggi ke terendah (pisah koma)")
    p_cl.add_argument("--division-sizes", help="Jumlah bot per divisi (pisah koma, divisi terakhir bisa dikosongkan untuk sisa)")
    p_cl.add_argument("--migration", type=int, default=2, help="Jumlah promosi/degradasi seragam antar divisi")
    p_cl.add_argument("--migrations", help="Jumlah promosi/degradasi per batas divisi (pisah koma, mis. '3,4')")
    p_cl.add_argument("--elo-weighted", action="store_true", help="Aktifkan pembobotan poin berdasarkan kekuatan Elo lawan")
    p_cl.add_argument("--continuous", action="store_true", help="Otomatis lanjut ke musim baru secara berkelanjutan")
    p_cl.add_argument("--init-season", action="store_true", help="Langsung bangun jadwal Season 1 saat dibuat")
    p_cl.add_argument("--score-win", type=float, default=3.0)
    p_cl.add_argument("--score-draw", type=float, default=1.0)
    p_cl.add_argument("--score-lost", type=float, default=0.0)

    p_cs = cr_sub.add_parser("swiss", help="Buat Turnamen Swiss (.swiss)")
    _add_common_create(p_cs, "10+0")
    p_cs.add_argument("--rounds", type=int, default=0, help="Jumlah ronde (0 = otomatis ceil(log2(N)))")
    p_cs.add_argument("--score-win", type=float, default=3.0)
    p_cs.add_argument("--score-draw", type=float, default=1.0)
    p_cs.add_argument("--score-lost", type=float, default=0.0)

    # edit
    p_ed = sub.add_parser("edit", help="Ubah peserta atau antrean turnamen (.mvm)")
    ed_sub = p_ed.add_subparsers(dest="edit_kind", required=True)
    p_et = ed_sub.add_parser("tournament", help="Edit turnamen .mvm")
    p_et.add_argument("name")
    p_et.add_argument("--remove-engines", help="Hapus engine (pisah koma)")
    p_et.add_argument("--add-engines", help="Tambah engine ('top:N' atau pisah koma)")
    p_et.add_argument("--regen-games", action="store_true", help="Bangun ulang seluruh antrean partai")
    p_et.add_argument("--rounds", type=int, default=1)
    p_et.add_argument("--time", default="3+0")
    p_et.add_argument("--resign", type=int)
    p_et.add_argument("--draw-min-ply", type=int)
    p_et.add_argument("--draw-range", type=int)

    # delete
    p_del = sub.add_parser("delete", help="Hapus file turnamen/liga/swiss")
    p_del.add_argument("kind", choices=["tournament", "league", "swiss"])
    p_del.add_argument("name")
    p_del.add_argument("--yes", "-y", action="store_true", help="Hapus tanpa konfirmasi")

    # start
    p_st = sub.add_parser("start", help="Jalankan turnamen/liga/swiss (foreground TUI atau background daemon)")
    p_st.add_argument("kind", choices=["tournament", "league", "swiss"])
    p_st.add_argument("name")
    p_st.add_argument("--workers", "-w", type=int, default=2, help="Jumlah partai paralel (default: 2)")
    mode_grp = p_st.add_mutually_exclusive_group()
    mode_grp.add_argument("--daemon", "-d", action="store_true", help="Jalankan di background (aman saat SSH putus)")
    mode_grp.add_argument("--tui", action="store_true", help="Jalankan di foreground dengan Live TUI Dashboard")
    mode_grp.add_argument("--no-tui", action="store_true", help="Jalankan di foreground tanpa TUI (otomatis keluar saat selesai)")
    p_st.add_argument("--auto-new-season", action="store_true", help="(League) Otomatis lanjut ke season berikutnya")
    p_st.add_argument("--ascii", action="store_true", help="Gunakan bidak ASCII di TUI")
    p_st.add_argument("--flip", action="store_true", help="Balik papan di TUI")

    # pause / resume / stop / status
    p_pa = sub.add_parser("pause", help="Jeda worker (True Mid-Game Pause membekukan jam)")
    p_pa.add_argument("--worker", "-w", type=int, help="Jeda worker tertentu")
    p_pa.add_argument("--all", "-a", action="store_true", help="Jeda semua worker (default)")
    p_pa.add_argument("--graceful", "-g", action="store_true", help="Selesaikan partai aktif dulu baru jeda")

    p_re = sub.add_parser("resume", help="Lanjutkan worker yang dijeda")
    p_re.add_argument("--worker", "-w", type=int, help="Lanjutkan worker tertentu")
    p_re.add_argument("--all", "-a", action="store_true", help="Lanjutkan semua worker (default)")

    p_sp = sub.add_parser("stop", help="Hentikan daemon lucas-cli")
    p_sp.add_argument("--graceful", "-g", action="store_true", help="Tunggu partai aktif selesai sebelum keluar")

    p_ss = sub.add_parser("status", help="Lihat status daemon & semua worker aktif")
    p_ss.add_argument("--json", action="store_true", help="Output JSON")
    p_ss.add_argument("--standings", action="store_true", help="Sertakan klasemen dalam snapshot JSON")

    # standings / games / replay / export-pgn
    p_sd = sub.add_parser("standings", help="Tampilkan klasemen sementara/akhir")
    p_sd.add_argument("kind", choices=["tournament", "league", "swiss"])
    p_sd.add_argument("name")
    p_sd.add_argument("--top", type=int, default=30, help="Jumlah peringkat teratas (0 = semua)")
    p_sd.add_argument("--crosstable", action="store_true", help="Tampilkan tabel silang (crosstable)")
    p_sd.add_argument("--season", type=int, help="Nomor season (0-based) untuk league/swiss")

    p_gm = sub.add_parser("games", help="Daftar partai yang sudah selesai")
    p_gm.add_argument("kind", choices=["tournament", "league", "swiss"])
    p_gm.add_argument("name")
    p_gm.add_argument("--limit", type=int, default=25)
    p_gm.add_argument("--season", type=int)

    p_rp = sub.add_parser("replay", help="Replay partai selesai langkah-per-langkah di terminal")
    p_rp.add_argument("kind", choices=["tournament", "league", "swiss"])
    p_rp.add_argument("name")
    p_rp.add_argument("--game", "-g", type=int, required=True, help="Nomor urut partai (1-based)")
    p_rp.add_argument("--ply", type=int, help="Langsung loncat ke ply tertentu")
    p_rp.add_argument("--season", type=int)
    p_rp.add_argument("--ascii", action="store_true")
    p_rp.add_argument("--flip", action="store_true")
    p_rp.add_argument("--once", action="store_true", help="Cetak 1 posisi lalu keluar (non-interaktif)")

    p_ex = sub.add_parser("export-pgn", help="Ekspor seluruh partai selesai ke file PGN")
    p_ex.add_argument("kind", choices=["tournament", "league", "swiss"])
    p_ex.add_argument("name")
    p_ex.add_argument("--out", "-o", required=True, help="Path file PGN output")
    p_ex.add_argument("--season", type=int)

    p_ns = sub.add_parser("next-season", help="Buat season liga berikutnya dengan promosi/degradasi")
    p_ns.add_argument("kind", choices=["league"])
    p_ns.add_argument("name")

    p_se = sub.add_parser("setup-engines", help="Unduh & pasang paket 81 engine UCI + buku pembukaan dari GitHub Release")
    p_se.add_argument("--force", action="store_true", help="Paksa unduh ulang meski engine sudah ada")
    p_se.add_argument("--url", default=DEFAULT_ENGINE_RELEASE_URL, help="Override URL tarball paket engine")
    p_se.add_argument("--no-sha", action="store_true", help="Lewati verifikasi SHA-256")

    # hidden internal daemon runner
    p_dm = sub.add_parser("_daemon", help=argparse.SUPPRESS)
    p_dm.add_argument("kind", choices=["tournament", "league", "swiss"])
    p_dm.add_argument("name")
    p_dm.add_argument("--workers", type=int, default=2)
    p_dm.add_argument("--auto-new-season", action="store_true")

    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    con = Console()
    paths = LucasPaths(root_dir=args.root, userdata_dir=args.userdata)

    try:
        if args.command is None:
            return run_interactive_menu(paths)
        if args.command == "tui":
            client = IPCClient(paths)
            if client.is_running():
                return run_live_dashboard(paths, orchestrator=None, ascii_mode=args.ascii, console=con)
            return run_interactive_menu(paths, ascii_mode=args.ascii)
        if args.command == "watch":
            return run_live_dashboard(
                paths, orchestrator=None, worker_id=args.worker, ascii_mode=args.ascii, flipped=args.flip, console=con
            )
        if args.command == "board":
            return run_live_board(
                paths, worker_id=args.worker_id, ascii_mode=args.ascii, flipped=args.flip, once=args.once, console=con
            )
        if args.command == "engines":
            return cmd_engines(args, paths, con)
        if args.command == "list":
            return cmd_list(args, paths, con)
        if args.command == "info":
            return cmd_info(args, paths, con)
        if args.command == "create":
            return cmd_create(args, paths, con)
        if args.command == "edit":
            return cmd_edit(args, paths, con)
        if args.command == "delete":
            return cmd_delete(args, paths, con)
        if args.command == "start":
            return cmd_start(args, paths, con)
        if args.command in ("pause", "resume", "stop"):
            return cmd_daemon_control(args, paths, con)
        if args.command == "status":
            return cmd_status(args, paths, con)
        if args.command == "standings":
            if args.top == 0:
                args.top = None
            return cmd_standings(args, paths, con)
        if args.command == "games":
            return cmd_games(args, paths, con)
        if args.command == "replay":
            return cmd_replay(args, paths, con)
        if args.command == "export-pgn":
            return cmd_export_pgn(args, paths, con)
        if args.command == "next-season":
            return cmd_next_season(args, paths, con)
        if args.command == "setup-engines":
            return cmd_setup_engines(args, paths, con)
        if args.command == "_daemon":
            asyncio.run(
                run_daemon_main(
                    paths=paths,
                    kind=args.kind,
                    name=args.name,
                    num_workers=args.workers,
                    auto_new_season=args.auto_new_season,
                )
            )
            return 0
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        con.print(f"[bold red]Error:[/bold red] {exc}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
