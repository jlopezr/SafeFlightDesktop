import asyncio
import copy
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_supervisor_mission import local_state

from safeflight.fleet.fleet import Fleet, default_configs
from safeflight.supervisor.exchange import ExchangeReader
from safeflight.supervisor.fleet_adapter import SupervisorFleetAdapter, timestamp
from safeflight.supervisor.observation import document_relation, parse_observation

ROOT = Path(__file__).resolve().parents[2]
FIX = ROOT / "tests/contract_fixtures/safeflight_observation_replay_v1"
INDEX = json.loads((FIX / "index.json").read_bytes())


def document(name="paired/in_flight/observation.json"):
    return json.loads((FIX / name).read_bytes())


def reseal(d):
    body = {k: v for k, v in d.items() if k != "exchange"}
    d["exchange"]["content_sha256"] = hashlib.sha256(
        json.dumps(
            body, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
        ).encode()
    ).hexdigest()
    return json.dumps(d).encode()


def adapter(tmp_path, d=None):
    d = d or document()
    clock = [timestamp(d["timestamp"]) + 0.1]
    fleet = Fleet(default_configs(), log_dir=tmp_path / "logs")
    fleet.active_id = "drone_02"
    return SupervisorFleetAdapter(fleet, clock=lambda: clock[0]), clock


def viewer(tmp_path):
    from safeflight.ui.fleet_app import FleetApp

    ui = object.__new__(FleetApp)
    ui.observation_adapter, clock = adapter(tmp_path)
    ui.fleet = ui.observation_adapter.fleet
    ui.adapter = SupervisorFleetAdapter(ui.fleet, clock=lambda: clock[0])
    ui.observation_reader = ExchangeReader(
        tmp_path, filename="observation.json", document_parser=parse_observation
    )
    ui.closed = False
    ui.observation_updates = 0
    ui.observation_accepted_digest = None
    for name in (
        "observation_status",
        "observation_title",
        "observation_clock",
        "observation_map_legend",
        "observation_relation",
        "observation_details",
    ):
        setattr(ui, name, SimpleNamespace(value="", color=None))
    ui.observation_selector = SimpleNamespace(value=None, options=[])
    ui.observation_selected = None
    ui.observation_cards = SimpleNamespace(controls=[])
    ui.observation_markers = SimpleNamespace(markers=[])
    ui.observation_paths = SimpleNamespace(polylines=[])
    ui.observation_centered_run = None
    ui.observation_center_pending = False
    ui._observation_render_key = None
    ui.page = SimpleNamespace(update=lambda: None)
    return ui, clock


def test_reference_fixture_bytes_stay_pinned():
    for name in ("SOURCE.json", "RELATION_SOURCE.json"):
        for e in json.loads((FIX / name).read_bytes())["files"]:
            if e["destination"]:
                assert (
                    hashlib.sha256((ROOT / e["destination"]).read_bytes()).hexdigest()
                    == e["sha256"]
                )


@pytest.mark.parametrize("name,expected", sorted(INDEX["fixtures"].items()))
def test_paced_reference_contract_cases(name, expected):
    if expected["reader"] == "REJECT":
        with pytest.raises(ValueError, match=expected["reason"]):
            parse_observation((FIX / name).read_bytes())
    else:
        d = parse_observation((FIX / name).read_bytes())
        assert d["observation"]["source_class"] == expected["source_class"]
        if expected.get("replay_clock"):
            assert d["observation"]["replay_clock"]["schema"] == "tfg.replay-clock/1"


@pytest.mark.parametrize(
    "mutate",
    [
        lambda d: d["observation"]["replay_clock"].update(speed=0),
        lambda d: d["observation"]["replay_clock"].update(speed=True),
        lambda d: d["observation"]["replay_clock"].update(speed=101),
        lambda d: d["observation"]["replay_clock"].update(schema="tfg.replay-clock/2"),
        lambda d: d["observation"]["replay_clock"].update(event_utc="2026-11-27T12:00:00Z"),
        lambda d: d["observation"]["replay_clock"]["vehicles_event_utc"].update(
            extra="2026-11-28T14:44:00Z"
        ),
        lambda d: d["vehicles"][0].update(timestamp="2027-01-15T09:01:01Z"),
        lambda d: d["observation"].update(source_class="SYNTHETIC"),
    ],
)
def test_resigned_clock_inconsistencies_still_rejected(mutate):
    d = document()
    mutate(d)
    with pytest.raises(ValueError):
        parse_observation(reseal(d))


@pytest.mark.parametrize("pair", ["in_flight", "end_of_replay"])
def test_real_paired_document_relation_never_rewrites_states(pair):
    m = document(f"paired/{pair}/current.json")
    o = document(f"paired/{pair}/observation.json")
    expected = document(f"paired/{pair}/relation.json")
    before = copy.deepcopy((m, o))
    assert document_relation(m, o) == expected and (m, o) == before
    assert expected["vehicles"]["rover_01"]["relation"] == "RECORD_ONLY"
    if pair == "end_of_replay":
        assert (
            next(e for e in o["observation"]["vehicles"] if e["vehicle_id"] == "rover_01")[
                "task_state"
            ]["value"]
            == "UNKNOWN"
        )
        assert all(v["state"] == "COMPLETED" for v in m["mission"]["vehicles"])


