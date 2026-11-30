"""Import and validation of QGroundControl .plan missions (read-only, nothing is sent)."""

import copy
import json
from pathlib import Path

import pytest
from pymavlink.dialects.v20 import ardupilotmega as m

from safeflight.safety import command_guard as cg
from safeflight.mission import mission_plan as mp

FIXTURES = Path(__file__).parent / "fixtures" / "missions"


def item(command, lat=0.0, lon=0.0, alt=0.0, frame=3, p1=0, **extra):
    return {
        "type": "SimpleItem",
        "command": command,
        "frame": frame,
        "autoContinue": True,
        "params": [p1, 0, 0, None, lat, lon, alt],
        **extra,
    }


def copter_plan(**mission):
    doc = {
        "fileType": "Plan",
        "version": 1,
        "groundStation": "QGroundControl",
        "geoFence": {"circles": [], "polygons": [], "version": 2},
        "rallyPoints": {"points": [], "version": 2},
        "mission": {
            "version": 2,
            "firmwareType": 3,
            "vehicleType": 2,
            "plannedHomePosition": [41.275, 1.987, 0.0],
            "items": [
                item(22, 41.275, 1.987, 5),
                item(16, 41.2752, 1.987, 5),
                item(16, 41.2752, 1.9873, 5),
                item(20, frame=2),
            ],
        },
    }
    doc["mission"].update(mission)
    return doc


def parse(doc):
    return mp.parse_plan_bytes(json.dumps(doc).encode(), "test.plan")


def messages(plan, severity):
    return " | ".join(str(i) for i in plan.issues if i.severity == severity)


# -- valid missions ----------------------------------------------------------------
def test_agent_exported_arducopter_plan_is_accepted():
    plan = mp.load_plan(FIXTURES / "arducopter_agent_export.plan")
    assert plan.errors == [], messages(plan, mp.ERROR)
    assert plan.vehicle == mp.ARDUCOPTER
    assert plan.status == mp.PENDING
    assert [i.name for i in plan.items] == ["TAKEOFF", "WAYPOINT", "WAYPOINT", "WAYPOINT", "RTL"]
    assert plan.returns_home
    assert plan.path()[0] == (41.275, 1.987)  # starts at home
    assert plan.return_leg()[-1] == (41.275, 1.987)  # RTL draws the way back
    assert plan.length_m() > 0
    assert len(plan.sha256) == 64  # identifies the file for SITL results


def test_ardurover_plan_is_recognised():
    plan = mp.load_plan(FIXTURES / "ardurover_waypoints.plan")
    assert plan.errors == [], messages(plan, mp.ERROR)
    assert plan.vehicle == mp.ARDUROVER
    assert plan.status == mp.PENDING
    assert len(plan.waypoints) == 3
    assert "ArduRover" in plan.summary()


def test_utf8_bom_is_accepted():
    data = b"\xef\xbb\xbf" + json.dumps(copter_plan()).encode()
    assert mp.parse_plan_bytes(data).errors == []


# -- format ------------------------------------------------------------------------
@pytest.mark.parametrize("data", [b"not json", b"[]", json.dumps({"fileType": "Mission"}).encode()])
def test_non_plan_files_are_rejected_without_exception(data):
    plan = mp.parse_plan_bytes(data)
    assert plan.status == mp.REJECTED
    assert plan.items == []


def test_unsupported_versions_are_rejected():
    doc = copter_plan(version=1)
    doc["version"] = 2
    errors = messages(parse(doc), mp.ERROR)
    assert "Versión de archivo" in errors and "Versión de misión" in errors


def test_complex_items_are_rejected():
    doc = copter_plan()
    doc["mission"]["items"].insert(1, {"type": "ComplexItem", "complexItemType": "survey"})
    plan = parse(doc)
    assert plan.status == mp.REJECTED
    assert any(i.item == 2 for i in plan.errors)


def test_missing_home_is_rejected():
    assert parse(copter_plan(plannedHomePosition=[0, 0, 0])).status == mp.REJECTED
    assert parse(copter_plan(plannedHomePosition=None)).status == mp.REJECTED


# -- vehicle and firmware -----------------------------------------------------------
def test_px4_flagged_plan_is_rejected():
    # Several planner outputs carry firmwareType 12 although the TFG flies ArduPilot.
    plan = parse(copter_plan(firmwareType=12))
    assert plan.status == mp.REJECTED
    assert "PX4" in messages(plan, mp.ERROR)


@pytest.mark.parametrize("vehicle_type", [1, 20, 0])  # fixed wing, VTOL, generic
def test_unsupported_vehicle_types_are_rejected(vehicle_type):
    plan = parse(copter_plan(vehicleType=vehicle_type))
    assert plan.vehicle is None and plan.status == mp.REJECTED


def test_rover_rejects_takeoff_and_land():
    doc = copter_plan(vehicleType=10)
    doc["mission"]["items"].append(item(21, frame=3))
    plan = parse(doc)
    errors = messages(plan, mp.ERROR)
    assert "TAKEOFF no admitido para ArduRover" in errors
    assert "LAND no admitido para ArduRover" in errors


def test_unknown_command_is_rejected():
    doc = copter_plan()
    doc["mission"]["items"].insert(2, item(31000, frame=2))
    assert "MAV_CMD 31000" in messages(parse(doc), mp.ERROR)


