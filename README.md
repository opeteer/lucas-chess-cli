# lucas-chess-cli

Headless pure-Python CLI & Live TUI for **Lucas Chess R6** (`R 6.2.4`) — built for running and managing engine tournaments, multi-division leagues, and Swiss events on Linux servers **without Qt, GUI, or Xvfb**, while staying natively compatible with Lucas Chess R6 database formats (`.mvm`, `.league`, `.swiss`).

> **Note:** Upstream Lucas Chess R6 binaries (`bin/`) and assets (`Resources/`) are **not** bundled in this repository (~1.1 GB, including engines >100 MB). Point `lucas-cli` at an existing Linux Lucas Chess R6 installation directory (via placement inside `LucasChessR/`, `--root`, or `LUCASCHESS_ROOT`).

---

## Features

- **100% Native Lucas Chess R6 Compatibility**
  - Reads and writes native SQLite + pickle/zlib schemas: `.mvm` (`Tournament`), `.league` (`League`), `.swiss` (`Swiss`), `RoundRobin.sqlite`, `uci_options_v2.sqlite`, `openings.lkop`, and `40H-Openings.epd`.
  - Files created or updated by `lucas-cli` can be opened directly in the Lucas Chess R6 GUI (and vice versa).
- **Zero-GUI Parallel UCI Runner**
  - Runs `N` concurrent matches asynchronously using `OSEngines.py` metadata and per-engine `LD_LIBRARY_PATH` / working directory handling (including Lc0 networks & Maia `go nodes`).
  - Supports **True Mid-Game Pause / Resume** via Unix domain socket IPC (`pause`/`resume`): freezes clocks (`GameClock`) and sends UCI `stop` cleanly without time forfeit, plus **graceful pause/stop** (`--graceful`).
  - Detached background daemon (`--daemon`) survives SSH disconnects; reconnect anytime via `watch`, `board`, or `status`.
- **Live Terminal Board & Interactive TUI**
  - Live chessboard per worker in Unicode (`♔♕♖♗♘♙` / `♚♛♜♝♞♟`) or ASCII (`--ascii`), square colors, last-move highlights, live clocks, centipawn/mate eval bar, depth/NPS/PV, ECO opening names, standings, logs, and step-by-step `replay`.
- **Multi-Division & Elo-Weighted Leagues**
  - Supports custom division names, uneven division sizes, per-boundary promotion/relegation quotas (`--migrations`), continuous multi-season auto-advancement (`--continuous`), and optional opponent-strength-weighted points (`--elo-weighted`).
- **CPU Compatibility Preflight**
  - `engines check` probes every engine with a real UCI handshake + search to catch CPU instruction incompatibilities (`SIGILL` on older AVX/BMI2 builds) and lets you exclude them automatically with `--skip-broken`.

---

## Requirements

- Linux with **Python 3.10+** (tested on Python 3.12 and 3.14)
- Existing **Lucas Chess R6** Linux directory (`bin/` and `Resources/`)
- Python dependencies (no PySide6 / Qt needed):
  - `python-chess>=1.999`
  - `rich>=13.0.0`
  - `psutil>=5.9.8`

---

## Installation

### Option 1: Install alongside Lucas Chess R6 (recommended)

Clone directly or point to your `LucasChessR` folder:

```bash
git clone https://github.com/opeteer/lucas-chess-cli.git
cd lucas-chess-cli
pip install -r requirements-cli.txt

# Point to your Lucas Chess R6 installation directory (or place files inside LucasChessR/)
export LUCASCHESS_ROOT=/path/to/LucasChessR
./lucas-cli.sh --help
```

### Option 2: Install as a CLI package (`lucas-cli`)

```bash
git clone https://github.com/opeteer/lucas-chess-cli.git
cd lucas-chess-cli
pip install .

# Auto-detects ~/LucasChessR, /opt/LucasChessR, CWD, or LUCASCHESS_ROOT / --root
lucas-cli --root /path/to/LucasChessR list
```

If you store `lucas_cli/` and `lucas-cli.sh` inside your `LucasChessR/` folder, both `root` and `UserData/` are detected automatically without extra flags.

---

## Quick Usage

### 1. Inspect engines & verify CPU compatibility

```bash
./lucas-cli.sh engines list --sort elo
./lucas-cli.sh engines check --workers 8
```

### 2. Create events

```bash
# Double round-robin tournament (.mvm)
./lucas-cli.sh create tournament MyTour --engines "top:16" --time 3+0 --rounds 1 --skip-broken

# 3-division continuous league (.league) with custom division names, quotas, and Elo weighting
./lucas-cli.sh create league MyLeague \
  --engines "top:79" \
  --divisions 3 \
  --division-names "Premier League,First League,Second League" \
  --division-sizes "20,25" \
  --migrations "3,4" \
  --time 1+0 \
  --elo-weighted \
  --continuous \
  --skip-broken

# Swiss tournament (.swiss)
./lucas-cli.sh create swiss SuperBlitz --engines "top:4" --time 10+0 --rounds 2 --skip-broken
```

### 3. Run headless in background or foreground TUI

```bash
# Background daemon (safe if SSH disconnects)
./lucas-cli.sh start tournament MyTour --workers 8 --daemon

# Live TUI dashboard attached to running daemon (tabs: Workers, Standings, Games, Logs)
./lucas-cli.sh watch            # add --ascii for plain ASCII pieces

# Focused live board for Worker #1
./lucas-cli.sh board 1

# Quick status check
./lucas-cli.sh status
```

**Interactive Dashboard Keys:** `←/→` switch worker • `1-4` switch tab • `p` pause/resume worker • `P` pause/resume all • `g` graceful pause • `G` graceful stop • `x` (x2) stop immediately • `f` flip board • `a` toggle Unicode/ASCII • `Enter` replay finished game • `q` detach/quit.

### 4. Pause, resume, edit, inspect standings, replay & export PGN

```bash
# True Mid-Game Pause (freezes clocks without time forfeit) / Resume / Graceful Stop
./lucas-cli.sh pause --all
./lucas-cli.sh resume --all
./lucas-cli.sh stop --graceful

# Edit tournament participants (e.g., remove crashing engines & clean up their games)
./lucas-cli.sh edit tournament MyTour --remove-engines "Weiss 1.2,Delocto 0.61n"

# Standings, crosstable, game list, terminal replay, PGN export
./lucas-cli.sh list
./lucas-cli.sh standings league MyLeague --crosstable
./lucas-cli.sh games tournament MyTour --limit 20
./lucas-cli.sh replay tournament MyTour --game 1
./lucas-cli.sh export-pgn tournament MyTour --out mytour.pgn
```

---

## Project Layout

```text
lucas_cli/
├── __main__.py          # CLI argument parser & command dispatcher
├── paths.py             # Lucas Chess R6 root / UserData / IPC path resolution
├── compat/              # Native codecs: huella, FIDE Elo, pickle shim, SQLite, zlib Game codec
├── catalog/             # Engine catalog (OSEngines.py + uci_options_v2) & ECO/Norman/Polyglot
├── models/              # Tournament (.mvm), League (.league), Swiss (.swiss) models
├── runner/              # Async UCI driver, GameClock, MatchRunner, Orchestrator, Unix IPC daemon
└── ui/                  # Unicode/ASCII board renderer, Rich tables, replay viewer, Live TUI
tests/
└── test_core.py         # Standalone unit tests (codecs, pairings, weighted league, clock, board)
```

---

## Running Tests

```bash
python3 -m unittest discover -s tests -v
```

---

## License

Licensed under the GNU General Public License v3.0 — see [LICENSE](LICENSE).
