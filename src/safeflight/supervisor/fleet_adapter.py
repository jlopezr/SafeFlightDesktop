"""Read-only external state adapter. Never authorises, plans, or sends commands.

Version 2 adds provenance, execution/plan IDs, measurements and progress. External
claims are explicitly labelled and age independently from live MAVLink telemetry.
"""

import copy
import math
import re
import time
from datetime import UTC, datetime
from typing import Any

from safeflight.i18n import N_, t
from safeflight.supervisor.mission import validate_mission


def timestamp(value):
    if not isinstance(value, str):
        raise ValueError(t("Timestamp externo ISO 8601 obligatorio"))
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            raise ValueError()
        return parsed.timestamp()
    except ValueError:
        raise ValueError(t("Timestamp externo requiere fecha, hora y zona")) from None


def number(value, minimum=None, maximum=None):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(t("Medida externa no finita"))
    if (minimum is not None and value < minimum) or (maximum is not None and value > maximum):
        raise ValueError(t("Medida externa fuera de rango"))
    return value


class SupervisorFleetAdapter:
    def __init__(self, fleet, clock=time.time):
        self.fleet = fleet
        self.external = {}
        self.clock = clock
        self.latest_run = None
        self.latest_timestamp = None
        self.previous_runs = set()
        self.mission = None
        self.mission_summary = None
        self.observation = None
        self.observation_history = {}
        self.trace_truncated = False
        self.source_document = None

    def ingest(self, snapshot):
        if not isinstance(snapshot, dict):
            raise ValueError(t("Snapshot externo debe ser un objeto"))
        schema = snapshot.get("schema")
        if schema not in ("safeflight.supervisor-view/1", "safeflight.supervisor-view/2"):
            raise ValueError(t("Contrato de estado del supervisor desconocido"))
        version2 = schema.endswith("/2")
        received = self.clock()
        mission, mission_summary = None, None
        if "mission" in snapshot:
            mission, mission_summary = validate_mission(
                snapshot, datetime.fromtimestamp(received, UTC)
            )
        observation = None
        if "observation" in snapshot:
            from safeflight.supervisor.observation import validate_observation_view

            observation = validate_observation_view(snapshot)
        run, created = snapshot.get("run_id"), None
        if version2:
            if not isinstance(run, str) or not re.fullmatch(
                r"[A-Za-z0-9][A-Za-z0-9_.-]{0,95}", run
            ):
                raise ValueError(t("run_id externo inválido"))
            created = timestamp(snapshot.get("timestamp"))
            if created > received + 30:
                raise ValueError(t("Reloj externo adelantado"))
            if run in self.previous_runs or (
                self.latest_timestamp is not None and created <= self.latest_timestamp
            ):
                raise ValueError(t("Snapshot externo repetido o anterior al mostrado"))
        if not isinstance(snapshot.get("vehicles"), list) or len(snapshot["vehicles"]) > 64:
            raise ValueError(t("Lista externa de vehículos inválida"))
        prepared: dict[str, dict[str, Any]] = {}
        for item in snapshot["vehicles"]:
            key = item["vehicle_id"]
            if key not in self.fleet.vehicles and key != "rover":
                raise ValueError(t("Identidad externa no registrada: ") + key)
            if key in prepared:
                raise ValueError(t("Identidad externa duplicada"))
            data: dict[str, Any] = dict(
                vehicle_id=key,
                state=str(item.get("state", "UNKNOWN"))[:80],
                trajectory=copy.deepcopy(item.get("trajectory", [])),
                position=copy.deepcopy(item.get("position")),
                source="EXTERNAL_READ_ONLY",
                run_id=run,
                source_timestamp=created,
                received_at=received,
            )
            if not isinstance(data["trajectory"], list) or len(data["trajectory"]) > 10000:
                raise ValueError(t("Trayectoria externa inválida"))
            for point in data["trajectory"] + (
                [data["position"]] if data["position"] is not None else []
            ):
                number(point["lat"], -90, 90)
                number(point["lon"], -180, 180)
                if point.get("alt") is not None:
                    number(point["alt"])
            if version2:
                assert created is not None
                updated = timestamp(item.get("timestamp", snapshot["timestamp"]))
                if updated > created + 1:
                    raise ValueError(t("Vehículo posterior al snapshot externo"))
                data["source_timestamp"] = updated
                plan = item.get("plan")
                if plan is not None:
                    if (
                        not isinstance(plan, dict)
                        or not isinstance(plan.get("id"), str)
                        or not plan["id"].strip()
                    ):
                        raise ValueError(t("Identificación del plan externo inválida"))
                    if not isinstance(plan.get("sha256"), str) or not re.fullmatch(
                        r"[0-9a-f]{64}", plan["sha256"]
                    ):
                        raise ValueError(t("Hash SHA-256 de plan externo inválido"))
                data["plan"] = copy.deepcopy(plan)
                progress = item.get("progress")
                if progress is not None:
                    current, total = progress.get("waypoint_index"), progress.get("waypoint_count")
                    if (
                        type(current) is not int
                        or type(total) is not int
                        or not 0 <= current <= total <= 10000
                    ):
                        raise ValueError(t("Progreso externo inválido"))
                    if type(progress.get("finished")) is not bool:
                        raise ValueError(t("Finalización externa inválida"))
                    if progress["finished"] and current != total:
                        raise ValueError(t("Finalización externa contradice progreso"))
                data["progress"] = copy.deepcopy(progress)
                for field in ("horizontal_speed_mps", "vertical_up_mps", "relative_altitude_m"):
                    value = item.get(field)
                    if value is not None:
                        number(value, 0 if field == "horizontal_speed_mps" else None)
                    data[field] = value
                mode = item.get("mode")
                if mode is not None and mode not in (
                    "GUIDED",
                    "LAND",
                    "RTL",
                    "AUTO",
                    "LOITER",
                    "STABILIZE",
                    "UNKNOWN",
                ):
                    raise ValueError(t("Modo externo inválido"))
                armed = item.get("armed")
                if armed is not None and type(armed) is not bool:
                    raise ValueError(t("Armado externo inválido"))
                errors = item.get("errors", [])
                if (
                    not isinstance(errors, list)
                    or len(errors) > 100
                    or any(not isinstance(e, str) or len(e) > 1000 for e in errors)
                ):
                    raise ValueError(t("Errores externos inválidos"))
                data.update(mode=mode, armed=armed, errors=copy.deepcopy(errors))
            prepared[key] = data
        if observation and self.observation and run == self.latest_run:
            if observation["source_class"] != self.observation["source_class"]:
                raise ValueError("OBSERVATION_SOURCE_CHANGED_IN_SESSION")
            if any(observation[k] != self.observation[k] for k in ("mission_id", "execution_id")):
                raise ValueError("OBSERVATION_IDENTITY_CHANGED_IN_SESSION")
            bindings = {
                e["vehicle_id"]: (e["sysid"], e["component"], e["view_id"])
                for e in self.observation["vehicles"]
            }
            if any(
                e["vehicle_id"] in bindings
                and bindings[e["vehicle_id"]] != (e["sysid"], e["component"], e["view_id"])
                for e in observation["vehicles"]
            ):
                raise ValueError("OBSERVATION_BINDING_CHANGED_IN_SESSION")
            for key, data in prepared.items():
                old_plan = (self.external.get(key) or {}).get("plan")
                if old_plan and data.get("plan") and old_plan["sha256"] != data["plan"]["sha256"]:
                    raise ValueError("OBSERVATION_PLAN_CHANGED_IN_SESSION")
            before, after = self.observation.get("replay_clock"), observation.get("replay_clock")
            if bool(before) != bool(after) or (
                before
                and after
                and any(
                    before[k] != after[k]
                    for k in ("event_origin_utc", "replay_origin_utc", "speed")
                )
            ):
                raise ValueError("REPLAY_CLOCK_CHANGED_IN_SESSION")
            if before and after and timestamp(after["event_utc"]) <= timestamp(before["event_utc"]):
                raise ValueError("REPLAY_EVENT_NOT_ADVANCING")
        # Commit only after validating the entire snapshot. No local session mutates.
        if observation:
            history = copy.deepcopy(self.observation_history) if run == self.latest_run else {}
            truncated = self.trace_truncated if run == self.latest_run else False
            for e in observation["vehicles"]:
                data = prepared[e["view_id"]]
                position = data["position"]
                points = history.setdefault(e["vehicle_id"], [])
                if e["field_classes"].get("position") == "OBSERVED" and position is not None:
                    event = (
                        (observation.get("replay_clock") or {})
                        .get("vehicles_event_utc", {})
                        .get(e["vehicle_id"])
                    )
                    point = dict(
                        lat=position["lat"],
                        lon=position["lon"],
                        vehicle_receipt_utc=event,
                        publication_timestamp=data["source_timestamp"],
                    )
                    if not points or (points[-1]["lat"], points[-1]["lon"]) != (
                        point["lat"],
                        point["lon"],
                    ):
                        points.append(point)
                    if len(points) > 2000:
                        del points[:-2000]
                        truncated = True
            self.observation_history, self.trace_truncated = history, truncated
        else:
            self.observation_history, self.trace_truncated = {}, False
        self.external = prepared
        self.mission, self.mission_summary = mission, mission_summary
        self.observation = observation
        self.source_document = copy.deepcopy(snapshot) if mission or observation else None
        if version2:
            if self.latest_run is not None and run != self.latest_run:
                self.previous_runs.add(self.latest_run)
            self.latest_run, self.latest_timestamp = run, created

    def external_view(self, key):
        result = copy.deepcopy(self.external.get(key))
        if result:
            age = self.clock() - (
                result["source_timestamp"]
                if result["source_timestamp"] is not None
                else result["received_at"]
            )
            result.update(age_s=max(0, age), stale=age > 5, authenticated_live_telemetry=False)
            result["classification"] = (
                self._mission_classification()
                if self.mission
                else self.observation["source_class"]
                if self.observation
                else "OFFLINE"
            )
        return result

    def observation_view(self):
        if self.observation is None:
            return None
        result = copy.deepcopy(self.observation)
        result.update(
            run_id=self.latest_run,
            publication_timestamp=self.latest_timestamp,
            publication_age_s=max(0, self.clock() - self.latest_timestamp),
            stale=self.clock() - self.latest_timestamp > 5,
            authenticated_live_telemetry=False,
            local_authority=False,
            trace_truncated=self.trace_truncated,
        )
        clock = result.get("replay_clock") or {}
        for e in result["vehicles"]:
            data = self.external_view(e["view_id"])
            if data is None:
                raise ValueError("OBSERVATION_VIEW_MISSING_EXTERNAL_STATE")
            e.update(
                state=data["state"],
                position=data["position"],
                mode=data["mode"],
                armed=data["armed"],
                horizontal_speed_mps=data["horizontal_speed_mps"],
                vertical_up_mps=data["vertical_up_mps"],
                errors=data["errors"],
                plan=data["plan"],
                publication_timestamp=data["source_timestamp"],
                publication_age_s=data["age_s"],
                stale=data["stale"] or result["stale"],
                vehicle_event_utc=clock.get("vehicles_event_utc", {}).get(e["vehicle_id"]),
                trace=copy.deepcopy(self.observation_history.get(e["vehicle_id"], [])),
            )
        return result

    def _mission_classification(self):
        # The v1 contract explicitly has no live observation producer. A recent
        # export time or REAL_SITL data kind is never a live-channel credential.
        return (
            N_("HISTÓRICA")  # data: compared and stored; translated where shown
            if self.mission and self.mission["run_verification"] is not None
            else "OFFLINE"
        )

    def mission_view(self):
        if self.mission is None:
            return None
        result = copy.deepcopy(self.mission)
        now = self.clock()
        result.update(
            classification=self._mission_classification(),
            authenticated_live_telemetry=False,
            age_s=max(0, now - self.latest_timestamp),
            stale=now - self.latest_timestamp > 5,
            local_authority=False,
            locally_reverified_run=False,
            snapshot_timestamp=self.latest_timestamp,
        )
        for vehicle in result["vehicles"]:
            local = self.fleet.vehicles.get(vehicle["vehicle_id"])
            vehicle["local_sysid"] = local.config.system_id if local else None
            vehicle["sysid_conflict"] = (
                local is not None and local.config.system_id != vehicle["sysid"]
            )
            a = vehicle["authorization"]
            vehicle["authorization_expired"] = bool(
                vehicle["state"] == "APPROVED"
                and a["valid_until"] is not None
                and timestamp(a["valid_until"]) <= now
            )
        return result

    def view(self):
        result = []
        for key, session in self.fleet.vehicles.items():
            snap = session.manager.snapshot()
            vehicle = session.manager.link.vehicle if session.manager.link else None
            loc = vehicle.location.global_relative_frame if vehicle else None
            result.append(
                dict(
                    vehicle_id=key,
                    system_id=session.config.system_id,
                    mode=snap.mode,
                    armed=snap.armed,
                    connected=snap.connected,
                    control=session.manager.guard.state,
                    connection_id=session.connection_id,
                    timestamp=datetime.now(UTC).isoformat(),
                    position=dict(lat=loc.lat, lon=loc.lon, relative_altitude_m=loc.alt)
                    if loc
                    else None,
                    speed=session.manager.measured_speed(),
                    progress=session.manager.trajectory_controller.get_status()
                    if session.manager.trajectory_controller
                    else None,
                    error=session.fault or session.manager.last_error,
                    external=self.external_view(key),
                )
            )
        if "rover" in self.external:
            result.append(dict(vehicle_id="rover", external=self.external_view("rover")))
        return result
