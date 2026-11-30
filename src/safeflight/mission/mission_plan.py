"""Read-only import and validation of QGroundControl ``.plan`` missions.

The mission is parsed, checked against what ArduCopter / ArduRover accept and
shown on the map. Nothing here talks to the vehicle: there is no upload path,
and CommandGuard has no permit kind for mission messages, so MISSION_COUNT /
MISSION_ITEM_INT stay blocked at the link even during a control session.

Input contract: the QGC plan format (``fileType: "Plan"``, ``version: 1``,
``mission.version: 2``) as written by QGroundControl and by the planner of
Agentic_Drone_Mission_Control (``inputs/qgroundcontrol_exporter.py``). The
planner logic itself is not duplicated here.

Pure logic (no Flet), so it can be unit-tested.
"""

from __future__ import annotations

import hashlib
import itertools
import json
import math
from dataclasses import dataclass, field
from pathlib import Path

from safeflight.config.map_view import MapView, distance_m, valid_coordinates
from safeflight.i18n import t

# -- mission status ------------------------------------------------------------
# Only PENDING and REJECTED are produced by the import itself. The other two
# need SITL results and an operator decision (next steps), never this module.
PENDING = "PENDING"
SIM_VALIDATED = "SIM_VALIDATED"
REJECTED = "REJECTED"
AWAITING_FIELD_AUTH = "AWAITING_FIELD_AUTH"

STATUS_LABELS = {
    PENDING: t("Pendiente de validación en simulación"),
    SIM_VALIDATED: t("Validada en simulación"),
    REJECTED: t("Rechazada"),
    AWAITING_FIELD_AUTH: t("Pendiente de autorización física"),
}

# -- vehicle and firmware (MAV_TYPE / MAV_AUTOPILOT) ---------------------------
ARDUCOPTER = "ArduCopter"
ARDUROVER = "ArduRover"

FIRMWARE_ARDUPILOT = 3
FIRMWARE_GENERIC = 0
FIRMWARE_PX4 = 12

COPTER_TYPES = {2, 3, 4, 13, 14, 15, 29}  # quad, coaxial, heli, hexa, octo, tri, dodeca
ROVER_TYPES = {10, 11}  # ground rover, surface boat

# -- MAV_CMD ---------------------------------------------------------------------
NAV_WAYPOINT = 16
NAV_LOITER_UNLIM = 17
NAV_LOITER_TURNS = 18
NAV_LOITER_TIME = 19
NAV_RETURN_TO_LAUNCH = 20
NAV_LAND = 21
NAV_TAKEOFF = 22
NAV_SPLINE_WAYPOINT = 82
NAV_DELAY = 93
DO_JUMP = 177

COMMAND_NAMES = {
    NAV_WAYPOINT: "WAYPOINT",
    NAV_LOITER_UNLIM: "LOITER_UNLIM",
    NAV_LOITER_TURNS: "LOITER_TURNS",
    NAV_LOITER_TIME: "LOITER_TIME",
    NAV_RETURN_TO_LAUNCH: "RTL",
    NAV_LAND: "LAND",
    NAV_TAKEOFF: "TAKEOFF",
    NAV_SPLINE_WAYPOINT: "SPLINE_WAYPOINT",
    NAV_DELAY: "DELAY",
    112: "CONDITION_DELAY",
    114: "CONDITION_DISTANCE",
    115: "CONDITION_YAW",
    DO_JUMP: "DO_JUMP",
    178: "DO_CHANGE_SPEED",
    179: "DO_SET_HOME",
    181: "DO_SET_RELAY",
    183: "DO_SET_SERVO",
    195: "DO_SET_ROI_LOCATION",
    197: "DO_SET_ROI_NONE",
    201: "DO_SET_ROI",
    203: "DO_DIGICAM_CONTROL",
    205: "DO_MOUNT_CONTROL",
    206: "DO_SET_CAM_TRIGG_DIST",
}

