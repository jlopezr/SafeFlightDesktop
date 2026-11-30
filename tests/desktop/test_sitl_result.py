"""SITL result contract: a result only validates the exact mission and vehicle it describes.

All results used here are SYNTHETIC fixtures (``"synthetic": true``); none comes
from a Gazebo/SITL run.
"""

import hashlib
import json
import shutil
from pathlib import Path

import pytest

from safeflight.mission import mission_plan as mp
from safeflight.mission import sitl_result as sr

FIXTURES = Path(__file__).parent / "fixtures"
COPTER_PLAN = FIXTURES / "missions" / "arducopter_agent_export.plan"
ROVER_PLAN = FIXTURES / "missions" / "ardurover_waypoints.plan"
SCHEMA = Path(__file__).parents[2] / "shared" / "schemas" / "sitl-result.schema.json"


@pytest.fixture
def copter():
    return mp.load_plan(COPTER_PLAN)


@pytest.fixture
def case(tmp_path):
    """Copy of a fixture directory that a test may modify; returns (dir, result dict, save)."""

    def make(name="arducopter_pass"):
        d = tmp_path / name
        shutil.copytree(FIXTURES / "sitl" / name, d)
        doc = json.loads((d / "result.json").read_text(encoding="utf-8"))

        def save():
            (d / "result.json").write_text(json.dumps(doc), encoding="utf-8")
            return d / "result.json"

        return d, doc, save

    return make


def rejected_with(a, text):
    return a.outcome == sr.RESULT_REJECTED and any(text in r for r in a.rejections)


# -- fixtures as shipped ---------------------------------------------------------------
def test_fixtures_are_marked_synthetic():
    for result in (FIXTURES / "sitl").glob("*/result.json"):
        doc = json.loads(result.read_text(encoding="utf-8"))
        assert doc["synthetic"] is True and doc["run_id"].startswith("synthetic-")
        for ev in doc["evidence"]:
            assert b"SYNTHETIC" in (result.parent / ev["path"]).read_bytes()


def trusted(a, data, base_dir):
    """Stand-in for an authenticated provenance check (see test_sitl_trust.py for HMAC)."""
    return True, "test"


def test_synthetic_pass_is_only_a_reader_test(copter):
    a = sr.load_result(FIXTURES / "sitl" / "arducopter_pass" / "result.json", copter)
    assert a.rejections == [] and a.pending_reasons == []
    assert a.synthetic
    assert all(e.state == sr.EV_OK for e in a.evidence) and len(a.evidence) == 2
    assert a.metrics["duration_s"] == {"value": 130.0, "unit": "s"}
    assert a.outcome == sr.SYNTHETIC_PASS
    assert sr.mission_status(copter, a) == mp.PENDING


def test_synthetic_result_never_validates_even_with_a_trusted_verifier(copter):
    a = sr.load_result(FIXTURES / "sitl" / "arducopter_pass" / "result.json", copter, trusted)
    assert not a.provenance_verified
    assert a.outcome == sr.SYNTHETIC_PASS and sr.mission_status(copter, a) == mp.PENDING


def test_synthetic_fail_does_not_reject_the_mission(copter):
    a = sr.load_result(FIXTURES / "sitl" / "arducopter_fail" / "result.json", copter)
    assert a.outcome == sr.SYNTHETIC_FAIL
    assert sr.mission_status(copter, a) == mp.PENDING
    assert "Waypoint 3" in a.verdict_reasons[0]


def test_rover_synthetic_result_is_read():
    rover = mp.load_plan(ROVER_PLAN)
    a = sr.load_result(FIXTURES / "sitl" / "ardurover_pass" / "result.json", rover)
    assert a.outcome == sr.SYNTHETIC_PASS and a.vehicle == mp.ARDUROVER


# -- provenance ----------------------------------------------------------------------------
def test_flipping_synthetic_to_false_gives_an_untrusted_result(case, copter):
    _d, doc, save = case()
    doc["synthetic"] = False
    a = sr.load_result(save(), copter)  # Desktop wires no verifier today
    assert a.rejections == [] and not a.provenance_verified
    assert a.outcome == sr.UNTRUSTED_PASS
    assert "procedencia no verificada" in sr.OUTCOME_LABELS[a.outcome]
    assert sr.mission_status(copter, a) == mp.PENDING


