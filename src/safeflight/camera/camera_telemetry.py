"""Read-only camera input from independently pinned recorded MAVLink files.

No transport, connection, sender or renderer. Receipt UTC and boot milliseconds
stay separate, following the TFG task observer's HOST_UTC/TLOG_RECEIPT rule.
Neither GLOBAL_POSITION_INT height is AGL. Replay never becomes live telemetry.
"""

import hashlib
import json
import math
import re
import struct
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, NotRequired, TypedDict, cast

from safeflight.camera.virtual_camera import CaptureError, utc

MAX_TLOG_BYTES = 16 * 1024 * 1024
MAX_FIELD_AGE_S = 3.0
MAX_POSE_SKEW_S = 0.5


class UnknownField(TypedDict):
    classification: Literal["UNKNOWN"]
    reason: str
    message: str
    age_s: NotRequired[float]


class ObservedField(TypedDict):
    classification: Literal["OBSERVED"]
    message: str
    received_utc: str
    age_s: float
    value: dict[str, Any]


Field = UnknownField | ObservedField


def _pinned_bytes(path, expected, limit):
    if not re.fullmatch(r"[0-9a-f]{64}", expected or ""):
        raise CaptureError("An independently trusted SHA-256 is required")
    with Path(path).open("rb") as source:
        data = source.read(limit + 1)
    if len(data) > limit or hashlib.sha256(data).hexdigest() != expected:
        raise CaptureError("Recorded source differs from its independently pinned evidence")
    return data


def _frames(data):
    # Decode only bytes, with pymavlink's CRC checking. No mavlink_connection,
    # socket or serial API is used, even for a malformed filename or log.
    from pymavlink.dialects.v20 import ardupilotmega as dialect

    parser = dialect.MAVLink(None)
    offset = 0
    while offset < len(data):
        if len(data) - offset < 10:
            raise CaptureError("Truncated receipt/frame in recorded telemetry")
        received = struct.unpack(">Q", data[offset : offset + 8])[0] / 1e6
        j = offset + 8
        magic = data[j]
        length = data[j + 1]
        if magic == 0xFD:
            if len(data) - j < 12:
                raise CaptureError("Truncated MAVLink 2 header")
            size = 12 + length + (13 if data[j + 2] & 1 else 0)
        elif magic == 0xFE:
            size = 8 + length
        else:
            raise CaptureError("Unexpected recorded frame boundary")
        if j + size > len(data):
            raise CaptureError("Truncated recorded frame")
        if not math.isfinite(received) or received <= 0:
            raise CaptureError("Invalid receipt UTC in recorded telemetry")
        try:
            message = parser.parse_char(data[j : j + size])
        except Exception:
            raise CaptureError("Invalid recorded MAVLink CRC/frame") from None
        if message is None or message.get_type() == "BAD_DATA":
            raise CaptureError("Invalid recorded MAVLink frame")
        yield received, message
        offset = j + size