# Commands whose position must be present and valid (they are drawn on the map).
POSITION_REQUIRED = {
    NAV_WAYPOINT,
    NAV_LOITER_UNLIM,
    NAV_LOITER_TURNS,
    NAV_LOITER_TIME,
    NAV_SPLINE_WAYPOINT,
}
# Commands where (0, 0) / empty means "current position" (not drawn).
POSITION_OPTIONAL = {NAV_TAKEOFF, NAV_LAND}
# Navigation commands with a flight altitude that must be above the ground.
ALTITUDE_CHECKED = POSITION_REQUIRED | {NAV_TAKEOFF}

# Conservative whitelists: anything else is rejected for review rather than guessed.
COPTER_COMMANDS = set(COMMAND_NAMES)
ROVER_COMMANDS = {
    NAV_WAYPOINT,
    NAV_LOITER_UNLIM,
    NAV_LOITER_TIME,
    NAV_RETURN_TO_LAUNCH,
    NAV_DELAY,
    112,
    114,
    DO_JUMP,
    178,
    179,
    181,
    183,
    195,
    197,
    201,
    203,
    205,
    206,
}

# -- MAV_FRAME -------------------------------------------------------------------
FRAME_GLOBAL = {0, 5}  # altitude AMSL
FRAME_RELATIVE = {3, 6}  # altitude relative to home
FRAME_TERRAIN = {10, 11}  # altitude above terrain (not verifiable offline)
FRAME_MISSION = 2  # commands without a position

MIN_FLIGHT_ALT_M = 1.0
MAX_ALT_WARNING_M = 120.0  # EU open category limit
MAX_RANGE_WARNING_M = 2000.0

ERROR = t("error")
WARNING = "warning"

# Why an error rejects the plan.
FORMAT = "format"  # not a well-formed QGC plan (QGC would not load it either)
UNSUPPORTED = "unsupported"  # valid for QGC, not supported by this importer yet
SAFETY = "safety"  # well-formed and supported, but unsafe as written

REJECTION_LABELS = {
    FORMAT: t("Formato .plan incorrecto"),
    UNSUPPORTED: t("Plan válido para QGroundControl, no soportado todavía por SafeFlight"),
    SAFETY: t("Rechazada por criterios de seguridad"),
}


@dataclass(frozen=True)
class Issue:
    severity: str
    message: str
    item: int | None = None  # 1-based mission item, None for the whole plan
    category: str | None = None  # FORMAT / UNSUPPORTED / SAFETY for errors

    def __str__(self) -> str:
        prefix = t("Ítem {item}: ", item=self.item) if self.item is not None else ""
        return prefix + self.message


@dataclass(frozen=True)
class MissionItem:
    seq: int  # 1-based position in the plan
    command: int
    name: str
    frame: int | None
    lat: float | None
    lon: float | None
    alt: float | None
    relative_alt: float | None
    param1: float | None = None

    @property
    def position(self) -> tuple[float, float] | None:
        if self.lat is None or self.lon is None:
            return None
        return self.lat, self.lon


@dataclass
class MissionPlan:
    source_name: str = ""
    sha256: str = ""
    firmware: int | None = None
    vehicle_type: int | None = None
    vehicle: str | None = None  # ARDUCOPTER / ARDUROVER
    home: tuple[float, float, float] | None = None
    items: list[MissionItem] = field(default_factory=list)
    issues: list[Issue] = field(default_factory=list)
    geofence_count: int = 0
    rally_count: int = 0

    @property
    def errors(self) -> list[Issue]:
        return [i for i in self.issues if i.severity == ERROR]

    @property
    def warnings(self) -> list[Issue]:
        return [i for i in self.issues if i.severity == WARNING]

    @property
    def status(self) -> str:
        """Status from the plan alone; SITL results are combined in safeflight.mission.sitl_result."""
        return REJECTED if self.errors else PENDING

    @property
    def rejection_kind(self) -> str | None:
        """The most basic reason first: FORMAT, then UNSUPPORTED, then SAFETY."""
        kinds = {i.category for i in self.errors}
        return next((k for k in (FORMAT, UNSUPPORTED, SAFETY) if k in kinds), None)

    @property
    def waypoints(self) -> list[MissionItem]:
        return [i for i in self.items if i.position is not None]

    @property
    def returns_home(self) -> bool:
        return any(i.command == NAV_RETURN_TO_LAUNCH for i in self.items)

    def path(self) -> list[tuple[float, float]]:
        """Home → positioned items in order (no return leg)."""
        points = [(self.home[0], self.home[1])] if self.home else []
        return points + [i.position for i in self.waypoints if i.position is not None]

    def return_leg(self) -> list[tuple[float, float]]:
        """Last positioned point → home, when the mission ends with RTL."""
        if not (self.home and self.returns_home and self.waypoints):
            return []
        last = self.waypoints[-1].position
        return [last, (self.home[0], self.home[1])] if last is not None else []

    def length_m(self) -> float:
        pts = self.path() + self.return_leg()[1:]
        return sum(distance_m(a, b) for a, b in itertools.pairwise(pts))

    def summary(self) -> str:
        vehicle = self.vehicle or t("vehículo no soportado")
        return t(
            "{vehicle} · {len} ítems · {len2} con posición · {length_m:.0f} m",
            vehicle=vehicle,
            len=len(self.items),
            len2=len(self.waypoints),
            length_m=self.length_m(),
        ) + (" · RTL" if self.returns_home else "")


