import asyncio
import copy
from dataclasses import asdict
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from safeflight.fleet.fleet import Fleet, default_configs
from safeflight.supervisor.fleet_adapter import SupervisorFleetAdapter, timestamp
from safeflight.supervisor.mission import SnapshotRejected, read_snapshot_file, validate_mission

FIXTURES = Path(__file__).resolve().parents[1] / "contract_fixtures/safeflight_mission_v1"
INDEX = json.loads((FIXTURES / "index.json").read_text())
NOW = timestamp("2026-11-29T12:00:00Z")


def fixture(name):
    return json.loads((FIXTURES / name).read_bytes())


def local_state(fleet):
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


def adapter(tmp_path, clock=lambda: NOW):
    fleet = Fleet(default_configs(), log_dir=tmp_path / "logs")
    fleet.active_id = "drone_02"
    return SupervisorFleetAdapter(fleet, clock=clock)


def test_original_fixture_bytes_match_source_manifest():
    rows = (FIXTURES / "SHA256SUMS").read_text().splitlines()
    assert len(rows) == 10
    for row in rows:
        digest, name = row.split()
        assert hashlib.sha256((FIXTURES / name).read_bytes()).hexdigest() == digest
    pin = json.loads((FIXTURES / "SOURCE.json").read_text())
    assert pin["source_commit"] == "ec3e16d908b679bcbc74d629e8e566c4c17dea4c"


@pytest.mark.parametrize("name,expected", sorted(INDEX["fixtures"].items()))
def test_reference_cases_keep_their_original_expected_results(tmp_path, name, expected):
    document = fixture(name)
    # Fixture approval/hold records are dated later than the fixed default
    # test clock. Evaluate structural conformance after their evidence time;
    # the separate future-clock regression keeps the production rejection.
    after_evidence = max(NOW, timestamp(document["timestamp"]) + 10)
    a = adapter(tmp_path, clock=lambda: after_evidence)
    before = local_state(a.fleet)
    if expected["reader"] == "REJECT":
        with pytest.raises(ValueError, match=expected["reason"]):
            a.ingest(fixture(name))
        assert a.mission_view() is None and a.external == {}
    else:
        a.ingest(fixture(name))
        view = a.mission_view()
        assert view["state"] == expected["state"]
        assert (
            not view["authenticated_live_telemetry"]
            and not view["local_authority"]
            and not view["locally_reverified_run"]
        )
        assert {v["vehicle_id"] for v in view["vehicles"]} == {"drone_01", "drone_02", "rover"}
        assert all(v["position"] is None for v in a.external.values())
        assert all(a.external_view(k)["stale"] for k in a.external)
    assert local_state(a.fleet) == before


def test_planned_then_completed_retains_evidence_and_local_identity(tmp_path, monkeypatch):
    a = adapter(tmp_path)

    def forbidden(*args, **kwargs):
        raise AssertionError("External mission invoked local operation")

    for name in ("connect", "authorize", "configure", "select", "set_trajectory"):
        monkeypatch.setattr(a.fleet, name, forbidden)
    for s in a.fleet.vehicles.values():
        monkeypatch.setattr(s.manager.guard, "request", forbidden)
    before = local_state(a.fleet)
    a.ingest(fixture("planned.json"))
    planned = a.mission_view()
    assert planned["classification"] == "OFFLINE" and planned["state"] == "PLANNED"
    a.ingest(fixture("completed_real_sitl.json"))
    done = a.mission_view()
    assert done["classification"] == "HISTÓRICA" and done["state"] == "COMPLETED"
    assert (
        done["mission_id"] == planned["mission_id"]
        and done["plan_version"] == planned["plan_version"]
    )
    assert done["events"] == fixture("completed_real_sitl.json")["mission"]["events"]
    assert done["run_verification"]["checks"] == 37
    assert any(
        "no independent rover completion contract yet" in basis
        for v in done["vehicles"]
        for basis in v["state_basis"]
    )
    assert local_state(a.fleet) == before
    with pytest.raises(ValueError, match="repetido"):
        a.ingest(fixture("completed_real_sitl.json"))
    with pytest.raises(ValueError, match="repetido"):
        a.ingest(fixture("planned.json"))
    assert a.mission_view()["state"] == "COMPLETED" and local_state(a.fleet) == before


