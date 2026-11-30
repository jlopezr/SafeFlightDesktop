import socket
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from safeflight.safety import command_guard as cg
from safeflight.fleet.fleet import Fleet, VehicleConfig
from safeflight.link.isolated_connection import Endpoint, FixedPeerUDP
from safeflight.fleet.fleet_video import FleetVideo
from scripts.mavlink.fleet_synthetic import SyntheticPeer
from pymavlink.dialects.v20 import ardupilotmega as mav


def wait(fn, timeout=8):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if fn():
            return True
        time.sleep(0.05)
    return False


_allocated_ports = set()


def port():
    # Do not hand out the same ephemeral number twice within this test process.
    # Closing a probe alone permits immediate reuse before its peer is started.
    while True:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.bind(("127.0.0.1", 0))
            value = sock.getsockname()[1]
        if value not in _allocated_ports:
            _allocated_ports.add(value)
            return value


@pytest.fixture
def pair(tmp_path):
    configs, peers = [], []
    for i in (1, 2):
        remote, local = port(), port()
        configs.append(
            VehicleConfig(
                f"drone_0{i}",
                f"Dron {i}",
                i,
                Endpoint("udp", "127.0.0.1", remote, local),
                f"sim:{i}",
            )
        )
        peers.append(SyntheticPeer(i, remote, local).start())
    fleet = Fleet(configs, log_dir=tmp_path)
    fleet.start()
    try:
        with ThreadPoolExecutor(2) as pool:
            assert all(pool.map(fleet.connect, fleet.vehicles))
        assert wait(lambda: all(s.manager.identity for s in fleet.vehicles.values()))
        yield fleet, peers
    finally:
        fleet.close()
        for peer in peers:
            peer.stop()


def authorize(fleet, key):
    session = fleet.vehicles[key]
    assert wait(lambda: session.manager.provenance()[0].verified)
    assert fleet.authorize(key, session.connection_id, [True] * 5, str(session.config.system_id))


def test_two_telemetry_and_selection_and_individual_disconnect(pair):
    fleet, peers = pair
    a, b = fleet.vehicles.values()
    assert a.manager.snapshot().system_id == 1
    assert b.manager.snapshot().system_id == 2
    assert (
        a.manager.link.vehicle.location.global_relative_frame.lat
        != b.manager.link.vehicle.location.global_relative_frame.lat
    )
    authorize(fleet, "drone_01")
    authorize(fleet, "drone_02")
    fleet.select("drone_02")
    assert a.manager.guard.state == b.manager.guard.state == cg.AUTHORIZED
    fleet.disconnect("drone_01")
    assert b.manager.guard.state == cg.AUTHORIZED
    assert b.manager.snapshot().heartbeat_age_s < 1
    assert a.manager.guard.state == cg.MONITOR


def test_wire_isolation_wrong_target_broadcast_and_delayed_permit(pair):
    fleet, peers = pair
    a, b = fleet.vehicles.values()
    authorize(fleet, "drone_01")
    factory = a.manager.link.vehicle.message_factory

    def arm(target, component=1):
        return factory.command_long_encode(
            target, component, mav.MAV_CMD_COMPONENT_ARM_DISARM, 0, 1, 0, 0, 0, 0, 0, 0
        )

    for target, component in ((2, 1), (0, 1), (1, 0)):
        a.manager.guard._last_request.clear()
        assert a.manager.guard.request(cg.ARM)
        a.manager.link.vehicle.send_mavlink(arm(target, component))
        time.sleep(0.15)
    assert a.manager.guard.request(cg.ARM) is not None
    a.manager.guard._last_request.clear()
    assert a.manager.guard.request(cg.ARM)
    a.manager.link.vehicle.send_mavlink(arm(1))
    assert wait(
        lambda: any(m.get_type() == "COMMAND_LONG" and m.command == 400 for m in peers[0].wire)
    )
    assert not any(cg.classify(m) == "control" for m in peers[1].wire)
    assert all(
        m.target_system == 1 and m.target_component == 1
        for m in peers[0].wire
        if cg.classify(m) == "control"
    )
    a.manager.guard._last_request.clear()
    assert a.manager.guard.request(cg.ARM)
    a.manager.guard.revoke()
    a.manager.link.vehicle.send_mavlink(arm(1))
    time.sleep(0.15)
    assert sum(cg.classify(m) == "control" for m in peers[0].wire) == 1


def test_loss_revokes_one_path_and_reconnect_requires_new_authorization(pair):
    fleet, peers = pair
    a, b = fleet.vehicles.values()
    authorize(fleet, "drone_01")
    authorize(fleet, "drone_02")
    old = a.connection_id
    peers[0].pause()
    assert wait(lambda: a.manager.guard.state == cg.MONITOR, 5)
    assert b.manager.guard.state == cg.AUTHORIZED
    peers[0].pause(False)
    assert fleet.connect("drone_01")
    assert a.connection_id != old
    assert not fleet.authorize("drone_01", old, [True] * 5, "1")
    assert b.manager.guard.state == cg.AUTHORIZED
    fleet.detach_ui()
    assert all(s.manager.guard.state == cg.MONITOR for s in fleet.vehicles.values())
    authorize(fleet, "drone_02")


def test_foreign_identity_poisons_link_without_mixing(pair):
    fleet, peers = pair
    a, b = fleet.vehicles.values()
    authorize(fleet, "drone_01")
    authorize(fleet, "drone_02")
    peers[0].mav.srcSystem = 2
    assert wait(lambda: bool(a.fault))
    assert a.manager.guard.state == cg.MONITOR
    assert a.manager.identity[0] == 1
    assert b.manager.guard.state == cg.AUTHORIZED
    assert not fleet.authorize("drone_01", a.connection_id, [True] * 5, "1")


