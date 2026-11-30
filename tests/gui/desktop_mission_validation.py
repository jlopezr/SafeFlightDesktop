#!/usr/bin/env python3
"""Mission (.plan) import validation of SafeFlight Desktop (no vehicle needed).

Runs the application from source (or a packaged --exe) with an isolated
configuration, presses "Importar .plan" with UI Automation and types the file
path in the native Open dialog.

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

The S-06/S-07 key is random, written under build/ (ignored by Git) and deleted at the end.

    python tests/gui/desktop_mission_validation.py [--exe SafeFlightDesktop.exe]
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import time
from pathlib import Path

from pywinauto import Desktop, mouse

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import desktop_gui_validation as g  # noqa: E402
import desktop_map_validation as mv  # noqa: E402
from desktop_gui_validation import Step  # noqa: E402

FIXTURES = g.ROOT / "tests" / "desktop" / "fixtures" / "missions"
SITL = g.ROOT / "tests" / "desktop" / "fixtures" / "sitl"
WORK = g.ROOT / "build" / "gui-mission-test"
OUT = g.ROOT / "build" / "gui-mission-evidence"


def pick_file(gui, path: Path, button="Importar .plan", timeout=20):
    gui.invoke(button)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        dialogs = [
            w
            for w in Desktop(backend="win32").windows(class_name="#32770")
            if w.is_visible() and w.window_text().startswith("Importar")
        ]
        if dialogs:
            time.sleep(0.5)
            # Fill the file name box and press "Open" (control id 1) directly: no keyboard focus needed.
            dlg = Desktop(backend="win32").window(handle=dialogs[0].handle)
            dlg.child_window(class_name="Edit", found_index=0).set_edit_text(str(path))
            dlg.child_window(control_id=1, class_name="Button").click()
            time.sleep(2.5)
            return
        time.sleep(0.5)
    raise RuntimeError("Open dialog not shown")


def status(gui, prefix, timeout=15):
    return gui.wait_text(lambda t: t.startswith("● ") and prefix in t, timeout=timeout)


def import_result(gui, path: Path):
    pick_file(gui, path, button="Importar resultado SITL")


def result_title(gui, text, timeout=10):
    return gui.wait_text(lambda t: t.startswith(text), timeout=timeout)


def shot_with_panel(gui, name, step, wheel=12):
    """Scrolls the sidebar to the mission panel for the screenshot, then back to the top
    (Flutter ignores UIA ScrollIntoView, and a scrolled sidebar breaks later Invoke calls)."""
    r = gui.win.rectangle()
    sidebar = (r.left + 150, r.top + 500)
    mouse.scroll(coords=sidebar, wheel_dist=-wheel)
    time.sleep(1.0)
    gui.shot(name, step)
    mouse.scroll(coords=sidebar, wheel_dist=40)
    time.sleep(1.0)


def console_has(text):
    """The issue list is selectable text (not exposed to UIA); the app also logs it."""
    return any(
        text in p.read_text(encoding="utf-8", errors="replace") for p in WORK.glob("console-*.txt")
    )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--exe")
    args = parser.parse_args()

    shutil.rmtree(WORK, ignore_errors=True)
    shutil.rmtree(OUT, ignore_errors=True)
    WORK.mkdir(parents=True)
    OUT.mkdir(parents=True)
    # Reuse the map harness with this script's isolated directories.
    mv.WORK, mv.CONFIG, g.OUT = WORK, WORK / "config", OUT

    copter = FIXTURES / "arducopter_agent_export.plan"
    rover = FIXTURES / "ardurover_waypoints.plan"
    px4 = WORK / "arducopter_marked_px4.plan"
    doc = json.loads(copter.read_text(encoding="utf-8"))
    doc["mission"]["firmwareType"] = 12
    px4.write_text(json.dumps(doc, indent=2), encoding="utf-8")

    sys.path.insert(0, str(g.ROOT))
    from safeflight.safety import sitl_trust as trust

    key = os.urandom(32)
    key_file = WORK / "ephemeral-sitl-trust.key"
    key_file.write_text(key.hex(), encoding="ascii")
    os.environ[trust.KEY_FILE_ENV] = str(key_file)

    def receipted(name, with_key):
        d = WORK / name
        shutil.copytree(SITL / "arducopter_pass", d)
        (d / trust.RECEIPT_FILE).unlink()
        doc = json.loads((d / "result.json").read_text(encoding="utf-8"))
        doc["synthetic"] = False
        doc["run_id"] = f"gui-test-{name}"
        data = json.dumps(doc, indent=2).encode()
        (d / "result.json").write_bytes(data)
        receipt = trust.make_receipt(with_key, doc["run_id"], data)
        (d / trust.RECEIPT_FILE).write_text(json.dumps(receipt, indent=2), encoding="utf-8")
        return d / "result.json"

    authentic = receipted("sitl_authentic", key)
    other_key = receipted("sitl_other_key", os.urandom(32))

    gui = mv.launch(args.exe)
    try:
        step = Step("P-01", "Plan exportado por el planificador (ArduCopter)")
        pick_file(gui, copter)
        st = status(gui, "Pendiente de validación")
        summary = gui.wait_text(lambda t: "ArduCopter ·" in t, timeout=5)
        shot_with_panel(gui, "P-01-arducopter.png", step)
        if st and summary and "RTL" in summary:
            step.ok(f"{st} | {summary.splitlines()[-1]}")
        else:
            step.fail(f"status={st!r} summary={summary!r}")

        step = Step("P-02", "Mismo plan marcado como PX4: rechazado")
        pick_file(gui, px4)
        st = status(gui, "Rechazada")
        shot_with_panel(gui, "P-02-px4-rejected.png", step)
        reason = console_has("[MISION]   error: El plan está marcado para PX4")
        step.ok(st) if st and reason else step.fail(f"status={st!r} reason={reason!r}")

        step = Step("P-03", "Plan ArduRover")
        pick_file(gui, rover)
        st = status(gui, "Pendiente de validación")
        summary = gui.wait_text(lambda t: "ArduRover ·" in t, timeout=5)
        gui.shot("P-03-ardurover.png", step)
        step.ok(summary.splitlines()[-1]) if st and summary else step.fail(
            f"status={st!r} summary={summary!r}"
        )

        step = Step("P-04", "Quitar misión")
        gui.invoke("Quitar misión")
        cleared = gui.wait_text(lambda t: t == "Sin misión cargada", timeout=5)
        step.ok() if cleared else step.fail("panel not cleared")

        tampered = WORK / "sitl_tampered"
        shutil.copytree(SITL / "arducopter_pass", tampered)
        with open(tampered / "evidence" / "executor.log", "ab") as f:
            f.write(b"edited after the run\n")

        pick_file(gui, copter)
        untrusted = WORK / "sitl_flag_edited"
        shutil.copytree(SITL / "arducopter_pass", untrusted)
        doc = json.loads((untrusted / "result.json").read_text(encoding="utf-8"))
        doc["synthetic"] = False
        (untrusted / "result.json").write_text(json.dumps(doc, indent=2), encoding="utf-8")
        (untrusted / trust.RECEIPT_FILE).unlink()

        step = Step("S-01", "Resultado sintético correspondiente y superado: solo prueba")
        import_result(gui, SITL / "arducopter_pass" / "result.json")
        st = status(gui, "Pendiente de validación SITL real")
        title = result_title(gui, "Prueba sintética superada")
        shot_with_panel(gui, "S-01-sitl-synthetic.png", step, wheel=20)
        step.ok(st) if st and title else step.fail(f"status={st!r} title={title!r}")

        step = Step("S-02", "Evidencia modificada: resultado rechazado")
        import_result(gui, tampered / "result.json")
        st = status(gui, "Pendiente de validación")
        title = result_title(gui, "Resultado SITL rechazado")
        shot_with_panel(gui, "S-02-sitl-tampered.png", step, wheel=20)
        ok = st and title and console_has("[SITL]   evidencia mismatch: evidence/executor.log")
        step.ok(st) if ok else step.fail(f"status={st!r} title={title!r}")

        step = Step("S-03", "Resultado de otra misión (rover) sobre la misión de copter")
        import_result(gui, SITL / "ardurover_pass" / "result.json")
        st = status(gui, "Pendiente de validación")
        title = result_title(gui, "Resultado SITL rechazado")
        ok = (
            st and title and console_has("[SITL]   rechazo: El resultado corresponde a otra misión")
        )
        step.ok(st) if ok else step.fail(f"status={st!r} title={title!r}")

        step = Step("S-04", "Resultado sintético NO superado: no rechaza la misión")
        import_result(gui, SITL / "arducopter_fail" / "result.json")
        st = status(gui, "Pendiente de validación SITL real")
        title = result_title(gui, "Prueba sintética no superada")
        step.ok(st) if st and title else step.fail(f"status={st!r} title={title!r}")

        step = Step("S-05", "synthetic cambiado a false: procedencia no verificada")
        import_result(gui, untrusted / "result.json")
        st = status(gui, "Pendiente de validación SITL real")
        title = result_title(
            gui, "Resultado importado: evidencias íntegras, procedencia no verificada"
        )
        shot_with_panel(gui, "S-05-sitl-untrusted.png", step, wheel=20)
        no_validated = gui.wait_text(lambda t: "Validada en simulación" in t, timeout=2) is None
        ok = (
            st
            and title
            and no_validated
            and console_has("procedencia_verificada=False resultado=UNTRUSTED_PASS")
        )
        step.ok(st) if ok else step.fail(
            f"status={st!r} title={title!r} no_validated={no_validated}"
        )

        step = Step(
            "S-06", "Resultado no sintético con recibo HMAC válido (clave efímera de prueba)"
        )
        import_result(gui, authentic)
        st_ = status(gui, "Validada en simulación")
        title = result_title(gui, "Resultado SITL de confianza: misión superada")
        shot_with_panel(gui, "S-06-sitl-authenticated.png", step, wheel=20)
        ok = st_ and title and console_has("procedencia: recibo HMAC válido")
        step.ok(st_) if ok else step.fail(f"status={st_!r} title={title!r}")

        step = Step("S-07", "Mismo resultado con recibo de otra clave: no verificado")
        import_result(gui, other_key)
        st_ = status(gui, "Pendiente de validación SITL real")
        title = result_title(
            gui, "Resultado importado: evidencias íntegras, procedencia no verificada"
        )
        ok = st_ and title and console_has("recibo emitido con otra clave")
        step.ok(st_) if ok else step.fail(f"status={st_!r} title={title!r}")
    finally:
        mv.stop(gui)
        key_file.unlink(missing_ok=True)
        os.environ.pop(trust.KEY_FILE_ENV, None)

    (OUT / "report.json").write_text(
        json.dumps(Step.results, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    failed = [r["id"] for r in Step.results if r["result"] != "PASS"]
    print(
        f"\n{len(Step.results) - len(failed)}/{len(Step.results)} PASS"
        + (f" · FAIL {failed}" if failed else "")
    )
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
