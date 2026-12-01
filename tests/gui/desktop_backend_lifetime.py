#!/usr/bin/env python3
"""Backend crash test, on any desktop: never connects, authorises or flies.

Kills the Python backend (SIGKILL / TerminateProcess) and checks the Flet window
does not outlive it (src/safeflight/config/native_lifetime.py), in the fleet and
the single-vehicle view. Cross-platform with pyguitest (tests/gui/flet_gui.py):

  uv run --group gui python tests/gui/desktop_backend_lifetime.py [--view fleet|single|both]
"""

import argparse
import json
import sys
import time
from pathlib import Path

from flet_gui import ROOT, FletGui, write_report

VIEWS = {
    "fleet": dict(title="SafeFlight · Flota SITL", args=("--fleet",)),
    "single": dict(title="SafeFlight", args=()),
}


def fleet_states(logs):
    states = {}
    for log in (logs / "fleet").glob("*/*.jsonl"):
        entries = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
        rows = [e for e in entries if e["event"] == "TELEMETRY"]
        if rows:
            states[log.stem] = rows[-1]["detail"]
    return states


def run_view(view, output):
    report = dict(platform=sys.platform, view=view, flight_requested=False, completed=False)
    try:
        with FletGui(output, **VIEWS[view]) as app:
            if view == "fleet":
                assert not (app.config / "fleet.json").exists(), "Use a fresh configuration"
                app.wait(lambda: len(app.texts()) > 30, 60, "Fleet view")
                states = app.wait(lambda: (s := fleet_states(app.logs)) and len(s) == 2 and s, 30)
                for state in states.values():
                    assert state["authorization"]["state"] == "MONITOR"
                    assert state["snapshot"]["connected"] is False
                report["initial_states"] = states
            else:
                app.wait_for_text("MODO:")
            app.screenshot("before-backend-loss")
            report.update(backend_pid=app.process.pid, frontend_pid=app.window.pid)

            app.process.kill()
            app.process.wait(timeout=10)
            start = time.monotonic()
            while time.monotonic() - start < 10 and app.gui.is_window_open(app.window):
                time.sleep(0.2)
            orphan = app.gui.is_window_open(app.window)
            report["orphan_window"] = orphan
            report["window_gone_after_s"] = None if orphan else round(time.monotonic() - start, 1)
            assert not orphan, "Orphan frontend remains after backend death"
            report["completed"] = True
    finally:
        write_report(output, report)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--view", choices=["fleet", "single", "both"], default="both")
    parser.add_argument("--output", type=Path, default=ROOT / "build" / "backend-lifetime")
    args = parser.parse_args()
    for view in VIEWS if args.view == "both" else [args.view]:
        run_view(view, args.output / view)
