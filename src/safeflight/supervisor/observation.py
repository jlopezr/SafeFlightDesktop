"""Offline camera preparation from the real TFG observation view, without links.

Strict reference reader from live_observation.py at 5821eba4f, retaining 0df9012fb compatibility, plus local
bounded display checks. The independent observation reader never feeds the mission poller
or authenticate a producer. A pinned file can never establish a LIVE channel.
"""

import copy
import hashlib
import json
import math

from safeflight.camera.camera_telemetry import _pinned_bytes
from safeflight.camera.virtual_camera import CaptureError
from safeflight.supervisor.exchange import MAX_BYTES
from safeflight.supervisor.fleet_adapter import number, timestamp

VIEW_KEYS = {"schema", "run_id", "timestamp", "vehicles", "observation"}
EXT_KEYS = {
    "schema",
    "source_class",
    "live",
    "mission_id",
    "execution_id",
    "is_execution_record",
    "authority",
    "commands_sent",
    "execution_authorized",
    "vehicles",
}
EX_KEYS = {"schema", "content_sha256", "content", "live_telemetry", "authority"}
CONTENT = {
    "LIVE": "LIVE_OBSERVATION",
    "REPLAY": "REPLAY_OBSERVATION",
    "SYNTHETIC": "SYNTHETIC_OBSERVATION",
}
PROVENANCE = {"LIVE": "LIVE_MAVLINK", "REPLAY": "REPLAY_RECORDED_SITL", "SYNTHETIC": "SYNTHETIC"}


def check_replay_clock(doc):
    """Recompute the producer's clock mapping, with its 2 microsecond bound."""
    try:
        ext = doc["observation"]
        c = ext["replay_clock"]
        keys = {
            "schema",
            "publication_clock",
            "speed",
            "event_origin_utc",
            "replay_origin_utc",
            "event_utc",
            "vehicles_event_utc",
            "meaning",
        }
        if (
            ext["source_class"] != "REPLAY"
            or set(c) != keys
            or c["schema"] != "tfg.replay-clock/1"
            or c["publication_clock"] != "REPLAY_SCHEDULE"
        ):
            raise ValueError("fields, schema or source class")
        speed = number(c["speed"], 0, 100)
        if speed <= 0:
            raise ValueError("speed must be positive")
        eo, ro = timestamp(c["event_origin_utc"]), timestamp(c["replay_origin_utc"])
        event = timestamp(c["event_utc"])
        if event < eo - 2e-6:
            raise ValueError("event precedes the replay window")

        def project(value):
            return round((ro + (timestamp(value) - eo) / speed) * 1e6) / 1e6

        if abs(project(c["event_utc"]) - timestamp(doc["timestamp"])) > 2e-6:
            raise ValueError("view timestamp does not map to the original event")
        ids = [e["vehicle_id"] for e in ext["vehicles"]]
        if sorted(c["vehicles_event_utc"]) != sorted(ids):
            raise ValueError("vehicle set differs")
        if not isinstance(c["meaning"], str) or len(c["meaning"]) > 1000:
            raise ValueError("meaning")
        for item, vid in zip(doc["vehicles"], ids, strict=False):
            ev = c["vehicles_event_utc"][vid]
            t = timestamp(ev)
            if t > event + 1e-6 or t < eo - 3:
                raise ValueError("vehicle event outside replay window")
            if abs(project(ev) - timestamp(item["timestamp"])) > 2e-6:
                raise ValueError("vehicle timestamp does not map to its original event")
        return c
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError) as exc:
        raise CaptureError("REPLAY_CLOCK: " + str(exc)[:120]) from None


