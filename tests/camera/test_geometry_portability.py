"""Measure frozen sidecar differences on every native CI architecture."""

import hashlib
import json
import math
import os
from pathlib import Path
import platform
import sys

from safeflight.camera.virtual_camera import EARTH_RADIUS_M, Optics, PoseSample, footprint
from safeflight.camera.virtual_photo_album import geometry_matches, read_photo_report

ROOT = Path(__file__).resolve().parents[2]
ALBUM = ROOT / "docs/evaluation/virtual-camera-20261129/orthophoto"


def numeric_leaves(value, path=()):
    if isinstance(value, dict):
        for key, item in value.items():
            yield from numeric_leaves(item, path + (key,))
    elif isinstance(value, (list, tuple)):
        for key, item in enumerate(value):
            yield from numeric_leaves(item, path + (key,))
    elif type(value) in (int, float):
        yield path, value


def test_native_geometry_rounding_is_submicrometre_and_preserves_receipts():
    report = dict(
        platform=platform.platform(),
        machine=platform.machine(),
        python=sys.version,
        float_mantissa_bits=sys.float_info.mant_dig,
        receipts=[],
    )
    doc = json.loads((ALBUM / "report.json").read_bytes())
    for capture in doc["results"]:
        path = ALBUM / capture["metadata_path"]
        raw = path.read_bytes()
        meta = json.loads(raw)
        sample = PoseSample(**meta["sample"])
        optics = Optics(**{k: meta["optics"][k] for k in ("width_px", "height_px", "hfov_deg")})
        expected = meta["geometry"]
        actual = footprint(sample, optics)
        a = dict(numeric_leaves(actual))
        differences = []
        scale = math.cos(math.radians(sample.latitude_deg))
        metres = []
        for field, reference in numeric_leaves(expected):
            value = a[field]
            delta = abs(value - reference)
            if delta:
                differences.append(
                    dict(
                        field=list(field),
                        reference=reference,
                        recomputed=value,
                        absolute_difference=delta,
                        ulps=delta / max(math.ulp(reference), math.ulp(value)),
                    )
                )
            if field[0] == "epsg3857_xy":
                metres.append(delta * scale)
            elif field[0] == "epsg4326_lonlat":
                metres.append(
                    delta * math.pi / 180 * EARTH_RADIUS_M * (scale if field[-1] == 0 else 1)
                )
            elif field[0] in ("local_east_north_m", "physical_altitude_agl_m"):
                metres.append(delta)
        maximum = max(metres, default=0)
        report["receipts"].append(
            dict(
                vehicle_id=capture["vehicle_id"],
                receipt_sha256=hashlib.sha256(raw).hexdigest(),
                exact_numeric_equality=not differences,
                differences=differences,
                max_ground_difference_m=maximum,
                rounding_comparison_passed=geometry_matches(expected, actual),
            )
        )
        # Independent physical bound: a micrometre is below the renderer's
        # existing 0.002 Mercator-unit output check by three orders of magnitude.
        assert path.read_bytes() == raw
    destination = os.environ.get("SAFEFLIGHT_GEOMETRY_REPORT")
    if destination:
        path = Path(destination)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    assert all(r["max_ground_difference_m"] < 1e-6 for r in report["receipts"])
    assert all(r["rounding_comparison_passed"] for r in report["receipts"])
    assert len(read_photo_report(ALBUM / "report.json", {"drone_01": 1, "drone_02": 2})) == 2
