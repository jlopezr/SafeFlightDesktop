"""Native Flet photograph/mission import checks with independent TCP tripwires.

Only view navigation, file paths and read-only import buttons are exercised.
The owned vehicle endpoints never send telemetry and record unexpected traffic.
Screenshots require ownership of the foreground before and after capture.
"""

import argparse
import hashlib
import json
import os
import re
from pathlib import Path
import socket
import subprocess
import sys
import threading
import time

from PIL import ImageGrab
from pywinauto import Desktop, mouse
import win32con
import win32gui

TITLE = "SafeFlight Desktop · Flota SITL"
ROOT = Path(__file__).resolve().parents[2]


def run(
    source,
    output,
    album,
    mission_directory=None,
    executable=None,
    exchange_directory=None,
    replay_directory=None,
):
    assert sys.platform == "win32"
    assert not Desktop(backend="uia").windows(title=TITLE), "Existing fleet window"
    output = output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    config = output / "config"
    config.mkdir()
    stop = threading.Event()
    traffic = []
    connections = []
    listeners = []
    workers = []

    def listen(sock, sysid):
        while not stop.is_set():
            try:
                peer, address = sock.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            connections.append(dict(sysid=sysid, peer=str(address)))
            with peer:
                peer.settimeout(0.3)
                try:
                    data = peer.recv(65536)
                    if data:
                        traffic.append(
                            dict(
                                sysid=sysid,
                                bytes=len(data),
                                sha256=hashlib.sha256(data).hexdigest(),
                            )
                        )
                except socket.timeout:
                    pass

    vehicles = []
    for i in (1, 2):
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        sock.settimeout(0.2)
        listeners.append(sock)
        thread = threading.Thread(target=listen, args=(sock, i), daemon=True)
        thread.start()
        workers.append(thread)
        vehicles.append(
            dict(
                vehicle_id=f"drone_0{i}",
                name=f"Ensayo {i}",
                system_id=i,
                endpoint=dict(
                    transport="tcp", host="127.0.0.1", port=sock.getsockname()[1], local_port=0
                ),
                video_source=f"sim:drone_0{i}",
                requested_speed_mps=1.0,
                validated_ceiling_m=None,
                trajectory=dict(name="offline", points=[]),
            )
        )
    cfg = config / "fleet.json"
    cfg.write_text(json.dumps(dict(schema=1, vehicles=vehicles)), encoding="utf-8")
    original_config = hashlib.sha256(cfg.read_bytes()).hexdigest()
    env = {
        **os.environ,
        "ENV_MODE": "dev",
        "SAFEFLIGHT_CONFIG_DIR": str(config),
        "SAFEFLIGHT_LOG_DIR": str(output / "logs"),
    }
    env.pop("TFG_SAFEFLIGHT_EXCHANGE_DIR", None)
    if exchange_directory:
        env["TFG_SAFEFLIGHT_EXCHANGE_DIR"] = str(exchange_directory.resolve())
    if replay_directory:
        env["TFG_SAFEFLIGHT_EXCHANGE_DIR"] = str(replay_directory.resolve())
    for name in ("SIM_conn_str", "REAL_conn_str"):
        env.pop(name, None)
    report = dict(
        completed=False,
        flight_requested=False,
        mavlink_connections=connections,
        mavlink_frames=traffic,
        steps=[],
    )
    source_root = source.resolve().parent if source else ROOT / "src" / "safeflight"
    report["source_sha256"] = {
        p: hashlib.sha256((source_root / p).read_bytes()).hexdigest()
        for p in (
            "app.py",
            "ui/fleet_app.py",
            "camera/virtual_photo_album.py",
            "supervisor/fleet_adapter.py",
            "supervisor/mission.py",
            "supervisor/exchange.py",
            "camera/camera_telemetry.py",
            "supervisor/observation.py",
        )
        if (source_root / p).exists()
    }
    if executable:
        report["executable_sha256"] = hashlib.sha256(executable.read_bytes()).hexdigest()
    process = None
    window = None

    def wait(predicate, seconds=30):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if replay_directory and (replay_directory / "abort-replay").exists():
                raise RuntimeError("Coordinator aborted replay; inspect producer log")
            assert process.poll() is None, "Application exited"
            result = predicate()
            if result:
                return result
            time.sleep(0.2)
        raise TimeoutError("Native UI condition timed out")

    def texts():
        result = []
        for control in window.descendants():
            result.append(control.window_text())
            try:
                value = control.iface_value.CurrentValue
                if isinstance(value, str):
                    result.append(value)
            except Exception:
                pass
        return result

    def foreground():
        hwnd = window.handle
        win32gui.ShowWindow(hwnd, win32con.SW_MAXIMIZE)
        try:
            win32gui.SetForegroundWindow(hwnd)
        except Exception:
            pass
        window.set_focus()
        wait(lambda: win32gui.GetForegroundWindow() == hwnd, 5)

    def click(label):
        candidates = [
            c for c in window.descendants(control_type="Button") if c.window_text() == label
        ]
        if label == "Cerrar":
            candidates = [
                c for c in candidates if c.parent().element_info.control_type != "TitleBar"
            ]
        assert len(candidates) == 1, (label, texts())
        candidates[0].iface_invoke.Invoke()
        time.sleep(0.3)

    def enter(label, value):
        external_top()

        def resolve():
            candidates = [
                c for c in window.descendants(control_type="Edit") if c.window_text() == label
            ]
            if not candidates:
                return None
            assert len({str(c.rectangle()) for c in candidates}) == 1, (label, texts())
            return candidates[0]

        control = wait(resolve, 10)
        foreground()
        control.set_focus()
        control.type_keys("^a")
        control.type_keys(value, with_spaces=True, pause=0.001)

    def external_top():
        foreground()
        rect = window.rectangle()
        mouse.scroll(coords=(rect.left + 650, rect.top + 550), wheel_dist=40)
        time.sleep(0.3)

    def shot(name):
        foreground()
        time.sleep(0.3)
        assert win32gui.GetForegroundWindow() == window.handle
        image = ImageGrab.grab(bbox=win32gui.GetWindowRect(window.handle), all_screens=True)
        assert win32gui.GetForegroundWindow() == window.handle
        image.save(output / (name + ".png"))

    with (output / "console.txt").open("w", encoding="utf-8") as log:
        try:
            command = (
                [str(executable.resolve())]
                if executable
                else [sys.executable, "-B", str(source.resolve())]
            )
            process = subprocess.Popen(
                command + ["--fleet"], cwd=output, env=env, stdout=log, stderr=log
            )
            (output / "application-process.json").write_text(
                json.dumps(dict(pid=process.pid, command=command, started_at=time.time())),
                encoding="utf-8",
            )

            def ready():
                nonlocal window
                wins = Desktop(backend="uia").windows(title=TITLE)
                if wins:
                    window = wins[0]
                    return "Fotografías virtuales" in texts()
                return False

            wait(ready, 60)

            def enabled_flags():
                return {
                    name: [
                        c.is_enabled()
                        for c in window.descendants(control_type="Button")
                        if c.window_text() == name
                    ]
                    for name in ("ARM", "TAKEOFF")
                }

            report["native_control_flags_before"] = enabled_flags()
            click("Ensayo 2 · drone_02")
            wait(lambda: "Ensayo 2 · SYSID 2" in texts())
            click("Fotografías virtuales")
            enter("Informe de fotografías virtuales (report.json)", str(album.resolve()))
            click("Cargar fotografías")
            wait(lambda: any("2 capturas importadas" in t for t in texts()))
            names = texts()
            assert any("drone_01 · SYSID 1 · OK" in t and "AGL 60 m" in t for t in names)
            assert any("drone_02 · SYSID 2 · OK" in t and "AGL 80 m" in t for t in names)
            assert "Ensayo 2 · SYSID 2" in names
            assert all(
                any("Fotografía virtual " + key == t for t in names)
                for key in ("drone_01", "drone_02")
            )
            assert not any("Error displaying" in t for t in names)
            shot("01-two-virtual-photos")
            report["steps"].append(
                "Two independent historical photos and AGL references rendered; manual selection retained"
            )
            click("Metadatos drone_01")
            wait(lambda: any("Metadatos de fotografía · drone_01" in t for t in texts()))
            assert any(
                "explicit synthetic flat-ground scenario" in t and "Integridad SHA-256" in t
                for t in texts()
            )
            shot("01b-photo-metadata")
            click("Cerrar")
            enter("Informe de fotografías virtuales (report.json)", str(output / "missing.json"))
            click("Cargar fotografías")
            wait(lambda: any("Álbum RECHAZADO" in t for t in texts()))
            assert not any("drone_01 · SYSID 1 · OK" in t for t in texts())
            shot("02-invalid-album-cleared")
            report["steps"].append("Invalid album clears old images and shows rejection")
            if replay_directory:
                replay_directory = replay_directory.resolve()
                click("Replay / observación")
                wait(lambda: any("Esperando observation.json" in t for t in texts()))
                shot("00-replay-readers-ready")
                (replay_directory / "request-play").write_text(
                    "native reader ready", encoding="utf-8"
                )
                click("Misión del Supervisor")
                wait(lambda: any("HISTÓRICA · COMPLETED · SUP-" in t for t in texts()), 60)
                shot("03-replay-historical-mission")
                click("Replay / observación")

                def observed_states():
                    result = {}
                    for value in texts():
                        if "Traza:" not in value:
                            continue
                        match = re.search(
                            r"(drone_01|drone_02|rover_01) · SYSID ([123]) · (UNKNOWN|NOT_STARTED|RUNNING|COMPLETED)",
                            value,
                        )
                        if match:
                            result[match[1]] = dict(sysid=int(match[2]), state=match[3], text=value)
                    return result

                def states_are(**expected):
                    actual = observed_states()
                    return (
                        actual
                        if all(actual.get(k, {}).get("state") == v for k, v in expected.items())
                        else None
                    )

                def replay_scroll(distance):
                    # Wheel over the map zooms the map. Scroll the containing
                    # column over a visible caption/card outside the map.
                    outer = window.rectangle()
                    for c in window.descendants():
                        values = [c.window_text()]
                        try:
                            values.append(c.iface_value.CurrentValue)
                        except Exception:
                            pass
                        if not any(
                            isinstance(v, str)
                            and v.startswith(
                                (
                                    "REPLAY — ARDUPILOT SITL",
                                    "Observación aceptada",
                                    "Observación RECHAZADA",
                                    "Vuelo original",
                                    "Registro histórico",
                                    "Consultar drone_",
                                    "Consultar rover_",
                                )
                            )
                            for v in values
                        ):
                            continue
                        b = c.rectangle()
                        if (
                            b.left > outer.left + 470
                            and b.top > outer.top + 245
                            and b.bottom < outer.bottom - 20
                            and b.height() > 5
                        ):
                            foreground()
                            mouse.scroll(
                                coords=(b.left + 10, b.top + b.height() // 2), wheel_dist=distance
                            )
                            time.sleep(0.3)
                            return
                    raise AssertionError("No visible replay caption available for outer scrolling")

                wait(lambda: len(observed_states()) == 3, 60)
                report["replay_samples"] = []

                def sample(stage):
                    def all_states():
                        actual = observed_states()
                        return actual if len(actual) == 3 else None

                    states = wait(all_states, 10)
                    values = texts()
                    report["replay_samples"].append(
                        dict(
                            stage=stage,
                            observed_at=time.time(),
                            vehicles=states,
                            clock=[t for t in values if t.startswith("Vuelo original ")],
                            source=[t for t in values if "REPLAY — ARDUPILOT SITL" in t],
                        )
                    )

                sample("three-vehicles")
                wait(
                    lambda: states_are(
                        drone_01="RUNNING", drone_02="RUNNING", rover_01="NOT_STARTED"
                    ),
                    180,
                )
                click("Centrar observaciones")
                time.sleep(1)

                def map_visible():
                    bounds = window.rectangle()
                    found = {}
                    for c in window.descendants():
                        match = re.match(r"^(D1|D2|R1)(?:\.|$)", c.window_text())
                        if match:
                            r = c.rectangle()
                            if (
                                r.left > bounds.left + 470
                                and r.top > bounds.top + 200
                                and r.bottom < bounds.bottom - 20
                            ):
                                found[match[1]] = str(r)
                    if len(found) == 3:
                        report["visible_marker_bounds"] = found
                        return True
                    return False

                for _ in range(12):
                    if map_visible():
                        break
                    replay_scroll(-2)
                assert map_visible(), "Three markers must be painted inside the window"
                sample("both-drones-running")
                shot("04-replay-three-vehicles-map")
                # Optional short recording of this actual owned Flet window.
                try:
                    import av

                    container = av.open(str(output / "replay-window.mp4"), "w")
                    try:
                        stream = container.add_stream("mpeg4", rate=3)
                        stream.width, stream.height, stream.pix_fmt = 1280, 720, "yuv420p"
                        for _ in range(45):
                            assert win32gui.GetForegroundWindow() == window.handle, (
                                "Foreground lost; capture stopped"
                            )
                            frame = ImageGrab.grab(
                                bbox=win32gui.GetWindowRect(window.handle), all_screens=True
                            )
                            assert win32gui.GetForegroundWindow() == window.handle, (
                                "Foreground changed during capture"
                            )
                            image = frame.convert("RGB").resize((1280, 720))
                            container.mux(stream.encode(av.VideoFrame.from_image(image)))
                            time.sleep(1 / 3)
                        container.mux(stream.encode())
                    finally:
                        container.close()
                    report["video_complete"] = True
                except Exception as exc:
                    report["video_complete"] = False
                    report["video_limitation"] = str(exc)
                replay_scroll(80)
                # Query the external vehicle through its separate consultation card.
                for _ in range(12):
                    buttons = [
                        c
                        for c in window.descendants(control_type="Button")
                        if c.window_text() == "Consultar rover_01"
                    ]
                    if buttons and buttons[0].rectangle().bottom < window.rectangle().bottom - 10:
                        break
                    replay_scroll(-3)
                click("Consultar rover_01")
                wait(lambda: any(t.startswith("Consulta rover_01") for t in texts()))
                assert "Ensayo 2 · SYSID 2" in texts()
                wait(
                    lambda: states_are(
                        drone_01="COMPLETED", drone_02="COMPLETED", rover_01="RUNNING"
                    ),
                    180,
                )
                sample("rover-running")
                shot("05-replay-rover-running")
                wait(lambda: (replay_directory / "producer-finished").exists(), 180)
                wait(
                    lambda: states_are(
                        drone_01="COMPLETED", drone_02="COMPLETED", rover_01="UNKNOWN"
                    ),
                    20,
                )
                sample("end-rover-unknown")
                replay_scroll(80)
                shot("06-replay-rover-unknown")
                (replay_directory / "request-replay-corrupt").write_text(
                    "fault injection requested by test", encoding="utf-8"
                )
                wait(
                    lambda: any(
                        "Observación RECHAZADA" in t and "CONTENT_HASH_MISMATCH" in t
                        for t in texts()
                    ),
                    20,
                )
                wait(
                    lambda: states_are(
                        drone_01="COMPLETED", drone_02="COMPLETED", rover_01="UNKNOWN"
                    ),
                    10,
                )
                shot("07-replay-corrupt-preserved")
                (replay_directory / "restore-replay").write_text(
                    "restore original bytes", encoding="utf-8"
                )
                wait(
                    lambda: any(
                        t.startswith("REPLAY — ARDUPILOT SITL · CADUCADO") for t in texts()
                    ),
                    20,
                )
                sample("expired")
                shot("08-replay-expired")
                click("Misión del Supervisor")
                external_top()
                assert any("HISTÓRICA · COMPLETED · SUP-" in t for t in texts()) and any(
                    "RUN_END" in t for t in texts()
                )
                click("Fotografías virtuales")
                enter("Informe de fotografías virtuales (report.json)", str(album.resolve()))
                click("Cargar fotografías")
                wait(lambda: any("2 capturas importadas" in t for t in texts()))
                assert any("pose SYNTHETIC" in t for t in texts())
                shot("09-synthetic-photographs-separate")
                report["steps"].append(
                    "Real three-vehicle paced SITL replay displayed in independent map; consultation did not select local vehicle; corrupt update retained the last valid view; expiry and original mission/timeline preserved; photos remain synthetic"
                )
                report["native_control_flags_after"] = enabled_flags()
                assert report["native_control_flags_after"] == report["native_control_flags_before"]
            if mission_directory or exchange_directory:
                mission_directory = (exchange_directory or mission_directory).resolve()
                click("Misión del Supervisor")
                if not exchange_directory:
                    enter(
                        "Archivo de estado del supervisor TFG",
                        str(mission_directory / "planned.json"),
                    )
                    click("Cargar estado TFG (solo lectura)")
                wait(lambda: any("OFFLINE · PLANNED · SUP-" in t for t in texts()))
                if exchange_directory:
                    assert any(
                        "Intercambio aceptado · actualización 1 · PLANNING_STATE" in t
                        for t in texts()
                    )
                assert any("drone_01 · SYSID 1 · PLANNED" in t for t in texts())
                assert any("rover · SYSID 3 · PLANNED" in t for t in texts())
                shot("03-supervisor-planned")
                report["steps"].append(
                    "Actual producer PLANNED file loaded and rendered without retargeting local selection"
                )
                # Test-only handshake with the separate producer process. The
                # application itself only reads the selected snapshot file.
                (mission_directory / "request-completed").write_text(
                    json.dumps(dict(planned_rendered_at=time.time())), encoding="utf-8"
                )
                if not exchange_directory:
                    wait(lambda: (mission_directory / "completed.json").is_file(), 60)
                    enter(
                        "Archivo de estado del supervisor TFG",
                        str(mission_directory / "completed.json"),
                    )
                    click("Cargar estado TFG (solo lectura)")
                wait(lambda: any("HISTÓRICA · COMPLETED · SUP-" in t for t in texts()))
                if exchange_directory:
                    assert any(
                        "Intercambio aceptado · actualización 2 · HISTORICAL_RECORD" in t
                        for t in texts()
                    )
                assert "Ensayo 2 · SYSID 2" in texts()
                wait(lambda: enabled_flags() == report["native_control_flags_before"], 5)
                report["native_control_flags_after"] = enabled_flags()
                shot("04-supervisor-completed")

                def timeline_visible():
                    outer = window.rectangle()
                    for control in window.descendants():
                        values = [control.window_text()]
                        try:
                            values.append(control.iface_value.CurrentValue)
                        except Exception:
                            pass
                        if any(isinstance(t, str) and "RUN_END" in t for t in values):
                            bounds = control.rectangle()
                            if bounds.top >= outer.top + 200 and bounds.bottom <= outer.bottom - 25:
                                report["timeline_visible_bounds"] = str(bounds)
                                return True
                    return False

                for _ in range(20):
                    if timeline_visible():
                        break
                    foreground()
                    rect = window.rectangle()
                    mouse.scroll(coords=(rect.left + 650, rect.top + 600), wheel_dist=-4)
                    time.sleep(0.3)
                assert timeline_visible(), "Timeline exists but is outside the visible viewport"
                shot("05-supervisor-timeline")
                # UIA can expose the full selectable text while only its upper
                # lines are painted. Also capture the real bottom of the view.
                foreground()
                rect = window.rectangle()
                mouse.scroll(coords=(rect.left + 650, rect.top + 600), wheel_dist=-40)
                time.sleep(0.4)
                shot("05b-supervisor-timeline-end")
                report["steps"].append(
                    "Actual producer historical COMPLETED file, evidence and original timeline rendered; no LIVE claim"
                )
                external_top()
                if exchange_directory:
                    (mission_directory / "request-corrupt").write_text(
                        "fault-injection requested by test only", encoding="utf-8"
                    )
                    wait(
                        lambda: any(
                            "Intercambio RECHAZADO" in t and "CONTENT_HASH_MISMATCH" in t
                            for t in texts()
                        )
                    )
                    assert any("HISTÓRICA · COMPLETED · SUP-" in t for t in texts())
                    assert any("RUN_END" in t for t in texts())
                    assert "Ensayo 2 · SYSID 2" in texts()
                    report["automatic_exchange"] = True
                    report["steps"].append(
                        "Periodic current.json updates rendered PLANNED and historical COMPLETED without manual imports; corrupt update rejected, previous mission/timeline retained"
                    )
                    shot("06-supervisor-invalid-rejected")
                    click("Detener observación")
                else:
                    enter(
                        "Archivo de estado del supervisor TFG",
                        str(mission_directory / "invalid.json"),
                    )
                    click("Cargar estado TFG (solo lectura)")
                    wait(
                        lambda: any(
                            "Snapshot RECHAZADO" in t and "MISSION_FIELDS" in t for t in texts()
                        )
                    )
                    shot("06-supervisor-invalid-rejected")
                    enter(
                        "Archivo de estado del supervisor TFG",
                        str(mission_directory / "completed.json"),
                    )
                    click("Cargar estado TFG (solo lectura)")
                    wait(
                        lambda: any("Snapshot RECHAZADO" in t and "repetido" in t for t in texts())
                    )
                    report["steps"].append("Invalid and repeated mission files rejected atomically")
            click("Operación local")
            wait(lambda: "Ensayo 2 · SYSID 2" in texts())
            assert not any("Error displaying" in t for t in texts())
            time.sleep(0.5)
            states = {}
            for path in (output / "logs/fleet").glob("*/*.jsonl"):
                events = [
                    json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()
                ]
                assert not any(e["event"] in ("CONNECT", "PENDING", "COMMAND") for e in events)
                rows = [e for e in events if e["event"] == "TELEMETRY"]
                if rows:
                    states[path.stem] = rows[-1]["detail"]
            assert len(states) == 2 and all(
                not s["snapshot"]["connected"] and s["authorization"]["state"] == "MONITOR"
                for s in states.values()
            )
            assert not connections and not traffic
            assert hashlib.sha256(cfg.read_bytes()).hexdigest() == original_config
            report.update(
                final_local_states=states,
                configuration_unchanged=True,
                selected_vehicle_unchanged=True,
            )
            window.close()
            process.wait(20)
            assert process.returncode == 0
            report.update(completed=True, exit_code=process.returncode)
        except Exception as exc:
            report["error"] = type(exc).__name__ + ": " + str(exc)
            if window:
                try:
                    (output / "controls.json").write_text(
                        json.dumps(texts(), ensure_ascii=False, indent=2), encoding="utf-8"
                    )
                except Exception:
                    pass
                try:
                    shot("failure-state")
                except Exception:
                    pass
            raise
        finally:
            if process and process.poll() is None:
                if window:
                    try:
                        window.close()
                        process.wait(10)
                    except Exception:
                        pass
                if process.poll() is None:
                    process.terminate()
                    process.wait(10)
            stop.set()
            for sock in listeners:
                sock.close()
            for worker in workers:
                worker.join(1)
            (output / "report.json").write_text(
                json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
    print(json.dumps(report, ensure_ascii=True))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    entry = parser.add_mutually_exclusive_group(required=True)
    entry.add_argument("--source", type=Path)
    entry.add_argument("--executable", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--album",
        type=Path,
        default=ROOT / "docs/evaluation/virtual-camera-20261129/orthophoto/report.json",
    )
    parser.add_argument("--mission-directory", type=Path)
    parser.add_argument("--exchange-directory", type=Path)
    parser.add_argument("--replay-directory", type=Path)
    args = parser.parse_args()
    run(
        args.source,
        args.output,
        args.album,
        args.mission_directory,
        args.executable,
        args.exchange_directory,
        args.replay_directory,
    )
