#!/usr/bin/env python3
"""Built fleet UI: saved configuration and two changing simulated videos.

Never connects MAVLink, opens authorisation, or sends flight commands. Uses a
fresh configuration and observes native controls, screenshots and station logs.
"""

import argparse
import contextlib
import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path

from pywinauto import Desktop

TITLE = "SafeFlight · Flota SITL"
KEYS = ("drone_01", "drone_02")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def run(executable, output, source=None):
    assert sys.platform == "win32"
    executable = executable.resolve() if executable else None
    source = source.resolve() if source else None
    output = output.resolve()
    assert not Desktop(backend="uia").windows(title=TITLE), "Close the existing fleet window first"
    output.mkdir(parents=True, exist_ok=False)
    config = output / "config"
    config.mkdir()
    config_file = config / "fleet.json"
    config_file.write_text(
        json.dumps(
            dict(
                schema=1,
                vehicles=[
                    dict(
                        vehicle_id=key,
                        name=f"Ensayo {i}",
                        system_id=i,
                        endpoint=dict(
                            transport="tcp", host="127.0.0.1", port=15759 + i, local_port=0
                        ),
                        video_source="sim:" + key,
                        requested_speed_mps=1.0,
                        validated_ceiling_m=None,
                        trajectory=dict(name=key, points=[]),
                    )
                    for i, key in enumerate(KEYS, 1)
                ],
            ),
            indent=2,
        ),
        encoding="utf-8",
    )
    config_hash = digest(config_file.read_bytes())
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
        entrypoint="SafeFlight.exe --fleet" if executable else "src/safeflight/app.py --fleet",
        flight_requested=False,
        mavlink_connection_requested=False,
        completed=False,
        executable_sha256=digest(executable.read_bytes()) if executable else None,
        configuration_sha256=config_hash,
    )
    process = None
    window = None

    def wait(predicate, seconds=30):
        until = time.monotonic() + seconds
        while time.monotonic() < until:
            value = predicate()
            if value:
                return value
            if process and process.poll() is not None:
                raise RuntimeError("Backend exited before completion")
            time.sleep(0.2)
        raise TimeoutError("Native GUI condition timed out")

    with (output / "console.txt").open("w") as console:
        try:
            # No source assets are available in this working directory: all app
            # resources must come from the distribution, configuration from env.
            command = [str(executable)] if executable else [sys.executable, "-B", str(source)]
            process = subprocess.Popen(
                [*command, "--fleet"], cwd=output, env=env, stdout=console, stderr=console
            )

            def rendered():
                nonlocal window
                windows = Desktop(backend="uia").windows(title=TITLE)
                if not windows:
                    return False
                window = windows[0]
                return any(e.window_text() == "Ensayo 1 · drone_01" for e in window.descendants())

            wait(rendered, 60)
            import win32con
            import win32gui

            hwnd = window.handle

            def native_state():
                return dict(
                    rectangle=win32gui.GetWindowRect(hwnd),
                    minimized=bool(win32gui.IsIconic(hwnd)),
                    visible=bool(win32gui.IsWindowVisible(hwnd)),
                )

            def restore():
                if win32gui.IsIconic(hwnd):
                    win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
                win32gui.ShowWindow(hwnd, win32con.SW_MAXIMIZE)
                with contextlib.suppress(Exception):
                    win32gui.SetForegroundWindow(hwnd)
                window.set_focus()
                if win32gui.GetForegroundWindow() != hwnd:
                    Desktop(backend="win32").window(handle=hwnd).set_focus()
                wait(lambda: win32gui.GetForegroundWindow() == hwnd, 5)

            report["window_before_restore"] = native_state()
            win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
            win32gui.ShowWindow(hwnd, win32con.SW_MAXIMIZE)
            with contextlib.suppress(Exception):
                win32gui.SetForegroundWindow(hwnd)
            time.sleep(1)
            report["window_after_restore"] = native_state()
            restore()
            shot = window.capture_as_image()
            assert win32gui.GetForegroundWindow() == hwnd, "Foreground changed during capture"
            if shot:
                shot.save(str(output / "initial-window.png"))

            def simulated():
                texts = []
                observations = []
                for e in window.descendants():
                    name = e.window_text()
                    texts.append(name)
                    value = None
                    try:
                        value = e.iface_value.CurrentValue
                        if isinstance(value, str):
                            texts.append(value)
                    except Exception:
                        pass
                    if name or value:
                        observations.append(
                            dict(kind=e.element_info.control_type, name=name, value=value)
                        )
                (output / "control-observations.json").write_text(
                    json.dumps(observations, indent=2), encoding="utf-8"
                )
                return all(
                    any("Vídeo: SIMULADO" in t and "sim:" + key in t for t in texts) for key in KEYS
                )

            wait(simulated)
            images = {}
            for key in KEYS:
                matches = [e for e in window.descendants() if e.window_text() == "Vídeo " + key]
                assert matches, "Simulated video accessibility element missing: " + key
                images[key] = matches[0]

            def capture(name):
                restore()
                shot = window.capture_as_image()
                assert win32gui.GetForegroundWindow() == hwnd, "Foreground changed during capture"
                shot.save(str(output / (name + ".png")))
                bounds = window.rectangle()
                hashes = {}
                for key, element in images.items():
                    r = element.rectangle()
                    assert r.width() > 0 and r.height() > 0
                    frame = shot.crop(
                        (
                            r.left - bounds.left,
                            r.top - bounds.top,
                            r.right - bounds.left,
                            r.bottom - bounds.top,
                        )
                    )
                    hashes[key] = digest(frame.tobytes())
                return hashes

            first = capture("01-config-and-video")
            button = next(
                e
                for e in window.descendants(control_type="Button")
                if e.window_text() == "Ensayo 2 · drone_02"
            )
            restore()
            try:
                button.iface_invoke.Invoke()
            except Exception:
                restore()
                button.click_input()
            wait(lambda: any(e.window_text() == "Ensayo 2 · SYSID 2" for e in window.descendants()))
            time.sleep(2)
            second = capture("02-second-selected")
            assert all(first[k] != second[k] for k in KEYS), "A simulated video did not change"
            states = {}

            def disconnected_states():
                for log in (output / "logs/fleet").glob("*/*.jsonl"):
                    entries = [
                        json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()
                    ]
                    assert not any(e["event"] in ("CONNECT", "PENDING") for e in entries)
                    rows = [e for e in entries if e["event"] == "TELEMETRY"]
                    if rows:
                        states[log.stem] = rows[-1]["detail"]
                return len(states) == 2

            wait(disconnected_states)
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
                working_directory_contains_no_source_resources=True,
            )
            window.close()
            process.wait(20)
            assert process.returncode == 0, "Backend exit code " + str(process.returncode)
            report.update(completed=True, exit_code=process.returncode)
        except Exception as exc:
            report["error"] = type(exc).__name__ + ": " + str(exc)
            if window:
                try:
                    restore()
                    shot = window.capture_as_image()
                    if win32gui.GetForegroundWindow() == hwnd:
                        shot.save(str(output / "failure.png"))
                except Exception:
                    pass
            raise
        finally:
            if process and process.poll() is None:
                if window:
                    try:
                        window.close()
                        process.wait(5)
                    except Exception:
                        pass
                if process.poll() is None:
                    process.terminate()
                    process.wait(10)
            (output / "report.json").write_text(
                json.dumps(report, indent=2) + "\n", encoding="utf-8"
            )
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    entry = parser.add_mutually_exclusive_group(required=True)
    entry.add_argument("--executable", type=Path)
    entry.add_argument("--source", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    run(args.executable, args.output, args.source)
