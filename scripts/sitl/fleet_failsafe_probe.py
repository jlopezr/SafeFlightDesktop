#!/usr/bin/env python3
"""Bounded SITL-only backend/inbound-loss experiment with an independent UART.

Explicit --run authorises this experiment's GUIDED/ARM/TAKEOFF on drone_01 only.
Never pauses the simulator, writes parameters, or sends recovery commands.
Stops only the owned demo containers on exit. This is not a hardware test.
"""

import argparse
import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))


def wait(predicate, seconds):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.2)
    return False


def save(path, data):
    path.write_text(json.dumps(data, indent=2, default=str) + "\n")


def controller(case, work):
    from safeflight.fleet.fleet import Fleet, default_configs

    fleet = Fleet(default_configs()[:1], log_dir=work / "controller-telemetry")
    fleet.start()
    try:
        assert fleet.connect("drone_01")
        s = fleet.vehicles["drone_01"]
        m = s.manager
        assert wait(
            lambda: (
                m.provenance()[0].verified
                and m.sim_evidence.prearm_ok
                and m.link.vehicle.is_armable
                and m.return_forecast(3).known
            ),
            120,
        )
        assert fleet.authorize("drone_01", s.connection_id, [True] * 5, "1")
        assert m.arm_and_takeoff_safe(3)
        save(
            work / "ready.json",
            dict(
                pid=os.getpid(),
                time=time.time(),
                snapshot=vars(m.snapshot()),
                parameters=m.parameter_snapshot(),
            ),
        )
        assert wait(lambda: (work / "cut-inbound").exists(), 200)
        # Drain the real socket so TCP backpressure does not pause the autopilot.
        # Discard all inbound MAVLink at the station only; observer UART is independent.
        original = m.link.handler.master.recv_msg

        def drop():
            original()
            return None

        m.link.handler.master.recv_msg = drop
        wait(lambda: (work / "stop-controller").exists(), 190)
        save(
            work / "controller-final.json",
            dict(
                time=time.time(),
                guard=m.guard.state,
                heartbeat_inhibited=m.link.heartbeat_inhibited,
                snapshot=vars(m.snapshot()),
            ),
        )
    finally:
        fleet.close()


def experiment(case, work):
    from fleet_preflight import verify

    manifest = verify()
    work.mkdir(parents=True, exist_ok=False)
    report = dict(
        simulation_only=True,
        case=case,
        completed=False,
        simulator_paused=False,
        recovery_commands_sent=False,
        isolation=manifest,
        started_at=time.time(),
    )
    save(work / "report.json", report)
    observer = None
    child = None
    try:
        with (
            (work / "observer.jsonl").open("w") as output,
            (work / "controller-console.txt").open("w") as console,
        ):
            observer = subprocess.Popen(
                [
                    "docker",
                    "exec",
                    "-i",
                    manifest["containers"][0]["name"],
                    "python3",
                    "-u",
                    "-",
                    "1",
                ],
                stdin=subprocess.PIPE,
                stdout=output,
                stderr=subprocess.STDOUT,
                text=True,
            )
            observer.stdin.write((ROOT / "scripts/sitl/sitl_observer.py").read_text())
            observer.stdin.close()
            child = subprocess.Popen(
                [
                    sys.executable,
                    "-B",
                    str(Path(__file__).resolve()),
                    "--controller",
                    case,
                    "--work",
                    str(work),
                ],
                stdout=console,
                stderr=subprocess.STDOUT,
            )
            assert wait(lambda: (work / "ready.json").exists() or child.poll() is not None, 150), (
                "Takeoff preparation timed out"
            )
            assert (work / "ready.json").exists(), "Controller failed before takeoff confirmation"
            report["before_loss"] = json.loads((work / "ready.json").read_text())
            report["loss_at"] = time.time()
            if case == "backend-death":
                child.kill()
                child.wait(10)
            else:
                (work / "cut-inbound").touch()

            def samples():
                rows = []
                for line in (work / "observer.jsonl").read_text().splitlines():
                    try:
                        rows.append(json.loads(line))
                    except ValueError:
                        pass
                return rows

            def outcome():
                rows = [r for r in samples() if r.get("received_at", 0) > report["loss_at"]]
                hb = [r for r in rows if r.get("message", {}).get("mavpackettype") == "HEARTBEAT"]
                saw_rtl = any(
                    r["message"]["custom_mode"] == 6 and r["message"]["base_mode"] & 128 for r in hb
                )
                disarmed = bool(hb and not hb[-1]["message"]["base_mode"] & 128)
                return saw_rtl and disarmed

            assert wait(outcome, 160), "Autonomous RTL and DISARM not independently confirmed"
            rows = [r for r in samples() if r.get("received_at", 0) > report["loss_at"]]
            positions = [
                r["message"]
                for r in rows
                if r.get("message", {}).get("mavpackettype") == "GLOBAL_POSITION_INT"
            ]
            hbs = [r for r in rows if r.get("message", {}).get("mavpackettype") == "HEARTBEAT"]
            assert (
                positions and positions[-1]["time_boot_ms"] - positions[0]["time_boot_ms"] > 5000
            ), "Autopilot clock did not demonstrably advance"
            report.update(
                completed=True,
                final_disarm=hbs[-1],
                autopilot_elapsed_ms=positions[-1]["time_boot_ms"] - positions[0]["time_boot_ms"],
                observed_modes=sorted({r["message"]["custom_mode"] for r in hbs}),
                maximum_relative_altitude_m=max(p["relative_alt"] / 1000 for p in positions),
            )
            if case == "inbound-loss":
                (work / "stop-controller").touch()
                child.wait(15)
                report["station_after_loss"] = json.loads(
                    (work / "controller-final.json").read_text()
                )
                assert report["station_after_loss"]["guard"] == "MONITOR"
                assert report["station_after_loss"]["heartbeat_inhibited"]
            for name, digest in manifest["parameter_sha256"].items():
                assert (
                    hashlib.sha256((ROOT / "build/fleet-sitl" / name).read_bytes()).hexdigest()
                    == digest
                )
            report["parameters_preserved"] = True
    except Exception as exc:
        report.update(completed=False, error=type(exc).__name__ + ": " + str(exc))
        raise
    finally:
        report["finished_at"] = time.time()
        save(work / "report.json", report)
        if child and child.poll() is None:
            child.kill()
            child.wait(10)
        if observer and observer.poll() is None:
            observer.terminate()
        subprocess.run(
            [sys.executable, str(ROOT / "scripts/sitl/fleet_sitl.py"), "stop"], check=True
        )
        print(json.dumps(report, indent=2), flush=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--case", choices=["backend-death", "inbound-loss"])
    p.add_argument("--run", action="store_true")
    p.add_argument("--controller", choices=["backend-death", "inbound-loss"])
    p.add_argument("--work", type=Path, required=True)
    args = p.parse_args()
    if args.controller:
        controller(args.controller, args.work.resolve())
    else:
        if not args.run or not args.case:
            p.error("Explicit --run and --case are required")
        experiment(args.case, args.work.resolve())
