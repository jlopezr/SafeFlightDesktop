#!/usr/bin/env python3
"""Reproducible two-vehicle GUIDED demonstration. Requires the exact containers
and isolation manifest created by fleet_sitl.py. Refuses hardware and AUTO.
Authorisations below belong to this explicit simulator test, not to UI startup.
"""

import json
import math
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from safeflight.fleet.fleet import Fleet, default_configs  # noqa: E402
from safeflight.safety import command_guard as cg  # noqa: E402

OUT = ROOT / "build" / "fleet-sitl" / "validation.json"
results = []


def wait(fn, timeout=90):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if fn():
            return True
        time.sleep(0.2)
    return False


def step(label, condition, **detail):
    item = dict(step=label, ok=bool(condition), detail=detail, time=time.time())
    results.append(item)
    OUT.write_text(json.dumps(dict(simulation_only=True, steps=results), indent=2, default=str))
    print(json.dumps(item, default=str), flush=True)
    if not condition:
        raise AssertionError(label)


def main():
    manifest = json.loads((OUT.parent / "isolation.json").read_text())
    for expected in manifest["containers"]:
        info = json.loads(
            subprocess.check_output(["docker", "inspect", expected["name"]], text=True)
        )[0]
        assert info["Id"] == expected["id"] and info["State"]["Running"]
        assert not info["HostConfig"]["Privileged"] and not info["HostConfig"]["Devices"]
        assert info["HostConfig"]["PortBindings"] == expected["ports"]
        network = json.loads(
            subprocess.check_output(
                ["docker", "network", "inspect", expected["network"]], text=True
            )
        )[0]
        assert network["Options"]["com.docker.network.bridge.enable_ip_masquerade"] == "false"
    fleet = Fleet(default_configs(), log_dir=OUT.parent / "logs")
    fleet.start()
    try:
        with ThreadPoolExecutor(2) as pool:
            step("independent TCP connections", all(pool.map(fleet.connect, fleet.vehicles)))
        sessions = list(fleet.vehicles.values())
        step(
            "two identities and telemetry",
            wait(
                lambda: all(
                    s.manager.identity
                    and s.manager.snapshot().gps_fix
                    and s.manager.snapshot().gps_fix >= 3
                    for s in sessions
                )
            ),
            identities=[s.manager.identity for s in sessions],
        )
        step(
            "SITL provenance and prearm",
            wait(
                lambda: all(
                    s.manager.provenance()[0].verified
                    and s.manager.sim_evidence.prearm_ok
                    and s.manager.sim_evidence.fs_gcs_enable
                    and s.manager.link.vehicle.is_armable
                    for s in sessions
                ),
                120,
            ),
            evidence=[vars(s.manager.sim_evidence) for s in sessions],
        )
        for s in sessions:
            manager = s.manager
            manager.link.vehicle.armed = True
        time.sleep(1)
        step("monitor mode blocks ARM", all(not s.manager.link.vehicle.armed for s in sessions))
        for s in sessions:
            decision = fleet.authorize(
                s.config.vehicle_id, s.connection_id, [True] * 5, str(s.config.system_id)
            )
            step("authorize " + s.config.vehicle_id, decision.allowed, reason=decision.reason)
            loc = s.manager.link.vehicle.location.global_relative_frame
            # Distinct three-waypoint paths, different directions and altitudes.
            direction = 1 if s.config.system_id == 1 else -1
            alt = 3 if direction == 1 else 4
            fleet.set_trajectory(
                s.config.vehicle_id,
                [
                    (
                        loc.lat + direction * n / 111319.5,
                        loc.lon + e / (111319.5 * math.cos(math.radians(loc.lat))),
                        alt,
                    )
                    for n, e in [(4, 0), (4, 4), (0, 4)]
                ],
            )
        with ThreadPoolExecutor(2) as pool:
            flights = list(
                pool.map(
                    lambda s: s.manager.arm_and_takeoff_safe(3 if s.config.system_id == 1 else 4),
                    sessions,
                )
            )
        step(
            "concurrent GUIDED ARM TAKEOFF",
            all(flights),
            errors=[s.manager.last_error for s in sessions],
            altitudes=[s.manager.link.vehicle.location.global_relative_frame.alt for s in sessions],
        )
        for s in sessions:
            step("start path " + s.config.vehicle_id, s.manager.set_mode_trajectory(s.trajectory))
        fleet.select("drone_02")
        step(
            "both GUIDED paths complete while drone_02 selected",
            wait(lambda: all(s.manager.trajectory_controller.finished for s in sessions), 90),
            progress=[s.manager.trajectory_controller.get_status() for s in sessions],
        )
        with ThreadPoolExecutor(2) as pool:
            step(
                "independent LAND and RTL",
                all(
                    pool.map(
                        lambda item: (
                            item[0].manager.land()
                            if item[1] == 0
                            else item[0].manager.return_to_launch()
                        ),
                        [(s, i) for i, s in enumerate(sessions)],
                    )
                ),
            )
        step(
            "both landed and disarmed",
            wait(lambda: all(not s.manager.link.vehicle.armed for s in sessions), 120),
            altitudes=[s.manager.link.vehicle.location.global_relative_frame.alt for s in sessions],
        )
        # New authorisation, independent loss during a second concurrent route.
        for s in sessions:
            if s.manager.guard.state != cg.AUTHORIZED:
                assert fleet.authorize(
                    s.config.vehicle_id, s.connection_id, [True] * 5, str(s.config.system_id)
                )
        time.sleep(2)
        with ThreadPoolExecutor(2) as pool:
            step(
                "second concurrent takeoff",
                all(pool.map(lambda s: s.manager.arm_and_takeoff_safe(3), sessions)),
            )
        for s in sessions:
            loc = s.manager.link.vehicle.location.global_relative_frame
            fleet.set_trajectory(s.config.vehicle_id, [(loc.lat + 25 / 111319.5, loc.lon, 3)])
            assert s.manager.set_mode_trajectory(s.trajectory)
        name = manifest["containers"][0]["name"]
        subprocess.run(["docker", "pause", name], check=True, capture_output=True)
        try:
            step(
                "link loss revokes drone_01 only during trajectory",
                wait(lambda: sessions[0].manager.guard.state == cg.MONITOR, 6)
                and sessions[1].manager.guard.state == cg.AUTHORIZED,
            )
            step(
                "lost path stopped, other path supervised",
                not sessions[0].manager.trajectory_controller.is_active
                and sessions[1].manager.trajectory_controller.is_active,
            )
        finally:
            subprocess.run(["docker", "unpause", name], check=True, capture_output=True)
        step(
            "link recovers without auto-authorisation",
            wait(lambda: sessions[0].manager.snapshot().heartbeat_age_s < 1, 15)
            and sessions[0].manager.guard.state == cg.MONITOR,
        )
        # Lost connection cannot be reauthorised while flying: simulator autopilot
        # GCS failsafe is responsible for recovery. Stop the second vehicle explicitly.
        step("LAND drone_02 after peer loss", sessions[1].manager.land())
        step(
            "failsafe or LAND returns both to disarmed",
            wait(lambda: all(not s.manager.link.vehicle.armed for s in sessions), 180),
            modes=[s.manager.snapshot().mode for s in sessions],
        )
        fleet.detach_ui()
        step(
            "UI detach revokes all sessions",
            all(s.manager.guard.state == cg.MONITOR for s in sessions),
        )
    finally:
        fleet.close()


if __name__ == "__main__":
    main()
