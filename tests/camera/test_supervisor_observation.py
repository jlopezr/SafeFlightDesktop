import hashlib
import json
from pathlib import Path

import pytest

from safeflight.supervisor.observation import parse_observation, recorded_observation_inputs
from safeflight.supervisor.exchange import parse_exchange, ExchangeRejected
from safeflight.camera.virtual_camera import CaptureError

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "tests/contract_fixtures/safeflight_observation_v1"
INDEX = json.loads((FIXTURES / "index.json").read_bytes())


def test_observation_fixture_bytes_keep_real_source_pin():
    pin = json.loads((FIXTURES / "SOURCE.json").read_bytes())
    assert pin["source_commit"] == "0df9012fb3c61888b3be6789d6319e91466b1140"
    for source in pin["files"]:
        if source["destination"]:
            assert (
                hashlib.sha256((ROOT / source["destination"]).read_bytes()).hexdigest()
                == source["sha256"]
            )


@pytest.mark.parametrize("name,expected", sorted(INDEX["fixtures"].items()))
def test_actual_observer_reference_accepts_and_rejections(name, expected):
    raw = (FIXTURES / name).read_bytes()
    if expected["reader"] == "REJECT":
        with pytest.raises(CaptureError, match=expected["reason"]):
            parse_observation(raw)
    else:
        assert parse_observation(raw)["observation"]["source_class"] == expected["source_class"]


def test_replay_camera_input_keeps_altitude_references_and_source_class():
    p = FIXTURES / "replay_real_sitl/observation.json"
    # Obtain the externally pinned file digest from the copied original seal.
    expected = next(
        line.split()[0]
        for line in (FIXTURES / "SHA256SUMS").read_text().splitlines()
        if line.split()[1].removeprefix("./") == "replay_real_sitl/observation.json"
    )
    rows = recorded_observation_inputs(p, expected, now_utc="2026-11-30T08:00:00Z")
    assert [r["system_id"] for r in rows] == [1, 2, 3]
    r = rows[0]
    assert r["source_class"] == "REPLAY" and r["stale"] and not r["authenticated_live_telemetry"]
    assert (
        r["altitudes"]["msl_m"] == 589.08
        and r["altitudes"]["relative_home_m"] == 5.007
        and r["altitudes"]["agl_m"] is None
    )
    assert r["attitude_radians"]["roll"] == pytest.approx(0.476 * 3.141592653589793 / 180)
    assert r["clock"]["per_field_receipt_utc"] is None and r["connection_id"] is None
    assert all(
        not r["capture_ready"] and not r["execution_authorized"] and r["commands_sent"] == 0
        for r in rows
    )


def test_observation_exchange_is_not_a_mission_exchange_and_is_not_auto_polled():
    with pytest.raises(ExchangeRejected, match="EXCHANGE_SCHEMA_NOT_SUPPORTED"):
        parse_exchange((FIXTURES / "replay_real_sitl/observation.json").read_bytes())


def test_synthetic_source_never_becomes_sitl_or_live():
    p = FIXTURES / "synthetic_two_drones/observation.json"
    expected = next(
        line.split()[0]
        for line in (FIXTURES / "SHA256SUMS").read_text().splitlines()
        if line.split()[1].removeprefix("./") == "synthetic_two_drones/observation.json"
    )
    doc = json.loads(p.read_bytes())
    rows = recorded_observation_inputs(p, expected, now_utc=doc["timestamp"])
    assert all(
        r["source_class"] == "SYNTHETIC"
        and r["provenance"] == "SYNTHETIC"
        and not r["capture_ready"]
        for r in rows
    )