def test_untrusted_fail_does_not_change_the_mission(case, copter):
    _d, doc, save = case("arducopter_fail")
    doc["synthetic"] = False
    a = sr.load_result(save(), copter)
    assert a.outcome == sr.UNTRUSTED_FAIL and sr.mission_status(copter, a) == mp.PENDING


def test_only_trusted_real_results_change_the_mission_status(case, copter):
    _d, doc, save = case()
    doc["synthetic"] = False
    a = sr.load_result(save(), copter, trusted)
    assert a.outcome == sr.VALIDATED and sr.mission_status(copter, a) == mp.SIM_VALIDATED
    _d, doc, save = case("arducopter_fail")
    doc["synthetic"] = False
    a = sr.load_result(save(), copter, trusted)
    assert a.outcome == sr.FAILED and sr.mission_status(copter, a) == mp.REJECTED


def test_verifier_is_not_consulted_for_rejected_or_synthetic_results(case, copter):
    calls = []

    def spy(*args):
        calls.append(args)
        return True, "spy"

    d, doc, save = case()
    sr.load_result(save(), copter, spy)  # synthetic
    doc["synthetic"] = False
    with open(d / "evidence" / "executor.log", "ab") as f:
        f.write(b"edited\n")
    a = sr.load_result(save(), copter, spy)  # tampered evidence
    assert calls == [] and a.outcome == sr.RESULT_REJECTED


@pytest.mark.parametrize(
    "verifier",
    [
        lambda *a: True,
        lambda *a: "yes",
        lambda *a: (1, "x"),
        lambda *a: ("yes", "x"),
        lambda *a: 1 / 0,
        lambda *a: None,
    ],
)
def test_only_an_explicit_true_from_the_verifier_counts(case, copter, verifier):
    _d, doc, save = case()
    doc["synthetic"] = False
    a = sr.load_result(save(), copter, verifier)
    assert not a.provenance_verified and a.outcome == sr.UNTRUSTED_PASS


def test_verifier_receives_the_exact_result_bytes(case, copter):
    _d, doc, save = case()
    doc["synthetic"] = False
    path = save()
    seen = {}
    sr.load_result(
        path, copter, lambda a, data, base: seen.update(data=data, base=base) or (True, "x")
    )
    assert seen["data"] == path.read_bytes() and seen["base"] == path.parent


def test_without_result_the_mission_stays_pending(copter):
    assert sr.mission_status(copter, None) == mp.PENDING


def test_import_never_reaches_field_authorisation(copter):
    a = sr.load_result(FIXTURES / "sitl" / "arducopter_pass" / "result.json", copter)
    assert sr.mission_status(copter, a) != mp.AWAITING_FIELD_AUTH


# -- correspondence ----------------------------------------------------------------------
def test_result_of_another_mission_is_rejected():
    rover = mp.load_plan(ROVER_PLAN)
    a = sr.load_result(FIXTURES / "sitl" / "arducopter_pass" / "result.json", rover)
    assert rejected_with(a, "otra misión")
    assert sr.mission_status(rover, a) == mp.PENDING


def test_one_byte_change_in_the_plan_breaks_correspondence(case):
    _d, _doc, save = case()
    edited = COPTER_PLAN.read_bytes().replace(b'"Altitude": 5.0', b'"Altitude": 5.1', 1)
    plan = mp.parse_plan_bytes(edited)
    assert plan.errors == []
    assert rejected_with(sr.load_result(save(), plan), "otra misión")


def test_result_for_another_vehicle_is_rejected(case, copter):
    _d, doc, save = case()
    doc["vehicle"]["vehicle"] = "ArduRover"
    assert rejected_with(sr.load_result(save(), copter), "es de ArduRover")


def test_non_ardupilot_result_is_rejected(case, copter):
    _d, doc, save = case()
    doc["vehicle"]["autopilot"] = "PX4"
    assert rejected_with(sr.load_result(save(), copter), "Autopiloto")


# -- evidence ------------------------------------------------------------------------------
def test_modified_evidence_is_rejected(case, copter):
    d, _doc, save = case()
    with open(d / "evidence" / "executor.log", "ab") as f:
        f.write(b"edited\n")
    a = sr.load_result(save(), copter)
    assert rejected_with(a, "modificada")
    assert {e.path: e.state for e in a.evidence}["evidence/executor.log"] == sr.EV_MISMATCH


