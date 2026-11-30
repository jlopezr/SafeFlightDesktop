import math
import time
import pytest
from pymavlink.dialects.v20 import ardupilotmega as mav
from safeflight.link import flight_conditions as fc
from safeflight.safety import command_guard as cg
from test_fleet import pair, authorize, wait


def parameters(**changes):
    p = dict(
        RTL_ALT_M=15.0,
        RTL_CLIMB_MIN_M=2.0,
        RTL_ALT_TYPE=0.0,
        RTL_CONE_SLOPE=3.0,
        RALLY_TOTAL=0.0,
        FENCE_ENABLE=0.0,
    )
    p.update(changes)
    return p


def test_rtl15_is_expected_from4_and_ceiling10_blocks_new_flight():
    r = fc.forecast(parameters(), 4, 4, 8, 10)
    assert r.known and r.relative_target_m == 15 and r.climb_m == 11
    assert not r.compatible and r.conservative_upper_m == 15
    assert fc.forecast(parameters(), 4, 4, 8, 20).compatible


def test_legacy_centimetres_and_modern_metres_agree():
    old = parameters()
    old.pop("RTL_ALT_M")
    old.pop("RTL_CLIMB_MIN_M")
    old.update(RTL_ALT=1500, RTL_CLIMB_MIN=200)
    assert fc.forecast(old, 4, 4, 8).to_dict() == fc.forecast(parameters(), 4, 4, 8).to_dict()
    assert fc.converted({"WPNAV_SPEED": 500}, "WP_SPD", "WPNAV_SPEED") == 5
    assert fc.converted({"WP_SPD": 5}, "WP_SPD", "WPNAV_SPEED") == 5


@pytest.mark.parametrize(
    "change",
    [
        {"RTL_ALT_M": None},
        {"RTL_ALT_M": float("nan")},
        {"RTL_ALT_TYPE": 1},
        {"RALLY_TOTAL": 1},
        {"RTL_CONE_SLOPE": None},
        {"RTL_CLIMB_MIN_M": -1},
        {"RTL_ALT": 1000},
    ],
)
def test_unknown_terrain_rally_or_contradictory_params_never_approve(change):
    r = fc.forecast(parameters(**change), 4, 4, 8, 20)
    assert not r.known and not r.compatible and r.reason


def test_current_height_climb_and_fence_do_not_invent_a_lower_guarantee():
    r = fc.forecast(
        parameters(FENCE_ENABLE=1, FENCE_TYPE=1, FENCE_ALT_MAX=10, FENCE_MARGIN=2), 20, 25, 1, 10
    )
    assert r.relative_target_m >= 20 and r.conservative_upper_m == 27 and not r.compatible
    assert "activa" in r.fence
    r = fc.forecast(parameters(), 4, 4, 1, 20)
    assert r.relative_target_m == 6  # cone cannot override minimum climb
    assert r.conservative_upper_m == 15


def test_speed_554_horizontal_vs_vertical_and_sustained_overshoot():
    clock = [0.0]
    monitor = fc.SpeedMonitor(lambda: clock[0])
    assert monitor.observe((0, 0, -5.54), 1, True)["horizontal_mps"] == 0
    assert not monitor.observe((0, 0, -5.54), 1, True)["excess"]
    assert monitor.observe((5.54, 0, 0), 1, True)["excess"]
    clock[0] = 2.1
    assert monitor.observe((5.54, 0, 0), 1, True)["sustained"]
    assert not monitor.observe((5.54, 0, 0), 1, False)["excess"]  # RTL is a different policy
    assert monitor.observe((float("nan"), 0, 0), 1, True)["horizontal_mps"] is None
    assert monitor.observe((1, 0, 0), 1, True, fresh=False)["horizontal_mps"] is None


def test_speed_is_a_bound_command_with_ack_not_a_parameter_write(pair):
    fleet, peers = pair
    s = fleet.vehicles["drone_01"]
    authorize(fleet, "drone_01")
    peers[0].armed = True
    assert wait(lambda: s.manager.snapshot().armed)
    assert s.manager.apply_navigation_speed(1)
    assert s.manager.speed_request_state == "ACK_ACCEPTED"
    commands = [m for m in peers[0].wire if m.get_type() == "COMMAND_LONG" and m.command == 178]
    assert (
        len(commands) == 1 and commands[0].target_system == 1 and commands[0].target_component == 1
    )
    assert commands[0].param1 == 1 and commands[0].param2 == 1 and commands[0].param3 == -1
    assert not any(cg.classify(m) == "control" for m in peers[1].wire)
    assert not any(m.get_type() == "PARAM_SET" for peer in peers for m in peer.wire)


def test_validated_ceiling_incompatible_authorization_denied_recovery_preserved(pair):
    from dataclasses import replace

    fleet, peers = pair
    s = fleet.vehicles["drone_01"]
    s.config = replace(s.config, validated_ceiling_m=10)
    assert wait(lambda: s.manager.return_forecast(3, 10).known)
    result = fleet.authorize("drone_01", s.connection_id, [True] * 5, "1")
    assert not result and "techo" in result.reason
    peers[0].armed = True
    assert wait(lambda: s.manager.snapshot().armed)
    assert fleet.authorize("drone_01", s.connection_id, [True] * 5, "1", recovery_only=True)
    assert s.manager.guard.request(cg.RTL)
    assert not s.manager.guard.request(cg.ARM)


def test_flight_condition_does_not_filter_autopilot_telemetry(pair):
    fleet, peers = pair
    s = fleet.vehicles["drone_01"]
    peers[0].custom_mode = 6  # autonomous RTL observed, no application request
    assert wait(lambda: s.manager.snapshot().mode == "RTL")
    assert s.manager.guard.state == "MONITOR"


def test_position_controller_transition_precedes_speed_ack_and_route(pair):
    fleet, peers = pair
    s = fleet.vehicles["drone_01"]
    m = s.manager
    authorize(fleet, "drone_01")
    peers[0].armed = True
    assert wait(lambda: m.snapshot().armed and m.gps_position_age_s() is not None)
    loc = m.link.vehicle.location.global_relative_frame
    fleet.set_trajectory("drone_01", [(loc.lat + 0.001, loc.lon, 3)])
    assert m.set_mode_trajectory(s.trajectory)
    assert wait(
        lambda: sum(x.get_type() == "SET_POSITION_TARGET_GLOBAL_INT" for x in peers[0].wire) >= 2
    )
    frames = [x for x in peers[0].wire if cg.classify(x) == "control"]
    hold, speed, route = frames[:3]
    assert hold.get_type() == "SET_POSITION_TARGET_GLOBAL_INT"
    assert abs(hold.lat_int / 1e7 - loc.lat) < 1e-7 and abs(hold.lon_int / 1e7 - loc.lon) < 1e-7
    assert speed.get_type() == "COMMAND_LONG" and speed.command == 178 and speed.param2 == 1
    assert route.get_type() == "SET_POSITION_TARGET_GLOBAL_INT" and route.lat_int != hold.lat_int
    # Reproduce the autopilot's reset on entering Pos: an earlier speed command
    # would be lost even if acknowledged. No destination is sent before speed ACK.
    position_mode = False
    effective_speed = 10
    for message in frames:
        if message.get_type() == "SET_POSITION_TARGET_GLOBAL_INT" and not position_mode:
            position_mode = True
            effective_speed = 10
        if message.get_type() == "COMMAND_LONG" and message.command == 178:
            effective_speed = message.param2
    assert effective_speed == 1
    assert not any(cg.classify(x) == "control" for x in peers[1].wire)
