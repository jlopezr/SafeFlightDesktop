"""SITL control session: offered only for a proven ArduPilot simulator; hardware requirements unchanged."""

import collections
import collections.abc
import socket
from types import SimpleNamespace

import pytest

if not hasattr(collections, "MutableMapping"):  # same shim as src/safeflight/__init__.py
    collections.MutableMapping = collections.abc.MutableMapping

from safeflight.safety import command_guard as cg
from safeflight.safety import simulation_provenance as sp

SITL_VERSION = dict(board_version=0, vendor_id=0, product_id=0, uid=0)
# Cube Orange-like identity (non-zero board id, CubePilot vendor, hardware serial)
CUBE_VERSION = dict(
    board_version=140 << 16, vendor_id=0x2DAE, product_id=0x1016, uid=0x3F0026001951333830373837
)


def sitl_evidence(**changes):
    ev = sp.SimEvidence(
        **SITL_VERSION,
        sim_speedup=1.0,
        source_hosts={"127.0.0.1"},
        autopilots={(1, 1)},
        prearm_ok=True,
        fs_gcs_enable=1.0,
    )
    for k, v in changes.items():
        setattr(ev, k, v)
    return ev


def snapshot(**changes):
    base = dict(
        connected=True,
        system_id=1,
        component_id=1,
        vehicle_type="2",
        heartbeat_age_s=0.2,
        armed=False,
        mode="STABILIZE",
        gps_fix=6,
        satellites=10,
    )
    base.update(changes)
    return cg.Snapshot(**base)


def guard_for(evidence, snap=None):
    g = cg.CommandGuard(clock=lambda: 1000.0, log=lambda *_: None)
    g.set_snapshot_source(lambda: snap or snapshot())
    g.set_provenance_source(lambda: (sp.assess(evidence), evidence))
    return g


ALL = [True] * 5


# ------------------------------------------------------------------ provenance
def test_sitl_evidence_is_verified():
    v = sp.assess(sitl_evidence())
    assert v.verified and v.system == (1, 1)


@pytest.mark.parametrize(
    "changes,status",
    [
        (dict(CUBE_VERSION), sp.NOT_SIMULATION),  # hardware identity
        ({"uid": 0x3F00260019}, sp.NOT_SIMULATION),  # a serial alone is hardware
        ({"source_hosts": {"172.16.15.85"}}, sp.NOT_SIMULATION),  # via the Raspberry Pi / network
        ({"source_hosts": {"127.0.0.1", "192.168.1.20"}}, sp.NOT_SIMULATION),  # mixed origins
        ({"autopilots": {(1, 1), (2, 1)}}, sp.NOT_SIMULATION),  # two autopilots on the link
        ({"sim_speedup": None}, sp.INCOMPLETE),  # no SIM_* parameter
        ({"board_version": None}, sp.INCOMPLETE),  # no AUTOPILOT_VERSION yet
        ({"source_hosts": set()}, sp.INCOMPLETE),  # unknown origin
        ({"autopilots": set()}, sp.INCOMPLETE),
    ],
)
def test_ambiguous_or_physical_provenance_is_never_simulation(changes, status):
    assert sp.assess(sitl_evidence(**changes)).status == status


def test_physical_signs_win_over_simulation_signs():
    # SIM_SPEEDUP present but a hardware identity: never treated as simulation
    v = sp.assess(sitl_evidence(**CUBE_VERSION))
    assert v.status == sp.NOT_SIMULATION and not v.verified


# ------------------------------------------------------------- SITL session
def test_sitl_session_authorised_and_marked():
    g = guard_for(sitl_evidence())
    d = g.authorize_simulation(ALL, "1")
    assert d and g.state == cg.AUTHORIZED and g.session.simulation
    assert g.status_text().startswith("SIMULACIÓN SITL")


@pytest.mark.parametrize(
    "evidence,snap,why",
    [
        (sitl_evidence(**CUBE_VERSION), None, "No es un simulador"),
        (sitl_evidence(source_hosts={"172.22.0.227"}), None, "No es un simulador"),
        (sitl_evidence(sim_speedup=None), None, "No es un simulador"),
        (sitl_evidence(prearm_ok=False), None, "pre-arm"),
        (sitl_evidence(fs_gcs_enable=0.0), None, "FS_GCS_ENABLE"),
        (sitl_evidence(), snapshot(armed=True), "desarmado"),
        (sitl_evidence(), snapshot(heartbeat_age_s=5.0), "Telemetría"),
        (sitl_evidence(autopilots={(2, 1)}), None, "no corresponde"),
    ],
)
def test_sitl_session_refused(evidence, snap, why):
    g = guard_for(evidence, snap)
    d = g.authorize_simulation(ALL, "1")
    assert not d and why in d.reason and g.state == cg.MONITOR


def test_sitl_session_needs_typed_sysid_and_all_confirmations():
    g = guard_for(sitl_evidence())
    assert not g.authorize_simulation(ALL, "2")
    assert not g.authorize_simulation([True, True, True, True, False], "1")
    assert g.state == cg.MONITOR