def parse_observation(data):
    def need(ok, why):
        if not ok:
            raise CaptureError(why)

    def unique(pairs):
        result = {}
        for key, value in pairs:
            need(key not in result, "JSON_FIELD_REPEATED")
            result[key] = value
        return result

    need(len(data) <= MAX_BYTES, "FILE_TOO_LARGE")
    try:
        doc = json.loads(
            data.decode("utf-8"),
            object_pairs_hook=unique,
            parse_constant=lambda _: (_ for _ in ()).throw(ValueError("non-finite JSON")),
        )
        ex = doc.get("exchange") if isinstance(doc, dict) else None
        need(
            isinstance(ex, dict)
            and ex.get("schema") == "tfg.safeflight-observation-exchange/1"
            and set(ex) == EX_KEYS,
            "OBSERVATION_EXCHANGE_SCHEMA",
        )
        assert ex is not None
        canonical = json.dumps(
            {k: v for k, v in doc.items() if k != "exchange"},
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        ).encode("utf-8")
        need(hashlib.sha256(canonical).hexdigest() == ex["content_sha256"], "CONTENT_HASH_MISMATCH")
        ext = validate_observation_view(doc)
        cls = ext["source_class"]
        need(
            ex["content"] == CONTENT[cls]
            and ex["live_telemetry"] is (cls == "LIVE")
            and ex["authority"] == "NONE",
            "EXCHANGE_LABELS",
        )
        return doc
    except CaptureError:
        raise
    except ValueError, TypeError, KeyError, AttributeError, RecursionError, UnicodeError:
        raise CaptureError("OBSERVATION_DOCUMENT_MALFORMED") from None


def validate_observation_view(doc):
    """Reference view checks plus bounded numeric display fields; no IO or authority."""

    def need(ok, why):
        if not ok:
            raise CaptureError(why)

    try:
        need(doc.get("schema") == "safeflight.supervisor-view/2", "VIEW_SCHEMA")
        need("mission" not in doc, "CARRIES_A_MISSION_RECORD")
        need(set(doc) - {"exchange"} == VIEW_KEYS, "VIEW_FIELDS")
        ext = doc["observation"]
        need(
            isinstance(ext, dict) and ext.get("schema") == "tfg.safeflight-observation/1",
            "EXTENSION_SCHEMA",
        )
        need(set(ext) - {"replay_clock"} == EXT_KEYS, "EXTENSION_FIELDS")
        cls = ext["source_class"]
        need(cls in CONTENT, "SOURCE_CLASS")
        need(ext["live"] is (cls == "LIVE"), "LIVE_FLAG")
        need(
            ext["authority"] == "NONE"
            and type(ext["commands_sent"]) is int
            and ext["commands_sent"] == 0
            and ext["execution_authorized"] is False
            and ext["is_execution_record"] is False,
            "CLAIMS_AUTHORITY_OR_EXECUTION",
        )
        need(
            isinstance(doc["run_id"], str) and doc["run_id"].startswith("OBS-"),
            "RUN_ID_NOT_AN_OBSERVATION_SESSION",
        )
        timestamp(doc["timestamp"])
        need(
            isinstance(ext["vehicles"], list)
            and isinstance(doc["vehicles"], list)
            and 1 <= len(ext["vehicles"]) == len(doc["vehicles"]) <= 64,
            "VEHICLE_COUNT",
        )
        ids = set()
        systems = set()
        for item, e in zip(doc["vehicles"], ext["vehicles"], strict=False):
            need(item["vehicle_id"] == e["view_id"], "VEHICLE_ORDER")
            need(
                item["state"] in ("NOT_STARTED", "RUNNING", "COMPLETED", "UNKNOWN")
                and item["state"] == e["task_state"]["value"],
                "STATE",
            )
            need(
                item["state"] != "COMPLETED"
                or (
                    cls != "SYNTHETIC"
                    and e["task_state"]["class"] == "DERIVED"
                    and e["task_event_id"] is not None
                ),
                "COMPLETED_WITHOUT_THE_COMPLETION_CONTRACT",
            )
            need(e["provenance"] == PROVENANCE[cls], "PROVENANCE")
            need(
                e["altitudes"]["agl_m"] is None
                or e["field_classes"].get("altitude_agl_m") == "OBSERVED",
                "AGL_NOT_OBSERVED",
            )
            need(e["vehicle_id"] not in ids and e["sysid"] not in systems, "DUPLICATE_IDENTITY")
            ids.add(e["vehicle_id"])
            systems.add(e["sysid"])
            need(
                type(e["sysid"]) is int
                and 1 <= e["sysid"] <= 255
                and type(e["component"]) is int
                and 1 <= e["component"] <= 255,
                "IDENTITY",
            )
            for key in ("msl_m", "relative_home_m", "agl_m"):
                if e["altitudes"][key] is not None:
                    number(e["altitudes"][key])
            if item["position"] is not None:
                number(item["position"]["lat"], -90, 90)
                number(item["position"]["lon"], -180, 180)
            if e["attitude_deg"] is not None:
                for key in ("roll", "pitch", "yaw"):
                    number(e["attitude_deg"][key])
            for name, field, maximum in (
                ("battery_percent", "battery_percent", 100),
                ("heading_deg", "heading_deg", 360),
            ):
                if name in e and e[name] is not None:
                    number(e[name], 0, maximum)
                    need(e["field_classes"].get(field) == "OBSERVED", "VALUE_NOT_OBSERVED: " + name)
            if e.get("landed_state") is not None:
                need(
                    e["landed_state"] in ("UNDEFINED", "ON_GROUND", "IN_AIR", "TAKEOFF", "LANDING")
                    and e["field_classes"].get("landed_state") == "OBSERVED",
                    "LANDED_STATE",
                )
        if "replay_clock" in ext:
            check_replay_clock(doc)
        return copy.deepcopy(ext)
    except CaptureError:
        raise
    except ValueError, TypeError, KeyError, AttributeError, RecursionError, UnicodeError:
        raise CaptureError("OBSERVATION_DOCUMENT_MALFORMED") from None


