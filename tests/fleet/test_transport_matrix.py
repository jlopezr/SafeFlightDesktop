"""Receiver-side MAVLink frame captures; no raw-IP/PCAP claims."""

import asyncio
import json
import time
from pathlib import Path
from types import SimpleNamespace
import pytest
from safeflight.safety import command_guard as cg
from safeflight.ui.fleet_app import FleetApp
from test_fleet import pair, authorize, wait


@pytest.mark.parametrize("key", ["drone_01", "drone_02"])
def test_bidirectional_command_recipient_counts_and_captures(pair, key):
    fleet, peers = pair
    for k in fleet.vehicles:
        authorize(fleet, k)
    session = fleet.vehicles[key]
    own = int(key[-1])
    other = 3 - own
    factory = session.manager.link.vehicle.message_factory
    attempted = []
    for target, component, allowed in [
        (other, 1, False),
        (0, 1, False),
        (own, 0, False),
        (own, 1, True),
    ]:
        session.manager.guard._last_request.clear()
        assert session.manager.guard.request(cg.ARM)
        msg = factory.command_long_encode(target, component, 400, 0, 1, 0, 0, 0, 0, 0, 0)
        session.manager.link.vehicle.send_mavlink(msg)
        assert wait(lambda: bool(msg.get_msgbuf()), 3), (
            "Command was not serialized within its permit lifetime"
        )
        attempted.append(
            dict(
                target=target,
                component=component,
                expected_allowed=allowed,
                frame_hex=bytes(msg.get_msgbuf()).hex(),
            )
        )
    assert wait(lambda: any(cg.classify(m) == "control" for m in peers[own - 1].wire), 5)
    counts = {
        str(i): sum(cg.classify(m) == "control" for m in peer.wire)
        for i, peer in enumerate(peers, 1)
    }
    assert counts[str(own)] == 1 and counts[str(other)] == 0
    capture = dict(
        kind="Actual MAVLink frames received by synthetic loopback UDP peers",
        vehicle_id=key,
        attempted=attempted,
        control_counts=counts,
        received={
            str(i): [bytes(m.get_msgbuf()).hex() for m in p.wire if cg.classify(m) == "control"]
            for i, p in enumerate(peers, 1)
        },
    )
    out = Path("build/test-evidence")
    out.mkdir(parents=True, exist_ok=True)
    (out / (key + "-recipient-capture.json")).write_text(json.dumps(capture, indent=2) + "\n")


def test_gcs_with_autopilot_sysid_component_cannot_refresh_vehicle_state(pair):
    fleet, peers = pair
    a, b = fleet.vehicles.values()
    authorize(fleet, "drone_01")
    authorize(fleet, "drone_02")
    original = peers[0]._send_cycle

    def spoof(*args):
        peers[0].mav.heartbeat_send(6, 8, 129, 6, 4, 3)

    peers[0]._send_cycle = spoof
    assert wait(lambda: bool(a.fault))
    assert a.manager.guard.state == "MONITOR"
    assert a.manager.snapshot().mode == "GUIDED" and not a.manager.snapshot().armed
    assert b.manager.guard.state == "AUTHORIZED"
    peers[0]._send_cycle = original


@pytest.mark.parametrize("kind", ["TAKEOFF", "RTL"])
def test_selector_change_after_dispatch_cannot_retarget_or_change_altitude(pair, kind):
    fleet, _ = pair
    a, b = fleet.vehicles.values()
    calls = []
    commands = []
    app = object.__new__(FleetApp)
    app.fleet = fleet
    app.pending = {}
    app.closed = False
    app.altitude = SimpleNamespace(value="3")
    app.page = SimpleNamespace(run_task=lambda fn, *args: calls.append((fn, args)))
    app.show = lambda text: None
    a.manager.arm_and_takeoff_safe = lambda altitude, **kwargs: (
        commands.append(("drone_01", altitude)) or True
    )
    a.manager.return_to_launch = lambda: commands.append(("drone_01", "RTL")) or True
    app.dispatch(kind)
    fleet.select("drone_02")
    app.altitude.value = "9"
    fn, args = calls[0]
    asyncio.run(fn(*args))
    assert commands == [("drone_01", 3.0 if kind == "TAKEOFF" else "RTL")]
    assert b.manager.link.is_connected


