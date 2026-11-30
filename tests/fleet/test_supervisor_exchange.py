import asyncio
import copy
import hashlib
import json
import threading
from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace

import pytest

from safeflight.fleet.fleet import Fleet, default_configs
from safeflight.supervisor.exchange import (
    MAX_BYTES,
    ExchangeReader,
    ExchangeRejected,
    parse_exchange,
)
from safeflight.supervisor.fleet_adapter import SupervisorFleetAdapter, timestamp

FIXTURES = Path(__file__).resolve().parents[1] / "contract_fixtures/safeflight_mission_v1"
EXCHANGE = FIXTURES / "exchange"
INDEX = json.loads((EXCHANGE / "index.json").read_bytes())


def sealed(document):
    """Construct explicit attack variants using the published canonical formula."""
    body = {k: v for k, v in document.items() if k != "exchange"}
    document = copy.deepcopy(document)
    verification = body["mission"]["run_verification"]
    document["exchange"] = dict(
        schema="tfg.safeflight-exchange/1",
        content_sha256=hashlib.sha256(
            json.dumps(
                body, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
            ).encode()
        ).hexdigest(),
        content="PLANNING_STATE"
        if verification is None
        else "HISTORICAL_RECORD"
        if verification["status"] == "VERIFIED"
        else "HISTORICAL_RECORD_NOT_VERIFIED",
        live_telemetry=False,
        authority="NONE",
    )
    return json.dumps(document).encode()


def fingerprint(fleet):
    return dict(
        active=fleet.active_id,
        vehicles={
            k: dict(
                config=asdict(s.config),
                connection=s.connection_id,
                manager=id(s.manager),
                guard=s.manager.guard.state,
                session=id(s.manager.guard.session),
                sent=list(s.manager.guard.sent_control),
                trajectory=repr(s.trajectory.points),
            )
            for k, s in fleet.vehicles.items()
        },
    )


def ui(tmp_path):
    from safeflight.ui.fleet_app import FleetApp

    fleet = Fleet(default_configs(), log_dir=tmp_path / "logs")
    fleet.active_id = "drone_02"
    obj = object.__new__(FleetApp)
    obj.fleet = fleet
    obj.closed = False
    obj.adapter = SupervisorFleetAdapter(fleet, clock=lambda: timestamp("2026-11-30T00:00:00Z"))
    obj.exchange_reader = ExchangeReader(tmp_path)
    obj.exchange_updates = 0
    obj.exchange_status = SimpleNamespace(value="")
    obj.mission_import_status = SimpleNamespace(value="")
    obj.mission_title = SimpleNamespace(value="", color=None)
    obj.mission_basis = SimpleNamespace(value="")
    obj.mission_vehicle_cards = SimpleNamespace(controls=[])
    obj.mission_timeline = SimpleNamespace(value="")
    obj._mission_render_key = None
    obj.page = SimpleNamespace(update=lambda: None)
    return obj


def test_frozen_reference_bytes_match_original_pin():
    pin = json.loads((EXCHANGE / "SOURCE.json").read_bytes())
    assert pin["original_exchange_commit"].startswith("8d65e1f8e")
    for source in pin["files"]:
        if source["destination"]:
            path = Path(__file__).resolve().parents[2] / source["destination"]
            assert hashlib.sha256(path.read_bytes()).hexdigest() == source["sha256"]


@pytest.mark.parametrize("name,expected", sorted(INDEX["fixtures"].items()))
def test_real_exchange_reference_cases(name, expected):
    if expected["reader"] == "REJECT":
        with pytest.raises(ExchangeRejected, match=expected["reason"]):
            parse_exchange((EXCHANGE / name).read_bytes())
    else:
        assert (
            parse_exchange((EXCHANGE / name).read_bytes())["mission"]["state"] == expected["state"]
        )


@pytest.mark.parametrize(
    "data,reason",
    [
        (b"[]", "NOT_A_DOCUMENT"),
        (b"\xff", "NOT_COMPLETE_JSON"),
        (b'{"x":NaN}', "NOT_COMPLETE_JSON"),
        (b'{"x":Infinity}', "NOT_COMPLETE_JSON"),
        (b'{"x":1,"x":2}', "JSON_FIELD_REPEATED"),
        (b"{}", "EXCHANGE_SCHEMA_NOT_SUPPORTED"),
        (b" " * (MAX_BYTES + 1), "FILE_TOO_LARGE"),
    ],
    ids=["array", "utf8", "nan", "infinity", "repeated-key", "missing-schema", "oversize"],
)
def test_ambiguous_json_or_unbounded_input_rejected(data, reason):
    with pytest.raises(ExchangeRejected, match=reason):
        parse_exchange(data)


@pytest.mark.parametrize(
    "change,reason",
    [
        (
            lambda d: d["exchange"].update(schema="tfg.safeflight-exchange/2"),
            "EXCHANGE_SCHEMA_NOT_SUPPORTED",
        ),
        (lambda d: d["exchange"].update(extra=True), "EXCHANGE_FIELDS"),
        (
            lambda d: d["exchange"].update(live_telemetry=0),
            "EXCHANGE_CLAIMS_LIVE_DATA_OR_AUTHORITY",
        ),
        (
            lambda d: d["exchange"].update(authority="REAL_SITL"),
            "EXCHANGE_CLAIMS_LIVE_DATA_OR_AUTHORITY",
        ),
        (lambda d: d["exchange"].update(content="HISTORICAL_RECORD"), "CONTENT_LABEL"),
        (lambda d: d["mission"].update(plan_version=2), "CONTENT_HASH_MISMATCH"),
    ],
)
def test_exchange_attacks_fail_closed(change, reason):
    d = json.loads((EXCHANGE / "planned/current.json").read_bytes())
    change(d)
    with pytest.raises(ExchangeRejected, match=reason):
        parse_exchange(json.dumps(d).encode())


