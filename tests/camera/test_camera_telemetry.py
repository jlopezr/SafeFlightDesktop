from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import struct

import pytest
from pymavlink.dialects.v20 import ardupilotmega as mav

from safeflight.camera.camera_telemetry import recorded_snapshot, replay_registry
from safeflight.camera.virtual_camera import CaptureError

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "tests/contract_fixtures/camera_sitl_replay_v1"
REGISTRY_SHA = "94e48bd2f4269e0c836fdb596291cb0895fd7b4e8848f24fb8a1602d960cfc37"
T0 = datetime(2026, 11, 28, 14, 44, 20, tzinfo=timezone.utc).timestamp()
BINDING = dict(
    vehicle_id="drone_01",
    system_id=1,
    component_id=1,
    connection_origin="synthetic fixture, no connection",
    mission_id="test-mission",
    execution_id="test-run",
    plan_sha256="a" * 64,
    recorded_kind="SYNTHETIC",
)


def fixture(
    path,
    *,
    sysid=1,
    component=1,
    attitude=True,
    fix=3,
    lat=410000000,
    roll=0.1,
    boot=1000,
    attitude_boot=1000,
    attitude_time=T0,
    regression=False,
):
    encoder = mav.MAVLink(None, srcSystem=sysid, srcComponent=component)
    frames = [
        (T0, mav.MAVLink_heartbeat_message(2, 3, 1, 0, 4, 3)),
        (T0, mav.MAVLink_gps_raw_int_message(0, fix, lat, 20000000, 100000, 100, 100, 0, 0, 10)),
        (
            T0,
            mav.MAVLink_global_position_int_message(boot, lat, 20000000, 100000, 5000, 0, 0, 0, 0),
        ),
    ]
    if attitude:
        frames.append(
            (attitude_time, mav.MAVLink_attitude_message(attitude_boot, roll, 0.2, 0.3, 0, 0, 0))
        )
    if regression:
        frames.append((T0 - 1, mav.MAVLink_heartbeat_message(2, 3, 1, 0, 4, 3)))
    data = b"".join(
        struct.pack(">Q", round(t * 1e6)) + message.pack(encoder) for t, message in frames
    )
    path.write_bytes(data)
    return hashlib.sha256(data).hexdigest()


def snapshot(path, digest, at=T0):
    return recorded_snapshot(
        path, digest, BINDING, at_utc=datetime.fromtimestamp(at, timezone.utc).isoformat()
    )


def test_historical_real_sitl_sources_are_pinned_and_remain_replay(monkeypatch):
    from pymavlink import mavutil

    monkeypatch.setattr(
        mavutil, "mavlink_connection", lambda *a, **kw: pytest.fail("No transport may be opened")
    )
    rows = replay_registry(FIXTURE / "registry.json", REGISTRY_SHA, at_utc="2026-11-28T14:44:20Z")
    expected = [(-35.3633485, 149.1650911), (-35.3632603, 149.1654011)]
    for i, (r, coords) in enumerate(zip(rows, expected), 1):
        assert r["system_id"] == i and r["vehicle_id"] == f"drone_0{i}"
        p = r["position"]["value"]
        assert (p["latitude_deg"], p["longitude_deg"]) == coords
        assert p["altitudes"] == [
            dict(metres=589.08, reference="AMSL", source="GLOBAL_POSITION_INT.alt"),
            dict(
                metres=5.001, reference="RELATIVE_HOME", source="GLOBAL_POSITION_INT.relative_alt"
            ),
        ]
        assert (
            r["attitude"]["classification"] == "OBSERVED"
            and r["attitude"]["value"]["frame"] == "NED_FRD_RADIANS"
        )
        assert r["provenance"] == "REPLAY_RECORDED_SITL" and not r["live"]
        assert r["clock"]["domain"] == "HOST_UTC" and len(r["clock"]["receipt_regressions"]) == 3
        assert not r["valid_at_replay_cut"] and any("CLOCK_REGRESSION" in p for p in r["problems"])
        assert (
            r["connection_id"] is None
            and r["agl"]["classification"] == "UNKNOWN"
            and r["camera_mount"] is None
        )
        assert (
            not r["capture_ready"]
            and r["commands_sent"] == 0
            and r["execution_authorized"] is False
        )


