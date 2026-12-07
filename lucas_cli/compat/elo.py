"""FIDE Elo delta calculation matching Code.Z.Util.fide_elo."""

from __future__ import annotations


def fide_elo(elo_player: int, elo_rival: int, result_int: int) -> int:
    """Return integer Elo delta matching Lucas Chess Util.fide_elo.

    result_int: 1 for win, 0 for draw, -1 for loss.
    """
    if result_int == 1:
        score = 1.0
    elif result_int == 0:
        score = 0.5
    else:
        score = 0.0

    if elo_player <= 1200:
        k = 40.0
    elif elo_player <= 2100:
        k = 32.0
    elif elo_rival < 2400:
        k = 24.0
    else:
        k = 16.0

    prob = 1.0 / (1.0 + 10.0 ** ((elo_rival - elo_player) / 400.0))
    return int(k * (score - prob))
