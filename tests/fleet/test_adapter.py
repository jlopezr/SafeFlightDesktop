import pytest

from safeflight.fleet.fleet import Fleet, default_configs
from safeflight.supervisor.fleet_adapter import SupervisorFleetAdapter


def test_external_state_is_display_only_and_atomic(tmp_path):
    fleet = Fleet(default_configs(), log_dir=tmp_path)
    adapter = SupervisorFleetAdapter(fleet)
    adapter.ingest(
        {
            "schema": "safeflight.supervisor-view/1",
            "vehicles": [
                {
                    "vehicle_id": "drone_01",
                    "state": "NAVIGATING",
                    "trajectory": [{"lat": 41, "lon": 2, "alt": 3}],
                },
                {"vehicle_id": "rover", "state": "IDLE", "position": {"lat": 41.01, "lon": 2.01}},
            ],
        }
    )
    assert adapter.view()[0]["external"]["state"] == "NAVIGATING"
    assert adapter.view()[-1]["vehicle_id"] == "rover"
    assert not fleet.vehicles["drone_01"].trajectory.points
    assert all(s.manager.guard.state == "MONITOR" for s in fleet.vehicles.values())
    with pytest.raises(ValueError):
        adapter.ingest(
            {"schema": "safeflight.supervisor-view/1", "vehicles": [{"vehicle_id": "alien"}]}
        )
    assert adapter.view()[0]["external"]["state"] == "NAVIGATING"


def snapshot2(at="2026-11-27T12:00:00Z", run="laboratory-01"):
    return dict(
        schema="safeflight.supervisor-view/2",
        run_id=run,
        timestamp=at,
        vehicles=[
            dict(
                vehicle_id="drone_01",
                state="NAVIGATING",
                mode="GUIDED",
                armed=True,
                plan=dict(id="route-a", sha256="a" * 64),
                progress=dict(waypoint_index=1, waypoint_count=3, finished=False),
                position=dict(lat=41.0, lon=2.0, alt=3.0),
                horizontal_speed_mps=1.0,
                vertical_up_mps=0.0,
                relative_altitude_m=3.0,
                errors=[],
            )
        ],
    )


def test_external_claims_never_change_auth_route_or_live_telemetry(tmp_path):
    from safeflight.supervisor.fleet_adapter import timestamp

    fleet = Fleet(default_configs(), log_dir=tmp_path)
    clock = [timestamp("2026-11-27T12:00:01Z")]
    adapter = SupervisorFleetAdapter(fleet, clock=lambda: clock[0])
    adapter.ingest(snapshot2())
    row = adapter.view()[0]
    assert row["control"] == "MONITOR" and row["mode"] is None and row["armed"] is None
    assert row["external"]["armed"] is True and row["external"]["plan"]["sha256"] == "a" * 64
    assert not row["external"]["authenticated_live_telemetry"] and not row["external"]["stale"]
    assert not fleet.vehicles["drone_01"].trajectory.points
    clock[0] += 10
    assert adapter.view()[0]["external"]["stale"]


@pytest.mark.parametrize(
    "mutate",
    [
        lambda s: s.update(run_id="bad\nrun"),
        lambda s: s.update(timestamp="2026-11-27T12:00:00"),
        lambda s: s["vehicles"][0]["plan"].update(sha256="missing"),
        lambda s: s["vehicles"][0].update(horizontal_speed_mps=float("nan")),
        lambda s: s["vehicles"][0].update(armed="DISARM"),
        lambda s: s["vehicles"][0]["progress"].update(finished=True),
        lambda s: s["vehicles"][0].update(timestamp="2026-11-28T12:00:00Z"),
    ],
)
def test_malformed_supervisor_data_is_atomic_and_cannot_grant_authority(tmp_path, mutate):
    from safeflight.supervisor.fleet_adapter import timestamp

    adapter = SupervisorFleetAdapter(
        Fleet(default_configs(), log_dir=tmp_path), clock=lambda: timestamp("2026-11-27T12:00:01Z")
    )
    adapter.ingest(snapshot2())
    bad = snapshot2("2026-11-27T12:00:00.500Z")
    mutate(bad)
    with pytest.raises(ValueError):
        adapter.ingest(bad)
    assert adapter.external["drone_01"]["source_timestamp"] == timestamp("2026-11-27T12:00:00Z")
    assert all(s.manager.guard.state == "MONITOR" for s in adapter.fleet.vehicles.values())


def test_replayed_snapshot_or_previous_run_cannot_replace_newer_state(tmp_path):
    from safeflight.supervisor.fleet_adapter import timestamp

    adapter = SupervisorFleetAdapter(
        Fleet(default_configs(), log_dir=tmp_path), clock=lambda: timestamp("2026-11-27T12:01:00Z")
    )
    adapter.ingest(snapshot2())
    with pytest.raises(ValueError):
        adapter.ingest(snapshot2())
    adapter.ingest(snapshot2("2026-11-27T12:00:05Z", "laboratory-02"))
    with pytest.raises(ValueError):
        adapter.ingest(snapshot2("2026-11-27T12:00:10Z", "laboratory-01"))
    assert adapter.latest_run == "laboratory-02"
