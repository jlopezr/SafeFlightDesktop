import json
import math
import shutil
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from safeflight.camera.virtual_camera import sha256  # noqa: E402
from safeflight.camera.virtual_photo_album import read_photo_report  # noqa: E402

ALBUM = ROOT / "docs/evaluation/virtual-camera-20261129/orthophoto"
BINDINGS = {"drone_01": 1, "drone_02": 2}


@pytest.fixture
def album(tmp_path):
    target = tmp_path / "album"
    shutil.copytree(ALBUM, target)
    return target / "report.json"


def edit(path, mutate):
    value = json.loads(path.read_text(encoding="utf-8"))
    mutate(value)
    path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")


def test_two_original_photos_have_independent_identity_and_integrity():
    photos = read_photo_report(ALBUM / "report.json", BINDINGS)
    assert set(photos) == set(BINDINGS)
    assert photos["drone_01"].image_sha256 != photos["drone_02"].image_sha256
    for key, value in photos.items():
        assert value.system_id == BINDINGS[key] and value.state == "OK"
        assert sha256(value.image_bytes) == value.image_sha256
        assert "HISTÓRICA" in value.label and "OFFLINE" in value.label and "AGL" in value.label
        assert "pose SYNTHETIC" in value.label


@pytest.mark.parametrize(
    "mutate",
    [
        lambda d: d.update(schema="unknown/1"),
        lambda d: d.update(physical_camera=True),
        lambda d: d.update(flight_commands=True),
        lambda d: d.update(completed=False),
        lambda d: d.update(samples_sha256="0" * 64),
        lambda d: d["results"][1].update(vehicle_id="drone_01"),
        lambda d: d["results"][1].update(capture_id=d["results"][0]["capture_id"]),
        lambda d: d["results"][0].update(image_path="../private.png"),
        lambda d: d["results"][0].update(metadata_path="/tmp/outside.json"),
        lambda d: d["results"][0].update(state="COMPLETED"),
    ],
)
def test_invalid_album_is_rejected(album, mutate):
    edit(album, mutate)
    with pytest.raises(ValueError):
        read_photo_report(album, BINDINGS)


@pytest.mark.parametrize(
    "mutate",
    [
        lambda d: d.update(image_sha256="0" * 64),
        lambda d: d.update(capture_id="0" * 32),
        lambda d: d["sample"].update(system_id=2),
        lambda d: d["sample"].update(altitude_reference="MSL"),
        lambda d: d.update(physical_camera=True),
        lambda d: d["geometry"].update(physical_altitude_agl_m=999),
    ],
)
def test_invalid_sidecar_is_rejected(album, mutate):
    doc = json.loads(album.read_text())
    meta = album.parent / doc["results"][0]["metadata_path"]
    edit(meta, mutate)
    with pytest.raises(ValueError):
        read_photo_report(album, BINDINGS)


def test_changed_registry_does_not_rebind_photo():
    with pytest.raises(ValueError):
        read_photo_report(ALBUM / "report.json", {"drone_01": 9, "drone_02": 2})


def test_corrupt_photo_is_not_displayed(album):
    d = json.loads(album.read_text())
    (album.parent / d["results"][0]["image_path"]).write_bytes(b"bad image")
    with pytest.raises(ValueError):
        read_photo_report(album, BINDINGS)


def test_duplicate_json_property_rejected(album):
    text = album.read_text(encoding="utf-8").replace(
        '"completed": true', '"completed": false, "completed": true'
    )
    album.write_text(text, encoding="utf-8")
    with pytest.raises(ValueError, match="duplicada"):
        read_photo_report(album, BINDINGS)


def test_declared_timeout_has_no_fallback_image(album):
    def change(d):
        d["completed"] = False
        d["results"][0].update(state="TIMEOUT", image_path=None, reason="Capture deadline")

    edit(album, change)
    result = read_photo_report(album, BINDINGS)
    assert result["drone_01"].image_bytes is None and result["drone_02"].state == "OK"


def test_cross_platform_libm_rounding_keeps_original_sidecar_bytes(album):
    d = json.loads(album.read_bytes())
    sidecar = album.parent / d["results"][0]["metadata_path"]
    edit(
        sidecar,
        lambda m: m["geometry"]["epsg3857_xy"][0].__setitem__(
            0, math.nextafter(m["geometry"]["epsg3857_xy"][0][0], math.inf)
        ),
    )
    before = sidecar.read_bytes()
    assert read_photo_report(album, BINDINGS)["drone_01"].state == "OK"
    assert sidecar.read_bytes() == before


@pytest.mark.parametrize(
    "value",
    [0.0, True, float("inf"), float("nan")],
    ids=["changed-coordinate", "bool", "inf", "nan"],
)
def test_geometry_rounding_allowance_rejects_real_changes_and_invalid_types(album, value):
    d = json.loads(album.read_bytes())
    sidecar = album.parent / d["results"][0]["metadata_path"]
    edit(sidecar, lambda m: m["geometry"]["epsg3857_xy"][0].__setitem__(0, value))
    with pytest.raises(ValueError):
        read_photo_report(album, BINDINGS)


def test_geometry_rejects_micrometre_shift():
    from safeflight.camera.virtual_photo_album import geometry_matches

    assert not geometry_matches(5000000.0 + 1e-6, 5000000.0)
    assert geometry_matches(math.nextafter(5000000.0, math.inf), 5000000.0)