@pytest.mark.parametrize(
    "name",
    [
        "rejected_missing_field.json",
        "rejected_unknown_version.json",
        "rejected_claims_authority.json",
    ],
)
def test_rejected_extensions_do_not_partially_replace_previous_state(tmp_path, name):
    a = adapter(tmp_path)
    a.ingest(fixture("planned.json"))
    before = copy.deepcopy(a.external)
    mission = a.mission_view()
    with pytest.raises(ValueError):
        a.ingest(fixture(name))
    assert a.external == before and a.mission_view() == mission


def test_matching_sysid_does_not_grant_external_approval_and_expiry_updates(tmp_path):
    document = fixture("approved_test_key.json")
    expiry = timestamp(document["mission"]["vehicles"][0]["authorization"]["valid_until"])
    clock = [expiry - 1]
    a = adapter(tmp_path, clock=lambda: clock[0])
    before = local_state(a.fleet)
    a.ingest(document)
    assert all(not v["authorization_expired"] for v in a.mission_view()["vehicles"])
    clock[0] += 2
    assert all(v["authorization_expired"] for v in a.mission_view()["vehicles"])
    assert (
        a.mission_view()["state"] == "APPROVED"
    )  # display the recorded state with expiry, do not fabricate another state
    assert local_state(a.fleet) == before


def test_declared_identity_conflict_is_displayed_without_reconfiguring(tmp_path):
    document = fixture("planned.json")
    document["mission"]["vehicles"][0]["sysid"] = 9
    document["vehicles"][0]["provenance"]["sysid"] = 9
    a = adapter(tmp_path)
    before = local_state(a.fleet)
    a.ingest(document)
    v = next(v for v in a.mission_view()["vehicles"] if v["vehicle_id"] == "drone_01")
    assert v["sysid_conflict"] and v["sysid"] == 9 and v["local_sysid"] == 1
    assert local_state(a.fleet) == before


def test_even_recent_real_sitl_evidence_is_not_a_live_channel(tmp_path):
    d = fixture("completed_real_sitl.json")
    a = adapter(tmp_path, clock=lambda: timestamp(d["timestamp"]) + 0.1)
    a.ingest(d)
    assert not a.mission_view()["stale"]
    assert (
        a.mission_view()["classification"] == "HISTÓRICA"
        and not a.mission_view()["authenticated_live_telemetry"]
    )


def test_structurally_valid_future_fixture_still_fails_the_existing_clock_guard(tmp_path):
    a = adapter(tmp_path)
    with pytest.raises(ValueError, match="adelantado"):
        a.ingest(fixture("approved_test_key.json"))
    assert a.mission_view() is None and a.external == {}


@pytest.mark.parametrize(
    "mutate",
    [
        lambda d: d["mission"]["events"].reverse(),
        lambda d: d["mission"].update(state="APPROVED"),
        lambda d: d["mission"].update(commands_sent=False),
        lambda d: d["provenance"].update(execution_authorized=True),
        lambda d: d["mission"]["vehicles"][0].update(state_basis="invented"),
        lambda d: d["mission"]["vehicles"][0]["authorization"].update(valid_until="bad-date"),
        lambda d: d["vehicles"][0].update(position={"lat": 0.0, "lon": 0.0, "alt": 10}),
        lambda d: d["mission"]["run_verification"].update(failed_checks=["check failed"]),
        lambda d: d["mission"]["vehicles"][1].update(sysid=1),
        lambda d: d["mission"]["events"][0].update(source="LIVE"),
        lambda d: d["mission"].update(plan_version=True),
    ],
)
def test_malformed_or_ambiguous_mission_fails_closed(tmp_path, mutate):
    d = fixture("completed_real_sitl.json")
    mutate(d)
    a = adapter(tmp_path)
    with pytest.raises(ValueError):
        a.ingest(d)
    assert a.external == {} and a.mission_view() is None


def test_strict_file_reader_rejects_duplicate_keys_nonfinite_and_size(tmp_path):
    p = tmp_path / "snapshot.json"
    for data in (b'{"schema":1,"schema":2}', b'{"value":NaN}', b" " * (2 * 1024 * 1024 + 1)):
        p.write_bytes(data)
        with pytest.raises(ValueError):
            read_snapshot_file(p)


def test_view_only_snapshot_remains_supported_and_clears_mission_extension(tmp_path):
    a = adapter(tmp_path)
    a.ingest(fixture("planned.json"))
    d = fixture("completed_real_sitl.json")
    del d["mission"]
    a.ingest(d)
    assert a.mission_view() is None and a.external["rover"]["state"] == "COMPLETED"
    assert all(not a.external_view(k)["authenticated_live_telemetry"] for k in a.external)


