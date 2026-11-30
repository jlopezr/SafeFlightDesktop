"""Window captures and colour checks for the UI video scenarios (macOS).

Only the app's own window is captured, by window id (``screencapture -l``), so
other windows on the screen never end up in the evidence, even when they cover
the app. The checks look for colours that only one picture has, so they do not
depend on where each video sits in the layout:

* the RTSP test pattern (ffmpeg ``testsrc``) has a saturated magenta bar that
  neither the map nor the UI uses;
* the synthetic fleet video of drone_02 has a flat purple background (#382245,
  models/FleetVideo.py).
"""

from __future__ import annotations

import json
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

from PIL import Image

_JXA_WINDOWS = """
ObjC.import('CoreGraphics');
const list = ObjC.deepUnwrap(ObjC.castRefToObject(
    $.CGWindowListCopyWindowInfo($.kCGWindowListOptionAll, $.kCGNullWindowID)));
JSON.stringify(list.filter(w => w.kCGWindowOwnerName === 'Flet')
    .map(w => ({id: w.kCGWindowNumber, pid: w.kCGWindowOwnerPID,
                w: w.kCGWindowBounds.Width, h: w.kCGWindowBounds.Height})));
"""


def supported() -> bool:
    return sys.platform == "darwin"


def flet_windows() -> list:
    out = subprocess.run(
        ["osascript", "-l", "JavaScript", "-e", _JXA_WINDOWS],
        capture_output=True,
        text=True,
        timeout=20,
    )
    return json.loads(out.stdout or "[]") if out.returncode == 0 else []


def flet_client_pids() -> set:
    """PIDs of running Flet desktop clients (macOS/Linux)."""
    if sys.platform.startswith("win"):
        return set()
    pattern = "Flet.app/Contents/MacOS/Flet" if sys.platform == "darwin" else "flet/flet"
    out = subprocess.run(["pgrep", "-f", pattern], capture_output=True, text=True)
    return {int(p) for p in out.stdout.split()}


def app_window_id(exclude_pids: set) -> int | None:
    """Newest main window of a Flet client not in ``exclude_pids``.

    Window titles of other apps are hidden without the Screen Recording
    permission, so the window is found by its process instead; any layer, since
    an always-on-top window is on the floating layer. The menu bar strips the
    client also owns are excluded by size."""
    ids = [
        w["id"]
        for w in flet_windows()
        if w["pid"] not in exclude_pids and w["w"] >= 200 and w["h"] >= 150
    ]
    return max(ids) if ids else None


def capture(path: Path, exclude_pids: set) -> Path | None:
    """Capture only the app window; None when it cannot be captured."""
    if not supported():
        return None
    window = app_window_id(exclude_pids)
    if window is None:
        return None
    path.parent.mkdir(parents=True, exist_ok=True)
    result = subprocess.run(
        ["screencapture", "-x", "-o", f"-l{window}", str(path)], capture_output=True, timeout=20
    )
    return path if result.returncode == 0 and path.exists() else None


def fraction(path: Path, predicate: Callable[[int, int, int], bool]) -> float:
    """Share of the window's pixels (downscaled) that match ``predicate``."""
    with Image.open(path) as image:
        image = image.convert("RGB")
        image = image.resize((max(1, image.width // 4), max(1, image.height // 4)))
        pixels = (
            list(image.getdata())
            if not hasattr(image, "get_flattened_data")
            else list(image.get_flattened_data())
        )
    if not pixels:
        return 0.0
    return sum(1 for r, g, b in pixels if predicate(r, g, b)) / len(pixels)


def is_test_pattern(r: int, g: int, b: int) -> bool:
    """Magenta bar of the RTSP test pattern (≈ 224,64,240 on screen)."""
    return r > 190 and g < 110 and b > 200


def is_drone02_sim(r: int, g: int, b: int) -> bool:
    """Background of drone_02's synthetic video (#382245 ≈ 56,34,69)."""
    return 44 <= r <= 70 and 22 <= g <= 48 and 56 <= b <= 84 and b > r + 6 and r > g + 10
