#!/usr/bin/env python3
"""Open/close the single-vehicle UI without connecting or flying, on any desktop.

The cross-platform version of desktop_single_windows_smoke.py (pywinauto, Windows
only), written with pyguitest: UI Automation on Windows, the Accessibility tree
on macOS, AT-SPI on Linux. Runs the app from source, or a built executable:

  python tests/gui/desktop_single_smoke.py --output build/single-smoke
  python tests/gui/desktop_single_smoke.py --output out --executable dist/SafeFlight.exe

macOS: grant Accessibility and Screen Recording to the program that runs this
(Terminal, VS Code) in System Settings > Privacy & Security. `pyguitest doctor`
lists what the desktop still needs.
"""

import argparse
import contextlib
import json
import os
import re
import signal
import sys
from pathlib import Path

import pyguitest

ROOT = Path(__file__).resolve().parents[2]
TITLE = "SafeFlight"
SIDEBAR = "Mostrar u ocultar controles"


def enable_accessibility(pid):
    """macOS: switch on the Flutter semantics tree, as VoiceOver does.

    Flutter's macOS embedder publishes no tree until an assistive client sets
    AXEnhancedUserInterface on the app (flutter/flutter#196631). The call
    reports kAXErrorNotImplemented (-25208) yet works; it only takes once the
    engine is running, so callers repeat it. Elsewhere the tree is always on.
    """
    if sys.platform != "darwin":
        return
    from ApplicationServices import AXUIElementCreateApplication, AXUIElementSetAttributeValue
    from CoreFoundation import kCFBooleanTrue

    AXUIElementSetAttributeValue(
        AXUIElementCreateApplication(pid), "AXEnhancedUserInterface", kCFBooleanTrue
    )


def texts(element):
    """Every text an element exposes: accessible name, description and value text."""
    out = []
    for attr in ("name", "description", "text"):
        with contextlib.suppress(Exception):
            value = getattr(element, attr)
            value = value() if callable(value) else value
            if isinstance(value, str) and value.strip():
                out.append(value.strip())
    return out


def run(executable, output):
    output = output.resolve()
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
    command = (
        [str(executable.resolve())]
        if executable
        else [sys.executable, "-B", str(ROOT / "src/safeflight/app.py")]
    )
    gui = pyguitest.connect()
    report = dict(
        platform=sys.platform,
        backend=str(gui.backend) if hasattr(gui, "backend") else None,
        entrypoint="executable" if executable else "source",
        flight_requested=False,
        completed=False,
    )
    exact = re.compile(rf"^{TITLE}$")
    assert not gui.find_windows(exact), f"Close the existing {TITLE} window first"
    console = (output / "console.txt").open("w")
    app = window = None
    try:
        app = gui.start_app(command, env=env, cwd=ROOT, stdout=console, stderr=console)
        window = gui.expect_window(exact, timeout=60)
        gui.focus_window(window)
        root = gui.window_element(exact)

        def all_texts():
            return [t for e in gui.elements(within=root) for t in texts(e)]

        def ready():
            # macOS: asked again until the Flutter engine is up and answers it.
            enable_accessibility(window.pid)
            return any(t.startswith("MODO:") for t in all_texts())

        assert gui.wait_until(ready, timeout=60, interval=1), "Main view was not rendered"

        # The connection controls live in the side panel, closed at start.
        toggle = gui.expect_element(name=SIDEBAR, within=root, timeout=10)
        toggle.click()  # its accessible action (Invoke, AXPress...), not a pointer click
        # Same checks as the pywinauto test: the CONNECT control, and the monitoring state.
        assert gui.wait_until(lambda: "CONECTAR" in all_texts(), timeout=20), (
            "Single-vehicle UI did not render its CONNECT control"
        )
        gui.wait(2)
        found = all_texts()
        (output / "texts.json").write_text(json.dumps(found, indent=2, ensure_ascii=False) + "\n")
        assert any("monitoriz" in t.casefold() for t in found), "Monitor status not displayed"
        gui.screenshot(str(output / "single-monitor.png"), window=window)

        gui.close_window(window)
        assert gui.wait_window_close(window, timeout=20), "Window did not close"
        exit_code = app.wait(timeout=20)
        console.flush()
        assert "[LINK] Conectando" not in (output / "console.txt").read_text()
        report.update(
            completed=True,
            monitor_displayed=True,
            connection_requested=False,
            exit_code=exit_code,
        )
    finally:
        if app and app.is_running():
            app.stop(timeout=10)
        # The Flet client is a separate process: do not leave its window behind.
        if window:
            with contextlib.suppress(Exception):
                if gui.is_window_open(window):
                    os.kill(window.pid, signal.SIGTERM)
        console.close()
        gui.close()
        (output / "report.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--executable", type=Path, help="built app (default: run from source)")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    run(args.executable, args.output)