def test_missing_evidence_keeps_the_mission_pending(case, copter):
    d, _doc, save = case()
    (d / "evidence" / "executor.log").unlink()
    a = sr.load_result(save(), copter)
    assert a.outcome == sr.UNVERIFIED
    assert sr.mission_status(copter, a) == mp.PENDING


def test_result_without_evidence_is_not_verifiable(case, copter):
    _d, doc, save = case()
    doc["evidence"] = []
    assert sr.load_result(save(), copter).outcome == sr.UNVERIFIED


def test_evidence_without_local_files_is_not_checked(copter):
    data = (FIXTURES / "sitl" / "arducopter_pass" / "result.json").read_bytes()
    a = sr.assess(data, copter, base_dir=None)  # web mode: no file system
    assert a.outcome == sr.UNVERIFIED
    assert {e.state for e in a.evidence} == {sr.EV_NOT_CHECKED}


@pytest.mark.parametrize(
    "path",
    [
        "../arducopter_fail/result.json",
        "/etc/passwd",
        "C:/Windows/win.ini",
        "evidence\\executor.log",
        "",
        ".",
    ],
)
def test_evidence_paths_cannot_leave_the_result_directory(case, copter, path):
    _d, doc, save = case()
    doc["evidence"][0]["path"] = path
    assert sr.load_result(save(), copter).outcome == sr.RESULT_REJECTED


def test_executed_plan_evidence_must_match_declared_hash(case, copter):
    d, doc, save = case()
    data = b"not the executed plan"
    (d / "evidence" / "executed.plan").write_bytes(data)
    doc["evidence"].append(
        {
            "path": "evidence/executed.plan",
            "kind": "executed_plan",
            "sha256": hashlib.sha256(data).hexdigest(),
        }
    )
    assert rejected_with(sr.load_result(save(), copter), "plan ejecutado declarado")


# -- transformations ------------------------------------------------------------------------
def test_transformed_plan_does_not_validate_the_imported_one(case, copter):
    _d, doc, save = case()
    doc["mission"]["executed_plan_sha256"] = "a" * 64
    doc["mission"]["transformed"] = True
    doc["mission"]["transformations"] = [
        {"kind": "home_offset", "description": "Moved to SITL home"}
    ]
    a = sr.load_result(save(), copter)
    assert a.outcome == sr.UNVERIFIED and a.transformed
    assert sr.mission_status(copter, a) == mp.PENDING


@pytest.mark.parametrize(
    "transformed,executed,transformations",
    [
        (False, "a" * 64, []),  # different plan executed but not declared
        (True, None, [{"description": "x"}]),  # declared transformed but identical
        (True, "a" * 64, []),  # transformed without saying how
    ],
)
def test_inconsistent_transformation_declarations_are_rejected(
    case, copter, transformed, executed, transformations
):
    _d, doc, save = case()
    m = doc["mission"]
    m.update(
        transformed=transformed,
        transformations=transformations,
        executed_plan_sha256=executed or m["source_plan_sha256"],
    )
    assert sr.load_result(save(), copter).outcome == sr.RESULT_REJECTED


# -- verdict consistency ----------------------------------------------------------------------
def test_pass_with_failed_criterion_is_rejected(case, copter):
    _d, doc, save = case()
    doc["criteria"][1]["result"] = "fail"
    assert rejected_with(sr.load_result(save(), copter), "criterios fallidos")


def test_pass_on_an_aborted_run_is_rejected(case, copter):
    _d, doc, save = case()
    doc["execution"].update(status="aborted", failure_reason="Gazebo crashed")
    assert rejected_with(sr.load_result(save(), copter), "contradictorio")


def test_fail_without_reason_is_rejected(case, copter):
    _d, doc, save = case("arducopter_fail")
    doc["verdict"]["reasons"] = []
    assert rejected_with(sr.load_result(save(), copter), "motivo")


def test_not_completed_run_requires_failure_reason(case, copter):
    _d, doc, save = case("arducopter_fail")
    doc["execution"]["status"] = "timeout"
    assert rejected_with(sr.load_result(save(), copter), "failure_reason")


def test_inconclusive_keeps_pending(case, copter):
    _d, doc, save = case()
    doc["verdict"] = {"result": "inconclusive", "reasons": ["Simulator stalled at WP2"]}
    assert sr.load_result(save(), copter).outcome == sr.UNVERIFIED


