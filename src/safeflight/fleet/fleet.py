"""N independent vehicle sessions. The supervisor can observe this registry,
not authorise or fly through the read-only adapter. UI selection never owns
supervision; all controllers are ticked even when another vehicle is selected.
"""

from __future__ import annotations

import json
import math
import re
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path

from safeflight.config.app_paths import user_config_dir, user_log_dir
from safeflight.i18n import t
from safeflight.link.drone_manager import DroneManager
from safeflight.link.isolated_connection import Endpoint, IsolatedConnection
from safeflight.mission.trajectory import Trajectory
from safeflight.safety import command_guard as cg


@dataclass(frozen=True)
class VehicleConfig:
    vehicle_id: str
    name: str
    system_id: int
    endpoint: Endpoint = field(default_factory=Endpoint)
    video_source: str = "sim:drone"
    requested_speed_mps: float = 1.0
    validated_ceiling_m: float | None = None

    def validate(self):
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,47}", self.vehicle_id):
            raise ValueError(t("Identificador de vehículo inválido"))
        if not self.name.strip() or not 1 <= self.system_id <= 254:
            raise ValueError(t("Nombre y SYSID 1–254 obligatorios"))
        self.endpoint.validate()
        if not math.isfinite(self.requested_speed_mps) or not 0.1 <= self.requested_speed_mps <= 5:
            raise ValueError(t("Velocidad solicitada 0.1–5 m/s"))
        if self.validated_ceiling_m is not None and (
            not math.isfinite(self.validated_ceiling_m) or self.validated_ceiling_m <= 0
        ):
            raise ValueError(t("Techo validado debe ser positivo"))


@dataclass
class VehicleSession:
    config: VehicleConfig
    manager: DroneManager = field(default_factory=DroneManager)
    trajectory: Trajectory = field(default_factory=lambda: Trajectory("GUIDED"))
    connection_id: str = ""
    fault: str = ""
    busy: bool = False
    last_telemetry_log: float = 0
    operation_lock: threading.Lock = field(default_factory=threading.Lock)
    stop_event: threading.Event = field(default_factory=threading.Event)