def test_complete_synthetic_pose_stays_synthetic_and_cannot_fabricate_agl(tmp_path):
    path = tmp_path / "pose.tlog"
    r = snapshot(path, fixture(path))
    assert r["valid_at_replay_cut"] and r["provenance"] == "SYNTHETIC"
    assert r["position"]["value"]["latitude_deg"] == 41.0
    assert r["attitude"]["value"]["roll_rad"] == pytest.approx(0.1)
    assert not r["capture_ready"] and r["capture_blockers"] == [
        "AGL_NOT_VERIFIED",
        "CAMERA_MOUNT_NOT_RECORDED",
    ]
    assert r["position"]["value"]["time_boot_ms"] == 1000 and r["clock"]["domain"] == "HOST_UTC"


@pytest.mark.parametrize(
    "options,reason",
    [
        (dict(attitude=False), "ATTITUDE_UNAVAILABLE"),
        (dict(fix=2), "GPS_NOT_VALID"),
        (dict(component=2), "IDENTITY_NOT_CONFIRMED"),
        (dict(sysid=2), "IDENTITY_NOT_CONFIRMED"),
        (dict(lat=900000001), "POSITION_OUT_OF_RANGE"),
        (dict(roll=float("nan")), "ATTITUDE_NOT_FINITE"),
        (dict(attitude_boot=2500), "VEHICLE_BOOT_TIMES_NOT_SYNCHRONIZED"),
        (dict(attitude_time=T0 - 1), "POSE_NOT_SYNCHRONIZED"),
        (dict(regression=True), "RECEIPT_CLOCK_REGRESSION"),
    ],
    ids=[
        "missing-attitude",
        "gps",
        "compid",
        "sysid",
        "coordinate",
        "nan",
        "boot-skew",
        "receipt-skew",
        "clock-step",
    ],
)
def test_invalid_or_partial_inputs_stop_capture(tmp_path, options, reason):
    p = tmp_path / "pose.tlog"
    r = snapshot(p, fixture(p, **options))
    assert (
        not r["valid_at_replay_cut"]
        and any(reason in v for v in r["problems"])
        and not r["capture_ready"]
    )


def test_stale_at_replay_cut_does_not_reuse_last_known_values(tmp_path):
    p = tmp_path / "pose.tlog"
    r = snapshot(p, fixture(p), at=T0 + 4)
    for name in ("heartbeat", "position", "attitude", "gps"):
        assert r[name]["classification"] == "UNKNOWN" and "value" not in r[name]
    assert not r["valid_at_replay_cut"]


def test_digest_mismatch_and_bad_crc_and_truncation_rejected(tmp_path):
    p = tmp_path / "pose.tlog"
    digest = fixture(p)
    with pytest.raises(CaptureError, match="pinned"):
        snapshot(p, "0" * 64)
    raw = bytearray(p.read_bytes())
    raw[-1] ^= 1
    p.write_bytes(raw)
    with pytest.raises(CaptureError, match="CRC/frame"):
        snapshot(p, hashlib.sha256(raw).hexdigest())
    p.write_bytes(raw[:-4])
    with pytest.raises(CaptureError, match="Truncated"):
        snapshot(p, hashlib.sha256(raw[:-4]).hexdigest())


def test_cut_before_recording_is_rejected_and_mixed_clock_is_not_accepted(tmp_path):
    p = tmp_path / "pose.tlog"
    digest = fixture(p)
    with pytest.raises(CaptureError, match="precedes"):
        snapshot(p, digest, at=T0 - 10)
    with pytest.raises(ValueError):
        recorded_snapshot(p, digest, BINDING, at_utc="2026-11-28T14:44:20")


def test_source_kind_cannot_claim_a_live_channel(tmp_path):
    p = tmp_path / "pose.tlog"
    digest = fixture(p)
    with pytest.raises(CaptureError, match="binding"):
        recorded_snapshot(
            p, digest, {**BINDING, "recorded_kind": "LIVE_MAVLINK"}, at_utc="2026-11-28T14:44:20Z"
        )


def test_registry_digest_and_contained_paths_are_required(tmp_path):
    with pytest.raises(CaptureError):
        replay_registry(FIXTURE / "registry.json", "0" * 64, at_utc="2026-11-28T14:44:20Z")
    registry = json.loads((FIXTURE / "registry.json").read_bytes())
    registry["vehicles"][0]["file"] = "../outside.tlog"
    p = tmp_path / "registry.json"
    raw = json.dumps(registry).encode()
    p.write_bytes(raw)
    with pytest.raises(CaptureError, match="contained"):
        replay_registry(p, hashlib.sha256(raw).hexdigest(), at_utc="2026-11-28T14:44:20Z")