def recorded_observation_inputs(path, trusted_sha256, *, now_utc):
    """Preserve the observation extension for future camera input, offline only.

    A document's source class is a producer claim, not proof of present reception.
    The view has no per-field receipt times, camera mount or connection UUID;
    none is manufactured. capture_ready remains false, including claimed AGL.
    """
    doc = parse_observation(_pinned_bytes(path, trusted_sha256, MAX_BYTES))
    ext = doc["observation"]
    if ext["source_class"] == "LIVE":
        raise CaptureError("A pinned file cannot accredit LIVE reception")
    result = []
    for item, e in zip(doc["vehicles"], ext["vehicles"], strict=False):
        age = timestamp(now_utc) - timestamp(item["timestamp"])
        classes = e["field_classes"]
        if age < -30:
            raise CaptureError("Observation timestamp is in the future")
        result.append(
            dict(
                vehicle_id=e["vehicle_id"],
                view_id=e["view_id"],
                system_id=e["sysid"],
                component_id=e["component"],
                connection_origin="TFG observation session " + doc["run_id"],
                connection_id=None,
                mission_id=ext["mission_id"],
                execution_id=ext["execution_id"],
                plan=copy.deepcopy(item["plan"]),
                source_class=ext["source_class"],
                provenance=e["provenance"],
                authenticated_live_telemetry=False,
                clock=dict(
                    domain="HOST_UTC",
                    source="TLOG_RECEIPT"
                    if ext["source_class"] == "REPLAY"
                    else "DECLARED_SCENARIO",
                    latest_receipt_utc=(ext.get("replay_clock") or {})
                    .get("vehicles_event_utc", {})
                    .get(e["vehicle_id"], item["timestamp"]),
                    publication_utc=item["timestamp"],
                    per_field_receipt_utc=None,
                ),
                replay_clock=copy.deepcopy(ext.get("replay_clock")),
                age_s=max(0, age),
                stale=age > 5,
                field_classes=copy.deepcopy(classes),
                position=copy.deepcopy(item["position"])
                if classes.get("position") == "OBSERVED"
                else None,
                altitudes=copy.deepcopy(e["altitudes"]),
                attitude_radians={k: math.radians(v) for k, v in e["attitude_deg"].items()}
                if e["attitude_deg"] is not None and classes.get("attitude_deg") == "OBSERVED"
                else None,
                attitude_frame="NED_FRD_RADIANS",
                link=copy.deepcopy(e["link"]),
                observation_event_id=e["observation_event_id"],
                task_event_id=e["task_event_id"],
                source_sha256=trusted_sha256,
                camera_mount=None,
                capture_ready=False,
                capture_blockers=[
                    "PER_FIELD_RECEIPT_TIMES_AND_SYNC_NOT_EXPORTED",
                    "CAMERA_MOUNT_NOT_RECORDED",
                    "AGL_NOT_LOCALLY_VERIFIED",
                ],
                commands_sent=0,
                execution_authorized=False,
            )
        )
    return result


