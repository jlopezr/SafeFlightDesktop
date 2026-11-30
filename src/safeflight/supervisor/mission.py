"""Mission extension reader, ported from the real TFG contract, without execution dependencies.

Reference: multiagent/supervisor/safeflight_mission.py at
 ec3e16d908b679bcbc74d629e8e566c4c17dea4c. Only the strict reader and its
 constants/aggregation are reused. Local display guards are below the reader.
"""

import copy
import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any, cast

VIEW_SCHEMA = "safeflight.supervisor-view/2"

SCHEMA = "tfg.safeflight-mission/1"

STATES = ("PLANNED", "APPROVED", "ON_HOLD", "EXECUTING", "COMPLETED", "FAILED", "UNKNOWN")

AUTHORIZATION = (
    "NONE",
    "NOT_EVALUATED",
    "UNSIGNED_RECORD",
    "NOT_VERIFIED",
    "VERIFIED",
    "CONSUMED",
    "ACCEPTED_BY_RECORDED_RUN",
    "NOT_ACCEPTED_BY_RECORDED_RUN",
)

HOLD = ("NONE", "REQUESTED", "RELEASED", "ACTIVE", "INVALID", "NOT_EVALUATED")

MISSION_ID = re.compile(r"SUP-\d{8}T\d{6}Z-[0-9a-f]{10}")

EXECUTION_ID = re.compile(r"EXE-[0-9a-f]{12}")

SHA256 = re.compile(r"[0-9a-f]{64}")


class SnapshotRejected(ValueError):
    pass


