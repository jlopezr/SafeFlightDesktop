"""Text that does not make its neighbours jump when a value gets shorter for a moment.

A HUD field such as ``A: 9.9m`` → ``A: 10.0m`` → ``A: 9.9m`` would change the
width of the bar on every update. ``StickyLength`` keeps the longest length seen
recently and pads shorter values with figure spaces (as wide as a digit): the
field grows at once when a value needs it and shrinks only after values have
stayed shorter for ``hold_s`` seconds.

Pure logic (no Flet), so it can be unit-tested.
"""

from __future__ import annotations

import time
from collections.abc import Callable

FIGURE_SPACE = "\u2007"


class StickyLength:
    def __init__(self, hold_s: float = 8.0, clock: Callable[[], float] = time.monotonic):
        self.hold_s = hold_s
        self.clock = clock
        self.length = 0
        self._last_long = 0.0  # last time a value needed the current length

    def fit(self, text: str) -> str:
        now = self.clock()
        if len(text) >= self.length or now - self._last_long >= self.hold_s:
            self.length = len(text)
            self._last_long = now
        return text + FIGURE_SPACE * (self.length - len(text))