def fit_view(plan: MissionPlan, viewport_px: float = 700.0) -> MapView | None:
    """Map view that frames the whole mission (home included), or None without positions."""
    pts = plan.path()
    if not pts:
        return None
    lats = [p[0] for p in pts]
    lons = [p[1] for p in pts]
    lat_c = (min(lats) + max(lats)) / 2
    lon_c = (min(lons) + max(lons)) / 2
    span_m = max(
        distance_m((min(lats), lon_c), (max(lats), lon_c)),
        distance_m((lat_c, min(lons)), (lat_c, max(lons))),
        50.0,
    )
    # Web Mercator: metres per pixel at zoom z = 156543 * cos(lat) / 2^z; 1.4 margin.
    zoom = math.log2(156543.0 * math.cos(math.radians(lat_c)) * viewport_px / (span_m * 1.4))
    return MapView(lat_c, lon_c, round(min(max(zoom, 3.0), 19.0), 2), "mission")


# -- parsing ---------------------------------------------------------------------
def _num(value) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) else None


def load_plan(path) -> MissionPlan:
    path = Path(path)
    return parse_plan_bytes(path.read_bytes(), source_name=path.name)


def parse_plan_bytes(data: bytes, source_name: str = "") -> MissionPlan:
    """Never raises for bad content: problems are reported as issues (status REJECTED)."""
    plan = MissionPlan(source_name=source_name, sha256=hashlib.sha256(data).hexdigest())

    def error(msg, item=None, category=FORMAT):
        plan.issues.append(Issue(ERROR, msg, item, category))

    def warning(msg, item=None):
        plan.issues.append(Issue(WARNING, msg, item))

    try:
        doc = json.loads(data.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError) as exc:
        error(t("No es un JSON válido ({exc}).", exc=exc))
        return plan
    if not isinstance(doc, dict) or doc.get("fileType") != "Plan":
        error(t('No es un archivo .plan de QGroundControl (falta "fileType": "Plan").'))
        return plan
    if doc.get("version") != 1:
        error(
            t(
                "Versión de archivo .plan no soportada: {get!r} (se espera 1).",
                get=doc.get("version"),
            ),
            category=UNSUPPORTED,
        )
    mission = doc.get("mission")
    if not isinstance(mission, dict):
        error(t('Falta la sección "mission".'))
        return plan
    if mission.get("version") != 2:
        error(
            t("Versión de misión no soportada: {get!r} (se espera 2).", get=mission.get("version")),
            category=UNSUPPORTED,
        )

    _check_vehicle(plan, mission, error, warning)
    _check_home(plan, mission, error)
    _parse_items(plan, mission, error, warning)
    _check_sequence(plan, error, warning)

    fence = doc.get("geoFence") or {}
    plan.geofence_count = len(fence.get("polygons") or []) + len(fence.get("circles") or [])
    plan.rally_count = len((doc.get("rallyPoints") or {}).get("points") or [])
    if plan.geofence_count or plan.rally_count:
        warning(
            t(
                "Incluye geovalla o puntos de rally: se muestran como recuento pero no se validan todavía."
            )
        )
    return plan


