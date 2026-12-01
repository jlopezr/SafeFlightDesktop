#!/usr/bin/env python3
"""Fleet view: saved configuration and two changing simulated videos, on any desktop.

Never connects MAVLink, opens authorisation, or sends flight commands. Uses a
fresh configuration and observes accessible controls, screenshots and station logs.
Cross-platform version of desktop_fleet_windows_smoke.py (pywinauto), with
pyguitest (tests/gui/flet_gui.py):

  uv run --group gui python tests/gui/desktop_fleet_smoke.py --output build/fleet-smoke
  uv run --group gui python tests/gui/desktop_fleet_smoke.py --output out --executable dist/SafeFlight.exe
"""

import argparse
import hashlib
import json
import sys
import time
from pathlib import Path

from flet_gui import FletGui, write_report
from PIL import Image

TITLE = "SafeFlight · Flota SITL"
KEYS = ("drone_01", "drone_02")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def fleet_config():
    return dict(
        schema=1,
        vehicles=[
            dict(
                vehicle_id=key,
                name=f"Ensayo {i}",
                system_id=i,
                endpoint=dict(transport="tcp", host="127.0.0.1", port=15759 + i, local_port=0),
                video_source="sim:" + key,
                requested_speed_mps=1.0,
                validated_ceiling_m=None,
                trajectory=dict(name=key, points=[]),
            )
            for i, key in enumerate(KEYS, 1)
        ],
    )


def run(executable, output, source=None):
    report = dict(
        platform=sys.platform,
        entrypoint=("executable" if executable else "source") + " --fleet",
        flight_requested=False,
        mavlink_connection_requested=False,
        completed=False,
        executable_sha256=digest(Path(executable).read_bytes()) if executable else None,
    )
    app = FletGui(
        output,
        title=TITLE,
        args=("--fleet",),
        executable=executable,
        source=source,
        # No source assets in this working directory: a built app must bring its own.
        cwd=Path(output).resolve(),
    )
    config_file = app.prepare() / "fleet.json"
    config_file.write_text(json.dumps(fleet_config(), indent=2), encoding="utf-8")
    config_hash = report["configuration_sha256"] = digest(config_file.read_bytes())
    try:
        with app:
            app.wait_for_text("Ensayo 1 · drone_01", exact=True, timeout=60)
            app.maximize()
            app.screenshot("initial-window")

            def simulated(key):
                # A card below the window's bottom edge is not in the accessibility tree.
                app.scroll_into_view("Vídeo " + key)
                texts = app.texts()
                (app.output / f"control-observations-{key}.json").write_text(
                    json.dumps(texts, indent=2, ensure_ascii=False), encoding="utf-8"
                )
                return any("Vídeo: SIMULADO" in t and "sim:" + key in t for t in texts)

            for key in KEYS:
                app.wait(lambda: simulated(key), 30, "Simulated video " + key)

            def capture(name):
                """Hash of each video's picture, each scrolled into view and cropped on its own."""
                hashes = {}
                for key in KEYS:
                    app.scroll_into_view("Vídeo " + key)
                    path = app.screenshot(f"{name}-{key}")
                    with Image.open(path) as shot:
                        # The screenshot is in pixels, extents in points (2x on Retina).
                        scale = shot.width / app.gui.geometry(app.window)[2]
                        x, y, w, h = app.extents(app.named("Vídeo " + key))
                        assert w > 0 and h > 0, (key, w, h)
                        box = tuple(round(v * scale) for v in (x, y, x + w, y + h))
                        assert box[2] <= shot.width and box[3] <= shot.height, (key, box)
                        hashes[key] = digest(shot.crop(box).tobytes())
                return hashes

            first = capture("01-config-and-video")
            app.scroll_into_view("Ensayo 2 · drone_02")
            app.click("Ensayo 2 · drone_02")
            app.wait_for_text("Ensayo 2 · SYSID 2", exact=True, timeout=20)
            time.sleep(2)
            second = capture("02-second-selected")
            assert all(first[k] != second[k] for k in KEYS), "A simulated video did not change"

            states = {}

            def disconnected_states():
                for log in (app.logs / "fleet").glob("*/*.jsonl"):
                    entries = [
                        json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()
                    ]
                    assert not any(e["event"] in ("CONNECT", "PENDING") for e in entries)
                    rows = [e for e in entries if e["event"] == "TELEMETRY"]
                    if rows:
                        states[log.stem] = rows[-1]["detail"]
                return len(states) == 2

            app.wait(disconnected_states, 30, "Station logs")
            assert all(
                not s["snapshot"]["connected"] and s["authorization"]["state"] == "MONITOR"
                for s in states.values()
            )
            assert digest(config_file.read_bytes()) == config_hash
            report.update(
                initial_frame_hashes=first,
                later_frame_hashes=second,
                final_states=states,
                saved_configuration_loaded=True,
                configuration_unchanged=True,
                selection_changed=True,
                two_simulated_videos_changing=True,
            )
            exit_code = app.close()
            assert exit_code == 0, "Backend exit code " + str(exit_code)
            report.update(completed=True, exit_code=exit_code)
    except Exception as exc:
        report["error"] = type(exc).__name__ + ": " + str(exc)
        raise
    finally:
        write_report(output, report)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--executable", type=Path, help="built app (default: run from source)")
    parser.add_argument("--source", type=Path, help="app.py to run (default: this checkout)")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    run(args.executable, args.output, args.source)