def test_profile_name_or_sysid_alone_never_grant_a_sitl_session():
    # SYSID 1 and a "SITL" profile name are not provenance: without the link evidence there is no SITL session
    g = cg.CommandGuard(clock=lambda: 1000.0, log=lambda *_: None)
    g.set_snapshot_source(lambda: snapshot())
    assert not g.authorize_simulation(ALL, "1")
    g.set_provenance_source(lambda: (sp.assess(sp.SimEvidence()), sp.SimEvidence()))
    assert not g.authorize_simulation(ALL, "1") and g.state == cg.MONITOR


def test_sitl_session_revoked_when_provenance_is_lost():
    ev = sitl_evidence()
    g = guard_for(ev)
    assert g.authorize_simulation(ALL, "1")
    ev.source_hosts.add("172.16.15.85")  # a non-local source appears on the link
    g.tick()
    assert g.state == cg.MONITOR and g.session is None
    assert not g.request(cg.ARM)


def test_sitl_session_revoked_when_a_second_autopilot_appears():
    ev = sitl_evidence()
    g = guard_for(ev)
    assert g.authorize_simulation(ALL, "1")
    ev.autopilots.add((2, 1))
    g.tick()
    assert g.state == cg.MONITOR


# ------------------------------------------------------- hardware unchanged
def test_hardware_session_requirements_unchanged_even_with_sitl_evidence():
    g = guard_for(sitl_evidence())
    assert not g.authorize(
        [True, True, True, True, False], "1"
    )  # still all five physical confirmations
    d = g.authorize(ALL, "1")
    assert d and not g.session.simulation  # a hardware session is never marked SITL


def test_hardware_session_is_not_revoked_by_the_provenance_check():
    ev = sitl_evidence(**CUBE_VERSION)  # real hardware evidence
    g = guard_for(ev)
    assert g.authorize(ALL, "1")
    g.tick()
    assert g.state == cg.AUTHORIZED and not g.session.simulation


# ------------------------------------------------- evidence from the link
def test_drone_manager_collects_provenance_from_messages():
    from safeflight.link.drone_manager import DroneManager

    dm = DroneManager()
    vehicle = SimpleNamespace(
        _master=SimpleNamespace(clients={("127.0.0.1", 50161)}, last_address=None)
    )
    hb = SimpleNamespace(
        autopilot=3,
        type=2,
        get_type=lambda: "HEARTBEAT",
        get_srcSystem=lambda: 1,
        get_srcComponent=lambda: 1,
    )
    gcs = SimpleNamespace(
        autopilot=8,
        type=6,
        get_type=lambda: "HEARTBEAT",
        get_srcSystem=lambda: 255,
        get_srcComponent=lambda: 190,
    )
    dm._on_any_message(vehicle, "HEARTBEAT", hb)
    dm._on_any_message(vehicle, "HEARTBEAT", gcs)  # MAVProxy's own heartbeat is not an autopilot
    dm._on_autopilot_version(vehicle, "AUTOPILOT_VERSION", SimpleNamespace(**SITL_VERSION))
    dm._on_param_value(
        vehicle, "PARAM_VALUE", SimpleNamespace(param_id="SIM_SPEEDUP", param_value=1.0)
    )
    dm._on_param_value(
        vehicle, "PARAM_VALUE", SimpleNamespace(param_id="FS_GCS_ENABLE", param_value=1.0)
    )
    dm._on_sys_status(
        vehicle,
        "SYS_STATUS",
        SimpleNamespace(onboard_control_sensors_health=sp.MAV_SYS_STATUS_PREARM_CHECK),
    )
    verdict, ev = dm.provenance()
    assert (
        verdict.verified and ev.autopilots == {(1, 1)} and ev.prearm_ok and ev.fs_gcs_enable == 1.0
    )
    dm._on_autopilot_version(vehicle, "AUTOPILOT_VERSION", SimpleNamespace(**CUBE_VERSION))
    assert dm.provenance()[0].status == sp.NOT_SIMULATION


def test_a_second_udp_client_on_the_port_ends_simulation_provenance():
    """udpin replies to every client: a Raspberry Pi also sending to the port must rule out SITL."""
    from safeflight.link.drone_manager import DroneManager

    dm = DroneManager()
    clients = {("127.0.0.1", 50161)}
    vehicle = SimpleNamespace(
        _master=SimpleNamespace(addresses=clients, last_address=None)
    )  # DroneKit udpin
    hb = SimpleNamespace(
        autopilot=3,
        type=2,
        get_type=lambda: "HEARTBEAT",
        get_srcSystem=lambda: 1,
        get_srcComponent=lambda: 1,
    )
    dm._on_any_message(vehicle, "HEARTBEAT", hb)
    dm._on_autopilot_version(vehicle, "AUTOPILOT_VERSION", SimpleNamespace(**SITL_VERSION))
    dm._on_param_value(
        vehicle, "PARAM_VALUE", SimpleNamespace(param_id="SIM_SPEEDUP", param_value=1.0)
    )
    assert dm.provenance()[0].verified
    clients.add(("172.16.15.85", 14560))
    dm._on_any_message(vehicle, "HEARTBEAT", hb)
    assert dm.provenance()[0].status == sp.NOT_SIMULATION


