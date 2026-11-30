"""SITL-only, single-peer transports for fleet sessions. Never uses mavudpin_multi.

UDP binds an exclusive local socket and connects it to a configured peer tuple:
there is no learned list of senders. TCP has one stream and never auto-reconnects.
Input identity is checked before DroneKit receives any telemetry. A foreign
SYSID/COMPID poisons this connection until an explicit reconnect.
"""

from __future__ import annotations

import socket
import time
from dataclasses import dataclass
from queue import Empty

from dronekit import Vehicle
from dronekit.mavlink import MAVConnection
from pymavlink import mavutil

from safeflight.i18n import t
from safeflight.link.protocols import mavlink_constants


def packet_source(message):
    if not message.get_type().startswith("UNKNOWN_"):
        return message.get_srcSystem(), message.get_srcComponent()
    # pymavlink 2.4.49's MAVLink_unknown keeps the complete frame but leaves
    # _header at 0/0. Check its wire header before discarding unsupported data.
    # Unknown payloads never become telemetry or evidence of provenance.
    raw = bytes(message.get_msgbuf())
    if len(raw) >= 12 and raw[0] == 0xFD and len(raw) == raw[1] + 12 + (13 if raw[2] & 1 else 0):
        return raw[5], raw[6]
    if len(raw) >= 8 and raw[0] == 0xFE and len(raw) == raw[1] + 8:
        return raw[3], raw[4]
    return None


@dataclass(frozen=True)
class Endpoint:
    transport: str = "tcp"
    host: str = "127.0.0.1"
    port: int = 15760
    local_port: int = 0

    def validate(self):
        # Fleet control is deliberately restricted to this host in this iteration.
        if self.transport not in ("tcp", "udp") or self.host != "127.0.0.1":
            raise ValueError(t("Flota SITL: solo TCP/UDP con IP 127.0.0.1; hardware bloqueado"))
        if not 1 <= self.port <= 65535 or not 0 <= self.local_port <= 65535:
            raise ValueError(t("Puerto fuera de rango"))


class FixedPeerUDP(mavutil.mavudp):
    def __init__(self, endpoint):
        # No SO_REUSEADDR, broadcast, learned senders, DNS, or peer replacement.
        self.port = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            self.port.bind(("127.0.0.1", endpoint.local_port))
            self.port.connect((endpoint.host, endpoint.port))
            self.port.setblocking(False)
            self.last_address = (endpoint.host, endpoint.port)
            mavutil.mavfile.__init__(self, self.port.fileno(), str(endpoint), source_system=255)
        except Exception:
            self.port.close()
            raise

    def recv(self, n=None):
        try:
            return self.port.recv(65535)
        except BlockingIOError, ConnectionRefusedError:
            return b""

    def write(self, buf):
        return self.port.send(buf)


class FleetVehicle(Vehicle):
    def initialize(self, rate=10, heartbeat_timeout=15):
        # Same handshake as DroneKit 2.9.2, with a deadline also covering
        # missing mode/parameter replies (the upstream parameter loop is unbounded).
        self._handler.start()
        start = time.monotonic()
        self._heartbeat_error = heartbeat_timeout
        self._heartbeat_started = True
        self._heartbeat_lastreceived = start

        def wait_for(predicate):
            while not predicate():
                if not self._handler._alive or time.monotonic() - start > heartbeat_timeout:
                    raise TimeoutError(t("SITL handshake incompleto"))
                time.sleep(0.05)

        wait_for(lambda: self._heartbeat_lastreceived != start)
        self._handler.target_system = self._heartbeat_system
        wait_for(lambda: self._flightmode not in (None, "INITIALISING", "MAV"))
        self._master.mav.request_data_stream_send(
            self._master.target_system, 1, mavlink_constants().MAV_DATA_STREAM_ALL, rate, 1
        )
        self.add_message_listener("HEARTBEAT", self.send_capabilities_request)

        def parameters_started():
            self._master.param_fetch_all()
            return self._params_count > -1

        wait_for(parameters_started)

    def simple_takeoff(self, alt=None):
        # DroneKit's original method builds (0,0). Fleet commands always name a vehicle.
        if alt is not None:
            self._master.mav.command_long_send(
                self._master.target_system,
                self._master.target_component,
                mavlink_constants().MAV_CMD_NAV_TAKEOFF,
                0,
                0,
                0,
                0,
                0,
                0,
                0,
                float(alt),
            )


