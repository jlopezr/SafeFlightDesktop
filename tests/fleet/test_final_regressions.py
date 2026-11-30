"""Final safety regressions, synthetic loopback only; no SITL or hardware starts."""

import asyncio
import socket
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pymavlink.dialects.v20 import ardupilotmega as mav
from dronekit.mavlink import mavudpin_multi
from safeflight.safety import command_guard as cg
from safeflight.safety import simulation_provenance as sp
from safeflight.ui.fleet_app import FleetApp
from test_fleet import pair, authorize, wait, port


@pytest.mark.parametrize("second_sysid", [1, 2])
def test_actual_dronekit_multi_sender_never_fans_out_flight_commands(second_sysid):
    encoder = mav.MAVLink(None, srcSystem=1, srcComponent=1)
    frame = lambda message: message.pack(encoder)
    heartbeat = frame(encoder.heartbeat_encode(2, 3, 1, 4, 3, 3))
    master = mavudpin_multi(f"127.0.0.1:{port()}")
    guard = cg.CommandGuard(log=lambda *_: None)
    guard.set_snapshot_source(lambda: cg.Snapshot(True, 1, 1, "2", 0.1, False, "GUIDED", 3, 12))
    evidence = sp.SimEvidence(
        board_version=0,
        vendor_id=0,
        product_id=0,
        uid=0,
        sim_speedup=1,
        source_hosts={"127.0.0.1"},
        autopilots={(1, 1)},
        prearm_ok=True,
        fs_gcs_enable=1,
    )
    guard.set_provenance_source(lambda: (sp.assess(evidence), evidence))
    guard.install(master)
    with (
        socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as first,
        socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as second,
    ):
        first.bind(("127.0.0.1", 0))
        second.bind(("127.0.0.1", 0))
        first.settimeout(0.15)
        second.settimeout(0.15)
        destination = master.port.getsockname()
        first.sendto(heartbeat, destination)
        assert wait(lambda: bool(master.recv()))
        assert guard.authorize_simulation([True] * 5, "1")
        assert guard.request(cg.ARM)
        master.write(frame(encoder.command_long_encode(1, 1, 400, 0, 1, 0, 0, 0, 0, 0, 0)))
        assert mav.MAVLink(None).parse_buffer(first.recv(65535))[0].command == 400
        assert guard.request(cg.LAND)  # a valid permit exists before the new peer
        foreign = mav.MAVLink(None, srcSystem=second_sysid, srcComponent=1)
        second.sendto(foreign.heartbeat_encode(2, 3, 1, 4, 3, 3).pack(foreign), destination)
        assert wait(lambda: bool(master.recv()))
        assert len(master.addresses) == 2
        master.write(frame(encoder.set_mode_encode(1, 1, 9)))
        assert guard.state == cg.MONITOR
        assert not guard.authorize_simulation([True] * 5, "1")
        assert not guard.authorize([True] * 5, "1")
        for peer in (first, second):
            with pytest.raises(socket.timeout):
                peer.recv(65535)
    master.close()


def test_arm_button_then_takeoff_does_not_request_duplicate_arm(pair):
    fleet, peers = pair
    session = fleet.vehicles["drone_01"]
    authorize(fleet, "drone_01")
    peers[0].armed = True  # represents the confirmed ARM button result
    assert wait(lambda: session.manager.snapshot().armed)
    assert session.manager.arm_and_takeoff_safe(3)
    assert wait(
        lambda: any(m.get_type() == "COMMAND_LONG" and m.command == 22 for m in peers[0].wire)
    )
    assert not any(m.get_type() == "COMMAND_LONG" and m.command == 400 for m in peers[0].wire)


def test_native_close_keeps_both_armed_links_and_never_implicitly_authorizes(pair):
    import flet as ft

    fleet, peers = pair
    for key in fleet.vehicles:
        authorize(fleet, key)
    for peer in peers:
        peer.armed = True
    assert wait(lambda: all(s.manager.snapshot().armed for s in fleet.vehicles.values()))
    tokens = [s.connection_id for s in fleet.vehicles.values()]
    app = object.__new__(FleetApp)
    messages = []
    app.fleet = fleet
    app.live = {}
    app.show = messages.append
    app.page = SimpleNamespace(window=SimpleNamespace(destroy=AsyncMock()))
    app.close = lambda: messages.append("closed")
    event = SimpleNamespace(type=ft.WindowEventType.CLOSE)
    asyncio.run(app.window_event(event))
    app.page.window.destroy.assert_not_called()
    assert [s.connection_id for s in fleet.vehicles.values()] == tokens
    assert all(
        s.manager.link.is_connected and s.manager.guard.state == cg.MONITOR
        for s in fleet.vehicles.values()
    )
    assert wait(
        lambda: all(s.manager.snapshot().heartbeat_age_s < 1 for s in fleet.vehicles.values())
    )
    for peer in peers:
        peer.armed = False
    assert wait(lambda: all(s.manager.snapshot().armed is False for s in fleet.vehicles.values()))
    asyncio.run(app.window_event(event))
    app.page.window.destroy.assert_awaited_once()
