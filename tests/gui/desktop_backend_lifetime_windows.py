#!/usr/bin/env python3
"""Native Windows crash test without connecting, authorising, or flying."""

import json
import os
import subprocess
import sys
import time
from pathlib import Path

from pywinauto import Desktop

ROOT = Path(__file__).resolve().parents[2]
TITLE = "SafeFlight · Flota SITL"


def main():
    assert sys.platform == "win32"
    assert not Desktop(backend="uia").windows(title=TITLE), "Close the existing fleet window first"
    work = ROOT / "build" / "backend-lifetime"
    work.mkdir(parents=True, exist_ok=True)
    config = work / "config"
    config.mkdir(exist_ok=True)
    assert not (config / "fleet.json").exists(), "Use a fresh configuration"
    env = {
        **os.environ,
        "SAFEFLIGHT_CONFIG_DIR": str(config),
        "SAFEFLIGHT_LANG": "es",  # the checks look for the Spanish texts
        "SAFEFLIGHT_LOG_DIR": str(work / "logs"),
    }
    report = dict(native_windows=True, flight_requested=False, completed=False)
    with (work / "console.txt").open("w") as console:
        process = subprocess.Popen(
            [sys.executable, "-B", str(ROOT / "src/safeflight/app.py"), "--fleet"],
            cwd=ROOT,
            env=env,
            stdout=console,
            stderr=console,
        )
        try:
            deadline = time.monotonic() + 60
            windows = []
            while time.monotonic() < deadline:
                windows = Desktop(backend="uia").windows(title=TITLE)
                if windows and len(windows[0].descendants()) > 30:
                    break
                assert process.poll() is None, "Backend failed before rendering"
                time.sleep(0.2)
            assert windows, "Native window was not rendered"
            window = windows[0]
            time.sleep(1)
            window.capture_as_image().save(str(work / "before-backend-loss.png"))
            states = {}
            for log in (work / "logs" / "fleet").glob("*/*.jsonl"):
                entries = [json.loads(line) for line in log.read_text().splitlines()]
                last = next(e for e in reversed(entries) if e["event"] == "TELEMETRY")
                states[log.stem] = last["detail"]
                assert last["detail"]["authorization"]["state"] == "MONITOR"
                assert last["detail"]["snapshot"]["connected"] is False
            assert len(states) == 2
            report.update(
                backend_pid=process.pid, frontend_pid=window.process_id(), initial_states=states
            )
            process.kill()
            process.wait(10)
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline and Desktop(backend="uia").windows(title=TITLE):
                time.sleep(0.1)
            assert not Desktop(backend="uia").windows(title=TITLE), (
                "Orphan frontend remains after backend death"
            )
            report.update(completed=True, orphan_window=False)
        finally:
            if process.poll() is None:
                process.terminate()
                process.wait(10)
            (work / "report.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
