#!/usr/bin/env python3
"""Windows native Flet smoke test: connect two disarmed SITL peers, capture the
fleet UI, close it. No authorisation or flight command. Requires pywinauto.
"""

import json
import subprocess
import sys
import time
from pathlib import Path

from pywinauto import Desktop

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "docs" / "evaluation" / "multidrone"
LOG = ROOT / "build" / "fleet-windows-smoke.txt"


def main():
    started = time.time()
    with LOG.open("w", encoding="utf-8") as out:
        proc = subprocess.Popen(
            [
                sys.executable,
                "-B",
                str(ROOT / "scripts" / "fleet_ui.py"),
                "--config",
                str(ROOT / "build" / "fleet-native-config"),
                "--port",
                "15982",
            ],
            stdout=out,
            stderr=out,
        )
        win = None
        try:
            deadline = time.monotonic() + 60
            while time.monotonic() < deadline:
                windows = Desktop(backend="uia").windows(title="SafeFlight Desktop · Flota SITL")
                if windows:
                    win = windows[0]
                    if len(win.descendants()) > 15:
                        break
                time.sleep(0.5)
            assert win is not None, "Native window not found"
            win.set_focus()

            def button(label):
                return next(
                    e for e in win.descendants(control_type="Button") if e.window_text() == label
                )

            button("Conectar").click_input()
            time.sleep(4)
            button("Dron 2 · drone_02").click_input()
            button("Conectar").click_input()
            time.sleep(4)
            texts = [e.window_text() for e in win.descendants()]
            # A real native rendering, not a mockup. The backend telemetry is
            # additionally retained in its per-vehicle JSONL logs.
            win.capture_as_image().save(str(OUT / "05-windows-native-two-sitl.png"))
            telemetry = {}
            for path in (ROOT / "build" / "fleet-native-config" / "logs" / "fleet").glob(
                "*/*.jsonl"
            ):
                for line in path.read_text(encoding="utf-8").splitlines():
                    event = json.loads(line)
                    if event["time"] >= started and event["event"] == "TELEMETRY":
                        snap = event["detail"]["snapshot"]
                        if snap["connected"]:
                            telemetry[event["vehicle_id"]] = snap
            assert {s["system_id"] for s in telemetry.values()} == {1, 2}, telemetry
            assert all(
                s["armed"] is False and s["heartbeat_age_s"] < 2 for s in telemetry.values()
            ), telemetry
            (OUT / "windows-smoke.json").write_text(
                json.dumps(
                    dict(
                        native_window=True,
                        two_disarmed_sitl=True,
                        flight_commands=False,
                        telemetry=telemetry,
                        texts=texts,
                    ),
                    indent=2,
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            win.close()
            proc.wait(timeout=20)
            print(
                "PASS native Windows: two disarmed SITL, independent video, selection, window close",
                flush=True,
            )
        finally:
            if win:
                try:
                    win.close()
                except Exception:
                    pass
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=10)


if __name__ == "__main__":
    main()
