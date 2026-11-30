#!/usr/bin/env python3
"""Consola de vuelo para un ArduCopter SITL: conectar, autorizar, despegar,
controlar con el teclado y aterrizar, sin la interfaz gráfica.

Solo SITL. La sesión se autoriza con ``CommandGuard.authorize_simulation``, que
exige lo mismo que el diálogo de la app: procedencia de simulación verificada
(``SimulationProvenance``), autopiloto desarmado, pre-arm correcto, failsafe de
estación de tierra activo, la lista SITL confirmada y el SYSID escrito. Un
vehículo que no demuestre ser un SITL queda en monitorización: esta consola
nunca pide la autorización de hardware.

Las órdenes usan los métodos protegidos de ``DroneManager`` (los de la app), y
el teclado, el ``KeyboardController`` de la app. Las teclas se leen con pynput
(grupo ``console``), solo mientras el modo teclado está activo; pynput escucha
el teclado de todo el sistema, no solo esta terminal. En macOS la terminal
necesita permiso de Accesibilidad (Ajustes > Privacidad y seguridad).

    uv run --group console python scripts/sitl/console_flight.py --connect udpin:0.0.0.0:14560
"""

from __future__ import annotations

import argparse
import contextlib
import os
import sys
import threading
import time
from collections.abc import Callable, Iterable
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


from safeflight.link.drone_manager import DroneManager  # noqa: E402
from safeflight.safety import command_guard as cg  # noqa: E402

# Same checklist as the SITL variant of the app's authorisation dialog (src/safeflight/app.py).
SITL_CHECKLIST = (
    "SIMULACIÓN: el enlace prueba un ArduPilot SITL (AUTOPILOT_VERSION de SITL, SIM_SPEEDUP, origen local, un solo autopiloto)",
    "Ningún vehículo físico (Cube Orange, Raspberry Pi, radio) está conectado a este equipo durante la prueba",
    "Comprobaciones pre-arm del autopiloto simulado sin errores",
    "Failsafe de estación de tierra del autopiloto simulado activo",
    "Autorizo esta sesión de pruebas EN SIMULACIÓN (caduca a los 20 min)",
)
PROVENANCE_WAIT_S = 15.0
TICK_S = 0.04  # 25 Hz, like the app's keyboard worker
KEY_HELP = "Flechas: mover · A/D: girar · W/S: subir/bajar · ESC: salir del modo teclado (queda en el sitio)"

MENU = """
--- CONSOLA SITL ---
1. Despegar
2. Control por teclado
3. Aterrizar (LAND)
4. Volver a casa (RTL)
5. Estado
6. Revocar la sesión
0. Salir"""


def key_name(key) -> str | None:
    """Name used by KeyboardController for a pynput key, or None if the key is not used."""
    special = {"up": "up", "down": "down", "left": "left", "right": "right", "esc": "esc"}
    name = getattr(key, "name", None)  # pynput.keyboard.Key members
    if name in special:
        return special[name]
    char = getattr(key, "char", None)  # pynput.keyboard.KeyCode
    if char and char.lower() in ("a", "d", "w", "s"):
        return char.lower()
    return None


def status_line(manager: DroneManager) -> str:
    snap = manager.snapshot()
    vehicle = manager.link.vehicle if manager.link else None
    alt = None
    with contextlib.suppress(Exception):
        alt = vehicle.location.global_relative_frame.alt if vehicle else None
    age = f"{snap.heartbeat_age_s:.1f} s" if snap.heartbeat_age_s is not None else "—"
    alt_text = f"{alt:.1f} m" if alt is not None else "—"
    armed = "ARMADO" if snap.armed else "desarmado" if snap.armed is False else "armado desconocido"
    return (
        f"SYSID {snap.system_id} · {snap.mode or '—'} · {armed} · altura {alt_text} · "
        f"heartbeat {age} · {manager.guard.status_text()}"
    )


