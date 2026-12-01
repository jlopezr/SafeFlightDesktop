#!/usr/bin/env python3
"""Mission (.plan) and SITL result import, on any desktop (no vehicle needed).

Cross-platform version of desktop_mission_validation.py (pywinauto), with pyguitest
(tests/gui/flet_gui.py). Runs the app from source (or --executable) with an isolated
configuration, presses the import buttons and types each path in the native Open dialog.

  P-01 planner-exported ArduCopter plan: pending simulation, drawn on the map
  P-02 same plan marked as PX4: rejected with the reason shown
  P-03 ArduRover plan: recognised as ArduRover
  P-04 "Quitar misión": panel back to "Sin misión cargada"
  S-01 matching passing SYNTHETIC result: "Prueba sintética superada", mission still pending
  S-02 same result with one evidence file modified: result rejected, mission pending
  S-03 result of another mission (rover): result rejected, mission pending
  S-04 matching failing SYNTHETIC result: mission NOT rejected, still pending
  S-05 synthetic flag edited to false, no receipt: "procedencia no verificada", pending
  S-06 non-synthetic copy with a valid HMAC receipt (ephemeral test key): "Validada en simulación"
  S-07 same copy receipted with another key: not verified, pending

The S-06/S-07 key is random, written under the output folder and deleted at the end.
While it runs the script types into the Open dialogs: leave keyboard and mouse alone.

  uv run --group gui python tests/gui/desktop_mission.py [--output build/gui-mission] [--executable ...]
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from pathlib import Path

from flet_gui import ROOT, FletGui, write_report

from safeflight.safety import sitl_trust as trust

FIXTURES = ROOT / "tests" / "desktop" / "fixtures" / "missions"
SITL = ROOT / "tests" / "desktop" / "fixtures" / "sitl"
PLAN, RESULT = "Importar .plan", "Importar resultado SITL"


class Steps:
    def __init__(self):
        self.results = []

    def record(self, step_id, title, ok, detail=""):
        self.results.append(
            dict(id=step_id, title=title, result="PASS" if ok else "FAIL", detail=str(detail))
        )
        print(f"{'PASS' if ok else 'FAIL'}  {step_id}  {title}  {detail}", flush=True)


def prepare_inputs(work: Path, key: bytes):
    copter = FIXTURES / "arducopter_agent_export.plan"
    doc = json.loads(copter.read_text(encoding="utf-8"))
    doc["mission"]["firmwareType"] = 12
    px4 = work / "arducopter_marked_px4.plan"
    px4.write_text(json.dumps(doc, indent=2), encoding="utf-8")

    def receipted(name, with_key):
        d = work / name
        shutil.copytree(SITL / "arducopter_pass", d)
        (d / trust.RECEIPT_FILE).unlink()
        result = json.loads((d / "result.json").read_text(encoding="utf-8"))
        result["synthetic"] = False
        result["run_id"] = f"gui-test-{name}"
        data = json.dumps(result, indent=2).encode()
        (d / "result.json").write_bytes(data)
        receipt = trust.make_receipt(with_key, result["run_id"], data)
        (d / trust.RECEIPT_FILE).write_text(json.dumps(receipt, indent=2), encoding="utf-8")
        return d / "result.json"

    tampered = work / "sitl_tampered"
    shutil.copytree(SITL / "arducopter_pass", tampered)
    with open(tampered / "evidence" / "executor.log", "ab") as f:
        f.write(b"edited after the run\n")

    untrusted = work / "sitl_flag_edited"
    shutil.copytree(SITL / "arducopter_pass", untrusted)
    result = json.loads((untrusted / "result.json").read_text(encoding="utf-8"))
    result["synthetic"] = False
    (untrusted / "result.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    (untrusted / trust.RECEIPT_FILE).unlink()

    return dict(
        copter=copter,
        px4=px4,
        rover=FIXTURES / "ardurover_waypoints.plan",
        tampered=tampered / "result.json",
        untrusted=untrusted / "result.json",
        authentic=receipted("sitl_authentic", key),
        other_key=receipted("sitl_other_key", os.urandom(32)),
    )


def run(executable, output):
    output = Path(output).resolve()
    if output.exists():
        shutil.rmtree(output)
    app = FletGui(output, title="SafeFlight", executable=executable)
    work = app.prepare().parent / "inputs"
    work.mkdir()
    key_file = work / "ephemeral-sitl-trust.key"
    key = os.urandom(32)
    key_file.write_text(key.hex(), encoding="ascii")
    os.environ[trust.KEY_FILE_ENV] = str(key_file)  # passed on to the app
    inputs = prepare_inputs(work, key)
    steps = Steps()

    try:
        with app:

            def status(prefix, timeout=15):
                return app.find_text(lambda t: t.startswith("● ") and prefix in t, timeout)

            def title(text, timeout=10):
                return app.find_text(lambda t: t.startswith(text), timeout)

            def logged(text):
                # The issue list is selectable text, not in the accessibility tree; the app logs it.
                return text in app.console()

            def shot(name, anchor):
                if anchor:
                    app.scroll_into_view(anchor)
                app.screenshot(name)

            app.wait_for_text("MODO:")
            app.click("Mostrar u ocultar controles")
            app.wait_for_text(PLAN, exact=True, timeout=20)

            app.pick_file(PLAN, inputs["copter"])
            st = status("Pendiente de validación")
            summary = app.find_text(lambda t: "ArduCopter ·" in t, 5)
            shot("P-01-arducopter", st)
            steps.record(
                "P-01",
                "Plan exportado por el planificador (ArduCopter)",
                bool(st and summary and "RTL" in summary),
                summary.splitlines()[-1] if summary else st,
            )

            app.pick_file(PLAN, inputs["px4"])
            st = status("Rechazada")
            shot("P-02-px4-rejected", st)
            reason = logged("[MISION]   error: El plan está marcado para PX4")
            steps.record("P-02", "Mismo plan marcado como PX4: rechazado", bool(st and reason), st)

            app.pick_file(PLAN, inputs["rover"])
            st = status("Pendiente de validación")
            summary = app.find_text(lambda t: "ArduRover ·" in t, 5)
            shot("P-03-ardurover", st)
            steps.record("P-03", "Plan ArduRover", bool(st and summary), summary)

            app.scroll_into_view("Quitar misión")
            app.click("Quitar misión")
            cleared = app.find_text(lambda t: t == "Sin misión cargada", 5)
            steps.record("P-04", "Quitar misión", bool(cleared))

            app.pick_file(PLAN, inputs["copter"])

            app.pick_file(RESULT, SITL / "arducopter_pass" / "result.json")
            st = status("Pendiente de validación SITL real")
            ti = title("Prueba sintética superada")
            shot("S-01-sitl-synthetic", ti)
            steps.record(
                "S-01",
                "Resultado sintético correspondiente y superado: solo prueba",
                bool(st and ti),
                st,
            )

            app.pick_file(RESULT, inputs["tampered"])
            st = status("Pendiente de validación")
            ti = title("Resultado SITL rechazado")
            shot("S-02-sitl-tampered", ti)
            ok = st and ti and logged("[SITL]   evidencia mismatch: evidence/executor.log")
            steps.record("S-02", "Evidencia modificada: resultado rechazado", bool(ok), st)

            app.pick_file(RESULT, SITL / "ardurover_pass" / "result.json")
            st = status("Pendiente de validación")
            ti = title("Resultado SITL rechazado")
            ok = st and ti and logged("[SITL]   rechazo: El resultado corresponde a otra misión")
            steps.record(
                "S-03", "Resultado de otra misión (rover) sobre la de copter", bool(ok), st
            )

            app.pick_file(RESULT, SITL / "arducopter_fail" / "result.json")
            st = status("Pendiente de validación SITL real")
            ti = title("Prueba sintética no superada")
            steps.record(
                "S-04", "Resultado sintético NO superado: no rechaza la misión", bool(st and ti), st
            )

            app.pick_file(RESULT, inputs["untrusted"])
            st = status("Pendiente de validación SITL real")
            ti = title("Resultado importado: evidencias íntegras, procedencia no verificada")
            shot("S-05-sitl-untrusted", ti)
            not_validated = app.find_text(lambda t: "Validada en simulación" in t, 2) is None
            ok = (
                st
                and ti
                and not_validated
                and logged("procedencia_verificada=False resultado=UNTRUSTED_PASS")
            )
            steps.record(
                "S-05", "synthetic cambiado a false: procedencia no verificada", bool(ok), st
            )

            app.pick_file(RESULT, inputs["authentic"])
            st = status("Validada en simulación")
            ti = title("Resultado SITL de confianza: misión superada")
            shot("S-06-sitl-authenticated", ti)
            ok = st and ti and logged("procedencia: recibo HMAC válido")
            steps.record("S-06", "Resultado no sintético con recibo HMAC válido", bool(ok), st)

            app.pick_file(RESULT, inputs["other_key"])
            st = status("Pendiente de validación SITL real")
            ti = title("Resultado importado: evidencias íntegras, procedencia no verificada")
            ok = st and ti and logged("recibo emitido con otra clave")
            steps.record(
                "S-07", "Mismo resultado con recibo de otra clave: no verificado", bool(ok), st
            )

            app.close()
    finally:
        key_file.unlink(missing_ok=True)
        os.environ.pop(trust.KEY_FILE_ENV, None)
        failed = [r["id"] for r in steps.results if r["result"] != "PASS"]
        write_report(
            output,
            dict(
                platform=sys.platform, steps=steps.results, failed=failed, total=len(steps.results)
            ),
        )
    return 1 if failed or len(steps.results) < 11 else 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--executable", type=Path, help="built app (default: run from source)")
    parser.add_argument("--output", type=Path, default=ROOT / "build" / "gui-mission")
    args = parser.parse_args()
    sys.exit(run(args.executable, args.output))
