"""HUD fields keep their recent width (safeflight.ui.sticky_text)."""

from safeflight.ui.sticky_text import FIGURE_SPACE, StickyLength


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


def test_grows_at_once_and_shrinks_only_after_the_hold():
    clock = Clock()
    field = StickyLength(hold_s=8, clock=clock)
    assert field.fit("A: 9.9m") == "A: 9.9m"
    assert field.fit("A: 10.0m") == "A: 10.0m"  # longer: grows immediately
    clock.now = 3
    assert field.fit("A: 9.9m") == "A: 9.9m" + FIGURE_SPACE  # shorter for a moment: same width
    clock.now = 7.9
    assert field.fit("A: 9.8m") == "A: 9.8m" + FIGURE_SPACE
    clock.now = 8
    assert field.fit("A: 9.7m") == "A: 9.7m"  # shorter for the whole hold: shrinks


def test_a_long_value_during_the_hold_restarts_it():
    clock = Clock()
    field = StickyLength(hold_s=8, clock=clock)
    field.fit("D: 100m")
    clock.now = 6
    field.fit("D: 100m")
    clock.now = 10  # only 4 s since the last long value
    assert field.fit("D: 99m") == "D: 99m" + FIGURE_SPACE
