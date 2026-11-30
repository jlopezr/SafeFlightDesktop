#!/usr/bin/env python3
"""Native Windows E2E of src/safeflight/app.py --fleet using real UI Automation input.
No flight model imports, RPC command hooks, parameter writes, or MAVLink sender.
Requires the two OWNED SITL containers started with preserved configuration.
Telemetry/logs are read-only evidence. --prepare-only never authorises or flies.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import itertools
import json
import math
import os
import shutil
import subprocess
import sys
import time
import traceback
from datetime import UTC, datetime
from pathlib import Path

from pywinauto import Desktop, mouse

ROOT = Path(__file__).resolve().parents[2]
TITLE = "SafeFlight · Flota SITL"
KEYS = ("drone_01", "drone_02")


def save(path, data):
    with path.open("w", encoding="utf-8", newline="\n") as out:
        json.dump(data, out, ensure_ascii=False, indent=2)
        out.write("\n")


def distance(a, b):
    return math.hypot(
        (a["lat"] - b["lat"]) * 111319.5,
        (a["lon"] - b["lon"]) * 111319.5 * math.cos(math.radians(a["lat"])),
    )


class Run:
    def __init__(self, prepare_only=False, executable=None):
        self.prepare_only = prepare_only
        self.executable = executable.resolve() if executable else None
        self.started = time.time()
        self.stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        self.out = ROOT / "docs" / "evaluation" / "multidrone-windows-e2e" / self.stamp
        self.out.mkdir(parents=True)
        self.work = ROOT / "build" / "windows-e2e" / self.stamp
        self.config = self.work / "config"
        self.config.mkdir(parents=True)
        self.report = dict(
            simulation_only=True,
            native_windows=True,
            entrypoint="src/safeflight/app.py --fleet",
            python=sys.executable,
            python_version=sys.version,
            started_at=self.started,
            steps=[],
            flight_requested=not prepare_only,
            completed=False,
        )
        if self.executable:
            self.report.update(
                entrypoint="SafeFlight.exe --fleet",
                executable_sha256=hashlib.sha256(self.executable.read_bytes()).hexdigest(),
            )
        self.proc = None
        self.win = None
        self.samples = {k: [] for k in KEYS}
        self.flush()

    def flush(self):
        save(self.out / "report.json", self.report)

    def step(self, label, ok=True, **detail):
        entry = dict(
            step=label, ok=bool(ok), elapsed_s=round(time.time() - self.started, 2), detail=detail
        )
        self.report["steps"].append(entry)
        self.flush()
        print(json.dumps(entry, ensure_ascii=True), flush=True)
        if not ok:
            raise AssertionError(label)

    def wait(self, fn, timeout=30):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            value = fn()
            if value:
                return value
            time.sleep(0.2)
        raise TimeoutError("condition not met within " + str(timeout) + "s")

    def events(self, key):
        events = []
        for path in (self.work / "logs" / "fleet").glob("*/" + key + ".jsonl"):
            for line in path.read_text(encoding="utf-8").splitlines():
                try:
                    events.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
        return events

    def telemetry(self, key):
        samples = [e for e in self.events(key) if e["event"] == "TELEMETRY"]
        self.samples[key] = samples
        return samples[-1] if samples else {}

    def snap(self, key):
        return self.telemetry(key).get("detail", {}).get("snapshot", {})

    def auth(self, key):
        return self.telemetry(key).get("detail", {}).get("authorization", {})

    def path(self, key):
        return self.telemetry(key).get("detail", {}).get("trajectory") or {}

    def fresh(self, key):
        e = self.telemetry(key)
        s = e.get("detail", {}).get("snapshot", {})
        return bool(
            s.get("connected") and s.get("heartbeat_age_s", 99) < 2 and time.time() - e["time"] < 3
        )

    def preflight(self):
        if sys.platform != "win32":
            raise RuntimeError("This test requires native Windows Python")
        if Desktop(backend="uia").windows(title=TITLE):
            raise RuntimeError("Existing fleet window: do not share this experiment")
        docker = (
            shutil.which("docker") or r"C:\Program Files\Docker\Docker\resources\bin\docker.exe"
        )

        def inspect(*args):
            return json.loads(subprocess.check_output([docker, *args], text=True))

        manifest = json.loads((ROOT / "build" / "fleet-sitl" / "isolation.json").read_text())
        assert manifest.get("configuration_reused") is True, (
            "use --reuse-config; do not rewrite failsafes"
        )
        owned = {c["name"] for c in manifest["containers"]}
        active = subprocess.check_output(
            [docker, "ps", "--format", "{{.Names}} {{.Image}}"], text=True
        )
        for line in active.splitlines():
            if any(
                s in line.lower() for s in ("ardupilot", "sitl", "mavproxy", "gazebo", "safeflight")
            ):
                assert line.split()[0] in owned, "another flight experiment is active"
        serial = subprocess.check_output(
            [
                "powershell.exe",
                "-NoProfile",
                "-Command",
                "Get-CimInstance Win32_SerialPort | Select-Object DeviceID,Description | ConvertTo-Json -Compress",
            ],
            text=True,
        ).strip()
        assert not serial, "Serial device detected: abort before UI flight"
        processes = subprocess.check_output(
            [
                "powershell.exe",
                "-NoProfile",
                "-Command",
                'Get-CimInstance Win32_Process | Where-Object { $_.Name -match "MissionPlanner|QGroundControl|mavproxy|arducopter" } | Select-Object ProcessId,Name | ConvertTo-Json -Compress',
            ],
            text=True,
        ).strip()
        assert not processes, "Another hardware/flight process detected"
        networks = []
        for i, c in enumerate(manifest["containers"], 1):
            obj = inspect("inspect", c["name"])[0]
            assert obj["Id"] == c["id"] and obj["State"]["Running"]
            assert obj["Config"]["Labels"]["safeflight.demo"] == "fleet"
            assert obj["Config"]["Entrypoint"] == ["/opt/fleet/arducopter"]
            assert not obj["HostConfig"]["Privileged"] and not obj["HostConfig"]["Devices"]
            assert not obj["HostConfig"].get("DeviceRequests")
            assert obj["HostConfig"]["CapDrop"] == ["ALL"]
            assert obj["HostConfig"]["PortBindings"] == {
                "5760/tcp": [{"HostIp": "127.0.0.1", "HostPort": str(15759 + i)}]
            }
            assert obj["NetworkSettings"]["Ports"]["5760/tcp"] == [
                {"HostIp": "127.0.0.1", "HostPort": str(15759 + i)}
            ]
            assert all(not m["RW"] and m["Destination"] == "/opt/fleet" for m in obj["Mounts"])
            assert not any(
                "/dev" in m["Source"] or "docker.sock" in m["Source"] for m in obj["Mounts"]
            )
            net = inspect("network", "inspect", c["network"])[0]
            assert net["Options"]["com.docker.network.bridge.enable_ip_masquerade"] == "false"
            assert len(net["Containers"]) == 1
            networks.append(net["Id"])
        assert len(set(networks)) == 2
        for name, digest in manifest["parameter_sha256"].items():
            assert (
                hashlib.sha256((ROOT / "build" / "fleet-sitl" / name).read_bytes()).hexdigest()
                == digest
            )
        self.manifest = manifest
        self.report["isolation"] = manifest
        self.step(
            "isolation accredited; no serial hardware or flight bridge",
            serial_ports=[],
            other_flight_processes=[],
            parameters_preserved=True,
        )

    def launch(self):
        save(
            self.config / "fleet.json",
            dict(
                schema=1,
                vehicles=[
                    dict(
                        vehicle_id=key,
                        name=f"Dron {i}",
                        system_id=i,
                        endpoint=dict(
                            transport="tcp", host="127.0.0.1", port=15759 + i, local_port=0
                        ),
                        video_source="sim:" + key,
                        trajectory=dict(name=key + " GUIDED", points=[]),
                    )
                    for i, key in enumerate(KEYS, 1)
                ],
            ),
        )
        env = {
            **os.environ,
            "SAFEFLIGHT_CONFIG_DIR": str(self.config),
            "SAFEFLIGHT_LANG": "es",  # the checks look for the Spanish texts
            "SAFEFLIGHT_LOG_DIR": str(self.work / "logs"),
        }
        self.console = (self.out / "console.txt").open("w", encoding="utf-8")
        command = (
            [str(self.executable), "--fleet"]
            if self.executable
            else [sys.executable, "-B", "-m", "safeflight", "--fleet"]
        )
        self.proc = subprocess.Popen(
            command, cwd=ROOT, env=env, stdout=self.console, stderr=self.console
        )

        def window():
            windows = Desktop(backend="uia").windows(title=TITLE)
            return windows[0] if windows and len(windows[0].descendants()) > 30 else None

        self.win = self.wait(window, 60)
        self.win.maximize()
        self.win.set_focus()
        self.step("open native " + self.report["entrypoint"], pid=self.proc.pid)

    def control(self, label, kind="Button"):
        matches = [e for e in self.win.descendants(control_type=kind) if e.window_text() == label]
        if not matches:
            raise LookupError((kind, label))
        return matches[0]

    def scroll_top(self):
        r = self.win.rectangle()
        mouse.scroll(coords=(r.left + 180, r.top + 400), wheel_dist=16)
        time.sleep(0.3)

    def click(self, label):
        if label in (
            "Conectar",
            "Desconectar",
            "Autorizar SITL",
            "TAKEOFF",
            "GUIDED",
            "ARM",
            "LAND",
            "RTL",
        ):
            self.scroll_top()
        control = self.reveal(label, "Button")
        if not control.is_enabled():
            raise RuntimeError("Disabled button: " + label)
        control.click_input()
        time.sleep(0.3)

    def select(self, key):
        self.click(f"Dron {KEYS.index(key) + 1} · {key}")

    def edit(self, label, value):
        control = self.reveal(label, "Edit")
        control.click_input()
        control.type_keys("^a")
        control.type_keys(value, with_spaces=True, with_newlines=True, pause=0.005)
        time.sleep(0.5)

    def reveal(self, label, kind):
        for _ in range(25):
            control = self.control(label, kind)
            rect = control.rectangle()
            outer = self.win.rectangle()
            if rect.top >= outer.top + 205 and rect.bottom <= outer.bottom - 45:
                return control
            direction = 3 if rect.top < outer.top + 205 else -3
            mouse.scroll(coords=(outer.left + 180, outer.top + 500), wheel_dist=direction)
            time.sleep(0.2)
        raise RuntimeError(
            f"Control could not be revealed: {label}; control={rect}; window={outer}; backend_exit={self.proc.poll()}"
        )

    def capture(self, name):
        self.win.capture_as_image().save(str(self.out / (name + ".png")))

    def connect_and_assign(self):
        for key in KEYS:
            self.select(key)
            self.click("Conectar")
            self.wait(lambda: self.fresh(key), 30)

        def position_ready(key):
            snapshot = self.snap(key)
            position = self.telemetry(key).get("detail", {}).get("position") or {}
            return (
                self.fresh(key)
                and snapshot.get("system_id") == KEYS.index(key) + 1
                and snapshot.get("component_id") == 1
                and (snapshot.get("gps_fix") or 0) >= 3
                and self.telemetry(key).get("detail", {}).get("prearm", {}).get("is_armable")
                is True
                and self.telemetry(key).get("detail", {}).get("prearm", {}).get("ekf_ok") is True
                and all(
                    position.get(c) is not None and math.isfinite(position[c])
                    for c in ("lat", "lon", "alt")
                )
                and (position["lat"], position["lon"]) != (0, 0)
            )

        self.wait(lambda: all(position_ready(k) for k in KEYS), 120)
        self.step(
            "two concurrent telemetry streams with valid GPS",
            snapshots={k: self.snap(k) for k in KEYS},
        )
        self.capture("01-two-connected")
        self.routes = {}
        for i, key in enumerate(KEYS, 1):
            self.select(key)
            loc = self.telemetry(key)["detail"]["position"]
            sign = 1 if i == 1 else -1
            alt = 3 if i == 1 else 4
            points = [
                dict(
                    x=loc["lat"] + sign * n / 111319.5,
                    y=loc["lon"] + e / (111319.5 * math.cos(math.radians(loc["lat"]))),
                    z=alt,
                )
                for n, e in ((10, 0), (10, 8), (0, 8))
            ]
            self.routes[key] = points
            text = "\n".join(f"{p['x']:.7f}, {p['y']:.7f}, {p['z']}" for p in points)
            self.edit("Trayectoria GUIDED · una línea: lat, lon, altura (m)", text)
            assign = self.control("Asignar trayectoria")
            r = assign.rectangle()
            outer = self.win.rectangle()
            if r.bottom > outer.bottom - 15:
                mouse.scroll(coords=(outer.left + 180, outer.top + 500), wheel_dist=-3)
                time.sleep(0.3)
            self.click("Asignar trayectoria")

            def saved():
                data = json.loads((self.config / "fleet.json").read_text(encoding="utf-8"))
                actual = next(
                    c["trajectory"]["points"] for c in data["vehicles"] if c["vehicle_id"] == key
                )
                return len(actual) == 3 and all(
                    abs(a["x"] - b["x"]) < 1e-7 and abs(a["y"] - b["y"]) < 1e-7 and a["z"] == b["z"]
                    for a, b in zip(actual, points, strict=False)
                )

            self.wait(saved, 8)
            self.step("assign independent route via native field " + key, points=points)
            self.scroll_top()
        self.capture("02-two-assigned-routes")

    def authorize(self, key, recovery=False):
        self.select(key)
        self.click("Autorizar SITL")
        boxes = [
            e
            for e in self.win.descendants(control_type="CheckBox")
            if e.window_text() != "Dibujar trayectoria del vehículo seleccionado"
        ]
        assert len(boxes) == 5, [e.window_text() for e in boxes]
        for box in boxes:
            if box.get_toggle_state() != 1:
                box.click_input(coords=(18, box.rectangle().height() // 2))
                time.sleep(0.25)
            self.wait(
                lambda: self.control(box.window_text(), "CheckBox").get_toggle_state() == 1, 3
            )
        self.edit("Escribe el SYSID", str(KEYS.index(key) + 1))
        end = time.monotonic() + 100
        while time.monotonic() < end:
            self.click("Autorizar")
            time.sleep(0.6)
            if self.auth(key).get("state") == "AUTHORIZED":
                break
            if not any(
                e.window_text() == "Autorizar" for e in self.win.descendants(control_type="Button")
            ):
                break
            time.sleep(2)
        self.wait(lambda: self.auth(key).get("state") == "AUTHORIZED", 5)
        entry = self.telemetry(key)
        auth = self.auth(key)
        assert (
            auth["connection_id"] == entry["connection_id"]
            and auth["system_id"] == KEYS.index(key) + 1
        )
        assert auth["recovery_only"] == recovery
        self.step(
            (
                "explicit recovery authorization "
                if recovery
                else "independent native authorization "
            )
            + key,
            connection_id=entry["connection_id"],
        )

    def fly(self):
        self.authorize(KEYS[0])
        self.step(
            "authorizing drone_01 does not authorize drone_02",
            self.auth(KEYS[1]).get("state") == "MONITOR",
        )
        self.authorize(KEYS[1])
        for i, key in enumerate(KEYS, 1):
            self.select(key)
            self.edit("Altura TAKEOFF / punto del mapa (1–10 m)", str(2 + i))
            self.click("GUIDED")
            self.wait(lambda: self.snap(key).get("mode") == "GUIDED", 12)
            self.click("ARM")
            self.wait(lambda: self.snap(key).get("armed") is True, 12)
            self.click("TAKEOFF")
            self.step("native GUIDED ARM TAKEOFF clicked " + key)
        for i, key in enumerate(KEYS, 1):
            self.wait(
                lambda: (
                    self.telemetry(key).get("detail", {}).get("position", {}).get("alt", 0)
                    >= (2 + i) * 0.95
                ),
                40,
            )
        self.step(
            "both takeoff altitudes confirmed",
            altitudes={k: self.telemetry(k)["detail"]["position"]["alt"] for k in KEYS},
        )
        self.capture("03-both-airborne")
        for key in KEYS:
            self.select(key)
            self.click("Ejecutar GUIDED")
            self.wait(lambda: self.path(key).get("is_active"), 8)
        self.select(KEYS[1])
        before = self.telemetry(KEYS[0])
        self.wait(lambda: self.telemetry(KEYS[0]).get("time", 0) > before["time"] + 2, 8)
        after = self.telemetry(KEYS[0])
        self.step(
            "drone_01 continues navigating while drone_02 selected",
            self.path(KEYS[0]).get("is_active")
            and distance(before["detail"]["position"], after["detail"]["position"]) > 0.3,
            movement_m=distance(before["detail"]["position"], after["detail"]["position"]),
        )
        self.select(KEYS[0])
        before = self.telemetry(KEYS[1])
        self.wait(lambda: self.telemetry(KEYS[1]).get("time", 0) > before["time"] + 2, 8)
        after = self.telemetry(KEYS[1])
        self.step(
            "drone_02 continues navigating while drone_01 selected",
            self.path(KEYS[1]).get("is_active")
            and distance(before["detail"]["position"], after["detail"]["position"]) > 0.3,
            movement_m=distance(before["detail"]["position"], after["detail"]["position"]),
        )
        self.capture("04-concurrent-guided-paths")
        self.wait(
            lambda: all(
                self.path(k).get("finished") and self.path(k).get("current_index") == 3
                for k in KEYS
            ),
            120,
        )
        self.step(
            "both native-started GUIDED routes completed", progress={k: self.path(k) for k in KEYS}
        )
        self.capture("05-both-routes-completed")
        tokens = {k: self.telemetry(k)["connection_id"] for k in KEYS}
        close_time = time.time()
        self.win.close()  # real native CLOSE event; must be refused while armed
        self.wait(lambda: all(self.auth(k).get("state") == "MONITOR" for k in KEYS), 10)
        self.wait(lambda: all(self.telemetry(k).get("time", 0) > close_time + 2 for k in KEYS), 8)
        self.step(
            "native close during armed flight retains both links and revokes sessions",
            self.proc.poll() is None
            and all(
                self.fresh(k)
                and self.snap(k).get("armed") is True
                and self.telemetry(k)["connection_id"] == tokens[k]
                for k in KEYS
            ),
        )
        self.capture("06-close-blocked-links-retained")
        for key in KEYS:
            self.authorize(key, recovery=True)
        self.select(KEYS[0])
        self.click("LAND")
        self.wait(lambda: self.snap(KEYS[0]).get("armed") is False, 90)
        self.first_disarm = self.telemetry(KEYS[0])
        self.step("native LAND and DISARM drone_01", snapshot=self.snap(KEYS[0]))
        self.click("Desconectar")
        self.wait(lambda: not self.snap(KEYS[0]).get("connected"), 10)
        self.wait(lambda: self.telemetry(KEYS[1]).get("time", 0) > self.first_disarm["time"] + 2, 8)
        self.step(
            "disconnect drone_01 preserves armed authorized drone_02",
            self.fresh(KEYS[1])
            and self.snap(KEYS[1]).get("armed") is True
            and self.auth(KEYS[1]).get("state") == "AUTHORIZED"
            and self.telemetry(KEYS[1])["connection_id"] == tokens[KEYS[1]],
        )
        self.capture("07-individual-disconnect")
        self.select(KEYS[1])
        self.click("RTL")
        self.wait(lambda: self.snap(KEYS[1]).get("mode") == "RTL", 12)
        self.wait(lambda: self.snap(KEYS[1]).get("armed") is False, 150)
        self.step("native RTL and DISARM drone_02", snapshot=self.snap(KEYS[1]))
        self.report["final_disarm_evidence"] = {
            KEYS[0]: self.first_disarm,
            KEYS[1]: self.telemetry(KEYS[1]),
        }
        self.capture("08-final-disarm")

    def finish(self):
        for name, digest in self.manifest["parameter_sha256"].items():
            assert (
                hashlib.sha256((ROOT / "build" / "fleet-sitl" / name).read_bytes()).hexdigest()
                == digest
            )
        self.step("failsafe parameter files unchanged; no PARAM_SET flight path")
        for key in KEYS:
            events = self.events(key)
            save(self.out / (key + "-events.json"), events)
            telemetry = [
                e
                for e in events
                if e["event"] == "TELEMETRY" and e["detail"]["snapshot"]["connected"]
            ]
            points = [
                e["detail"]["position"]
                for e in telemetry
                if (e["detail"]["snapshot"].get("gps_fix") or 0) >= 3
                and e["detail"]["position"]
                and all(e["detail"]["position"].get(c) is not None for c in ("lat", "lon", "alt"))
            ]
            armed = [e for e in telemetry if e["detail"]["snapshot"].get("armed")]
            modes = [e["detail"]["snapshot"]["mode"] for e in telemetry]
            metrics = dict(
                telemetry_samples=len(telemetry),
                max_altitude_m=max((p["alt"] for p in points if p["alt"] is not None), default=0),
                approximate_distance_m=sum(distance(a, b) for a, b in itertools.pairwise(points)),
                armed_first_seen=armed[0]["time"] if armed else None,
                armed_last_seen=armed[-1]["time"] if armed else None,
                connection_ids=sorted({e["connection_id"] for e in telemetry}),
                telemetry_sample_period_s=1,
                mode_sequence=[
                    mode for i, mode in enumerate(modes) if i == 0 or mode != modes[i - 1]
                ],
            )
            guided = [
                e
                for e in telemetry
                if (e["detail"].get("trajectory") or {}).get("is_active")
                and e["detail"]["snapshot"]["mode"] == "GUIDED"
            ]
            metrics.update(
                requested_horizontal_mps=1.0,
                maximum_guided_horizontal_mps=max(
                    (e["detail"].get("speed", {}).get("horizontal_mps") or 0 for e in guided),
                    default=None,
                ),
                maximum_guided_horizontal_monitor_mps=max(
                    (
                        e["detail"].get("speed", {}).get("guided_maximum_mps") or 0
                        for e in telemetry
                    ),
                    default=None,
                ),
                sustained_guided_excess_samples=sum(
                    bool(e["detail"].get("speed", {}).get("sustained")) for e in guided
                ),
                speed_ack_states=sorted(
                    {e["detail"].get("speed", {}).get("request_state", "UNKNOWN") for e in guided}
                ),
                maximum_rtl_horizontal_mps=max(
                    (
                        e["detail"].get("speed", {}).get("horizontal_mps") or 0
                        for e in telemetry
                        if e["detail"]["snapshot"]["mode"] == "RTL"
                    ),
                    default=None,
                ),
            )
            metrics["waypoint_nearest_sample_error_m"] = [
                min(
                    (
                        distance(e["detail"]["position"], dict(lat=p["x"], lon=p["y"]))
                        for e in guided
                        if e["detail"].get("position")
                    ),
                    default=None,
                )
                for p in self.routes.get(key, [])
            ]
            metrics["waypoint_controller_acceptance_m"] = 1.5
            metrics["waypoint_altitude_tolerance_m"] = 0.8
            save(self.out / (key + "-metrics.json"), metrics)
            if not self.prepare_only:
                self.step(
                    "measured GUIDED speed matches request " + key,
                    metrics["speed_ack_states"] == ["ACK_ACCEPTED"]
                    and metrics["sustained_guided_excess_samples"] == 0,
                    **{
                        k: metrics[k]
                        for k in (
                            "requested_horizontal_mps",
                            "maximum_guided_horizontal_monitor_mps",
                            "sustained_guided_excess_samples",
                        )
                    },
                )
        self.win.close()
        self.proc.wait(timeout=20)
        self.step("window closes safely after both DISARM")
        self.report["completed"] = not self.prepare_only
        self.report["prepare_only_pass"] = self.prepare_only
        self.report["finished_at"] = time.time()
        self.flush()
        self.console.close()

    def run(self):
        try:
            self.preflight()
            self.launch()
            self.connect_and_assign()
            if not self.prepare_only:
                self.fly()
            self.finish()
        except Exception:
            self.report["error"] = traceback.format_exc()
            self.report["backend_exit_code"] = self.proc.poll() if self.proc else None
            self.report["completed"] = False
            self.flush()
            if self.win:
                with contextlib.suppress(Exception):
                    self.capture("failure")
            # Never terminate an armed host or silently report flight success.
            # Preserve the UI/links for explicit operator recovery if needed.
            if (
                self.proc
                and self.proc.poll() is None
                and not any(self.snap(k).get("armed") for k in KEYS)
            ):
                try:
                    self.win.close()
                    self.proc.wait(timeout=15)
                except Exception:
                    pass
            raise


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prepare-only", action="store_true")
    parser.add_argument(
        "--executable", type=Path, help="Validate this built Windows executable instead of source"
    )
    args = parser.parse_args()
    Run(args.prepare_only, args.executable).run()