def recorded_snapshot(path, expected_sha256, binding, *, at_utc):
    """Snapshot at a replay cut, preserving partial/unknown fields honestly.

    Binding comes from the caller's independently pinned registry, including
    recorded source kind, mission, execution and endpoint. Endpoint is metadata;
    it is never opened or installed into the operational fleet registry.
    """
    for field in ("vehicle_id", "connection_origin", "mission_id", "execution_id"):
        if (
            not isinstance(binding.get(field), str)
            or not binding[field]
            or len(binding[field]) > 256
        ):
            raise CaptureError("Missing recorded identity: " + field)
    if (
        type(binding.get("system_id")) is not int
        or not 1 <= binding["system_id"] <= 255
        or type(binding.get("component_id")) is not int
        or not 1 <= binding["component_id"] <= 255
        or binding.get("recorded_kind") not in ("REAL_SITL", "SYNTHETIC")
        or not re.fullmatch(r"[0-9a-f]{64}", binding.get("plan_sha256", ""))
    ):
        raise CaptureError("Invalid recorded vehicle binding")
    cut = utc(at_utc).timestamp()
    frames = list(_frames(_pinned_bytes(path, expected_sha256, MAX_TLOG_BYTES)))
    if not frames or cut < frames[0][0]:
        raise CaptureError("Replay cut precedes recorded telemetry")
    latest: dict[str, tuple[float, Any]] = {}
    foreign = False
    previous = None
    regressions = []
    for received, message in frames:
        # pymavlink returns a different dynamic class for every MAVLink message.
        # The base ``MAVLink_message`` stub does not expose message-specific fields.
        message = cast(Any, message)
        if previous is not None and received < previous and received <= cut:
            regressions.append(
                dict(
                    previous_receipt_s=previous, receipt_s=received, backward_s=previous - received
                )
            )
        previous = received
        if received > cut:
            continue
        kind = message.get_type()
        if (
            kind == "HEARTBEAT"
            and message.autopilot == 3
            and message.get_srcSystem() != binding["system_id"]
        ):
            foreign = True
        if (
            message.get_srcSystem() != binding["system_id"]
            or message.get_srcComponent() != binding["component_id"]
        ):
            continue
        if kind in ("HEARTBEAT", "GLOBAL_POSITION_INT", "ATTITUDE", "GPS_RAW_INT") and (
            kind not in latest or received >= latest[kind][0]
        ):
            latest[kind] = (received, message)

    def observed(kind: str, value: Callable[[Any], dict[str, Any]]) -> Field:
        row = latest.get(kind)
        if row is None:
            return UnknownField(classification="UNKNOWN", reason="MESSAGE_MISSING", message=kind)
        age = cut - row[0]
        if age > MAX_FIELD_AGE_S:
            return UnknownField(
                classification="UNKNOWN",
                reason="STALE_AT_REPLAY_CUT",
                message=kind,
                age_s=age,
            )
        return ObservedField(
            classification="OBSERVED",
            message=kind,
            received_utc=datetime.fromtimestamp(row[0], UTC).isoformat(),
            age_s=age,
            value=value(row[1]),
        )

    heartbeat = observed("HEARTBEAT", lambda m: dict(autopilot=m.autopilot, mav_type=m.type))
    identity_ok = (
        not foreign
        and heartbeat.get("value", {}).get("autopilot") == 3
        and heartbeat.get("value", {}).get("mav_type") == 2
    )
    gps = observed("GPS_RAW_INT", lambda m: dict(fix_type=m.fix_type))
    position = observed(
        "GLOBAL_POSITION_INT",
        lambda m: dict(
            latitude_deg=m.lat / 1e7,
            longitude_deg=m.lon / 1e7,
            altitudes=[
                dict(metres=m.alt / 1000.0, reference="AMSL", source="GLOBAL_POSITION_INT.alt"),
                dict(
                    metres=m.relative_alt / 1000.0,
                    reference="RELATIVE_HOME",
                    source="GLOBAL_POSITION_INT.relative_alt",
                ),
            ],
            time_boot_ms=m.time_boot_ms,
            clock_domain="VEHICLE_BOOT_MS",
        ),
    )
    attitude = observed(
        "ATTITUDE",
        lambda m: dict(
            roll_rad=m.roll,
            pitch_rad=m.pitch,
            yaw_rad=m.yaw,
            frame="NED_FRD_RADIANS",
            time_boot_ms=m.time_boot_ms,
            clock_domain="VEHICLE_BOOT_MS",
        ),
    )
    problems = []
    if regressions:
        problems.append(
            "RECEIPT_CLOCK_REGRESSION; freshness cannot be accredited across a clock step"
        )
    if not identity_ok:
        problems.append("IDENTITY_NOT_CONFIRMED")
    if gps.get("value", {}).get("fix_type", 0) < 3:
        problems.append("GPS_NOT_VALID")
    if position["classification"] == "OBSERVED":
        p = position["value"]
        if not -85 < p["latitude_deg"] < 85 or not -180 <= p["longitude_deg"] <= 180:
            problems.append("POSITION_OUT_OF_RANGE")
    else:
        problems.append("POSITION_UNAVAILABLE")
    if attitude["classification"] == "OBSERVED":
        if any(
            not math.isfinite(attitude["value"][k]) for k in ("roll_rad", "pitch_rad", "yaw_rad")
        ):
            problems.append("ATTITUDE_NOT_FINITE")
    else:
        problems.append("ATTITUDE_UNAVAILABLE")
    if position["classification"] == "OBSERVED" and attitude["classification"] == "OBSERVED":
        if (
            abs((utc(position["received_utc"]) - utc(attitude["received_utc"])).total_seconds())
            > MAX_POSE_SKEW_S
        ):
            problems.append("POSE_NOT_SYNCHRONIZED")
        boot_delta = (position["value"]["time_boot_ms"] - attitude["value"]["time_boot_ms"]) % (
            2**32
        )
        if min(boot_delta, 2**32 - boot_delta) > MAX_POSE_SKEW_S * 1000:
            problems.append("VEHICLE_BOOT_TIMES_NOT_SYNCHRONIZED")
    return dict(
        schema="safeflight.camera-telemetry/1",
        vehicle_id=binding["vehicle_id"],
        system_id=binding["system_id"],
        component_id=binding["component_id"],
        connection_origin=binding["connection_origin"],
        connection_id=None,
        connection_id_status="NOT_RECORDED; source digest identifies a recording, not a live connection UUID",
        mission_id=binding["mission_id"],
        execution_id=binding["execution_id"],
        plan_sha256=binding["plan_sha256"],
        provenance="REPLAY_RECORDED_SITL"
        if binding["recorded_kind"] == "REAL_SITL"
        else "SYNTHETIC",
        recorded_kind=binding["recorded_kind"],
        source=dict(path=Path(path).name, sha256=expected_sha256),
        clock=dict(
            domain="HOST_UTC",
            source="TLOG_RECEIPT",
            replay_at_utc=at_utc,
            receipt_regressions=regressions,
        ),
        live=False,
        heartbeat=heartbeat,
        gps=gps,
        position=position,
        attitude=attitude,
        valid_at_replay_cut=not problems,
        problems=problems,
        agl=dict(
            classification="UNKNOWN",
            reason="Neither AMSL nor RELATIVE_HOME is AGL; no verified terrain/range reference",
        ),
        camera_mount=None,
        capture_ready=False,
        capture_blockers=[*problems, "AGL_NOT_VERIFIED", "CAMERA_MOUNT_NOT_RECORDED"],
        commands_sent=0,
        execution_authorized=False,
    )


def replay_registry(path, trusted_sha256, *, at_utc):
    path = Path(path).resolve()
    registry = json.loads(_pinned_bytes(path, trusted_sha256, 256 * 1024))
    if registry.get("schema") != "safeflight.camera-replay-registry/1" or not isinstance(
        registry.get("vehicles"), list
    ):
        raise CaptureError("Unsupported replay registry")
    results = []
    systems = set()
    vehicles = set()
    for entry in registry["vehicles"]:
        binding = entry["binding"]
        target = (path.parent / entry["file"]).resolve()
        if (
            not target.is_relative_to(path.parent)
            or binding["system_id"] in systems
            or binding["vehicle_id"] in vehicles
        ):
            raise CaptureError("Replay paths/identities must be independent and contained")
        systems.add(binding["system_id"])
        vehicles.add(binding["vehicle_id"])
        results.append(recorded_snapshot(target, entry["sha256"], binding, at_utc=at_utc))
    if not 1 <= len(results) <= 64:
        raise CaptureError("Invalid number of replay vehicles")
    return results
