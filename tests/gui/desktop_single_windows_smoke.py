#!/usr/bin/env python3
"""Open/close a built single-vehicle Windows UI without connecting or flying."""

import argparse
import contextlib
import hashlib
import json
import os
import subprocess
import time
from pathlib import Path

from pywinauto import Desktop


def run(executable, output):
    executable, output = executable.resolve(), output.resolve()
    assert not Desktop(backend="uia").windows(title="SafeFlight")
    output.mkdir(parents=True, exist_ok=False)
    config = output / "config"
    config.mkdir()
    env = {
        **os.environ,
        "ENV_MODE": "dev",
        "SAFEFLIGHT_CONFIG_DIR": str(config),
        "SAFEFLIGHT_LANG": "es",  # the checks look for the Spanish texts
        "SAFEFLIGHT_LOG_DIR": str(output / "logs"),
    }
    for name in ("SIM_CONN_STR", "REAL_CONN_STR"):
        env.pop(name, None)
    report = dict(
        native_windows=True,
        entrypoint="SafeFlight.exe",
        flight_requested=False,
        executable_sha256=hashlib.sha256(executable.read_bytes()).hexdigest(),
        completed=False,
    )
    process = None
    window = None
    with (output / "console.txt").open("w") as console:
        try:
            process = subprocess.Popen([str(executable)], env=env, stdout=console, stderr=console)
            deadline = time.monotonic() + 60
            ready = False
            while time.monotonic() < deadline:
                windows = Desktop(backend="uia").windows(title="SafeFlight")
                if windows:
                    candidate = windows[0]
                    window = candidate
                    candidate.set_focus()
                    if any(e.window_text() == "CONECTAR" for e in candidate.descendants()):
                        ready = True
                        break
                assert process.poll() is None, "Executable exited before rendering"
                time.sleep(0.2)
            assert ready, "Single-vehicle UI did not render its CONNECT control"
            window.set_focus()
            time.sleep(2)
            texts = [e.window_text() for e in window.descendants()]
            assert any("monitoriz" in t.casefold() for t in texts), "Monitor status not displayed"
            assert any(t == "CONECTAR" for t in texts), "Connection control missing"
            window.capture_as_image().save(str(output / "single-monitor.png"))
            window.close()
            process.wait(20)
            console.flush()
            assert "[LINK] Conectando" not in (output / "console.txt").read_text()
            report.update(
                completed=True,
                monitor_displayed=True,
                connection_requested=False,
                exit_code=process.returncode,
            )
        finally:
            if process and process.poll() is None:
                if window:
                    with contextlib.suppress(Exception):
                        window.close()
                process.terminate()
                process.wait(10)
            (output / "report.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--executable", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    run(args.executable, args.output)