class Fleet:
    def __init__(self, configs=(), log_dir=None):
        self.vehicles = {}
        self.active_id = None
        self.lock = threading.RLock()
        self._stop = threading.Event()
        self.log_dir = Path(log_dir or user_log_dir() / "fleet") / time.strftime("%Y%m%d-%H%M%S")
        self._log_lock = threading.Lock()
        for config in configs:
            self.add(config)

    def log(self, vehicle_id, event, detail):
        with self._log_lock:
            self.log_dir.mkdir(parents=True, exist_ok=True)
            with (self.log_dir / f"{vehicle_id}.jsonl").open("a", encoding="utf-8") as out:
                s = self.vehicles.get(vehicle_id)
                out.write(
                    json.dumps(
                        dict(
                            time=time.time(),
                            vehicle_id=vehicle_id,
                            connection_id=s.connection_id if s else None,
                            event=event,
                            detail=detail,
                        ),
                        ensure_ascii=False,
                    )
                    + "\n"
                )

    def add(self, config):
        config.validate()
        with self.lock:
            if config.vehicle_id in self.vehicles:
                raise ValueError(t("Identificador duplicado"))
            for s in self.vehicles.values():
                if s.config.system_id == config.system_id:
                    self._fault(s, t("SYSID duplicado en el registro"))
                    raise ValueError(t("SYSID duplicado; sesión existente revocada"))
                if (
                    s.config.endpoint.transport,
                    s.config.endpoint.host,
                    s.config.endpoint.port,
                ) == (config.endpoint.transport, config.endpoint.host, config.endpoint.port) or (
                    s.config.endpoint.transport == config.endpoint.transport == "udp"
                    and config.endpoint.local_port
                    and s.config.endpoint.local_port == config.endpoint.local_port
                ):
                    raise ValueError(t("Cada vehículo requiere un destino y socket exclusivos"))
            self.vehicles[config.vehicle_id] = VehicleSession(config)
            self.active_id = self.active_id or config.vehicle_id

    def select(self, vehicle_id):
        with self.lock:
            selected = self.vehicles[vehicle_id]
            old = self.vehicles.get(self.active_id)
            if old and old is not selected and old.manager.kb_controller:
                # Stop only manual input; another drone's GUIDED path continues.
                old.manager.kb_controller.stop()
            self.active_id = vehicle_id
        self.log(vehicle_id, "SELECT", "Vehículo seleccionado para control manual")
        return selected

    def configure(self, config):
        config.validate()
        with self.lock:
            session = self.vehicles[config.vehicle_id]
            if session.busy or (session.manager.link and session.manager.link.is_connected):
                raise ValueError(t("Desconecta este vehículo antes de editar su conexión"))
            for other in self.vehicles.values():
                if other is session:
                    continue
                a, b = other.config.endpoint, config.endpoint
                if other.config.system_id == config.system_id:
                    raise ValueError(t("SYSID duplicado"))
                if (a.transport, a.host, a.port) == (b.transport, b.host, b.port) or (
                    a.transport == b.transport == "udp"
                    and b.local_port
                    and a.local_port == b.local_port
                ):
                    raise ValueError(t("Cada vehículo requiere un destino y socket exclusivos"))
            session.config = config

    def _fault(self, session, reason):
        session.stop_event.set()
        session.fault = reason
        session.manager.guard.revoke(reason)
        session.manager._stop_controllers_silently()
        self.log(session.config.vehicle_id, "FAULT", reason)

    def connect(self, vehicle_id):
        session = self.vehicles[vehicle_id]
        with session.operation_lock:
            if session.manager.link:
                self.disconnect(vehicle_id, _locked=True)
            session.busy = True
            session.stop_event = threading.Event()
            session.fault = ""
            token = uuid.uuid4().hex
            manager = DroneManager()
            session.manager, session.connection_id = manager, token
            manager.guard._log = lambda text: self.log(vehicle_id, "COMMAND", text)

            def route_error():
                if session.manager is not manager or session.connection_id != token:
                    return t("Generación de conexión sustituida")
                if session.fault:
                    return session.fault
                link = manager.link
                if not isinstance(link, IsolatedConnection) or not link.is_connected or link.fault:
                    return t("Enlace desconectado o ambiguo")
                if link.route_error():
                    return link.route_error()
                if manager.identity is None or manager.identity[:2] != (
                    session.config.system_id,
                    1,
                ):
                    return t("Identidad del vehículo no confirmada")
                snap = manager.snapshot()
                if snap.heartbeat_age_s is None or snap.heartbeat_age_s > cg.HEARTBEAT_MAX_AGE_S:
                    # Do not mask a broken inbound link with outgoing GCS
                    # heartbeats. Let this SITL's own GCS failsafe act.
                    link.heartbeat_inhibited = True
                    return t("Pérdida de enlace: autorización revocada")
                return ""

            manager.guard.bind_route(token, (session.config.system_id, 1), route_error)
            manager.guard.flight_check = lambda kind, mode: self.flight_reason(session, kind, mode)
            manager.guard.validated_altitude_limit_m = session.config.validated_ceiling_m
            manager.connection_factory = lambda *a, **kw: IsolatedConnection(
                session.config.endpoint,
                session.config.system_id,
                manager.guard,
                lambda reason: self._fault(session, reason),
                heartbeat_timeout=kw.get("heartbeat_timeout", 30),
            )
            try:
                ok = manager.setup_drone(
                    connection_string="fleet", heartbeat_timeout=10, connect_timeout=15
                )
                if ok:
                    manager.set_speed(session.config.requested_speed_mps)
                self.log(
                    vehicle_id, "CONNECT", dict(ok=ok, endpoint=asdict(session.config.endpoint))
                )
                return ok
            finally:
                session.busy = False

    def disconnect(self, vehicle_id, _locked=False):
        session = self.vehicles[vehicle_id]
        session.stop_event.set()
        if not _locked:
            with session.operation_lock:
                return self.disconnect(vehicle_id, _locked=True)
        manager = session.manager
        manager.guard.revoke(t("Desconexión individual"))
        manager._stop_controllers_silently()
        if manager.health:
            manager.health.stop()
        if manager.link:
            manager.link.disconnect()
        self.log(vehicle_id, "DISCONNECT", "Solo este vehículo")

    def authorize(
        self, vehicle_id, connection_id, confirmations, typed_system_id, *, recovery_only=False
    ):
        session = self.vehicles[vehicle_id]
        if session.connection_id != connection_id or session.busy:
            return cg.Decision(False, t("La conexión cambió; vuelve a abrir la autorización"))
        # Fleet is SITL-only. The legacy physical checklist remains in the single-drone UI.
        if len(confirmations) != 5:
            return cg.Decision(False, t("Se requieren las cinco confirmaciones SITL"))
        if not recovery_only:
            reason = self.flight_reason(session, "NEW_FLIGHT", None)
            if reason:
                return cg.Decision(False, reason)
        decision = session.manager.guard.authorize_simulation(
            confirmations, typed_system_id, recovery_only=recovery_only
        )
        if decision and session.manager.link:
            session.manager.link.heartbeat_inhibited = False
        return decision

    def flight_reason(self, session, kind, mode):
        if kind in (cg.LAND, cg.RTL) or mode in ("LAND", "RTL"):
            return ""
        maximum = max((p.z for p in session.trajectory.points), default=0)
        forecast = session.manager.return_forecast(maximum, session.config.validated_ceiling_m)
        if not forecast.known or not forecast.compatible:
            return t("Condiciones de vuelo: ") + forecast.reason
        if (
            session.config.validated_ceiling_m is not None
            and maximum > session.config.validated_ceiling_m
        ):
            return t("Trayectoria supera el techo relativo validado")
        return ""

    def set_trajectory(self, vehicle_id, points):
        session = self.vehicles[vehicle_id]
        if (
            session.manager.trajectory_controller
            and session.manager.trajectory_controller.is_active
        ):
            raise ValueError(t("Detén la trayectoria antes de editarla"))
        trajectory = Trajectory(vehicle_id + " GUIDED")
        for lat, lon, alt in points:
            if not all(math.isfinite(x) for x in (lat, lon, alt)) or not (
                -90 <= lat <= 90 and -180 <= lon <= 180 and 1 <= alt <= 10
            ):
                raise ValueError(t("Waypoint inválido (altura 1–10 m)"))
            trajectory.add_point(lat, lon, alt)
        session.trajectory = trajectory
        self.log(vehicle_id, "TRAJECTORY", trajectory.to_dict())

    def tick(self):
        for session in list(self.vehicles.values()):
            try:
                session.manager.tick()
                link = session.manager.link
                if (
                    link
                    and not link.fault
                    and link.heartbeat_inhibited
                    and session.manager.snapshot().armed is False
                ):
                    link.heartbeat_inhibited = False
                if time.monotonic() - session.last_telemetry_log >= 1:
                    session.last_telemetry_log = time.monotonic()
                    snap = session.manager.snapshot()
                    vehicle = session.manager.link.vehicle if session.manager.link else None
                    position = None
                    if vehicle:
                        loc = vehicle.location.global_relative_frame
                        position = dict(lat=loc.lat, lon=loc.lon, alt=loc.alt)
                    permit_session = session.manager.guard.session
                    controller = session.manager.trajectory_controller
                    self.log(
                        session.config.vehicle_id,
                        "TELEMETRY",
                        dict(
                            snapshot=asdict(snap),
                            position=position,
                            prearm=dict(
                                is_armable=getattr(vehicle, "is_armable", None),
                                ekf_ok=getattr(vehicle, "ekf_ok", None),
                            ),
                            trajectory=controller.get_status() if controller else None,
                            controller_mode=session.manager.current_mode,
                            speed=session.manager.measured_speed(),
                            return_forecast=session.manager.return_forecast(
                                max((p.z for p in session.trajectory.points), default=0),
                                session.config.validated_ceiling_m,
                            ).to_dict(),
                            parameters=session.manager.parameter_snapshot(),
                            authorization=dict(
                                state=session.manager.guard.state,
                                system_id=permit_session.system_id if permit_session else None,
                                connection_id=permit_session.route_token
                                if permit_session
                                else None,
                                recovery_only=bool(permit_session and permit_session.recovery_only),
                            ),
                        ),
                    )
            except Exception as exc:
                self._fault(session, t("Fallo de supervisión: ") + str(exc))

    def start(self):
        if getattr(self, "thread", None) and self.thread.is_alive():
            return
        self._stop.clear()

        def supervise():
            while not self._stop.wait(0.04):
                self.tick()

        self.thread = threading.Thread(target=supervise, daemon=True, name="fleet-supervision")
        self.thread.start()

    def detach_ui(self):
        for session in self.vehicles.values():
            session.stop_event.set()
            session.manager.guard.revoke(t("Interfaz cerrada: nueva autorización requerida"))
            session.manager._stop_controllers_silently()
        # Keep telemetry and supervision while the host process lives, for reattachment.

    def close(self):
        self.detach_ui()
        self._stop.set()
        if getattr(self, "thread", None):
            self.thread.join(timeout=2)
        for vehicle_id in self.vehicles:
            self.disconnect(vehicle_id)

    def save(self, path=None):
        path = Path(path or user_config_dir() / "fleet.json")
        path.parent.mkdir(parents=True, exist_ok=True)
        data = dict(
            schema=1,
            vehicles=[
                asdict(s.config) | {"trajectory": s.trajectory.to_dict()}
                for s in self.vehicles.values()
            ],
        )
        temp = path.with_suffix(".tmp")
        temp.write_text(json.dumps(data, indent=2), encoding="utf-8")
        temp.replace(path)

    @classmethod
    def load(cls, path=None, **kwargs):
        path = Path(path or user_config_dir() / "fleet.json")
        if not path.exists():
            return cls(default_configs(), **kwargs)
        data = json.loads(path.read_text(encoding="utf-8"))
        if data.get("schema") != 1:
            raise ValueError(t("Versión de configuración de flota desconocida"))
        fleet = cls(**kwargs)
        for raw in data["vehicles"]:
            config = VehicleConfig(
                raw["vehicle_id"],
                raw["name"],
                raw["system_id"],
                Endpoint(**raw["endpoint"]),
                raw["video_source"],
                raw.get("requested_speed_mps", 1.0),
                raw.get("validated_ceiling_m"),
            )
            fleet.add(config)
            fleet.set_trajectory(
                config.vehicle_id,
                [(p["x"], p["y"], p["z"]) for p in raw.get("trajectory", {}).get("points", [])],
            )
        return fleet


def default_configs():
    return [
        VehicleConfig(
            f"drone_0{i}", t("Dron {i}", i=i), i, Endpoint(port=15760 + i - 1), f"sim:drone_0{i}"
        )
        for i in (1, 2)
    ]
