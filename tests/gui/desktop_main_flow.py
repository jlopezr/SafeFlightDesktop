#!/usr/bin/env python3
"""Main user flow on any desktop: profiles, telemetry, video, persistence and logs.

Cross-platform version of desktop_gui_validation.py (pywinauto), with pyguitest
(tests/gui/flet_gui.py). Runs the app from source (or --executable) with an isolated
configuration and only local test sources:

  * scripts/mavlink/mavlink_test_sender.py  synthetic ArduCopter telemetry (UDP)
  * docker/rtsp-test-server                 RTSP test server (Docker, port 18554)

No vehicle, Raspberry Pi or autopilot is contacted and no flight command is sent.
Without the RTSP server the video steps are NOT_RUN. While it runs (about 3 minutes)
the script types into the profile editor and clicks the profile dropdown: leave
keyboard and mouse alone.

  uv run --group gui python tests/gui/desktop_main_flow.py [--output build/gui-main-flow] [--executable ...]
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import sys
import time
from pathlib import Path

from flet_gui import ROOT, FletGui, write_report

# Run as a plain script: the MAVLink simulator lives in scripts/.
sys.path.insert(0, str(ROOT / "scripts" / "mavlink"))
from mavlink_test_sender import TelemetrySimulator

PROFILE_NAME = "Banco de pruebas"
MAVLINK_PORT = 14571
RTSP_URL = "rtsp://127.0.0.1:18554/test"
# Valid RTSP URL where nothing listens: the video must report the signal as lost.
RTSP_DEAD_URL = "rtsp://127.0.0.1:18555/none"
EDIT, SAVE = "Editar perfiles…", "Guardar y seleccionar"


class Steps:
    def __init__(self):
        self.results = []

    def record(self, step_id, title, ok, detail=""):
        result = "PASS" if ok else "FAIL"
        self.results.append(dict(id=step_id, title=title, result=result, detail=str(detail)))
        print(f"{result}  {step_id}  {title}  {detail}", flush=True)

    def not_run(self, step_id, title, detail):
        self.results.append(dict(id=step_id, title=title, result="NOT_RUN", detail=detail))
        print(f"NOT_RUN  {step_id}  {title}  {detail}", flush=True)


def udp_port_free(port):
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.bind(("0.0.0.0", port))
        return True
    except OSError:
        return False


def rtsp_available():
    try:
        with socket.create_connection(("127.0.0.1", 18554), timeout=1):
            return True
    except OSError:
        return False


def pid_alive(pid):
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def live(t):
    return "EN DIRECTO" in t.upper()


def lost(t):
    # Nothing listening is a refused connection: "Error de recepción"; a dropped stream, "Sin señal".
    return any(state in t.upper() for state in ("SIN SEÑAL", "ERROR DE RECEPCIÓN"))


def open_sidebar(app):
    app.wait_for_text("MODO:")
    if not app.has_text("CONECTAR"):
        app.click("Mostrar u ocultar controles")
    app.wait_for_text("CONECTAR", exact=True, timeout=20)


def edit_profile(app, *fields, new=None):
    """Open the editor, optionally press `new` (Nuevo/Duplicar), type the fields, save."""
    app.click(EDIT)
    app.wait_for_text(SAVE, exact=True, timeout=10)
    if new:
        app.click(new)
        time.sleep(0.8)
    for label, text in fields:
        app.type_into(label, text)


def save_profile(app):
    app.click(SAVE)
    app.wait_gone(SAVE, timeout=10)
    time.sleep(0.5)


def run(executable, output):
    output = Path(output).resolve()
    if output.exists():
        shutil.rmtree(output)
    steps = Steps()
    sim = None
    port = f"udpin:0.0.0.0:{MAVLINK_PORT}"

    def app_for(run_id):
        app = FletGui(output, title="SafeFlight", executable=executable)
        app.console_path = output / f"console-{run_id}.txt"
        return app

    def profiles(app):
        return json.loads((app.config / "connection_profiles.json").read_text(encoding="utf-8"))

    try:
        app = app_for(1)
        with app:
            open_sidebar(app)
            steps.record("D-01", "La aplicación arranca y muestra la ventana principal", True)

            mav = app.value("MAVLink")
            src = app.find_text(lambda t: t == f"Fuente en uso: RTSP {RTSP_URL} (TCP)", 5)
            app.screenshot("D-02-panel-lateral")
            steps.record(
                "D-02",
                "Panel lateral: perfil por defecto y cadena MAVLink derivada del perfil",
                mav == "udpin:0.0.0.0:14560" and bool(src),
                f"MAVLink={mav}; {src}",
            )

            edit_profile(
                app,
                ("Nombre", PROFILE_NAME),
                ("Puerto local", str(MAVLINK_PORT)),
                ("URL RTSP", RTSP_URL),
                new="Nuevo",
            )
            app.screenshot("D-03-editor-nuevo")
            save_profile(app)
            doc = profiles(app)
            active = next(p for p in doc["profiles"] if p["id"] == doc["active_profile_id"])
            mav = app.wait(lambda: (v := app.value("MAVLink")) == port and v, 10, "MAVLink")
            new_id = active["id"]
            steps.record(
                "D-03",
                "Crear un perfil nuevo desde el editor y guardarlo",
                active["name"] == PROFILE_NAME
                and active["mavlink"]["local_port"] == MAVLINK_PORT
                and active["video"]["rtsp_url"] == RTSP_URL
                and mav == port,
                f"perfil '{new_id}' activo; MAVLink={mav}",
            )

            edit_profile(app, new="Duplicar")
            save_profile(app)
            doc = profiles(app)
            copies = [
                p
                for p in doc["profiles"]
                if p["name"].startswith(PROFILE_NAME) and p["id"] != new_id
            ]
            steps.record(
                "D-04",
                "Duplicar un perfil desde el editor y guardar la copia",
                bool(copies)
                and doc["active_profile_id"] == copies[0]["id"]
                and len(doc["profiles"]) == 6,
                f"perfiles={[p['id'] for p in doc['profiles']]}, activo={doc['active_profile_id']}",
            )

            app.select("Perfil de conexión", PROFILE_NAME)
            doc = profiles(app)
            steps.record(
                "D-05",
                "Seleccionar el perfil desde el desplegable del panel lateral",
                doc["active_profile_id"] == new_id and app.value("MAVLink") == port,
                f"activo={doc['active_profile_id']}",
            )
            app.close()

        app = app_for(2)
        with app:
            open_sidebar(app)
            mav = app.value("MAVLink")
            app.screenshot("D-06-reapertura")
            steps.record(
                "D-06",
                "Persistencia: el perfil activo se conserva tras cerrar y reabrir",
                mav == port,
                f"tras reiniciar: MAVLink={mav}",
            )

            sim = TelemetrySimulator("127.0.0.1", MAVLINK_PORT, rate_hz=8, custom_mode=5).start()
            app.click("CONECTAR")
            ok = app.find_text(lambda t: t.startswith("MAVLink: OK"), 60)
            mode = app.find_text(lambda t: t == "MODO: LOITER", 20)
            sats = app.find_text(lambda t: t == "SAT: 12", 20)
            steps.record(
                "D-07",
                "CONECTAR usa el endpoint del perfil (generador solo en el puerto del perfil)",
                bool(ok and mode and sats),
                f"{ok}, {mode}, {sats}",
            )

            title = "Vídeo RTSP del perfil visible en la ventana"
            if not rtsp_available():
                steps.not_run("D-08", title, "servidor RTSP de pruebas no disponible en 18554")
            else:
                on = app.find_text(live, 40)
                app.screenshot("D-08-telemetria-video-rtsp")
                steps.record("D-08", title, bool(on), on)

            sim.pause(True)
            stale = app.find_text(lambda t: "TELEMETRÍA OBSOLETA" in t, 12)
            app.screenshot("D-09-heartbeat-perdido")
            sim.pause(False)  # resumed well before the 15 s link-loss monitor of the app
            back = app.find_text(lambda t: t.startswith("MAVLink: OK"), 15)
            steps.record(
                "D-09",
                "Pérdida y recuperación del heartbeat reflejadas en pantalla",
                bool(stale and back),
                f"{stale} → {back}",
            )

            title = "Cambiar la URL RTSP desde el editor, sin reiniciar"
            if not rtsp_available():
                steps.not_run("D-10", title, "servidor RTSP de pruebas no disponible en 18554")
            else:
                edit_profile(app, ("URL RTSP", RTSP_DEAD_URL))
                save_profile(app)
                off = app.find_text(lost, 30)
                edit_profile(app, ("URL RTSP", RTSP_URL))
                save_profile(app)
                on = app.find_text(live, 60)
                src = app.find_text(lambda t: t.startswith("Fuente en uso: RTSP"), 5)
                app.click("Intercambiar mapa y vídeo")  # video as main view for the evidence
                time.sleep(2)
                app.screenshot("D-10-video-rtsp")
                steps.record(
                    "D-10", title, bool(off and on and src), f"sin servidor → {off}; {src} → {on}"
                )

            client = app.window.pid
            code = app.close()
            sim.stop()
            sim = None
            time.sleep(3)
            free = udp_port_free(MAVLINK_PORT)
            steps.record(
                "D-11",
                "Cerrar la ventana libera procesos y puertos",
                code is not None and not pid_alive(client) and free,
                f"código de salida {code}; cliente vivo={pid_alive(client)}; puerto libre={free}",
            )

        logs = sorted(app.logs.glob("safeflight-*.log"))
        content = "\n".join(p.read_text(encoding="utf-8", errors="replace") for p in logs)
        needed = [
            f"Conectando con perfil '{PROFILE_NAME}'",
            port,
            "Fuente aplicada: RTSP",
            "SESIÓN CERRADA",
        ]
        missing = [n for n in needed if n not in content]
        steps.record(
            "D-12",
            "Registro de sesión en el directorio de logs del usuario",
            len(logs) >= 2 and not missing,
            f"{len(logs)} ficheros de sesión; faltan={missing}",
        )
    except Exception as exc:  # the step that was running fails; the report says why
        steps.record("ERROR", "Excepción durante la prueba", False, f"{type(exc).__name__}: {exc}")
    finally:
        if sim:
            sim.stop()
        failed = [r["id"] for r in steps.results if r["result"] == "FAIL"]
        write_report(
            output,
            dict(
                platform=sys.platform, steps=steps.results, failed=failed, total=len(steps.results)
            ),
        )
    return 1 if failed or len(steps.results) < 12 else 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--executable", type=Path, help="built app (default: run from source)")
    parser.add_argument("--output", type=Path, default=ROOT / "build" / "gui-main-flow")
    args = parser.parse_args()
    sys.exit(run(args.executable, args.output))