def _when(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def aggregate(states) -> str:
    s = set(states)
    if not s:
        return "UNKNOWN"
    for dominant in ("FAILED", "UNKNOWN", "EXECUTING"):
        if dominant in s:
            return dominant
    if s == {"COMPLETED"}:
        return "COMPLETED"
    if "COMPLETED" in s:
        return "UNKNOWN"  # some vehicles done and others not started: no single mission state
    if "ON_HOLD" in s:
        return "ON_HOLD"
    return "APPROVED" if s == {"APPROVED"} else "PLANNED"


MISSION_KEYS = {
    "schema",
    "mission_id",
    "scenario_id",
    "manifest_sha256",
    "plan_version",
    "execution_id",
    "state",
    "data_kind",
    "planning_data_kind",
    "hold",
    "run_verification",
    "vehicles",
    "dependencies",
    "events",
    "source",
    "execution_authorized",
    "commands_sent",
    "read_only",
}

VEHICLE_KEYS = {
    "vehicle_id",
    "source_vehicle_id",
    "role",
    "vehicle_class",
    "task_id",
    "sysid",
    "sysid_source",
    "plan",
    "state",
    "state_basis",
    "source_status",
    "authorization",
}

AUTH_KEYS = {"status", "signed", "issued_at", "valid_until", "problems"}


def read(snapshot: dict, *, now: datetime | None = None) -> dict:
    """Validate a snapshot the way a mission-aware consumer must; return a display view or raise SnapshotRejected.
    Strict: unknown versions, missing or extra fields and ambiguous authorization states are rejected."""

    def need(ok, reason):
        if not ok:
            raise SnapshotRejected(reason)

    need(
        isinstance(snapshot, dict) and snapshot.get("schema") == VIEW_SCHEMA,
        "VIEW_SCHEMA_NOT_SUPPORTED",
    )
    raw_mission = snapshot.get("mission")
    need(isinstance(raw_mission, dict), "MISSION_EXTENSION_MISSING")
    # ``need`` raises on invalid data but is intentionally not a TypeGuard.
    # Make the validation boundary explicit for the remaining strict checks.
    m = cast(dict[str, Any], raw_mission)
    need(m.get("schema") == SCHEMA, f"MISSION_SCHEMA_NOT_SUPPORTED: {m.get('schema')!r}")
    need(set(m) == MISSION_KEYS, f"MISSION_FIELDS: {sorted(set(m) ^ MISSION_KEYS)}")
    need(
        m["execution_authorized"] is False and m["commands_sent"] == 0 and m["read_only"] is True,
        "SNAPSHOT_CLAIMS_AUTHORITY",
    )
    need(
        isinstance(m["mission_id"], str) and MISSION_ID.fullmatch(m["mission_id"]),
        "MISSION_ID_FORMAT",
    )
    exe = m["execution_id"]
    need(
        exe is None or (isinstance(exe, str) and EXECUTION_ID.fullmatch(exe)), "EXECUTION_ID_FORMAT"
    )
    need(snapshot.get("run_id") == (exe or m["mission_id"]), "RUN_ID_MISMATCH")
    need(
        isinstance(m["manifest_sha256"], str) and SHA256.fullmatch(m["manifest_sha256"]),
        "MANIFEST_HASH_FORMAT",
    )
    need(type(m["plan_version"]) is int and m["plan_version"] >= 1, "PLAN_VERSION")
    need(m["state"] in STATES, f"MISSION_STATE: {m['state']!r}")
    need(isinstance(m["hold"], dict) and m["hold"].get("status") in HOLD, "HOLD_STATUS")
    need(isinstance(m["events"], list) and m["events"], "EVENTS_MISSING")
    try:
        times = [_when(e["at"]) for e in m["events"]]
        snap_time = _when(snapshot["timestamp"])
    except KeyError, TypeError, ValueError:
        raise SnapshotRejected("EVENT_TIME_FORMAT") from None
    need(
        all(t.tzinfo is not None for t in times) and times == sorted(times),
        "EVENTS_NOT_ORDERED_UTC",
    )
    need(snap_time == times[-1], "SNAPSHOT_TIME_IS_NOT_THE_LAST_EVIDENCE")
    view = {v.get("vehicle_id"): v for v in snapshot.get("vehicles") or []}
    need(isinstance(m["vehicles"], list) and m["vehicles"], "VEHICLES_MISSING")
    need(len(view) == len(snapshot["vehicles"]) == len(m["vehicles"]), "VEHICLE_LISTS_DIFFER")
    sysids = [v.get("sysid") for v in m["vehicles"]]
    need(len(set(sysids)) == len(sysids), "SYSID_REPEATED")
    run_state = m["run_verification"] is not None
    if run_state:
        need(
            exe is not None and m["run_verification"].get("status") in ("VERIFIED", "NOT_VERIFIED"),
            "RUN_VERIFICATION",
        )
    out = []
    for v in m["vehicles"]:
        need(
            isinstance(v, dict) and set(v) == VEHICLE_KEYS, f"VEHICLE_FIELDS: {v.get('vehicle_id')}"
        )
        w = view.get(v["vehicle_id"])
        need(w is not None, f"VEHICLE_NOT_IN_VIEW: {v['vehicle_id']}")
        assert w is not None
        need(type(v["sysid"]) is int and 1 <= v["sysid"] <= 255, f"SYSID: {v['vehicle_id']}")
        need(
            v["state"] in STATES and w.get("state") == v["state"],
            f"VEHICLE_STATE: {v['vehicle_id']}",
        )
        plan = v["plan"]
        need(
            isinstance(plan, dict)
            and isinstance(plan.get("sha256"), str)
            and SHA256.fullmatch(plan["sha256"])
            and w.get("plan") == {"id": plan["id"], "sha256": plan["sha256"]},
            f"PLAN_BINDING: {v['vehicle_id']}",
        )
        a = v["authorization"]
        need(
            isinstance(a, dict) and set(a) == AUTH_KEYS and a["status"] in AUTHORIZATION,
            f"AUTHORIZATION_FIELDS: {v['vehicle_id']}",
        )
        st = v["state"]
        # ambiguous combinations: no state may rest on evidence it does not carry
        if st == "APPROVED":
            need(
                a["status"] == "VERIFIED"
                and a["signed"] is True
                and exe is not None
                and not run_state
                and m["hold"]["status"] != "ACTIVE"
                and a["valid_until"],
                f"AMBIGUOUS_APPROVAL: {v['vehicle_id']}",
            )
        else:
            need(
                a["status"] != "VERIFIED",
                f"VERIFIED_AUTHORIZATION_WITHOUT_APPROVED_STATE: {v['vehicle_id']}",
            )
        if st == "ON_HOLD":
            need(
                m["hold"]["status"] == "ACTIVE" and not run_state,
                f"AMBIGUOUS_HOLD: {v['vehicle_id']}",
            )
        if st in ("EXECUTING", "COMPLETED", "FAILED"):
            need(
                run_state and m["run_verification"]["status"] == "VERIFIED",
                f"STATE_WITHOUT_RUN: {v['vehicle_id']}",
            )
        if st == "COMPLETED":
            need(m["data_kind"] == "REAL_SITL", f"COMPLETION_DATA_KIND: {v['vehicle_id']}")
        if st == "PLANNED":
            need(
                not run_state
                and m["hold"]["status"] in ("NONE", "REQUESTED", "RELEASED", "NOT_EVALUATED"),
                f"AMBIGUOUS_PLANNED: {v['vehicle_id']}",
            )
        expired = bool(st == "APPROVED" and now is not None and _when(a["valid_until"]) <= now)
        out.append(
            {
                "vehicle_id": v["vehicle_id"],
                "sysid": v["sysid"],
                "state": st,
                "plan_sha256": plan["sha256"],
                "authorization": a["status"],
                "authorization_expired": expired,
            }
        )
    need(m["state"] == aggregate(v["state"] for v in m["vehicles"]), "MISSION_STATE_INCONSISTENT")
    return {
        "mission_id": m["mission_id"],
        "execution_id": exe,
        "plan_version": m["plan_version"],
        "state": m["state"],
        "data_kind": m["data_kind"],
        "vehicles": out,
        "events": len(m["events"]),
        "read_only": True,
    }


def _need(condition, reason):
    if not condition:
        raise SnapshotRejected(reason)


def _text(value, nullable=False):
    return (value is None and nullable) or (isinstance(value, str) and 0 < len(value) <= 4096)


def _strings(value):
    return isinstance(value, list) and len(value) <= 1000 and all(_text(item) for item in value)


def validate_mission(snapshot, now):
    """Reference semantics plus bounded display types; no evidence or signature IO.

    VERIFIED in a snapshot remains a producer assertion. The consumer does not
    have the original run files or an authenticated live channel. Never derive
    an operational authorization or live telemetry from this document.
    """
    try:
        summary = read(snapshot, now=now)
        m = snapshot["mission"]
        _need(
            type(m["commands_sent"]) is int and m["commands_sent"] == 0, "SNAPSHOT_CLAIMS_AUTHORITY"
        )
        provenance = snapshot.get("provenance")
        if provenance is not None:
            _need(
                isinstance(provenance, dict)
                and provenance.get("execution_authorized") is False
                and type(provenance.get("commands_sent")) is int
                and provenance["commands_sent"] == 0,
                "SNAPSHOT_CLAIMS_AUTHORITY",
            )
        _need(
            _text(m["data_kind"], True) and _text(m["planning_data_kind"], True), "DATA_KIND_FORMAT"
        )
        _need(_text(m["scenario_id"], True), "SCENARIO_ID_FORMAT")
        _need(
            isinstance(m["source"], dict)
            and set(m["source"]) == {"mission_dir", "manifest_file_sha256", "run"}
            and _text(m["source"]["mission_dir"])
            and _text(m["source"]["run"], True)
            and isinstance(m["source"]["manifest_file_sha256"], str)
            and SHA256.fullmatch(m["source"]["manifest_file_sha256"]),
            "SOURCE_FORMAT",
        )
        _need(len(m["vehicles"]) <= 64 and len(m["events"]) <= 10000, "DISPLAY_LIMIT")
        ids = [v["vehicle_id"] for v in m["vehicles"]]
        _need(len(set(ids)) == len(ids), "VEHICLE_REPEATED")
        known = set(ids) | {v["source_vehicle_id"] for v in m["vehicles"]}
        for event in m["events"]:
            _need(
                isinstance(event, dict)
                and set(event) == {"at", "kind", "vehicle_id", "status", "source"},
                "EVENT_FIELDS",
            )
            _need(
                _text(event["kind"])
                and _text(event["status"], True)
                and event["source"] in ("MANIFEST", "APPROVAL_RECORD", "PLAN_HOLD", "RUN_EVENTS")
                and (event["vehicle_id"] is None or event["vehicle_id"] in known),
                "EVENT_FORMAT",
            )
        for vehicle, view in zip(
            m["vehicles"],
            [
                next(w for w in snapshot["vehicles"] if w["vehicle_id"] == v["vehicle_id"])
                for v in m["vehicles"]
            ],
            strict=False,
        ):
            key = vehicle["vehicle_id"]
            _need(
                all(
                    _text(vehicle[k], k in ("vehicle_class", "task_id", "source_status"))
                    for k in (
                        "vehicle_id",
                        "source_vehicle_id",
                        "role",
                        "vehicle_class",
                        "task_id",
                        "source_status",
                    )
                ),
                "VEHICLE_TEXT_FIELDS: " + key,
            )
            _need(_strings(vehicle["state_basis"]), "STATE_BASIS_FORMAT: " + key)
            _need(
                vehicle["sysid_source"] in ("FLEET_DECLARATION", "RUN_BINDING"),
                "SYSID_SOURCE: " + key,
            )
            _need(
                set(vehicle["plan"]) == {"id", "sha256", "profile", "path"}
                and all(
                    _text(vehicle["plan"][k], k == "profile") for k in ("id", "profile", "path")
                ),
                "PLAN_FIELDS: " + key,
            )
            auth = vehicle["authorization"]
            _need(
                (auth["signed"] is None or type(auth["signed"]) is bool)
                and _strings(auth["problems"]),
                "AUTHORIZATION_FORMAT: " + key,
            )
            for field in ("issued_at", "valid_until"):
                if auth[field] is not None:
                    _need(
                        isinstance(auth[field], str) and _when(auth[field]).tzinfo is not None,
                        "AUTHORIZATION_TIME: " + key,
                    )
            _need(
                view.get("position") is None
                and view.get("trajectory") == []
                and all(
                    view.get(k) is None
                    for k in (
                        "progress",
                        "mode",
                        "armed",
                        "relative_altitude_m",
                        "horizontal_speed_mps",
                        "vertical_up_mps",
                    )
                ),
                "MISSION_SNAPSHOT_IS_NOT_TELEMETRY: " + key,
            )
        _need(
            isinstance(m["dependencies"], list) and len(m["dependencies"]) <= 1000,
            "DEPENDENCIES_FORMAT",
        )
        for dependency in m["dependencies"]:
            _need(
                isinstance(dependency, dict)
                and all(_text(dependency.get(k)) for k in ("task_id", "after", "condition")),
                "DEPENDENCY_FORMAT",
            )
        verification = m["run_verification"]
        if verification is not None:
            _need(
                set(verification) == {"status", "record", "checks", "failed_checks", "tool"}
                and type(verification["checks"]) is int
                and verification["checks"] >= 0
                and _strings(verification["failed_checks"])
                and _text(verification["record"])
                and _text(verification["tool"]),
                "RUN_VERIFICATION_FIELDS",
            )
            _need(
                verification["status"] != "VERIFIED" or not verification["failed_checks"],
                "RUN_VERIFICATION_CONTRADICTION",
            )
        return copy.deepcopy(m), summary
    except SnapshotRejected:
        raise
    except KeyError, TypeError, AttributeError, ValueError, StopIteration, OverflowError:
        raise SnapshotRejected("MISSION_DOCUMENT_MALFORMED") from None


def read_snapshot_file(path):
    """Read one bounded file; duplicate JSON keys/non-finite constants fail closed."""

    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise SnapshotRejected("JSON_FIELD_REPEATED: " + key)
            result[key] = value
        return result

    def constant(_):
        raise SnapshotRejected("JSON_NON_FINITE")

    with Path(path).open("rb") as source:
        data = source.read(2 * 1024 * 1024 + 1)
    if len(data) > 2 * 1024 * 1024:
        raise SnapshotRejected("SNAPSHOT_TOO_LARGE")
    return json.loads(data, object_pairs_hook=unique, parse_constant=constant)
