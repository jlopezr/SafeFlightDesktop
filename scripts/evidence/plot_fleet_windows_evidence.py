#!/usr/bin/env python3
"""Offline plots from native Windows E2E evidence. Never connects to vehicles."""

import argparse
import json
import math
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    args = parser.parse_args()
    figure, axes = plt.subplots(2, 2, figsize=(12, 8), layout="constrained")
    for row, key in enumerate(("drone_01", "drone_02")):
        events = json.loads((args.run / (key + "-events.json")).read_text(encoding="utf-8"))
        telemetry = [
            e
            for e in events
            if e["event"] == "TELEMETRY"
            and e["detail"]["snapshot"].get("armed")
            and (e["detail"]["snapshot"].get("gps_fix") or 0) >= 3
            and e["detail"]["position"]
        ]
        origin = telemetry[0]["detail"]["position"]

        def xy(lat, lon, origin=origin):
            return (
                (lon - origin["lon"]) * 111319.5 * math.cos(math.radians(origin["lat"])),
                (lat - origin["lat"]) * 111319.5,
            )

        points = next(
            e["detail"]["points"]
            for e in events
            if e["event"] == "TRAJECTORY" and len(e["detail"]["points"]) == 3
        )
        planned = [(0, 0)] + [xy(p["x"], p["y"]) for p in points]
        axes[row, 0].plot(
            *zip(*planned, strict=False), "k--o", label="Ruta asignada en GUI", linewidth=1
        )
        for n, p in enumerate(planned[1:], 1):
            axes[row, 0].annotate(str(n), p, xytext=(4, 5), textcoords="offset points")
        coordinates = [
            xy(e["detail"]["position"]["lat"], e["detail"]["position"]["lon"]) for e in telemetry
        ]
        axes[row, 0].plot(
            *zip(*coordinates, strict=False), label="Posición MAVLink observada", color="#0369a1"
        )
        axes[row, 0].set(
            title=f"{key} · trayectoria",
            xlabel="Este relativo (m)",
            ylabel="Norte relativo (m)",
            aspect="equal",
        )
        axes[row, 0].legend(fontsize=8)
        elapsed = [e["time"] - telemetry[0]["time"] for e in telemetry]
        altitude = [e["detail"]["position"]["alt"] for e in telemetry]
        axes[row, 1].plot(elapsed, altitude, color="#7e22ce", label="Altitud relativa observada")
        rtl = [
            (t, a)
            for t, a, e in zip(elapsed, altitude, telemetry, strict=False)
            if e["detail"]["snapshot"]["mode"] == "RTL"
        ]
        if rtl:
            axes[row, 1].plot(
                *zip(*rtl, strict=False),
                color="#c2410c",
                label="RTL: parámetros previos del autopiloto",
            )
        axes[row, 1].set(
            title=f"{key} · altitud",
            xlabel="Segundos desde primer ARM observado",
            ylabel="Altitud relativa (m)",
        )
        axes[row, 1].legend(fontsize=8)
    for ax in axes.flat:
        ax.grid(alpha=0.3)
    figure.suptitle("SafeFlight Windows E2E · comandos desde botones nativos · telemetría ~1 Hz")
    figure.savefig(args.run / "trajectories-and-altitude.png", dpi=160)
    figure.savefig(args.run / "trajectories-and-altitude.svg")


if __name__ == "__main__":
    main()