def test_recomputed_hash_never_bypasses_mission_rules():
    d = json.loads((EXCHANGE / "completed/current.json").read_bytes())
    d["mission"]["execution_authorized"] = True
    with pytest.raises(ExchangeRejected, match="SNAPSHOT_CLAIMS_AUTHORITY"):
        parse_exchange(sealed(d))


def test_reader_only_reads_current_accepts_up_to_contract_limit_and_ignores_temporaries(tmp_path):
    (tmp_path / ".current.json.bad.tmp").write_bytes(b"invalid")
    (tmp_path / "other.json").write_bytes(b"invalid")
    (tmp_path / "current.json").write_bytes(
        (EXCHANGE / "planned/current.json").read_bytes() + b" " * (3 * 1024 * 1024)
    )
    reader = ExchangeReader(tmp_path)
    assert reader.read().document["mission"]["state"] == "PLANNED"
    assert reader.read().document is None
    (tmp_path / "current.json").write_bytes(b" " * (MAX_BYTES + 1))
    with pytest.raises(ExchangeRejected, match="FILE_TOO_LARGE"):
        reader.read()


def test_missing_and_recovery_and_malformed_content_keep_last_valid_view(tmp_path, monkeypatch):
    obj = ui(tmp_path)

    def forbidden(*args, **kwargs):
        raise AssertionError("External data called an operation")

    for name in ("connect", "configure", "authorize", "select", "set_trajectory"):
        monkeypatch.setattr(obj.fleet, name, forbidden)
    for s in obj.fleet.vehicles.values():
        monkeypatch.setattr(s.manager.guard, "request", forbidden)
    before = fingerprint(obj.fleet)
    p = tmp_path / "current.json"
    asyncio.run(obj.poll_exchange_once())
    assert "RECHAZADO" in obj.exchange_status.value
    p.write_bytes((EXCHANGE / "planned/current.json").read_bytes())
    asyncio.run(obj.poll_exchange_once())
    assert obj.adapter.mission_view()["state"] == "PLANNED" and obj.exchange_updates == 1
    asyncio.run(obj.poll_exchange_once())
    assert obj.exchange_updates == 1
    p.write_bytes((EXCHANGE / "completed/current.json").read_bytes())
    asyncio.run(obj.poll_exchange_once())
    previous = obj.adapter.mission_view()
    assert previous["classification"] == "HISTÓRICA" and "RUN_END" in obj.mission_timeline.value
    p.write_bytes(b"{")
    asyncio.run(obj.poll_exchange_once())
    assert "RECHAZADO" in obj.exchange_status.value
    assert obj.adapter.mission_view() == previous
    p.unlink()
    asyncio.run(obj.poll_exchange_once())
    assert obj.adapter.mission_view() == previous
    p.write_bytes((EXCHANGE / "planned/current.json").read_bytes())
    asyncio.run(obj.poll_exchange_once())
    assert (
        "repetido o anterior" in obj.exchange_status.value
        and obj.adapter.mission_view() == previous
    )
    p.write_bytes((EXCHANGE / "completed/current.json").read_bytes())
    asyncio.run(obj.poll_exchange_once())
    assert "repetido" in obj.exchange_status.value and obj.exchange_updates == 2
    assert fingerprint(obj.fleet) == before


@pytest.mark.parametrize("name", ["approved_test_key.json", "completed_real_sitl.json"])
def test_sealed_approved_or_completed_preserves_all_local_authority(tmp_path, name):
    obj = ui(tmp_path)
    before = fingerprint(obj.fleet)
    (tmp_path / "current.json").write_bytes(sealed(json.loads((FIXTURES / name).read_bytes())))
    asyncio.run(obj.poll_exchange_once())
    assert obj.exchange_updates == 1 and fingerprint(obj.fleet) == before
    assert not obj.adapter.mission_view()["local_authority"]
    assert not obj.adapter.mission_view()["authenticated_live_telemetry"]


def test_stop_during_worker_read_prevents_late_commit_and_does_not_block_loop(tmp_path):
    obj = ui(tmp_path)
    started = threading.Event()
    finish = threading.Event()
    reader = obj.exchange_reader
    original = reader.read
    (tmp_path / "current.json").write_bytes((EXCHANGE / "planned/current.json").read_bytes())

    def slow():
        started.set()
        assert finish.wait(5)
        return original()

    reader.read = slow

    async def scenario():
        task = asyncio.create_task(obj.poll_exchange_once())
        for _ in range(100):
            if started.is_set():
                break
            await asyncio.sleep(0.01)
        assert started.is_set()
        obj.stop_exchange()
        finish.set()
        await task

    asyncio.run(scenario())
    assert obj.adapter.mission_view() is None and obj.exchange_updates == 0


def test_explicit_absolute_directory_required(tmp_path):
    for p in ("", "relative"):
        with pytest.raises(ExchangeRejected, match="ABSOLUTE_REQUIRED"):
            ExchangeReader(p)