# -- items ---------------------------------------------------------------------------
def test_waypoint_without_position_is_rejected():
    doc = copter_plan()
    doc["mission"]["items"][1] = item(16, 0, 0, 5)
    plan = parse(doc)
    assert any(i.item == 2 and "sin coordenadas" in i.message for i in plan.errors)


def test_copter_waypoint_below_minimum_altitude_is_rejected():
    doc = copter_plan()
    doc["mission"]["items"][2] = item(16, 41.2752, 1.9873, 0.5)
    assert any(i.item == 3 for i in parse(doc).errors)


def test_amsl_altitude_is_made_relative_to_home():
    doc = copter_plan(plannedHomePosition=[41.275, 1.987, 250.0])
    doc["mission"]["items"][1] = item(16, 41.2752, 1.987, 260.0, frame=0)
    plan = parse(doc)
    assert plan.items[1].relative_alt == pytest.approx(10.0)
    assert plan.errors == []


def test_high_altitude_and_far_waypoints_warn_without_rejecting():
    doc = copter_plan()
    doc["mission"]["items"][2] = item(16, 41.30, 1.987, 150)
    plan = parse(doc)
    assert plan.status == mp.PENDING
    warnings = messages(plan, mp.WARNING)
    assert "supera 120 m" in warnings and "del home" in warnings


def test_copter_without_takeoff_or_final_rtl_warns():
    doc = copter_plan()
    doc["mission"]["items"] = [item(16, 41.2752, 1.987, 5)]
    warnings = messages(parse(doc), mp.WARNING)
    assert "no empieza con TAKEOFF" in warnings and "no termina con RTL ni LAND" in warnings


def test_terrain_frame_warns_and_unknown_frame_rejects():
    doc = copter_plan()
    doc["mission"]["items"][1] = item(16, 41.2752, 1.987, 5, frame=10)
    doc["mission"]["items"][2] = item(16, 41.2752, 1.9873, 5, frame=1)
    plan = parse(doc)
    assert any(i.item == 2 for i in plan.warnings)
    assert any(i.item == 3 for i in plan.errors)


def test_do_jump_target_must_exist():
    doc = copter_plan()
    doc["mission"]["items"].insert(3, item(177, frame=2, p1=2))
    assert parse(doc).errors == []
    doc["mission"]["items"][3] = item(177, frame=2, p1=42)
    assert "DO_JUMP" in messages(parse(doc), mp.ERROR)


def test_geofence_is_reported_but_not_validated():
    doc = copter_plan()
    doc["geoFence"]["polygons"] = [{"inclusion": True, "polygon": [[41, 2], [41.1, 2], [41, 2.1]]}]
    plan = parse(doc)
    assert plan.geofence_count == 1 and "geovalla" in messages(plan, mp.WARNING)


def test_parsing_does_not_modify_input():
    doc = copter_plan()
    before = copy.deepcopy(doc)
    parse(doc)
    assert doc == before


# -- map view --------------------------------------------------------------------------
def test_fit_view_frames_the_mission():
    plan = mp.load_plan(FIXTURES / "arducopter_agent_export.plan")
    view = mp.fit_view(plan)
    lats = [p[0] for p in plan.path()]
    assert min(lats) <= view.lat <= max(lats)
    assert 14 <= view.zoom <= 19 and view.source == "mission"
    assert mp.fit_view(mp.parse_plan_bytes(b"{}")) is None


# -- no transfer path ------------------------------------------------------------------
class _Sink:
    def write(self, data):
        pass


def test_mission_upload_stays_blocked_even_in_a_control_session():
    """Import is display-only: CommandGuard has no permit kind for mission transfer."""
    enc = m.MAVLink(_Sink(), srcSystem=255, srcComponent=190)
    guard = cg.CommandGuard(clock=lambda: 1000.0, log=lambda _: None)
    snap = cg.Snapshot(
        connected=True,
        system_id=1,
        component_id=1,
        vehicle_type="2",
        heartbeat_age_s=0.2,
        armed=False,
        mode="GUIDED",
        gps_fix=3,
        satellites=12,
    )
    guard.set_snapshot_source(lambda: snap)
    assert guard.authorize([True] * 5, "1")
    assert guard.state == cg.AUTHORIZED
    upload = [
        enc.mission_count_encode(1, 1, 5),
        enc.mission_item_int_encode(1, 1, 0, 3, 16, 0, 1, 0, 0, 0, 0, 412750000, 19870000, 5),
        enc.mission_clear_all_encode(1, 1),
        enc.mission_set_current_encode(1, 1, 1),
        enc.command_long_encode(1, 1, m.MAV_CMD_MISSION_START, 0, 0, 0, 0, 0, 0, 0, 0),
    ]
    for msg in upload:
        assert guard.filter_bytes(msg.pack(enc)) == b""
    assert guard.sent_control == []


def test_mission_module_has_no_link_dependencies():
    source = Path(mp.__file__).read_text(encoding="utf-8")
    for forbidden in ("dronekit", "pymavlink", "DroneManager", "DroneConnection", "CommandGuard"):
        assert f"import {forbidden}" not in source and f"from {forbidden}" not in source
        assert f"models.{forbidden}" not in source