# Reference relation from observation_replay.py at 44b3ed2b698292fb9b84ea8b661de356a1b95be8.
RELATION = "tfg.safeflight-document-relation/1"


def document_relation(current: dict, observation: dict) -> dict:
    """How the mission document (current.json) and the observation (observation.json) relate, vehicle by vehicle.

    Both documents must already have passed their readers. They answer different questions: the mission record says
    what the verified run recorded; the observation says what the link showed, and accredits COMPLETED only from the
    coordinator's RESULT with a trusted completion report. So "record COMPLETED, observation not" is an expected
    difference with an explanation (RECORD_ONLY), never a contradiction; "observation COMPLETED, record not" is one."""
    m, ext = current["mission"], observation["observation"]
    out = {
        "schema": RELATION,
        "mission_id": m["mission_id"],
        "execution_id": m["execution_id"],
        "observation_source_class": ext["source_class"],
        "observation_live": ext["live"],
        "observation_event_utc": (ext.get("replay_clock") or {}).get(
            "event_utc", observation["timestamp"]
        ),
        "mission_record_content": current["exchange"]["content"],
        "vehicles": {},
    }
    if (m["mission_id"], m["execution_id"]) != (ext["mission_id"], ext["execution_id"]):
        out["status"] = "UNRELATED"
        out["reason"] = "different mission or execution: show them apart, never joined"
        return out
    observed = {
        e["vehicle_id"]: (e, item)
        for e, item in zip(ext["vehicles"], observation["vehicles"], strict=False)
    }
    problems = []
    for rv in m["vehicles"]:
        vid = rv["source_vehicle_id"]
        rec = {
            "vehicle_id": vid,
            "view_id": rv["vehicle_id"],
            "sysid": rv["sysid"],
            "mission_record": {"state": rv["state"], "basis": rv.get("state_basis", [])},
        }
        if vid not in observed:
            rec.update(
                relation="NOT_OBSERVED",
                explanation="no observation of this vehicle at this instant",
            )
            out["vehicles"][vid] = rec
            continue
        e, item = observed[vid]
        if (
            e["sysid"] != rv["sysid"]
            or (item.get("plan") or {}).get("sha256") != rv["plan"]["sha256"]
            or e["view_id"] != rv["vehicle_id"]
        ):
            problems.append(vid)
            rec.update(
                relation="IDENTITY_MISMATCH",
                explanation="SYSID, view id or plan differ between the documents",
            )
            out["vehicles"][vid] = rec
            continue
        ts_ = e["task_state"]
        rec["observation"] = {"state": ts_["value"], "class": ts_["class"], "rule": ts_["rule"]}
        record_done, observed_done = rv["state"] == "COMPLETED", ts_["value"] == "COMPLETED"
        if observed_done and not record_done:
            problems.append(vid)
            rec.update(
                relation="CONTRADICTION",
                explanation="the observation accredits a completion the verified record does not have",
            )
        elif observed_done:
            rec.update(relation="AGREE", explanation="both accredit the completion")
        elif record_done:
            rec.update(
                relation="RECORD_ONLY",
                explanation="the verified run record says COMPLETED; the observation does not accredit it "
                f"({ts_['rule']}): it needs the coordinator RESULT with a trusted completion "
                "report, or the observed instant is earlier",
            )
        else:
            rec.update(
                relation="NO_COMPLETION_CLAIM", explanation="neither document claims a completion"
            )
        out["vehicles"][vid] = rec
    out["status"] = "INCONSISTENT" if problems else "RELATED"
    if problems:
        out["reason"] = f"identity or completion disagreement for {sorted(problems)}"
    return out