def test_duplicate_id_sysid_and_endpoint(tmp_path):
    a = VehicleConfig("drone_01", "Dron 1", 1)
    fleet = Fleet([a], log_dir=tmp_path)
    with pytest.raises(ValueError, match="SYSID duplicado"):
        fleet.add(VehicleConfig("drone_02", "Dron 2", 1, Endpoint(port=15761)))
    assert fleet.vehicles["drone_01"].fault
    with pytest.raises(ValueError, match="exclusivos"):
        fleet.add(VehicleConfig("drone_03", "Dron 3", 3))
    with pytest.raises(ValueError, match="hardware bloqueado"):
        Fleet([VehicleConfig("cube", "Cube", 4, Endpoint(host="192.168.1.10"))])


def test_udp_second_sender_never_receives_commands():
    remote, local = port(), port()
    endpoint = Endpoint("udp", "127.0.0.1", remote, local)
    with (
        socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as peer,
        socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as foreign,
    ):
        peer.bind(("127.0.0.1", remote))
        foreign.bind(("127.0.0.1", 0))
        foreign.settimeout(0.1)
        conn = FixedPeerUDP(endpoint)
        try:
            foreign.sendto(b"foreign", ("127.0.0.1", local))
            assert conn.recv() == b""
            conn.write(b"only peer")
            assert peer.recv(100) == b"only peer"
            with pytest.raises(socket.timeout):
                foreign.recv(100)
        finally:
            conn.close()


def test_two_videos_and_paths_persist_independently(tmp_path):
    fleet = Fleet(
        [
            VehicleConfig("drone_01", "Dron 1", 1),
            VehicleConfig("drone_02", "Dron 2", 2, Endpoint(port=15761)),
        ],
        log_dir=tmp_path,
    )
    fleet.set_trajectory("drone_01", [(41, 2, 3), (41.0001, 2, 3)])
    fleet.set_trajectory("drone_02", [(42, 3, 4)])
    path = tmp_path / "fleet.json"
    fleet.save(path)
    loaded = Fleet.load(path, log_dir=tmp_path)
    assert len(loaded.vehicles["drone_01"].trajectory.points) == 2
    assert loaded.vehicles["drone_02"].trajectory.points[0].x == 42
    videos = [FleetVideo("drone_01", "sim:one").start(), FleetVideo("drone_02", "sim:two").start()]
    try:
        assert wait(lambda: all(v.frame_count > 1 for v in videos))
        assert videos[0].frame != videos[1].frame
        videos[0].close()
        count = videos[1].frame_count
        assert wait(lambda: videos[1].frame_count > count)
    finally:
        for video in videos:
            video.close()


def test_recovery_after_revoke_is_explicit_and_land_rtl_only(pair):
    fleet, peers = pair
    s = fleet.vehicles["drone_01"]
    authorize(fleet, "drone_01")
    peers[0].armed = True
    assert wait(lambda: s.manager.snapshot().armed)
    fleet.detach_ui()
    assert not fleet.authorize("drone_01", s.connection_id, [True] * 5, "1")
    assert not s.manager.guard.authorize([True] * 5, "1")
    assert fleet.authorize("drone_01", s.connection_id, [True] * 5, "1", recovery_only=True)
    assert not s.manager.guard.request(cg.VELOCITY)
    assert not s.manager.guard.request(cg.TAKEOFF, altitude=3)
    assert s.manager.guard.request(cg.LAND)


def test_ui_detach_keeps_sessions_and_trajectories_for_reopen(pair):
    fleet, _ = pair
    for key, s in fleet.vehicles.items():
        authorize(fleet, key)
        fleet.set_trajectory(key, [(41, 2, s.config.system_id + 2)])
    tokens = [s.connection_id for s in fleet.vehicles.values()]
    fleet.detach_ui()
    assert [s.connection_id for s in fleet.vehicles.values()] == tokens
    assert all(
        s.manager.link.is_connected and s.manager.guard.state == cg.MONITOR
        for s in fleet.vehicles.values()
    )
    assert [s.trajectory.points[0].z for s in fleet.vehicles.values()] == [3, 4]
    fleet.select("drone_02")
    authorize(fleet, "drone_02")
    assert fleet.vehicles["drone_01"].manager.guard.state == cg.MONITOR


def test_kernel_peer_change_revokes_before_a_command_can_leave(pair):
    fleet, peers = pair
    a, b = fleet.vehicles.values()
    authorize(fleet, "drone_01")
    authorize(fleet, "drone_02")
    a.manager.link.handler.master.port.connect(("127.0.0.1", port()))
    assert not a.manager.guard.request(cg.ARM)
    assert a.manager.guard.state == cg.MONITOR
    assert b.manager.guard.state == cg.AUTHORIZED
    assert not any(cg.classify(m) == "control" for peer in peers for m in peer.wire)


def test_config_edit_rejects_shared_destination_before_persisting(tmp_path):
    fleet = Fleet(
        [
            VehicleConfig("drone_01", "Dron 1", 1),
            VehicleConfig("drone_02", "Dron 2", 2, Endpoint(port=15761)),
        ],
        log_dir=tmp_path,
    )
    previous = fleet.vehicles["drone_02"].config
    with pytest.raises(ValueError, match="exclusivos"):
        fleet.configure(
            VehicleConfig("drone_02", "Dron 2", 2, Endpoint(port=15760, local_port=33333))
        )
    assert fleet.vehicles["drone_02"].config == previous
    path = tmp_path / "fleet.json"
    fleet.save(path)
    assert Fleet.load(path, log_dir=tmp_path).vehicles["drone_02"].config == previous