def wait_for_provenance(
    manager: DroneManager,
    timeout_s: float = PROVENANCE_WAIT_S,
    clock: Callable[[], float] = time.monotonic,
    sleep=time.sleep,
):
    """Ask for the SITL evidence (read-only requests) until it is verified or the time runs out."""
    deadline = clock() + timeout_s
    asked_at = None
    while True:
        verdict, evidence = manager.provenance()
        if verdict.verified or clock() >= deadline:
            return verdict, evidence
        if asked_at is None or clock() - asked_at >= 2.0:
            manager.request_provenance()
            asked_at = clock()
        sleep(0.2)


def authorize(
    manager: DroneManager, ask: Callable[[str], str] = input, say: Callable[[str], None] = print
) -> bool:
    """SITL session only: every checklist item, then the typed SYSID. Never the hardware path."""
    verdict, evidence = manager.provenance()
    if not verdict.verified:
        say("No es un simulador verificado: solo monitorización. " + "; ".join(verdict.reasons))
        return False
    say(
        f"SIMULACIÓN SITL VERIFICADA (SYSID {verdict.system[0]}): SIM_SPEEDUP = {evidence.sim_speedup}, "
        f"pre-arm {'OK' if evidence.prearm_ok else 'NO superado'}, FS_GCS_ENABLE = {evidence.fs_gcs_enable}"
    )
    confirmations = []
    for item in SITL_CHECKLIST:
        answer = ask(f"  ¿{item}? [s/N] ").strip().lower()
        confirmations.append(answer in ("s", "si", "sí", "y", "yes"))
        if not confirmations[-1]:
            say("Autorización cancelada.")
            return False
    typed = ask("  Escribe el SYSID del vehículo: ")
    decision = manager.guard.authorize_simulation(confirmations, typed)
    say(decision.reason)
    return bool(decision)


