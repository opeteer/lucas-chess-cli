# lucas-chess-cli

Headless pure-Python CLI & Live TUI for **Lucas Chess R6** (`R 6.2.4`) — built for running and managing engine tournaments, multi-division leagues, and Swiss events on Linux servers **without Qt, GUI, or Xvfb**, while staying natively compatible with Lucas Chess R6 database formats (`.mvm`, `.league`, `.swiss`).

## What Is Included in This Repository

Everything needed to deploy and run tournaments & leagues directly on another Linux x86_64 machine (without the 465 MB Qt/PySide6 GUI):

- **Application (`lucas_cli/`, `lucas-cli.sh`)** — pure-Python CLI, async UCI runner, true mid-game clock pause/resume daemon, and live terminal board/TUI.
- **Engine Catalog & Scheduling Data (`bin/OS/linux/`, `Resources/`)** — `OSEngines.py` (81 engines), `uci_options_v2.sqlite`, `openings.lkop` (ECO detector), `RoundRobin.sqlite`, and `40H-Openings.epd`.
- **Pre-configured Events (`UserData/`)**:
  - **Hardymann Chess Leagues** (`UserData/Leagues/Hardymann Chess Leagues.league`): 3-division continuous bullet (`1+0`) league across **79 healthy bots** — **Premier League** (20 bots, bottom 3 relegated), **First League** (25 bots, bottom 4 relegated), **Second League** (34 bots) — with opponent-strength (**Elo-weighted**) scoring (`3/1/0` base).
  - **Tour1** (`UserData/Tournaments/Tour1.mvm`): 79-bot double round-robin (`3+0`).
  - **SuperBlitz Tournament** (`UserData/Swiss/SuperBlitz Tournament.swiss`): top-4 Swiss (`10+0`).
- **All 81 Engine Binaries + Opening Books (`releases/tag/engines-linux-v1`)** — packaged separately in [GitHub Releases](https://github.com/opeteer/lucas-chess-cli/releases/tag/engines-linux-v1) (`lucas-engines-linux-x86_64.tar.gz`, ~245 MB compressed) to stay within GitHub file-size limits without Git LFS bandwidth caps, installed automatically in 1 command via `./setup-server.sh` or `./lucas-cli.sh setup-engines`.

---

## Quick Start on Any Fresh Linux x86_64 Server

```bash
git clone https://github.com/opeteer/lucas-chess-cli.git
cd lucas-chess-cli

# 1. Install Python dependencies (or isolated .venv) + download all 81 engines & books
./setup-server.sh

# 2. (Optional) Check which engines pass UCI + search on this server CPU
./lucas-cli.sh engines check --workers 8

# 3. Start Hardymann Chess Leagues immediately in background daemon
./lucas-cli.sh start league "Hardymann Chess Leagues" --workers 8 --daemon

# 4. Watch live Unicode chessboard, eval bar, standings, and logs
./lucas-cli.sh watch
```

> Already have Lucas Chess R6 extracted elsewhere on disk? Point to it directly with `export LUCASCHESS_ROOT=/path/to/LucasChessR` or `--root /path/to/LucasChessR` instead of downloading engines again.

---

## Features

- **100% Native Lucas Chess R6 Compatibility**
  - Reads and writes native SQLite + pickle/zlib schemas: `.mvm`, `.league`, `.swiss`, `RoundRobin.sqlite`, `uci_options_v2.sqlite`, `openings.lkop`, and `40H-Openings.epd`.
  - Files created or updated by `lucas-cli` open directly in Lucas Chess R6 GUI (and vice versa).
- **Zero-GUI Parallel UCI Runner & True Mid-Game Pause**
  - Runs `N` concurrent matches asynchronously using per-engine `LD_LIBRARY_PATH` / working directory handling (including Lc0 networks, Maia `go nodes`, and automatic non-AVX2 fallback when moving between CPUs).
  - Supports **True Mid-Game Pause / Resume** via Unix domain socket IPC (`pause`/`resume`): freezes clocks (`GameClock`) and sends UCI `stop` cleanly without time forfeit, plus **graceful pause/stop** (`--graceful`).
  - Detached background daemon (`--daemon`) survives SSH disconnects; reconnect anytime via `watch`, `board`, or `status`.
- **Live Terminal Board & Interactive TUI**
  - Live chessboard per worker in Unicode (`♔♕♖♗♘♙` / `♚♛♜♝♞♟`) or ASCII (`--ascii`), square colors, last-move highlights, live clocks, centipawn/mate eval bar, depth/NPS/PV, ECO opening names, standings, logs, and step-by-step `replay`.
- **Multi-Division & Elo-Weighted Leagues**
  - Custom division names, unequal division sizes, per-boundary promotion/relegation quotas (`--migrations`), continuous multi-season auto-advancement (`--continuous`), and opponent-strength-weighted scoring (`--elo-weighted`).
- **CPU Compatibility Preflight**
  - `engines check` probes every engine with a real UCI handshake + search to catch CPU instruction incompatibilities (`SIGILL` on older CPUs) and skips broken engines with `--skip-broken`.

---

## Common Commands

```bash
# Interactive TUI menu / auto-attach to running daemon
./lucas-cli.sh

# Inspect events, standings, crosstables, and engine health
./lucas-cli.sh list
./lucas-cli.sh info league "Hardymann Chess Leagues"
./lucas-cli.sh standings league "Hardymann Chess Leagues" --crosstable
./lucas-cli.sh engines list --sort elo
./lucas-cli.sh engines check --workers 8

# Create new Tournament, League, or Swiss
./lucas-cli.sh create tournament MyTour --engines "top:16" --time 3+0 --rounds 1 --skip-broken
./lucas-cli.sh create league MyLeague --engines "all" --divisions 3 --division-names "Premier,First,Second" --division-sizes "20,25" --migrations "3,4" --time 1+0 --elo-weighted --continuous --skip-broken
./lucas-cli.sh create swiss WeekendSwiss --engines "top:8" --rounds 4 --time 10+0 --skip-broken

# Start, watch, true-pause, resume, stop
./lucas-cli.sh start league "Hardymann Chess Leagues" --workers 8 --daemon
./lucas-cli.sh watch                  # or: ./lucas-cli.sh board 1
./lucas-cli.sh pause --all            # freezes clocks mid-game without forfeit
./lucas-cli.sh resume --all
./lucas-cli.sh stop --graceful        # wait for active games to finish then exit

# Replay & PGN export
./lucas-cli.sh games tournament Tour1 --limit 20
./lucas-cli.sh replay tournament Tour1 --game 181
./lucas-cli.sh export-pgn league "Hardymann Chess Leagues" --out hardymann.pgn
```

**Dashboard Keybindings:** `←/→` switch worker • `1-4` switch tab (`Workers`, `Standings`, `Games`, `Logs`) • `p` pause/resume worker • `P` pause/resume all • `g` graceful pause • `G` graceful stop • `x` (x2) stop immediately • `f` flip board • `a` toggle Unicode/ASCII • `Enter` replay finished game • `q` detach/quit.

---

## Running Tests

```bash
python3 -m unittest discover -s tests -v
```

---

## License

Licensed under the GNU General Public License v3.0 — see [LICENSE](LICENSE).
