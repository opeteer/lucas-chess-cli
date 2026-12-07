#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "${SCRIPT_DIR}"

echo "=== Setup lucas-chess-cli Server ==="

if ! command -v python3 >/dev/null 2>&1; then
    echo "Error: python3 tidak ditemukan. Pasang Python 3.10+ terlebih dahulu." >&2
    exit 1
fi

# Gunakan python3 sistem jika dependensi sudah ada, atau buat .venv terisolasi
if python3 -c "import chess, rich, psutil" >/dev/null 2>&1; then
    PYTHON_BIN="python3"
    echo "[1/3] Dependensi Python sudah tersedia di sistem."
else
    echo "[1/3] Membuat virtualenv .venv dan memasang dependensi..."
    python3 -m venv "${SCRIPT_DIR}/.venv"
    PYTHON_BIN="${SCRIPT_DIR}/.venv/bin/python"
    "${PYTHON_BIN}" -m pip install --upgrade pip >/dev/null
    "${PYTHON_BIN}" -m pip install -r "${SCRIPT_DIR}/requirements-cli.txt"
fi

echo "[2/3] Mengunduh & memasang 81 engine UCI + buku pembukaan..."
PYTHONPATH="${SCRIPT_DIR}" "${PYTHON_BIN}" -m lucas_cli setup-engines "$@"

echo "[3/3] Memeriksa daftar event & status liga..."
PYTHONPATH="${SCRIPT_DIR}" "${PYTHON_BIN}" -m lucas_cli list

echo
echo "Siap! Contoh menjalankan Hardymann Chess Leagues:"
echo "  ./lucas-cli.sh start league \"Hardymann Chess Leagues\" --workers 8 --daemon"
echo "  ./lucas-cli.sh watch"
