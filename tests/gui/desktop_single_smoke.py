#!/usr/bin/env python3
"""Open/close the single-vehicle UI without connecting or flying, on any desktop.

Cross-platform version of desktop_single_windows_smoke.py (pywinauto), with
pyguitest (tests/gui/flet_gui.py). Runs the app from source, or a built executable:

  uv run --group gui python tests/gui/desktop_single_smoke.py --output build/single-smoke
  uv run --group gui python tests/gui/desktop_single_smoke.py --output out --executable dist/SafeFlight.exe
"""

import argparse
import sys
from pathlib import Path

from flet_gui import FletGui, write_report


def run(executable, output):
    report = dict(
        platform=sys.platform,
        entrypoint="executable" if executable else "source",
        flight_requested=False,
        completed=False,
    )
    try:
        with FletGui(output, title="SafeFlight", executable=executable) as app:
            app.wait_for_text("MODO:")
            # The connection controls live in the side panel, closed at start.
            app.click("Mostrar u ocultar controles")
            app.wait_for_text("CONECTAR", exact=True, timeout=20)
            app.wait(lambda: any("monitoriz" in t.casefold() for t in app.texts()), 10, "Monitor")
            app.screenshot("single-monitor")
            exit_code = app.close()
            assert "[LINK] Conectando" not in app.console()
            report.update(
                completed=True,
                monitor_displayed=True,
                connection_requested=False,
                exit_code=exit_code,
            )
    finally:
        write_report(output, report)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--executable", type=Path, help="built app (default: run from source)")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    run(args.executable, args.output)
