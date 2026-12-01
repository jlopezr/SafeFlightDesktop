#!/usr/bin/env python3
"""Backend crash test of the fleet view, on any desktop: never connects, authorises or flies.

Kills the Python backend and checks the Flet window does not outlive it.
Cross-platform with pyguitest (tests/gui/flet_gui.py):

  uv run --group gui python tests/gui/desktop_backend_lifetime.py [--output build/backend-lifetime]
"""

import argparse
import json
import sys
import time
from pathlib import Path

from flet_gui import ROOT, FletGui, write_report

TITLE = "SafeFlight · Flota SITL"


def fleet_states(logs):
    states = {}
    for log in (logs / "fleet").glob("*/*.jsonl"):
        entries = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
        rows = [e for e in entries if e["event"] == "TELEMETRY"]
        if rows:
            states[log.stem] = rows[-1]["detail"]
    return states


def run(output):
    report = dict(platform=sys.platform, flight_requested=False, completed=False)
    try:
        with FletGui(output, title=TITLE, args=("--fleet",)) as app:
            assert not (app.config / "fleet.json").exists(), "Use a fresh configuration"
            app.wait(lambda: len(app.texts()) > 30, 60, "Fleet view")
            states = app.wait(lambda: (s := fleet_states(app.logs)) and len(s) == 2 and s, 30)
            for state in states.values():
                assert state["authorization"]["state"] == "MONITOR"
                assert state["snapshot"]["connected"] is False
            app.screenshot("before-backend-loss")
            report.update(
                backend_pid=app.process.pid, frontend_pid=app.window.pid, initial_states=states
            )

            app.process.kill()
            app.process.wait(timeout=10)
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline and app.gui.is_window_open(app.window):
                time.sleep(0.2)
            orphan = app.gui.is_window_open(app.window)
            report["orphan_window"] = orphan
            assert not orphan, "Orphan frontend remains after backend death"
            report["completed"] = True
    finally:
        write_report(output, report)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--output", type=Path, default=ROOT / "build" / "backend-lifetime")
    run(parser.parse_args().output)