def test_independent_adapters_clock_freshness_traces_and_local_authority(tmp_path, monkeypatch):
    obs, clock = adapter(tmp_path)
    mission = SupervisorFleetAdapter(obs.fleet, clock=obs.clock)

    def forbidden(*a, **k):
        raise AssertionError("Read-only observation called an operation")

    for name in ("connect", "configure", "authorize", "select", "set_trajectory"):
        monkeypatch.setattr(obs.fleet, name, forbidden)
    for s in obs.fleet.vehicles.values():
        monkeypatch.setattr(s.manager.guard, "request", forbidden)
    before = local_state(obs.fleet)
    m = document("paired/in_flight/current.json")
    d = document()
    mission.ingest(m)
    mission_before = copy.deepcopy(mission.mission_view())
    obs.ingest(d)
    view = obs.observation_view()
    assert len(view["vehicles"]) == 3 and view["source_class"] == "REPLAY" and not view["stale"]
    assert (
        view["replay_clock"] == d["observation"]["replay_clock"]
        and not view["local_authority"]
        and not view["authenticated_live_telemetry"]
    )
    assert all(len(e["trace"]) == 1 for e in view["vehicles"])
    assert [e["sysid"] for e in view["vehicles"]] == [1, 2, 3]
    assert mission.mission_view() == mission_before and obs.mission_view() is None
    with pytest.raises(ValueError, match="repetido"):
        obs.ingest(d)
    clock[0] += 6
    assert obs.observation_view()["stale"] and all(
        e["stale"] for e in obs.observation_view()["vehicles"]
    )
    assert obs.observation_view()["source_class"] == "REPLAY" and local_state(obs.fleet) == before


def test_reader_only_reads_its_fixed_file_and_manual_history_is_not_replaced(tmp_path):
    ui, clock = viewer(tmp_path)
    p = tmp_path / "observation.json"
    ui.adapter.ingest(document("paired/in_flight/current.json"))
    history = copy.deepcopy(ui.adapter.source_document)
    (tmp_path / "current.json").write_bytes(b"not an observation")
    p.write_bytes((FIX / "paired/in_flight/observation.json").read_bytes())
    asyncio.run(ui.poll_observation_once())
    assert ui.observation_updates == 1
    assert (
        ui.adapter.source_document == history
        and "REPLAY — ARDUPILOT SITL" in ui.observation_title.value
    )
    assert len(ui.observation_markers.markers) == 3 and len(ui.observation_cards.controls) == 3
    assert (
        "2026-11-28" in ui.observation_clock.value
        and "2027" not in ui.observation_clock.value.split("·")[0]
    )
    old = ui.observation_adapter.source_document
    original = p.read_bytes()
    p.write_bytes(b"{")
    asyncio.run(ui.poll_observation_once())
    assert (
        "RECHAZADA" in ui.observation_status.value and ui.observation_adapter.source_document == old
    )
    p.write_bytes(original)
    asyncio.run(ui.poll_observation_once())
    assert ui.observation_updates == 1
    assert "sin nueva aceptación" in ui.observation_status.value
    clock[0] += 6
    ui.render_observations()
    assert (
        "CADUCADO" in ui.observation_title.value and "CADUCADO" in ui.observation_map_legend.value
    )
    before = local_state(ui.fleet)
    ui.select_observation("rover_01")
    assert local_state(ui.fleet) == before
    assert "RECORD_ONLY" in ui.observation_details.value


def test_marker_coordinates_match_document_not_operational_vehicle(tmp_path):
    ui, _ = viewer(tmp_path)
    d = document()
    ui.observation_adapter.ingest(d)
    ui.render_observations()
    for marker, item in zip(ui.observation_markers.markers, d["vehicles"], strict=False):
        assert (
            marker.coordinates.latitude == item["position"]["lat"]
            and marker.coordinates.longitude == item["position"]["lon"]
        )
    assert ui.fleet.active_id == "drone_02" and len(ui.fleet.vehicles) == 2


def test_zero_measurements_are_not_missing():
    from safeflight.ui.fleet_app import observation_number

    assert observation_number(None, " m") == "N/D" and observation_number(0, " m") == "0 m"
    assert observation_number(0, "%") == "0%"


def test_age_refresh_reuses_cards_and_marker_controls(tmp_path):
    ui, clock = viewer(tmp_path)
    ui.observation_adapter.ingest(document())
    ui.render_observations()
    cards = list(ui.observation_cards.controls)
    markers = list(ui.observation_markers.markers)
    clock[0] += 6
    ui.render_observations()
    assert all(a is b for a, b in zip(cards, ui.observation_cards.controls, strict=False))
    assert all(a is b for a, b in zip(markers, ui.observation_markers.markers, strict=False))
    assert all(m.content.bgcolor == "#64748b" for m in markers)


def test_temporal_rollback_rejected_without_replacing_last_view(tmp_path):
    d = document()
    a, _ = adapter(tmp_path, d)
    a.ingest(d)
    before = a.observation_view()
    earlier = document("replay_real_sitl/observation.json")
    with pytest.raises(ValueError, match="repetido o anterior"):
        a.ingest(earlier)
    assert a.observation_view() == before