def keyboard_control(manager: DroneManager, say: Callable[[str], None] = print) -> None:
    """Drive with the keyboard until ESC; the vehicle then holds its position."""
    try:
        from pynput import keyboard
    except ImportError:
        say("Falta pynput: uv sync --group console")
        return
    if not manager.set_mode_infantil():
        say(f"Control por teclado no disponible: {manager.last_error or 'sesión no autorizada'}")
        return
    pressed: set = set()
    done = threading.Event()
    lock = threading.Lock()

    def push():
        with lock:
            manager.kb_controller.set_pressed_keys(set(pressed))

    def on_press(key):
        name = key_name(key)
        if name == "esc":
            done.set()
            return False
        if name:
            pressed.add(name)
            push()

    def on_release(key):
        name = key_name(key)
        if name:
            pressed.discard(name)
            push()

    say(KEY_HELP)
    listener = keyboard.Listener(on_press=on_press, on_release=on_release)
    listener.start()
    if getattr(listener, "IS_TRUSTED", True) is False:
        say(
            "macOS no deja leer el teclado: da permiso de Accesibilidad a esta terminal. ESC no funcionará; Ctrl+C para salir."
        )
    try:
        while not done.is_set() and manager.current_mode == manager.MODE_MANUAL_KEYBOARD:
            done.wait(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        listener.stop()
        pressed.clear()
        manager.stop_active_controller()  # zero velocity: holds position
        flush_terminal_input()
        say("Modo teclado terminado: el vehículo mantiene la posición.")


def flush_terminal_input() -> None:
    """Drop the keystrokes pynput saw that the terminal also buffered."""
    try:
        if os.name == "nt":
            import msvcrt

            while msvcrt.kbhit():
                msvcrt.getwch()
        else:
            import termios

            termios.tcflush(sys.stdin, termios.TCIFLUSH)
    except Exception:
        pass


def wait_landed(
    manager: DroneManager, say: Callable[[str], None] = print, timeout_s: float = 180.0
) -> None:
    vehicle = manager.link.vehicle
    deadline = time.monotonic() + timeout_s
    try:
        while time.monotonic() < deadline and vehicle.armed:
            alt = vehicle.location.global_relative_frame.alt
            say(f"  Descendiendo… {alt:.1f} m" if alt is not None else "  Descendiendo…")
            time.sleep(1.0)
    except KeyboardInterrupt:
        say("Espera interrumpida (el aterrizaje sigue).")
        return
    say("En tierra y desarmado." if not vehicle.armed else "Sigue armado tras la espera.")


def ticker(manager: DroneManager, stop: threading.Event) -> None:
    """Control loop, as the app's worker: guard expiry/provenance checks and keyboard setpoints."""
    while not stop.is_set():
        try:
            manager.tick()
        except Exception as exc:
            print(f"[CONSOLA] tick: {exc}")
        stop.wait(TICK_S)


def menu(
    manager: DroneManager, ask: Callable[[str], str] = input, say: Callable[[str], None] = print
) -> None:
    while True:
        say(MENU)
        say(status_line(manager))
        try:
            choice = ask("Opción: ").strip()
        except EOFError, KeyboardInterrupt:
            choice = "0"
        if choice == "1":
            if manager.guard.state != cg.AUTHORIZED and not authorize(manager, ask, say):
                continue
            try:
                altitude = float(ask("  Altura de despegue (m, 1-10) [3]: ").strip() or 3)
            except ValueError:
                say("Altura no válida.")
                continue
            if not 1 <= altitude <= 10:
                say("Altura fuera de 1-10 m.")
                continue
            ok = manager.arm_and_takeoff_safe(altitude=altitude)
            say("Altura alcanzada." if ok else f"Despegue no completado: {manager.last_error}")
        elif choice == "2":
            keyboard_control(manager, say)
        elif choice == "3":
            say("LAND solicitado." if manager.land() else f"LAND rechazado: {manager.last_error}")
            if manager.link and manager.link.vehicle and manager.link.vehicle.armed:
                wait_landed(manager, say)
        elif choice == "4":
            say(
                "RTL solicitado."
                if manager.return_to_launch()
                else f"RTL rechazado: {manager.last_error}"
            )
        elif choice == "5":
            verdict, _ = manager.provenance()
            say(
                f"Procedencia: {verdict.status}"
                + (f" ({'; '.join(verdict.reasons)})" if verdict.reasons else "")
            )
        elif choice == "6":
            manager.stop_active_controller()
            manager.guard.revoke("Revocada por el operador")
            say("Sesión revocada: solo monitorización.")
        elif choice == "0" and exit_allowed(manager, ask, say):
            return


def exit_allowed(
    manager: DroneManager, ask: Callable[[str], str] = input, say: Callable[[str], None] = print
) -> bool:
    snap = manager.snapshot()
    if snap.armed is False:
        return True
    say("El vehículo sigue ARMADO (o su estado es desconocido). Aterriza antes de salir.")
    return ask("  Escribe SALIR para cerrar igualmente: ").strip() == "SALIR"


def main(argv: Iterable[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__.split("\n\n")[0], formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--connect",
        default=os.getenv("SIM_conn_str") or "udpin:0.0.0.0:14560",  # noqa: SIM112
        help="cadena MAVLink del SITL (por defecto SIM_conn_str o udpin:0.0.0.0:14560)",
    )
    args = parser.parse_args(list(argv) if argv is not None else None)

    manager = DroneManager()
    if not manager.setup_drone(connection_string=args.connect):
        print("No se pudo conectar.")
        return 1
    stop = threading.Event()
    threading.Thread(target=ticker, args=(manager, stop), daemon=True, name="console-tick").start()
    try:
        print("Comprobando que el vehículo es un SITL…")
        verdict, _ = wait_for_provenance(manager)
        if verdict.verified:
            print(f"SITL verificado: SYSID {verdict.system[0]}.")
        else:
            print(
                "No se ha verificado un SITL: solo monitorización ("
                + "; ".join(verdict.reasons)
                + ")."
            )
        menu(manager)
    finally:
        manager.stop_active_controller()
        manager.guard.revoke("Consola cerrada")
        stop.set()
        if manager.link:
            manager.link.disconnect()
    return 0


if __name__ == "__main__":
    sys.exit(main())