class IsolatedConnection:
    def __init__(self, endpoint, system_id, guard, on_fault, heartbeat_timeout=30):
        endpoint.validate()
        self.endpoint, self.system_id = endpoint, system_id
        self.guard, self.on_fault = guard, on_fault
        self.heartbeat_timeout = heartbeat_timeout
        self.vehicle = None
        self.is_connected = False
        self.fault = ""
        self.handler = None
        self.heartbeat_inhibited = False
        self.guard.heartbeat_allowed = lambda: not self.heartbeat_inhibited

    def _fault(self, reason):
        if not self.fault:
            self.heartbeat_inhibited = True
            self.fault = reason
            self.guard.revoke(reason)
            self.on_fault(reason)

    def route_error(self):
        if self.fault:
            return self.fault
        handler = self.handler
        if handler is None or handler.master is None:
            return t("No se puede comprobar el destino efectivo de la conexión")
        try:
            if handler.master.port.getpeername() != (self.endpoint.host, self.endpoint.port):
                return t("El destino efectivo de la conexión cambió")
        except AttributeError, OSError:
            return t("No se puede comprobar el destino efectivo de la conexión")
        return ""

    def connect(self):
        master = None
        try:
            ep = self.endpoint
            if ep.transport == "udp":
                master = FixedPeerUDP(ep)
            else:
                master = mavutil.mavlink_connection(
                    f"tcp:{ep.host}:{ep.port}", retries=1, autoreconnect=False
                )
                master.last_address = (ep.host, ep.port)
            # DroneKit 2.9.2 has no master injection API. Initialise its queue and
            # thread closures on a temporary *unstarted* loopback UDP transport,
            # then replace that transport before Vehicle.initialize starts threads.
            # No monkey patches of global factories or other live sessions.
            # Destination port 0: the bootstrap never sends. pymavlink >= 2.4.50
            # binds udpout sockets on Windows to 0.0.0.0:<destination port>, so a
            # fixed port made the second of two concurrent connects fail with
            # WinError 10048; port 0 gets an ephemeral port each time.
            handler = MAVConnection("udpout:127.0.0.1:0")
            bootstrap = handler.master
            master.mav = bootstrap.mav
            bootstrap.close()
            handler.master = master
            self.handler = handler
            # Disable DroneKit's silent target_system rewrite. Wrong targets must
            # reach CommandGuard unchanged and be rejected, never retargeted.
            handler.fix_targets = lambda message: None
            master.target_system, master.target_component = self.system_id, 1
            original_recv = master.recv_msg

            def checked_recv():
                while True:
                    msg = original_recv()
                    if msg is None:
                        return None
                    if msg.get_type() == "BAD_DATA":
                        continue
                    source = packet_source(msg)
                    if source != (self.system_id, 1):
                        self._fault(
                            t(
                                "Identidad ambigua ({get_type}): esperado {system_id}/1, recibido {source}",
                                get_type=msg.get_type(),
                                system_id=self.system_id,
                                source=source,
                            )
                        )
                        continue
                    if msg.get_type().startswith("UNKNOWN_"):
                        continue
                    if msg.get_type() == "HEARTBEAT" and (msg.autopilot != 3 or msg.type == 6):
                        self._fault(
                            t("HEARTBEAT GCS/companion no puede acreditar un autopiloto ArduPilot")
                        )
                        continue
                    return msg

            master.recv_msg = checked_recv
            self.guard.install(master)  # installed before any startup message
            self.vehicle = FleetVehicle(handler)
            self.vehicle.initialize(rate=10, heartbeat_timeout=self.heartbeat_timeout)
            if self.fault:
                raise ValueError(self.fault)
            self.is_connected = True
            return True
        except Exception as exc:
            self._fault(str(exc))
            self.disconnect()
            return False

    def disconnect(self):
        self.is_connected = False
        self.guard.revoke(t("Conexión cerrada"))
        if self.handler:
            # Discard queued commands rather than waiting for DroneKit.close's
            # queue drain after stopping its consumer thread.
            self.handler._alive = False
            self.handler.stop_threads()
            while True:
                try:
                    self.handler.out_queue.get_nowait()
                except Empty:
                    break
            self.handler.master.close()
        self.vehicle = None
