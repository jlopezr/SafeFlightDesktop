#!/usr/bin/env python3
"""Offline compatibility check of .plan files and SITL results against SafeFlight Desktop.

Uses the same reader as the application (models/MissionPlan, SitlResult,
SitlTrust); standard library only, so it runs with plain ``python3`` on Linux
(WSL) as well as on Windows. It never connects to a vehicle and never changes
any file. The SITL key is read from --key-file, SAFEFLIGHT_SITL_KEY_FILE or the
Desktop configuration directory, and is never printed (only its key_id).

    python3 scripts/mission/check_mission_compat.py PLAN [PLAN ...] [--expect-vehicle ArduRover]
    python3 scripts/mission/check_mission_compat.py PLAN --result RUN_DIR/result.json [--key-file KEY]
    python3 scripts/mission/check_mission_compat.py --vector

Exit codes: 0 every plan accepted (and, with --result, the result VALIDATES the plan;
with --vector, the shared HMAC test vector reproduces); 2 plans accepted but the
result does not validate (synthetic, unauthenticated, insufficient); 1 something was
rejected or the vector does not reproduce.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))


from safeflight.mission import mission_plan as mp  # noqa: E402
from safeflight.mission import sitl_result as sr  # noqa: E402
from safeflight.safety import sitl_trust as st  # noqa: E402

VECTOR = ROOT / "shared" / "examples" / "sitl-receipt.test-vector.json"


def check_plan(path: Path, expect_vehicle):
    plan = mp.load_plan(path)
    ok = not plan.errors and (expect_vehicle is None or plan.vehicle == expect_vehicle)
    print(f"{'OK  ' if ok else 'FAIL'} {path}")
    print(f"     {plan.summary()} · firmwareType {plan.firmware} · vehicleType {plan.vehicle_type}")
    print(f"     sha256 {plan.sha256}")
    print(
        f"     estado: {mp.STATUS_LABELS[plan.status]}"
        + (f" · {mp.REJECTION_LABELS[plan.rejection_kind]}" if plan.rejection_kind else "")
    )
    if expect_vehicle and plan.vehicle != expect_vehicle:
        print(f"     error: se esperaba {expect_vehicle}")
    for issue in plan.issues:
        print(f"     {issue.severity}{'/' + issue.category if issue.category else ''}: {issue}")
    return plan, ok


def check_result(path: Path, plan, key_file):
    key, key_note = st.load_key(key_file)
    a = sr.load_result(path, plan, st.make_verifier(key))
    status = sr.mission_status(plan, a)
    print(f"\nresultado {path}")
    print(f"     {sr.OUTCOME_LABELS[a.outcome]}  [{a.outcome}]")
    print(f"     estado de la misión: {mp.STATUS_LABELS[status]}")
    print(
        f"     run_id {a.run_id or '?'} · {a.vehicle or '?'} {a.vehicle_id} · sintético={a.synthetic}"
    )
    print(f"     procedencia: {a.provenance_note} · {key_note}")
    print(f"     result.json sha256 {a.result_sha256}")
    for ev in a.evidence:
        print(f"     evidencia {ev.state:12} {ev.kind:17} {ev.path} {ev.detail}")
    for c in a.criteria:
        print(f"     criterio  {c['result']:13} {c['id']}")
    for name, m in a.metrics.items():
        print(f"     métrica   {name} = {m['value']:g} {m['unit']}")
    for r in a.rejections:
        print(f"     rechazo: {r}")
    for r in a.pending_reasons:
        print(f"     pendiente: {r}")
    if a.outcome == sr.VALIDATED:
        return 0
    return 1 if a.outcome == sr.RESULT_REJECTED else 2


def check_vector():
    v = json.loads(VECTOR.read_text(encoding="utf-8"))
    key = bytes.fromhex(v["key_hex"])  # public test key, not a secret
    result = bytes.fromhex(v["result_bytes_hex"])
    receipt = st.make_receipt(key, v["run_id"], result)
    checks = {
        "message": st.message(v["run_id"], v["result_sha256"]).hex() == v["message_hex"],
        "hmac": receipt["hmac_sha256"] == v["hmac_sha256"],
        "key_id": receipt["key_id"] == v["key_id"],
        "receipt": receipt == v["receipt"],
        "verify": st.verify_receipt(key, json.dumps(v["receipt"]).encode(), v["run_id"], result)[0],
    }
    print(f"vector {VECTOR.name} (python {sys.version.split()[0]}, {sys.platform})")
    for name, ok in checks.items():
        print(f"     {'OK  ' if ok else 'FAIL'} {name}")
    print(f"     hmac {receipt['hmac_sha256']}")
    return 0 if all(checks.values()) else 1


def main(argv=None) -> int:
    # Messages contain non-ASCII text ("→", accents): never crash on a legacy console code page.
    for stream in (sys.stdout, sys.stderr):
        with contextlib.suppress(AttributeError, ValueError):
            stream.reconfigure(errors="replace")
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    p.add_argument("plans", nargs="*", type=Path)
    p.add_argument("--expect-vehicle", choices=[mp.ARDUCOPTER, mp.ARDUROVER])
    p.add_argument("--result", type=Path, help="result.json for the (single) plan")
    p.add_argument("--key-file", type=Path, help="SITL key file (default: Desktop configuration)")
    p.add_argument("--vector", action="store_true", help="reproduce the shared HMAC test vector")
    args = p.parse_args(argv)
    if not args.plans and not args.vector:
        p.error("indica al menos un .plan o --vector")
    if args.result and len(args.plans) != 1:
        p.error("--result necesita exactamente un .plan")

    try:
        code = check_vector() if args.vector else 0
        plans_ok = True
        for path in args.plans:
            plan, ok = check_plan(path, args.expect_vehicle)
            plans_ok &= ok
        if not plans_ok:
            return 1
        if args.result:
            code = max(code, check_result(args.result, plan, args.key_file))
        return code
    except OSError as exc:
        print(f"FAIL no se puede leer {exc.filename}: {exc.strerror}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
