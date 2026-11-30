#!/usr/bin/env python3
"""Two finite photographs through the external nadir renderer, without vehicle links.

Default WMS is a deterministic loopback grid, clearly labelled synthetic.
--ortho explicitly opts into the IGN PNOA network service and attribution.
"""

from __future__ import annotations

import argparse
import html
import json
import math
import sys
import threading
from dataclasses import asdict
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from safeflight.camera.virtual_camera import (  # noqa: E402
    EARTH_RADIUS_M,
    CameraBinding,
    MapSource,
    NadirCamProvider,
    Optics,
    PoseSample,
    load_pinned_replay,
    sha256,
)


class GridWms(BaseHTTPRequestHandler):
    """Small map data fixture, not a substitute implementation of the renderer."""

    def do_GET(self):
        from PIL import Image, ImageDraw

        try:
            q = {k.upper(): v[0] for k, v in parse_qs(urlsplit(self.path).query).items()}
            width, height = int(q["WIDTH"]), int(q["HEIGHT"])
            if not 1 <= width <= 1024 or not 1 <= height <= 1024 or q["LAYERS"] != "synthetic-grid":
                raise ValueError("Unsupported fixture request")
            minx, miny, maxx, maxy = map(float, q["BBOX"].split(","))
            if not minx < maxx or not miny < maxy:
                raise ValueError("Bad bbox")
            cx, cy = self.server.grid_origin
            image = Image.new("RGB", (width, height))
            # Colour axes are geographic: red increases east, green north.
            # They test the external renderer's orientation using actual pixels.
            for y in range(height):
                north = maxy - (maxy - miny) * y / height - cy
                for x in range(width):
                    east = minx + (maxx - minx) * x / width - cx
                    r = max(15, min(240, int(128 + east * 0.6)))
                    g = max(15, min(240, int(128 + north * 0.6)))
                    image.putpixel((x, y), (r, g, 60))
            draw = ImageDraw.Draw(image)
            draw.text((8, 8), "SYNTHETIC WMS GRID / N +green / E +red", fill="white")
            body = BytesIO()
            image.save(body, format="PNG")
            data = body.getvalue()
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        except KeyError, ValueError:
            self.send_error(400, "Synthetic WMS fixture rejected request")

    def log_message(self, *_):
        pass


def start_grid_wms(latitude_deg=0.0, longitude_deg=0.0):
    server = ThreadingHTTPServer(("127.0.0.1", 0), GridWms)
    server.grid_origin = (
        EARTH_RADIUS_M * math.radians(longitude_deg),
        EARTH_RADIUS_M * math.log(math.tan(math.pi / 4 + math.radians(latitude_deg) / 2)),
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server


def demo_sample(index: int) -> PoseSample:
    return PoseSample(
        vehicle_id=f"drone_0{index}",
        system_id=index,
        connection_id=f"synthetic-connection-{index}",
        timestamp_utc=datetime.now(UTC).isoformat(),
        source_kind="SYNTHETIC",
        latitude_deg=41.6155 + (index - 1) * 0.0009,
        longitude_deg=0.8725 + (index - 1) * 0.0017,
        altitude_m=60.0 + 20 * (index - 1),
        altitude_reference="AGL",
        agl_source="explicit synthetic flat-ground scenario",
        roll_rad=math.radians(3 * (index - 1)),
        pitch_rad=math.radians(-2 * (index - 1)),
        yaw_rad=math.radians(90 * (index - 1)),
        mission_id="virtual-photo-demo",
        run_id="synthetic-two-vehicle-demo",
    )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--engine-script", type=Path, required=True)
    p.add_argument("--engine-python", type=Path, default=Path(sys.executable))
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--ortho", action="store_true")
    p.add_argument("--replay", type=Path)
    p.add_argument("--replay-sha256")
    args = p.parse_args()
    out = args.output.resolve()
    out.mkdir(parents=True, exist_ok=False)
    server = None
    if args.ortho:
        source = MapSource(
            "https://www.ign.es/wms-inspire/pnoa-ma",
            "OI.OrthoimageCoverage",
            "Obra derivada del servicio PNOA máxima actualidad — CC BY 4.0 scne.es; fecha de adquisición no consultada",
            "https://www.ign.es/resources/licencia/Condiciones_licenciaUso_IGN.pdf",
        )
    else:
        server = start_grid_wms(41.6155, 0.8725)
        source = MapSource(
            f"http://127.0.0.1:{server.server_port}",
            "synthetic-grid",
            "SafeFlight synthetic grid, generated for deterministic tests",
            "synthetic-test-data",
            image_kind="VIRTUAL_SYNTHETIC_GRID",
            acquisition_epoch="synthetic",
        )
    bindings = {f"drone_0{i}": CameraBinding(i, f"synthetic-connection-{i}") for i in (1, 2)}
    provider = NadirCamProvider(
        args.engine_script, args.engine_python, out, bindings, source, Optics(), timeout_s=45
    )
    if args.replay and not args.replay_sha256:
        p.error("Replay requires a digest obtained independently from the trusted source")
    samples = load_pinned_replay(args.replay, args.replay_sha256) if args.replay else None
    results, used_samples = [], []
    try:
        for index in (1, 2):
            sample = samples[index - 1] if samples else demo_sample(index)
            used_samples.append(asdict(sample))
            result = provider.capture(sample)
            row = asdict(result)
            for field in ("image_path", "metadata_path"):
                if row[field]:
                    row[field] = str(Path(row[field]).relative_to(out)).replace("\\", "/")
            results.append(row)
    finally:
        if server:
            server.shutdown()
            server.server_close()
    replay_bytes = (json.dumps(used_samples, indent=2, ensure_ascii=False) + "\n").encode()
    (out / "input-samples.json").write_bytes(replay_bytes)
    report = dict(
        schema="safeflight.virtual-photo-demo/1",
        physical_camera=False,
        flight_commands=False,
        source=asdict(source),
        samples_sha256=sha256(replay_bytes),
        results=results,
        completed=all(r["state"] == "OK" for r in results),
    )
    (out / "report.json").write_text(
        json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    cards = []
    for sample, result in zip(used_samples, results, strict=False):
        title = html.escape(
            f"{sample['vehicle_id']} · SYSID {sample['system_id']} · {sample['source_kind']} · {result['state']}"
        )
        body = "<p>Imagen no disponible: " + html.escape(result["reason"]) + "</p>"
        if result["image_path"]:
            body = (
                '<img src="'
                + html.escape(result["image_path"])
                + '" alt="Fotografía virtual"><p><a href="'
                + html.escape(result["metadata_path"])
                + '">Metadatos de captura</a></p>'
            )
        cards.append(
            "<figure><h2>"
            + title
            + "</h2>"
            + body
            + "<figcaption>"
            + html.escape(source.attribution)
            + "</figcaption></figure>"
        )
    page = (
        '<!doctype html><meta charset="utf-8"><title>SafeFlight · Fotografías virtuales</title><style>body{font:16px sans-serif;background:#101827;color:#eee;margin:24px}main{display:flex;flex-wrap:wrap;gap:20px}figure{margin:0;max-width:640px}img{max-width:100%}a{color:#7dd3fc}</style><h1>Fotografías VIRTUALES · dos vehículos simulados</h1><p>No son fotografías de una cámara física. Sin validación fotogramétrica. Fuente: '
        + html.escape(source.image_kind)
        + "</p><main>"
        + "".join(cards)
        + "</main>"
    )
    (out / "gallery.html").write_text(page, encoding="utf-8")
    print(json.dumps(report, ensure_ascii=True))
    return 0 if report["completed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