def test_flet_file_callback_retains_local_state_and_rejection_message(tmp_path):
    from safeflight.ui.fleet_app import FleetApp

    a = adapter(tmp_path)
    ui = object.__new__(FleetApp)
    ui.adapter = a
    ui.fleet = a.fleet
    ui.supervisor_path = SimpleNamespace(value=str(FIXTURES / "planned.json"))
    ui.mission_import_status = SimpleNamespace(value="")
    ui.page = SimpleNamespace(update=lambda: None)
    ui.mission_title = SimpleNamespace(value="", color=None)
    ui.mission_basis = SimpleNamespace(value="")
    ui.mission_vehicle_cards = SimpleNamespace(controls=[])
    ui.mission_timeline = SimpleNamespace(value="")
    ui._mission_render_key = None
    ui.show = lambda _: None
    before = local_state(a.fleet)
    asyncio.run(ui.load_supervisor())
    assert "PLANNED" in ui.mission_title.value and "OFFLINE" in ui.mission_title.value
    ui.supervisor_path.value = str(FIXTURES / "completed_real_sitl.json")
    asyncio.run(ui.load_supervisor())
    assert "COMPLETED" in ui.mission_title.value and "HISTÓRICA" in ui.mission_title.value
    assert "RUN_END" in ui.mission_timeline.value and len(ui.mission_vehicle_cards.controls) == 3
    asyncio.run(ui.load_supervisor())
    assert (
        "RECHAZADO" in ui.mission_import_status.value
        and "repetido" in ui.mission_import_status.value
    )
    assert local_state(a.fleet) == before


@pytest.mark.parametrize(
    "name", ["approved_test_key.json", "completed_real_sitl.json", "observation"]
)
@pytest.mark.parametrize("via_exchange", [False, True], ids=["manual", "exchange"])
def test_actual_flet_controls_stay_disabled_from_local_guard_after_external_state(
    tmp_path, monkeypatch, name, via_exchange
):
    import importlib

    module = importlib.import_module("safeflight.ui.fleet_app")

    class Video:
        def __init__(self, *_):
            pass

        def start(self):
            return self

        def snapshot(self):
            return dict(status="SIMULADO", source="unit-test")

        def display_frame(self):
            return None

        def close(self):
            pass

    monkeypatch.setattr(module, "FleetVideo", Video)
    a = adapter(tmp_path)
    monkeypatch.setattr(a.fleet, "start", lambda: None)
    holder = {}
    page = SimpleNamespace(
        web=True,
        add=lambda *args: None,
        run_task=lambda *_: None,
        update=lambda: setattr(holder["ui"], "closed", True),
    )
    ui = module.FleetApp(page, a.fleet)
    holder["ui"] = ui
    d = (
        json.loads(
            (
                FIXTURES.parent
                / "safeflight_observation_replay_v1/paired/in_flight/observation.json"
            ).read_bytes()
        )
        if name == "observation"
        else fixture(name)
    )
    ui.adapter.clock = lambda: timestamp(d["timestamp"]) + 10
    ui.observation_adapter.clock = lambda: timestamp(d["timestamp"]) + 0.1
    before = local_state(a.fleet)
    if name == "observation":
        from safeflight.supervisor.exchange import ExchangeReader
        from safeflight.supervisor.observation import parse_observation

        if via_exchange:
            (tmp_path / "observation.json").write_text(json.dumps(d))
            ui.observation_reader = ExchangeReader(
                tmp_path, filename="observation.json", document_parser=parse_observation
            )
            asyncio.run(ui.poll_observation_once())
            assert ui.observation_updates == 1
            ui.closed = False
        else:
            ui.observation_adapter.ingest(d)
    elif via_exchange:
        from safeflight.supervisor.exchange import ExchangeReader
        from test_supervisor_exchange import sealed

        path = tmp_path / "current.json"
        path.write_bytes(sealed(d))
        ui.exchange_reader = ExchangeReader(tmp_path)
        asyncio.run(ui.poll_exchange_once())
        assert ui.exchange_updates == 1
        ui.closed = False  # page.update above stops the loop after one refresh in this test
    else:
        ui.adapter.ingest(d)
    for button in ui.normal_buttons:
        button.disabled = False  # prove the refresh enforces the local guard
    asyncio.run(ui.refresh())
    assert all(button.disabled is True for button in ui.normal_buttons + ui.emergency_buttons)
    assert local_state(a.fleet) == before