@pytest.mark.parametrize(
    "criterion", ["mission_readback_match", "all_waypoints_reached", "mission_end_reached"]
)
def test_required_criteria_must_pass(case, copter, criterion):
    _d, doc, save = case()
    doc["synthetic"] = False
    doc["criteria"] = [c for c in doc["criteria"] if c["id"] != criterion]
    a = sr.load_result(save(), copter, trusted)
    assert a.outcome == sr.UNVERIFIED and sr.mission_status(copter, a) == mp.PENDING
    assert any(criterion in r for r in a.pending_reasons)


def test_pass_without_checked_criteria_is_not_enough(case, copter):
    _d, doc, save = case()
    for c in doc["criteria"]:
        c["result"] = "not_evaluated"
    assert sr.load_result(save(), copter).outcome == sr.UNVERIFIED


# -- format -------------------------------------------------------------------------------------
@pytest.mark.parametrize(
    "mutate",
    [
        lambda d: d.update(schema="other"),
        lambda d: d.update(schema_version=2),
        lambda d: d.pop("run_id"),
        lambda d: d.pop("synthetic"),
        lambda d: d.update(created_at="22/11/2026"),
        lambda d: d["mission"].update(source_plan_sha256="ABC"),
        lambda d: d["metrics"].update(bad={"value": "fast", "unit": "s"}),
        lambda d: d["evidence"][0].update(kind="photo"),
    ],
)
def test_malformed_results_are_rejected(case, copter, mutate):
    _d, doc, save = case()
    mutate(doc)
    assert sr.load_result(save(), copter).outcome == sr.RESULT_REJECTED


def test_garbage_is_rejected_without_exception(copter):
    assert sr.assess(b"\x00\xff", copter).outcome == sr.RESULT_REJECTED


def test_rejected_plan_cannot_be_validated_by_a_result():
    doc = json.loads(COPTER_PLAN.read_bytes())
    doc["mission"]["firmwareType"] = 12
    data = json.dumps(doc).encode()
    plan = mp.parse_plan_bytes(data)
    assert plan.rejection_kind == mp.UNSUPPORTED
    assert sr.mission_status(plan, None) == mp.REJECTED


def test_result_reader_has_no_link_dependencies():
    source = Path(sr.__file__).read_text(encoding="utf-8")
    for forbidden in ("dronekit", "pymavlink", "DroneManager", "DroneConnection", "CommandGuard"):
        assert f"import {forbidden}" not in source and f"models.{forbidden}" not in source


# -- schema file ------------------------------------------------------------------------------
def test_shared_schema_matches_the_reader():
    schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
    assert schema["properties"]["schema"]["const"] == sr.SCHEMA_ID
    assert schema["properties"]["schema_version"]["const"] in sr.SUPPORTED_VERSIONS
    assert set(schema["properties"]["verdict"]["properties"]["result"]["enum"]) == sr.VERDICTS
    assert (
        set(schema["properties"]["execution"]["properties"]["status"]["enum"])
        == sr.EXECUTION_STATUSES
    )
    assert set(schema["$defs"]["evidence"]["properties"]["kind"]["enum"]) == sr.EVIDENCE_KINDS
    assert set(schema["properties"]["vehicle"]["properties"]["vehicle"]["enum"]) == sr.VEHICLES
    fixture = json.loads(
        (FIXTURES / "sitl" / "arducopter_pass" / "result.json").read_text(encoding="utf-8")
    )
    assert set(schema["required"]) <= set(fixture)


# -- mission plan rejection kinds ------------------------------------------------------------------
def test_plan_rejections_distinguish_format_from_unsupported():
    assert mp.parse_plan_bytes(b"{").rejection_kind == mp.FORMAT
    doc = json.loads(COPTER_PLAN.read_bytes())
    doc["mission"]["items"][1] = {"type": "ComplexItem", "complexItemType": "survey"}
    assert mp.parse_plan_bytes(json.dumps(doc).encode()).rejection_kind == mp.UNSUPPORTED
    doc = json.loads(COPTER_PLAN.read_bytes())
    doc["mission"]["items"][1]["params"][6] = 0.2
    assert mp.parse_plan_bytes(json.dumps(doc).encode()).rejection_kind == mp.SAFETY
    assert mp.load_plan(COPTER_PLAN).rejection_kind is None
