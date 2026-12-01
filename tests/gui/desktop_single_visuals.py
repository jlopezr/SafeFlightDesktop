#!/usr/bin/env python3
"""The three single-view icon controls, on any desktop; never connects MAVLink.

Cross-platform version of desktop_single_visuals_windows.py (pywinauto), with
pyguitest (tests/gui/flet_gui.py). Flight controls stay disabled and are never pressed.

  uv run --group gui python tests/gui/desktop_single_visuals.py --output build/single-visuals
  uv run --group gui python tests/gui/desktop_single_visuals.py --output out --executable dist/SafeFlight.exe
"""

import argparse
import sys
from pathlib import Path

from flet_gui import FletGui, write_report

SWAP, SIDEBAR, TELEMETRY = (
    "Intercambiar mapa y vídeo",
    "Mostrar u ocultar controles",
    "Mostrar u ocultar telemetría",
)


def run(executable, output, source=None):
    report = dict(
        platform=sys.platform,
        entrypoint="executable" if executable else "source",
        completed=False,
        flight_requested=False,
        connection_requested=False,
        steps=[],
    )
    try:
        # Run from the output folder: a built app must not need the source tree.
        with FletGui(
            output, title="SafeFlight", executable=executable, source=source, cwd=Path(output)
        ) as app:

            def clean():
                errors = [t for t in app.texts() if "Error displaying" in t]
                assert not errors, errors

            def views(name):
                return app.console().count("VISTA PRINCIPAL: " + name)

            app.wait(lambda: all(app.has_text(label) for label in (SWAP, SIDEBAR, TELEMETRY)), 60)
            clean()
            app.screenshot("01-icons-rendered")
            report["steps"].append("three named icon buttons render without errors")

            app.click(SIDEBAR)
            app.wait_for_text("CONECTAR", exact=True, timeout=20)
            assert any("monitoriz" in t.casefold() for t in app.texts())
            app.screenshot("02-connect-monitor")
            names = app.texts()
            for label in ("CONECTAR", "LAND", "RTL", "ÓRDENES DE TRAYECTORIA"):
                assert label in names, (label, names)
            report["land_scrolled_into_view"] = app.scroll_into_view("LAND")
            app.screenshot("02-controls-monitor")
            report["steps"].append(
                "CONNECT, blocked monitor state, trajectory, LAND and RTL present"
            )

            app.click(SIDEBAR)
            app.wait_gone("CONECTAR")
            app.click(SIDEBAR)
            app.wait_for_text("CONECTAR", exact=True, timeout=20)
            report["steps"].append("sidebar hides and restores independently")

            assert not app.has_text("DESARMADO")
            app.click(TELEMETRY)
            app.wait_for_text("DESARMADO", exact=True, timeout=20)
            app.screenshot("03-telemetry-open")
            app.click(TELEMETRY)
            app.wait_gone("DESARMADO")
            report["steps"].append("telemetry panel opens and closes independently")

            maps = views("MAPA")
            app.click(SWAP)
            app.wait(lambda: views("VIDEO") > 0, 20, "Video as main view")
            app.screenshot("04-video-main")
            app.click(SWAP)
            app.wait(lambda: views("MAPA") > maps, 20, "Map as main view")
            report["steps"].append("map and video swap in both directions")

            clean()
            report["control_texts"] = app.texts()
            exit_code = app.close()
            assert exit_code == 0, exit_code
            assert "[LINK] Conectando" not in app.console()
            report.update(completed=True, exit_code=exit_code)
    except Exception as exc:
        report["error"] = f"{type(exc).__name__}: {exc}"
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
