"""Reader of SITL execution results (contract ``safeflight.sitl-result`` v1).

A result is written by the SITL executor after running ONE ``.plan`` on ONE
simulated vehicle. SafeFlight only accepts it for the mission it describes:
the SHA-256 of the imported ``.plan`` must match, the vehicle must match and
every referenced evidence file must be present next to the result with the
declared SHA-256. Contract: ``shared/protocols/sitl-result-contract.md``.

Two independent questions are answered:

Integrity (checked here): is the result well formed, about this exact plan and
vehicle, and are its evidence files the ones it declares?
  * REJECTED    -> ignored (other mission or vehicle, modified evidence,
                   malformed or contradictory content).
  * UNVERIFIED  -> consistent but not enough (missing evidence, transformed
                   plan, inconclusive...).
  * passed / failed -> an intact result with a pass / fail verdict.

Provenance (NOT provable from the file): did a trusted SITL executor really
produce it? Hashes do not answer this, and ``synthetic`` is just a field that
anyone can edit. Only results whose provenance is verified by the
``verify_provenance`` hook (HMAC receipts, ``safeflight.safety.sitl_trust``) change the
mission status; without key or receipt an intact result is shown as
"evidencias íntegras, procedencia no verificada" and the mission stays pending.
Synthetic results never change the mission status, even with a valid receipt.

A result never authorises anything on a real vehicle: it is display-only
input and there is no path from here to CommandGuard or the MAVLink link.

Pure logic (no Flet), so it can be unit-tested.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import TypeGuard

from safeflight.i18n import t
from safeflight.mission import mission_plan as mp

SCHEMA_ID = "safeflight.sitl-result"
SUPPORTED_VERSIONS = {1}

EXECUTION_STATUSES = {"completed", "aborted", "failed", "timeout"}
VERDICTS = {"pass", "fail", "inconclusive"}
CRITERION_RESULTS = {"pass", "fail", "not_evaluated"}
EVIDENCE_KINDS = {
    "dataflash_log",
    "tlog",
    "mission_readback",
    "executed_plan",
    "simulator_log",
    "executor_log",
    "video",
    "screenshot",
    "other",
}
VEHICLES = {mp.ARDUCOPTER, mp.ARDUROVER}

# Outcomes. Only VALIDATED and FAILED (trusted, non-synthetic) change the mission status.
VALIDATED = "VALIDATED"
FAILED = "FAILED"
UNTRUSTED_PASS = "UNTRUSTED_PASS"
UNTRUSTED_FAIL = "UNTRUSTED_FAIL"
SYNTHETIC_PASS = "SYNTHETIC_PASS"
SYNTHETIC_FAIL = "SYNTHETIC_FAIL"
UNVERIFIED = "UNVERIFIED"
RESULT_REJECTED = "REJECTED"

OUTCOME_LABELS = {
    VALIDATED: t("Resultado SITL de confianza: misión superada"),
    FAILED: t("Resultado SITL de confianza: misión NO superada"),
    UNTRUSTED_PASS: t("Resultado importado: evidencias íntegras, procedencia no verificada (pass)"),
    UNTRUSTED_FAIL: t("Resultado importado: evidencias íntegras, procedencia no verificada (fail)"),
    SYNTHETIC_PASS: t("Prueba sintética superada: no es una validación SITL"),
    SYNTHETIC_FAIL: t("Prueba sintética no superada: no es una validación SITL"),
    UNVERIFIED: t("Resultado SITL insuficiente: la misión sigue pendiente"),
    RESULT_REJECTED: t("Resultado SITL rechazado"),
}

# verify_provenance(assessment, result_bytes, base_dir) -> (True, note) only for an authenticated
# result; anything else (False, other types, exceptions) leaves it unverified. See safeflight.safety.sitl_trust.
ProvenanceVerifier = Callable[["SitlAssessment", bytes, Path | None], tuple[bool, str]]

# Criteria that must be present and "pass" for a result to validate a mission.
REQUIRED_CRITERIA = ("mission_readback_match", "all_waypoints_reached", "mission_end_reached")

# Evidence check states.
EV_OK = "ok"
EV_MISSING = "missing"
EV_MISMATCH = "mismatch"
EV_BAD_PATH = "invalid_path"
EV_NOT_CHECKED = "not_checked"

_SHA256 = re.compile(r"^[0-9a-f]{64}$")


@dataclass(frozen=True)
class EvidenceCheck:
    path: str
    kind: str
    sha256: str
    state: str
    detail: str = ""


@dataclass
class SitlAssessment:
    source_name: str = ""
    result_sha256: str = ""
    run_id: str = ""
    group_id: str | None = None
    synthetic: bool = False
    vehicle: str | None = None
    vehicle_id: str = ""
    created_at: str = ""
    simulator: str = ""
    execution_status: str = ""
    verdict: str = ""
    verdict_reasons: list[str] = field(default_factory=list)
    transformed: bool = False
    transformations: list[str] = field(default_factory=list)
    executed_plan_sha256: str = ""
    criteria: list[dict] = field(default_factory=list)
    metrics: dict[str, dict] = field(default_factory=dict)
    evidence: list[EvidenceCheck] = field(default_factory=list)
    rejections: list[str] = field(default_factory=list)  # result is ignored
    pending_reasons: list[str] = field(default_factory=list)  # consistent but not enough
    provenance_verified: bool = False  # set only by a verifier
    provenance_note: str = t("procedencia no comprobada")

    @property
    def outcome(self) -> str:
        if self.rejections:
            return RESULT_REJECTED
        if self.verdict == "fail":
            failed = True
        elif self.pending_reasons:
            return UNVERIFIED
        else:
            failed = False
        if self.synthetic:
            return SYNTHETIC_FAIL if failed else SYNTHETIC_PASS
        if not self.provenance_verified:
            return UNTRUSTED_FAIL if failed else UNTRUSTED_PASS
        return FAILED if failed else VALIDATED


def mission_status(plan: mp.MissionPlan, assessment: SitlAssessment | None = None) -> str:
    """Combined status. Only trusted, non-synthetic results change it; AWAITING_FIELD_AUTH is
    never reached from an imported file."""
    if plan.errors:
        return mp.REJECTED
    if assessment is None:
        return mp.PENDING
    if assessment.outcome == VALIDATED:
        return mp.SIM_VALIDATED
    if assessment.outcome == FAILED:
        return mp.REJECTED
    return mp.PENDING


# -- helpers -----------------------------------------------------------------------
def _is_sha(value: object) -> TypeGuard[str]:
    return isinstance(value, str) and bool(_SHA256.match(value))


def _is_time(value: object) -> TypeGuard[str]:
    if not isinstance(value, str) or not value.endswith("Z"):
        return False
    try:
        datetime.fromisoformat(value[:-1] + "+00:00")
        return True
    except ValueError:
        return False


def _number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _nonempty_str(value: object) -> TypeGuard[str]:
    return isinstance(value, str) and value.strip() != ""


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _resolve_evidence(base_dir: Path, rel: str) -> Path | None:
    """Relative POSIX path inside the result directory, or None."""
    if not _nonempty_str(rel) or "\\" in rel or ":" in rel:
        return None
    pure = PurePosixPath(rel)
    if pure.is_absolute() or ".." in pure.parts:
        return None
    base = base_dir.resolve()
    target = (base / Path(*pure.parts)).resolve()
    return target if target.is_relative_to(base) and target != base else None


# -- reading -------------------------------------------------------------------------
def load_result(
    path, plan: mp.MissionPlan, verify_provenance: ProvenanceVerifier | None = None
) -> SitlAssessment:
    path = Path(path)
    return assess(
        path.read_bytes(),
        plan,
        base_dir=path.parent,
        source_name=path.name,
        verify_provenance=verify_provenance,
    )


def assess(
    data: bytes,
    plan: mp.MissionPlan,
    base_dir: Path | None = None,
    source_name: str = "",
    verify_provenance: ProvenanceVerifier | None = None,
) -> SitlAssessment:
    """Never raises for bad content. ``base_dir`` is where evidence paths are resolved;
    without it (web mode) evidence cannot be verified and the result stays UNVERIFIED.
    ``verify_provenance`` is consulted only for intact, non-synthetic results."""
    a = _assess(data, plan, base_dir, source_name)
    if a.rejections:
        a.provenance_note = t("no comprobada: resultado rechazado")
    elif a.synthetic:
        a.provenance_note = t("no aplicable: resultado sintético")
    elif verify_provenance is None:
        a.provenance_note = t("sin verificador de procedencia")
    else:
        try:
            outcome = verify_provenance(a, data, base_dir)
        except Exception as exc:
            outcome = (False, t("error del verificador ({name__})", name__=type(exc).__name__))
        if isinstance(outcome, tuple) and len(outcome) == 2 and outcome[0] is True:
            a.provenance_verified, a.provenance_note = True, str(outcome[1])
        else:
            note = (
                outcome[1]
                if isinstance(outcome, tuple) and len(outcome) == 2
                else t("respuesta no válida")
            )
            a.provenance_note = t("no verificada: {note}", note=note)
    return a


def _assess(
    data: bytes, plan: mp.MissionPlan, base_dir: Path | None, source_name: str
) -> SitlAssessment:
    a = SitlAssessment(source_name=source_name, result_sha256=hashlib.sha256(data).hexdigest())
    reject = a.rejections.append
    pending = a.pending_reasons.append

    try:
        doc = json.loads(data.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError) as exc:
        reject(t("No es un JSON válido ({exc}).", exc=exc))
        return a
    if not isinstance(doc, dict) or doc.get("schema") != SCHEMA_ID:
        reject(t('No es un resultado SITL (falta "schema": "{SCHEMA_ID}").', SCHEMA_ID=SCHEMA_ID))
        return a
    if doc.get("schema_version") not in SUPPORTED_VERSIONS:
        reject(t("Versión de esquema no soportada: {get!r}.", get=doc.get("schema_version")))
        return a

    run_id = doc.get("run_id")
    a.run_id = run_id if _nonempty_str(run_id) else ""
    if not a.run_id:
        reject(t("Falta run_id."))
    a.group_id = doc.get("group_id") if _nonempty_str(doc.get("group_id")) else None
    if not isinstance(doc.get("synthetic"), bool):
        reject(t("Falta synthetic (true/false)."))
    # Synthetic results go through the same checks (that is what fixtures test) and are
    # always labelled as such in the UI; the physical phase must refuse them.
    a.synthetic = doc.get("synthetic") is True
    created_at = doc.get("created_at")
    a.created_at = created_at if _is_time(created_at) else ""
    if not a.created_at:
        reject(t("created_at debe ser una fecha ISO-8601 en UTC terminada en Z."))
    producer = doc.get("producer")
    if not isinstance(producer, dict) or not _nonempty_str(producer.get("name")):
        reject(t("Falta producer.name (ejecutor que generó el resultado)."))

    _check_vehicle(doc.get("vehicle"), plan, a, reject)
    _check_mission(doc.get("mission"), plan, a, reject, pending)
    _check_environment(doc.get("environment"), a, reject)
    _check_execution(doc.get("execution"), doc.get("verdict"), a, reject)
    _check_criteria(doc.get("criteria"), a, reject, pending)
    _check_metrics(doc.get("metrics"), a, reject)
    _check_evidence(doc.get("evidence"), base_dir, a, reject, pending)

    if plan.errors:
        pending(t("La misión importada tiene errores propios: un resultado no puede validarla."))
    return a


def _check_vehicle(vehicle, plan, a, reject):
    if not isinstance(vehicle, dict):
        reject(t("Falta la sección vehicle."))
        return
    a.vehicle = vehicle.get("vehicle")
    a.vehicle_id = vehicle.get("vehicle_id") if _nonempty_str(vehicle.get("vehicle_id")) else ""
    if not a.vehicle_id:
        reject(t("Falta vehicle.vehicle_id."))
    if vehicle.get("autopilot") != "ArduPilot":
        reject(
            t(
                "Autopiloto del resultado no soportado: {get!r} (se espera ArduPilot).",
                get=vehicle.get("autopilot"),
            )
        )
    if a.vehicle not in VEHICLES:
        reject(t("Vehículo del resultado no soportado: {vehicle!r}.", vehicle=a.vehicle))
    elif plan.vehicle != a.vehicle:
        reject(
            t(
                "El resultado es de {vehicle} y la misión importada es de {value}.",
                vehicle=a.vehicle,
                value=plan.vehicle or t("otro vehículo"),
            )
        )


def _check_mission(mission, plan, a, reject, pending):
    if not isinstance(mission, dict):
        reject(t("Falta la sección mission."))
        return
    source = mission.get("source_plan_sha256")
    executed = mission.get("executed_plan_sha256")
    if not _is_sha(source) or not _is_sha(executed):
        reject(
            t(
                "source_plan_sha256 y executed_plan_sha256 deben ser SHA-256 en hexadecimal minúscula."
            )
        )
        return
    if source != plan.sha256:
        assert isinstance(source, str)
        reject(
            t(
                "El resultado corresponde a otra misión (sha256 {value}…, importada {value2}…).",
                value=source[:12],
                value2=plan.sha256[:12],
            )
        )
        return
    transformed = mission.get("transformed")
    transformations = mission.get("transformations") or []
    if not isinstance(transformed, bool) or not isinstance(transformations, list):
        reject(t("mission.transformed debe ser true/false y mission.transformations una lista."))
        return
    a.transformed = transformed
    a.executed_plan_sha256 = executed
    a.transformations = [
        str(item.get("description", item)) if isinstance(item, dict) else str(item)
        for item in transformations
    ]
    if not transformed and executed != source:
        reject(t("El plan ejecutado difiere del importado pero transformed es false."))
    elif transformed and executed == source:
        reject(t("transformed es true pero el plan ejecutado es idéntico al importado."))
    elif transformed and not transformations:
        reject(t("transformed es true pero no se describen las transformaciones."))
    elif transformed:
        pending(
            t(
                "El ejecutor transformó el plan antes de simularlo: el resultado no corresponde exactamente a la misión importada."
            )
        )


def _check_environment(env, a, reject):
    if not isinstance(env, dict) or not _nonempty_str(env.get("simulator")):
        reject(t("Falta environment.simulator."))
        return
    a.simulator = env["simulator"]
    for key in ("ardupilot_version",):
        if not _nonempty_str(env.get(key)):
            reject(t("Falta environment.{key}.", key=key))


def _check_execution(execution, verdict, a, reject):
    if not isinstance(execution, dict) or execution.get("status") not in EXECUTION_STATUSES:
        reject(t("execution.status debe ser uno de {sorted}.", sorted=sorted(EXECUTION_STATUSES)))
        return
    a.execution_status = execution["status"]
    for key in ("started_at", "finished_at"):
        if not _is_time(execution.get(key)):
            reject(t("execution.{key} debe ser una fecha ISO-8601 en UTC terminada en Z.", key=key))
    if a.execution_status != "completed" and not _nonempty_str(execution.get("failure_reason")):
        reject(t("Una ejecución no completada debe indicar execution.failure_reason."))

    if not isinstance(verdict, dict) or verdict.get("result") not in VERDICTS:
        reject(t("verdict.result debe ser uno de {sorted}.", sorted=sorted(VERDICTS)))
        return
    a.verdict = verdict["result"]
    reasons = verdict.get("reasons") or []
    a.verdict_reasons = [str(r) for r in reasons] if isinstance(reasons, list) else []
    if a.verdict != "pass" and not a.verdict_reasons:
        reject(t("Un veredicto fail/inconclusive debe indicar el motivo (verdict.reasons)."))
    if a.verdict == "pass" and a.execution_status != "completed":
        reject(t("Veredicto pass con una ejecución no completada: resultado contradictorio."))


def _check_criteria(criteria, a, reject, pending):
    if not isinstance(criteria, list):
        reject(t("criteria debe ser una lista."))
        return
    for c in criteria:
        if not (
            isinstance(c, dict)
            and _nonempty_str(c.get("id"))
            and c.get("result") in CRITERION_RESULTS
        ):
            reject(t("Criterio mal formado: {c!r}.", c=c))
            return
        a.criteria.append(c)
    if a.verdict == "pass":
        failed = [c["id"] for c in a.criteria if c["result"] == "fail"]
        if failed:
            reject(t("Veredicto pass con criterios fallidos: {join}.", join=", ".join(failed)))
        passed = {c["id"] for c in a.criteria if c["result"] == "pass"}
        missing = [c for c in REQUIRED_CRITERIA if c not in passed]
        if missing:
            pending(
                t("Criterios obligatorios no superados o ausentes: ") + ", ".join(missing) + "."
            )
    if a.verdict == "inconclusive":
        pending(t("Veredicto inconcluso: ") + "; ".join(a.verdict_reasons))


def _check_metrics(metrics, a, reject):
    if not isinstance(metrics, dict):
        reject(t("metrics debe ser un objeto {nombre: {value, unit}}."))
        return
    for name, m in metrics.items():
        if not (isinstance(m, dict) and _number(m.get("value")) and isinstance(m.get("unit"), str)):
            reject(t("Métrica mal formada: {name}.", name=name))
            return
        a.metrics[name] = m


def _check_evidence(evidence, base_dir, a, reject, pending):
    if not isinstance(evidence, list) or not evidence:
        pending(t("El resultado no referencia ninguna evidencia."))
        return
    for ev in evidence:
        if not isinstance(ev, dict):
            reject(t("Evidencia mal formada."))
            continue
        rel, kind, digest = ev.get("path"), ev.get("kind"), ev.get("sha256")
        if (
            not isinstance(rel, str)
            or not isinstance(kind, str)
            or kind not in EVIDENCE_KINDS
            or not _is_sha(digest)
        ):
            reject(t("Evidencia {rel!r}: kind o sha256 no válidos.", rel=rel))
            continue
        if base_dir is None:
            a.evidence.append(EvidenceCheck(str(rel), kind, digest, EV_NOT_CHECKED))
            continue
        target = _resolve_evidence(Path(base_dir), rel)
        if target is None:
            a.evidence.append(
                EvidenceCheck(
                    str(rel),
                    kind,
                    digest,
                    EV_BAD_PATH,
                    t("ruta fuera del directorio del resultado"),
                )
            )
            reject(
                t(
                    "Evidencia {rel!r}: la ruta debe ser relativa y estar dentro del directorio del resultado.",
                    rel=rel,
                )
            )
            continue
        if not target.is_file():
            a.evidence.append(EvidenceCheck(rel, kind, digest, EV_MISSING, t("no disponible")))
            continue
        actual = sha256_file(target)
        if actual != digest:
            a.evidence.append(
                EvidenceCheck(
                    rel, kind, digest, EV_MISMATCH, t("sha256 real {value}…", value=actual[:12])
                )
            )
            reject(t("Evidencia {rel} modificada: su sha256 no coincide.", rel=rel))
            continue
        a.evidence.append(EvidenceCheck(rel, kind, digest, EV_OK))

    # A copy of the executed plan, when attached, must be exactly the declared one.
    for e in a.evidence:
        if (
            e.kind == "executed_plan"
            and a.executed_plan_sha256
            and e.sha256 != a.executed_plan_sha256
        ):
            reject(
                t(
                    "La evidencia {path} no es el plan ejecutado declarado (executed_plan_sha256).",
                    path=e.path,
                )
            )
    missing = [e.path for e in a.evidence if e.state in (EV_MISSING, EV_NOT_CHECKED)]
    if missing:
        pending(t("Evidencias no verificables: ") + ", ".join(missing) + ".")
