"""Monotonic chess clock with true mid-game pause & resume support."""

from __future__ import annotations

import time


class GameClock:
    """Fischer time control clock where paused duration never consumes player time."""

    def __init__(self, minutes: float, increment_sec: float = 0.0):
        base_ms = max(1000.0, float(minutes) * 60.0 * 1000.0)
        self.white_ms: float = base_ms
        self.black_ms: float = base_ms
        self.inc_ms: float = max(0.0, float(increment_sec) * 1000.0)
        self.active_side: bool | None = None
        self._turn_start: float | None = None
        self._accumulated_turn_ms: float = 0.0
        self.paused: bool = False

    def start_turn(self, is_white: bool) -> None:
        self.active_side = is_white
        self._accumulated_turn_ms = 0.0
        self.paused = False
        self._turn_start = time.monotonic()

    def pause(self) -> None:
        """Freeze the clock cleanly; time spent paused is never deducted."""
        if self.paused or self._turn_start is None or self.active_side is None:
            self.paused = True
            return
        elapsed = (time.monotonic() - self._turn_start) * 1000.0
        self._accumulated_turn_ms += elapsed
        if self.active_side:
            self.white_ms = max(0.0, self.white_ms - elapsed)
        else:
            self.black_ms = max(0.0, self.black_ms - elapsed)
        self._turn_start = None
        self.paused = True

    def resume(self) -> None:
        if not self.paused:
            return
        self.paused = False
        if self.active_side is not None:
            self._turn_start = time.monotonic()

    def stop_turn(self, is_white: bool, apply_increment: bool = True) -> tuple[float, float, bool]:
        """Finish current move turn. Returns (move_elapsed_ms, remaining_ms, flagged)."""
        elapsed = 0.0
        if self._turn_start is not None and not self.paused:
            elapsed = (time.monotonic() - self._turn_start) * 1000.0
            if is_white:
                self.white_ms -= elapsed
            else:
                self.black_ms -= elapsed
        total_move_ms = self._accumulated_turn_ms + elapsed
        self._turn_start = None
        self._accumulated_turn_ms = 0.0
        self.active_side = None

        rem = self.white_ms if is_white else self.black_ms
        if rem <= 0.0:
            if is_white:
                self.white_ms = 0.0
            else:
                self.black_ms = 0.0
            return total_move_ms, 0.0, True

        if apply_increment and self.inc_ms > 0.0:
            if is_white:
                self.white_ms += self.inc_ms
                rem = self.white_ms
            else:
                self.black_ms += self.inc_ms
                rem = self.black_ms
        return total_move_ms, rem, False

    def remaining_ms(self, is_white: bool) -> float:
        w, b = self.snapshot()
        return w if is_white else b

    def snapshot(self) -> tuple[float, float]:
        """Return live (white_ms, black_ms) without mutating internal state."""
        w = self.white_ms
        b = self.black_ms
        if self._turn_start is not None and not self.paused and self.active_side is not None:
            elapsed = (time.monotonic() - self._turn_start) * 1000.0
            if self.active_side:
                w = max(0.0, w - elapsed)
            else:
                b = max(0.0, b - elapsed)
        return w, b