def test_one_telemetry_loss_stops_its_path_and_other_keeps_sending_positions(pair):
    fleet, peers = pair
    for key, s in fleet.vehicles.items():
        authorize(fleet, key)
        peers[int(key[-1]) - 1].armed = True
    assert wait(lambda: all(s.manager.snapshot().armed for s in fleet.vehicles.values()))
    for key, s in fleet.vehicles.items():
        loc = s.manager.link.vehicle.location.global_relative_frame
        fleet.set_trajectory(key, [(loc.lat + 0.001, loc.lon, 3)])
        assert s.manager.set_mode_trajectory(s.trajectory)
    peers[0].pause()
    assert wait(lambda: fleet.vehicles["drone_01"].manager.guard.state == "MONITOR", 5)
    second = fleet.vehicles["drone_02"]
    assert (
        second.manager.guard.state == "AUTHORIZED"
        and second.manager.trajectory_controller.is_active
    )
    count = sum(m.get_type() == "SET_POSITION_TARGET_GLOBAL_INT" for m in peers[1].wire)
    assert wait(
        lambda: sum(m.get_type() == "SET_POSITION_TARGET_GLOBAL_INT" for m in peers[1].wire) > count
    )


def test_duplicate_arm_and_takeoff_are_not_queued_by_native_dispatch(pair):
    fleet, _ = pair
    app = object.__new__(FleetApp)
    calls = []
    messages = []
    app.fleet = fleet
    app.pending = {}
    app.closed = False
    app.altitude = SimpleNamespace(value="3")
    app.page = SimpleNamespace(run_task=lambda fn, *args: calls.append((fn, args)))
    app.show = messages.append
    app.dispatch("ARM")
    app.dispatch("ARM")
    app.dispatch("TAKEOFF")
    assert len(calls) == 1 and len(messages) == 2
    # Recovery is still available while a normal sequence is pending.
    app.altitude.value = "invalid"
    app.dispatch("LAND")
    assert len(calls) == 2 and calls[-1][1][0] == "LAND"


def test_airborne_takeoff_request_sends_no_second_takeoff(pair):
    fleet, peers = pair
    s = fleet.vehicles["drone_01"]
    authorize(fleet, "drone_01")
    peers[0].armed = True
    assert wait(lambda: s.manager.snapshot().armed)
    s.manager._landed_state = 2  # received EXTENDED_SYS_STATE / IN_AIR
    assert not s.manager.arm_and_takeoff_safe(3)
    time.sleep(0.2)
    assert not any(m.get_type() == "COMMAND_LONG" and m.command == 22 for m in peers[0].wire)


def test_wrong_tcp_port_has_bounded_failure_and_does_not_revoke_other(pair):
    from dataclasses import replace
    from safeflight.link.isolated_connection import Endpoint
    from test_fleet import port

    fleet, peers = pair
    authorize(fleet, "drone_02")
    a, b = fleet.vehicles.values()
    token = b.connection_id
    fleet.disconnect("drone_01")
    fleet.configure(replace(a.config, endpoint=Endpoint("tcp", "127.0.0.1", port())))
    start = time.monotonic()
    assert not fleet.connect("drone_01")
    assert time.monotonic() - start < 15
    assert a.manager.guard.state == "MONITOR"
    assert b.connection_id == token and b.manager.guard.state == "AUTHORIZED"


@pytest.mark.parametrize("source,blocked", [(1, False), (2, True)])
def test_unsupported_message_wire_header_cannot_invent_or_hide_a_sender(pair, source, blocked):
    from pymavlink.dialects.v20 import ardupilotmega as mav
    from safeflight.link.isolated_connection import packet_source

    fleet, peers = pair
    a, b = fleet.vehicles.values()
    authorize(fleet, "drone_01")
    authorize(fleet, "drone_02")
    # A message ID absent from the installed dialect (pymavlink 2.4.50 added 345,
    # so it is looked up): its decoded object reports 0/0. This frame is
    # deliberately not trusted as decoded or CRC-verified telemetry.
    msgid = next(i for i in range(300, 0x10000) if i not in mav.mavlink_map)
    raw = bytes(
        [0xFD, 1, 0, 0, 1, source, 1, msgid & 0xFF, (msgid >> 8) & 0xFF, msgid >> 16, 0, 0, 0]
    )
    unknown = mav.MAVLink_unknown(msgid, raw)
    assert unknown.get_srcSystem() == 0 and packet_source(unknown) == (source, 1)
    peers[0].sock.sendto(raw, peers[0].target)
    time.sleep(0.3)
    assert bool(a.fault) == blocked
    assert a.manager.guard.state == ("MONITOR" if blocked else "AUTHORIZED")
    assert b.manager.guard.state == "AUTHORIZED"