class _PeerSocket(socket.socket):
    """A TCP socket that reports a chosen peer (a real remote peer cannot be made in a test)."""

    def __init__(self, peer):
        super().__init__(socket.AF_INET, socket.SOCK_STREAM)
        self.peer = peer

    def getpeername(self):
        if self.peer is None:
            raise OSError("not connected")
        return self.peer


@pytest.mark.parametrize(
    ("peer", "expected"),
    [
        (("127.0.0.1", 5762), sp.VERIFIED),  # tcp:127.0.0.1:5762, docker/sitl
        (("172.16.15.85", 5760), sp.NOT_SIMULATION),  # a TCP link through the network
        (None, sp.INCOMPLETE),  # not connected: no origin known
    ],
)
def test_a_tcp_link_counts_its_peer_as_the_packet_source(peer, expected):
    from safeflight.link.drone_manager import DroneManager

    dm = DroneManager()
    with _PeerSocket(peer) as port:
        vehicle = SimpleNamespace(_master=SimpleNamespace(port=port, last_address=None))
        hb = SimpleNamespace(
            autopilot=3,
            type=2,
            get_type=lambda: "HEARTBEAT",
            get_srcSystem=lambda: 1,
            get_srcComponent=lambda: 1,
        )
        dm._on_any_message(vehicle, "HEARTBEAT", hb)
    dm._on_autopilot_version(vehicle, "AUTOPILOT_VERSION", SimpleNamespace(**SITL_VERSION))
    dm._on_param_value(
        vehicle, "PARAM_VALUE", SimpleNamespace(param_id="SIM_SPEEDUP", param_value=1.0)
    )
    assert dm.provenance()[0].status == expected


def test_a_real_loopback_tcp_link_is_local():
    from safeflight.link.drone_manager import DroneManager

    dm = DroneManager()
    with (
        socket.create_server(("127.0.0.1", 0)) as server,
        socket.create_connection(server.getsockname()) as port,
    ):
        vehicle = SimpleNamespace(_master=SimpleNamespace(port=port, last_address=None))
        hb = SimpleNamespace(
            autopilot=8, get_type=lambda: "HEARTBEAT", get_srcComponent=lambda: 190
        )
        dm._on_any_message(vehicle, "HEARTBEAT", hb)
    assert dm.sim_evidence.source_hosts == {"127.0.0.1"}


# ------------------------------------------- UI page close during a flight
def _manager_with(armed, authorised):
    from safeflight.link.drone_manager import DroneManager

    dm = DroneManager()
    dm.link = SimpleNamespace(vehicle=SimpleNamespace(armed=armed), is_connected=True)
    dm.trajectory_controller = SimpleNamespace(is_active=True)
    dm.kb_controller = SimpleNamespace(is_active=False, pressed_keys=set())
    dm.current_mode = dm.MODE_FOLLOW_TRAJECTORY
    dm.guard.set_snapshot_source(lambda: snapshot(armed=armed))
    if authorised:
        assert dm.guard.authorize(ALL, "1")
    return dm


def test_ui_close_while_armed_keeps_the_link_and_suspends_the_session():
    """SITL incident 26/11: a page close after the last waypoint destroyed the link with the vehicle in the air."""
    dm = _manager_with(armed=True, authorised=True)
    assert dm.retain_link_on_ui_close("close") is True
    assert dm.guard.state == cg.SUSPENDED and not dm.trajectory_controller.is_active
    assert dm.current_mode == dm.MODE_GUIDED_STATIONARY
    assert dm.guard.request(cg.LAND) and dm.guard.request(
        cg.RTL
    )  # the pilot can still land or return
    assert not dm.guard.request(cg.TAKEOFF, altitude=5.0)  # anything else needs a new authorisation


def test_ui_close_with_a_session_but_disarmed_keeps_the_link():
    dm = _manager_with(armed=False, authorised=True)
    assert dm.retain_link_on_ui_close("disconnect") is True and dm.guard.state == cg.SUSPENDED


def test_ui_close_idle_and_disarmed_releases_the_link():
    dm = _manager_with(armed=False, authorised=False)
    assert dm.retain_link_on_ui_close("close") is False and dm.guard.state == cg.MONITOR


def test_ui_close_sends_no_command():
    dm = _manager_with(armed=True, authorised=True)
    sent = []
    dm.link.vehicle.send_mavlink = lambda msg: sent.append(msg)
    dm.retain_link_on_ui_close("close")
    assert sent == [] and dm.guard.sent_control == []
