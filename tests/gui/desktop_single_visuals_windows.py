"""Native Windows regression for the three single-view icon controls; never connects MAVLink."""

import argparse
import contextlib
import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import win32con
import win32gui
from PIL import ImageGrab
from pywinauto import Desktop

LABELS = (
    "Intercambiar mapa y vídeo",
    "Mostrar u ocultar controles",
    "Mostrar u ocultar telemetría",
)


def run(executable, output, source=None):
    assert sys.platform == "win32"
    output = output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    config = output / "config"
    config.mkdir()
    report = dict(completed=False, flight_requested=False, connection_requested=False, steps=[])
    env = {
        **os.environ,
        "ENV_MODE": "dev",
        "PYTHONUNBUFFERED": "1",
        "SAFEFLIGHT_CONFIG_DIR": str(config),
        "SAFEFLIGHT_LANG": "es",  # the checks look for the Spanish texts
        "SAFEFLIGHT_LOG_DIR": str(output / "logs"),
    }
    for key in ("SIM_CONN_STR", "REAL_CONN_STR"):
        env.pop(key, None)
    command = (
        [str(executable.resolve())] if executable else [sys.executable, "-B", str(source.resolve())]
    )
    if executable:
        report["executable_sha256"] = hashlib.sha256(executable.read_bytes()).hexdigest()
    process = None
    window = None

    def wait(predicate, seconds=20):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            assert process.poll() is None, "Application exited unexpectedly"
            value = predicate()
            if value:
                return value
            time.sleep(0.2)
        raise TimeoutError("Native visual condition timed out")

    def texts():
        values = []
        for control in window.descendants():
            values.append(control.window_text())
            try:
                value = control.iface_value.CurrentValue
                if isinstance(value, str):
                    values.append(value)
            except Exception:
                pass
        return values

    def restore():
        hwnd = window.handle
        foreground = win32gui.GetForegroundWindow()
        if foreground != hwnd:
            other = Desktop(backend="uia").window(handle=foreground)
            try:
                names = [c.window_text() for c in other.descendants()]
                if "safeflight.exe" in [n.lower() for n in names]:
                    cancel = [c for c in other.descendants() if c.window_text() == "Cancelar"]
                    if len(cancel) == 1:
                        cancel[0].invoke()
                        report["own_firewall_prompt_declined"] = True
            except Exception:
                pass
        if win32gui.IsIconic(hwnd):
            win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
        win32gui.ShowWindow(hwnd, win32con.SW_MAXIMIZE)
        with contextlib.suppress(Exception):
            win32gui.SetForegroundWindow(hwnd)
        window.set_focus()
        if win32gui.GetForegroundWindow() != hwnd:
            Desktop(backend="win32").window(handle=hwnd).set_focus()
        wait(lambda: win32gui.GetForegroundWindow() == hwnd, 5)

    def button(label):
        controls = [c for c in window.descendants() if c.window_text() == label]
        if label in LABELS:
            # Flutter exposes the tooltip wrapper as a Group; a hovered tooltip
            # can add a second Text node with the same name.
            controls = [c for c in controls if c.element_info.control_type == "Group"]
        assert len(controls) == 1, (label, texts())
        control = controls[0]
        if label in LABELS:
            children = control.descendants(control_type="Button")
            report.setdefault("icon_accessibility", {})[label] = [
                dict(
                    kind=c.element_info.control_type,
                    name=c.window_text(),
                    rectangle=str(c.rectangle()),
                )
                for c in control.descendants()
            ]
            assert len(children) == 1, (label, report["icon_accessibility"])
            return children[0]
        return control

    def clean():
        errors = [t for t in texts() if "Error displaying" in t]
        assert not errors, errors

    def click(label):
        restore()
        control = button(label)
        try:
            control.iface_invoke.Invoke()
        except Exception:
            control.click_input()
        time.sleep(0.4)
        clean()

    def shot(name):
        restore()
        time.sleep(0.3)
        # Never label an unrelated foreground window as application evidence.
        if win32gui.GetForegroundWindow() != window.handle:
            report.setdefault("unavailable_screenshots", []).append(name)
            return
        shot = ImageGrab.grab(bbox=win32gui.GetWindowRect(window.handle), all_screens=True)
        if win32gui.GetForegroundWindow() != window.handle:
            report.setdefault("unavailable_screenshots", []).append(name)
            return
        shot.save(output / (name + ".png"))

    with (output / "console.txt").open("w", encoding="utf-8") as log:
        try:
            assert not Desktop(backend="uia").windows(title="SafeFlight")
            process = subprocess.Popen(command, cwd=output, env=env, stdout=log, stderr=log)

            def ready():
                nonlocal window
                windows = Desktop(backend="uia").windows(title="SafeFlight")
                if windows:
                    window = windows[0]
                    restore()
                    return all(label in texts() for label in LABELS)
                return False

            wait(ready, 60)
            clean()
            shot("01-icons-rendered")
            report["steps"].append("three named icon buttons render without errors")
            click(LABELS[1])
            wait(lambda: "CONECTAR" in texts())
            assert any("monitoriz" in t.lower() for t in texts())
            # Scroll the sidebar itself: flight controls remain disabled and are never clicked.
            from pywinauto import mouse

            rect = window.rectangle()
            shot("02-connect-monitor")
            for _ in range(25):
                names = texts()
                land = button("LAND").rectangle()
                trajectory = next(
                    (
                        c.rectangle()
                        for c in window.descendants()
                        if c.window_text() == "TRAJECTORY COMMANDS"
                    ),
                    None,
                )
                if land.top > rect.top + 40 and trajectory and trajectory.bottom < rect.bottom - 30:
                    break
                direction = 1 if land.top < rect.top + 40 else -1
                restore()
                mouse.scroll(coords=(rect.left + 160, rect.top + 500), wheel_dist=direction)
                time.sleep(0.4)
            else:
                raise AssertionError(
                    "LAND, RTL and trajectory controls did not scroll into the visible sidebar"
                )
            names = texts()
            assert all(label in names for label in ("CONECTAR", "LAND", "RTL")), names
            assert any("TRAJECTORY" in t for t in names), names
            shot("02-controls-monitor")
            report["steps"].append(
                "CONNECT, blocked monitor state, trajectory, LAND and RTL present"
            )
            click(LABELS[1])
            wait(lambda: "CONECTAR" not in texts())
            click(LABELS[1])
            wait(lambda: "CONECTAR" in texts())
            report["steps"].append("sidebar hides and restores independently")
            assert "DESARMADO" not in texts()
            click(LABELS[2])
            wait(lambda: "DESARMADO" in texts())
            shot("03-telemetry-open")
            click(LABELS[2])
            wait(lambda: "DESARMADO" not in texts())
            report["steps"].append("telemetry panel opens and closes independently")
            map_count = (
                (output / "console.txt")
                .read_text(encoding="utf-8", errors="replace")
                .count("VISTA PRINCIPAL: MAPA")
            )
            click(LABELS[0])
            log.flush()
            wait(
                lambda: (
                    "VISTA PRINCIPAL: VIDEO"
                    in (output / "console.txt").read_text(encoding="utf-8", errors="replace")
                )
            )
            shot("04-video-main")
            click(LABELS[0])
            wait(
                lambda: (
                    (output / "console.txt")
                    .read_text(encoding="utf-8", errors="replace")
                    .count("VISTA PRINCIPAL: MAPA")
                    > map_count
                )
            )
            report["steps"].append("map and video swap in both directions")
            clean()
            report["control_texts"] = texts()
            window.close()
            process.wait(20)
            log.flush()
            assert process.returncode == 0
            assert "[LINK] Conectando" not in (output / "console.txt").read_text(
                encoding="utf-8", errors="replace"
            )
            report.update(completed=True, exit_code=process.returncode)
        except Exception as exc:
            report["error"] = f"{type(exc).__name__}: {exc}"
            if window:
                report["observations"] = [
                    dict(
                        name=c.window_text(),
                        kind=c.element_info.control_type,
                        rectangle=str(c.rectangle()),
                        parent_kind=c.parent().element_info.control_type,
                    )
                    for c in window.descendants()
                    if c.window_text()
                ]
            if window:
                with contextlib.suppress(Exception):
                    shot("failure")
            raise
        finally:
            if process and process.poll() is None and window:
                window.close()
                process.wait(20)
            (output / "report.json").write_text(
                json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
            )
    print(json.dumps(report, ensure_ascii=True))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--executable", type=Path)
    group.add_argument("--source", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    run(args.executable, args.output, args.source)