def _check_vehicle(plan, mission, error, warning):
    firmware = mission.get("firmwareType")
    vehicle_type = mission.get("vehicleType")
    plan.firmware = firmware if isinstance(firmware, int) else None
    plan.vehicle_type = vehicle_type if isinstance(vehicle_type, int) else None

    if firmware == FIRMWARE_PX4:
        error(
            t(
                "El plan está marcado para PX4 (firmwareType 12); SafeFlight solo admite ArduPilot (3)."
            ),
            category=UNSUPPORTED,
        )
    elif firmware == FIRMWARE_GENERIC:
        warning(t("Firmware genérico (firmwareType 0): se valida como ArduPilot."))
    elif not isinstance(firmware, int) or isinstance(firmware, bool):
        error(t("firmwareType ausente o no numérico: {firmware!r}.", firmware=firmware))
    elif firmware != FIRMWARE_ARDUPILOT:
        error(f"Firmware no soportado: firmwareType {firmware!r}.", category=UNSUPPORTED)

    if vehicle_type in COPTER_TYPES:
        plan.vehicle = ARDUCOPTER
    elif vehicle_type in ROVER_TYPES:
        plan.vehicle = ARDUROVER
    elif not isinstance(vehicle_type, int) or isinstance(vehicle_type, bool):
        error(t("vehicleType ausente o no numérico: {vehicle_type!r}.", vehicle_type=vehicle_type))
    else:
        error(
            t(
                "Tipo de vehículo no soportado: vehicleType {vehicle_type!r} (solo multirrotor → ArduCopter o rover/barco → ArduRover).",
                vehicle_type=vehicle_type,
            ),
            category=UNSUPPORTED,
        )


def _check_home(plan, mission, error):
    home = mission.get("plannedHomePosition")
    if not isinstance(home, list) or len(home) < 3:
        error(t("Falta plannedHomePosition [lat, lon, alt]."))
        return
    lat, lon, alt = (_num(v) for v in home[:3])
    if lat is None or lon is None or not valid_coordinates(lat, lon):
        error(t("plannedHomePosition fuera de rango: {value}.", value=home[:3]))
        return
    if lat == 0.0 and lon == 0.0:
        error(t("plannedHomePosition es (0, 0): el plan no tiene un home real."))
        return
    plan.home = (lat, lon, alt if alt is not None else 0.0)


