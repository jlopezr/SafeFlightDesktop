#!/usr/bin/env python3
"""Fleet UI development entrypoint. Desktop by default; --web for GUI validation.
--synthetic selects ONLY fixed loopback synthetic peers, does not auto-connect
or authorise. --config isolates test settings from normal user settings.
"""

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--web", action="store_true")
parser.add_argument("--synthetic", action="store_true")
parser.add_argument("--port", type=int, default=15980)
parser.add_argument("--config", type=Path)
args = parser.parse_args()
if args.config:
    os.environ["SAFEFLIGHT_CONFIG_DIR"] = str(args.config.resolve())
    os.environ["SAFEFLIGHT_LOG_DIR"] = str(args.config.resolve() / "logs")
import flet as ft  # noqa: E402

from safeflight.fleet.fleet import Fleet, VehicleConfig  # noqa: E402
from safeflight.link.isolated_connection import Endpoint  # noqa: E402
from safeflight.ui.fleet_app import FleetApp  # noqa: E402

fleet = None
if args.synthetic:
    fleet = Fleet(
        [
            VehicleConfig(
                f"drone_0{i}",
                f"Dron {i}",
                i,
                Endpoint("udp", "127.0.0.1", 15859 + i, 15869 + i),
                f"sim:drone_0{i}",
            )
            for i in (1, 2)
        ]
    )


def main(page):
    FleetApp(page, fleet)


ft.context.disable_auto_update()
ft.run(
    main,
    view=ft.AppView.WEB_BROWSER if args.web else ft.AppView.FLET_APP,
    host="127.0.0.1",
    port=args.port,
)