def _parse_items(plan, mission, error, warning):
    items = mission.get("items")
    if not isinstance(items, list) or not items:
        error(t("La misión no contiene ítems."))
        return
    allowed = ROVER_COMMANDS if plan.vehicle == ARDUROVER else COPTER_COMMANDS

    for seq, raw in enumerate(items, start=1):
        if not isinstance(raw, dict):
            error(t("Ítem con formato no válido."), seq)
            continue
        if raw.get("type") == "ComplexItem":
            error(
                t(
                    "Ítem complejo {get!r} (survey/corridor) no soportado todavía; exporta la misión como SimpleItem.",
                    get=raw.get("complexItemType"),
                ),
                seq,
                UNSUPPORTED,
            )
            continue
        if raw.get("type") != "SimpleItem":
            error(t("Tipo de ítem desconocido: {get!r}.", get=raw.get("type")), seq)
            continue
        command = raw.get("command")
        if not isinstance(command, int) or isinstance(command, bool):
            error(t("Ítem sin comando MAVLink."), seq)
            continue
        name = COMMAND_NAMES.get(command, f"MAV_CMD {command}")
        if command not in allowed:
            error(
                t(
                    "Comando {name} no admitido para {value}.",
                    name=name,
                    value=plan.vehicle or t("este vehículo"),
                ),
                seq,
                UNSUPPORTED,
            )
        if raw.get("autoContinue") is False:
            warning(
                t("{name} con autoContinue=false: la misión se detendrá en este ítem.", name=name),
                seq,
            )

        frame = raw.get("frame")
        params = raw.get("params")
        if not isinstance(params, list) or len(params) != 7:
            error(t("{name}: params debe tener 7 valores.", name=name), seq)
            plan.items.append(MissionItem(seq, command, name, frame, None, None, None, None))
            continue
        lat, lon, alt = _num(params[4]), _num(params[5]), _num(params[6])

        position = None
        if command in POSITION_REQUIRED or command in POSITION_OPTIONAL:
            empty = lat is None or lon is None or (lat == 0.0 and lon == 0.0)
            if empty and command in POSITION_REQUIRED:
                error(t("{name} sin coordenadas válidas.", name=name), seq)
            elif not empty and not valid_coordinates(lat, lon):
                error(
                    t(
                        "{name} con coordenadas fuera de rango ({value}, {value2}).",
                        name=name,
                        value=params[4],
                        value2=params[5],
                    ),
                    seq,
                )
            elif not empty:
                position = (lat, lon)

        relative_alt = None
        if command in POSITION_REQUIRED or command in POSITION_OPTIONAL:
            relative_alt = _relative_altitude(plan, frame, alt, name, seq, error, warning)
        elif frame not in (FRAME_MISSION, *FRAME_RELATIVE, *FRAME_GLOBAL):
            warning(t("{name} con frame {frame!r} poco habitual.", name=name, frame=frame), seq)

        if plan.vehicle == ARDUCOPTER and command in ALTITUDE_CHECKED and relative_alt is not None:
            if relative_alt < MIN_FLIGHT_ALT_M:
                error(
                    t(
                        "{name} a {relative_alt:.1f} m sobre el home: por debajo de {MIN_FLIGHT_ALT_M:.0f} m.",
                        name=name,
                        relative_alt=relative_alt,
                        MIN_FLIGHT_ALT_M=MIN_FLIGHT_ALT_M,
                    ),
                    seq,
                    SAFETY,
                )
            elif relative_alt > MAX_ALT_WARNING_M:
                warning(
                    t(
                        "{name} a {relative_alt:.0f} m sobre el home: supera {MAX_ALT_WARNING_M:.0f} m.",
                        name=name,
                        relative_alt=relative_alt,
                        MAX_ALT_WARNING_M=MAX_ALT_WARNING_M,
                    ),
                    seq,
                )

        if position and plan.home:
            dist = distance_m(position, plan.home[:2])
            if dist > MAX_RANGE_WARNING_M:
                warning(t("{name} a {dist:.0f} m del home.", name=name, dist=dist), seq)

        plan.items.append(
            MissionItem(
                seq,
                command,
                name,
                frame,
                position[0] if position else None,
                position[1] if position else None,
                alt,
                relative_alt,
                _num(params[0]),
            )
        )


def _relative_altitude(plan, frame, alt, name, seq, error, warning) -> float | None:
    if alt is None:
        error(t("{name} sin altitud.", name=name), seq)
        return None
    if frame in FRAME_RELATIVE:
        return alt
    if frame in FRAME_GLOBAL:
        return alt - plan.home[2] if plan.home else None
    if frame in FRAME_TERRAIN:
        warning(
            t(
                "{name} con altitud sobre el terreno: no se puede verificar sin modelo del terreno.",
                name=name,
            ),
            seq,
        )
        return None
    error(
        t("{name} con frame MAVLink no soportado: {frame!r}.", name=name, frame=frame),
        seq,
        UNSUPPORTED,
    )
    return None


def _check_sequence(plan, error, warning):
    if not plan.items:
        return
    nav = [i for i in plan.items if i.command in COMMAND_NAMES and i.command < 100]

    if plan.vehicle == ARDUCOPTER:
        if not nav or nav[0].command != NAV_TAKEOFF:
            warning(
                t("ArduCopter: la misión no empieza con TAKEOFF; en tierra no despegará en AUTO.")
            )
        if not nav or nav[-1].command not in (NAV_RETURN_TO_LAUNCH, NAV_LAND):
            warning(
                t("ArduCopter: la misión no termina con RTL ni LAND; quedará en vuelo al acabar.")
            )
    if not plan.waypoints:
        error(t("La misión no tiene ningún punto con posición."))

    # DO_JUMP param1 is the 1-based target item (QGC doJumpId == mission sequence).
    for item in plan.items:
        if item.command == DO_JUMP:
            target = item.param1
            if target is None or target != int(target) or not 1 <= target <= len(plan.items):
                error(t("DO_JUMP a un ítem inexistente ({target!r}).", target=target), item.seq)
            elif int(target) == item.seq:
                error(t("DO_JUMP a sí mismo."), item.seq)
