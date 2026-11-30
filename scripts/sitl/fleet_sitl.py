#!/usr/bin/env python3
"""Start/stop only this demo's two isolated ArduCopter containers. No MAVProxy,
serial/USB devices, privileged mode, host network, shared writable workspace,
or publicly bound ports. Copy a prebuilt SITL binary and defaults, never build
or edit the TFG checkout. Requires an existing image containing its libraries.
"""

import argparse
import hashlib
import json
import shutil
import socket
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WORK = ROOT / "build" / "fleet-sitl"
PREFIX = "safeflight-fleet-demo"


def docker(*args):
    return subprocess.check_output(["docker", *map(str, args)], text=True).strip()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["start", "stop", "inspect"])
    parser.add_argument(
        "--reuse-config",
        action="store_true",
        help="Reuse existing validated files without writing parameters, including failsafes",
    )
    parser.add_argument("--binary", type=Path)
    parser.add_argument("--defaults", type=Path)
    parser.add_argument("--image", default="tfg/safeflight-sitl-base:2026-11-26")
    args = parser.parse_args()
    if args.action == "stop":
        for i in (1, 2):
            name = f"{PREFIX}-{i}"
            # Stop only a matching owned demo; never kill arbitrary flight processes.
            try:
                info = json.loads(docker("inspect", name))[0]
                if info["Config"]["Labels"].get("safeflight.demo") != "fleet":
                    raise RuntimeError("Ownership label missing")
                docker("stop", name)
                docker("rm", name)
                docker("network", "rm", name)
            except subprocess.CalledProcessError:
                pass
        return
    if args.action == "inspect":
        for i in (1, 2):
            print(docker("inspect", f"{PREFIX}-{i}"))
        return
    if not args.reuse_config and (not args.binary or not args.defaults):
        parser.error("--binary and --defaults are required")
    active = docker("ps", "--format", "{{.Names}} {{.Image}}")
    if any(
        term in active.lower() for term in ("ardupilot", "sitl", "gazebo", "mavproxy", "safeflight")
    ):
        raise RuntimeError("Hay otro experimento de vuelo activo: no se inicia la demostración")
    for p in (15760, 15761):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", p))
    WORK.mkdir(parents=True, exist_ok=True)
    if args.reuse_config:
        for name in ("arducopter", "copter.parm", "vehicle-1.parm", "vehicle-2.parm"):
            if not (WORK / name).is_file():
                raise RuntimeError("Validated configuration missing: " + name)
        previous = json.loads((WORK / "isolation.json").read_text())
        if (
            hashlib.sha256((WORK / "arducopter").read_bytes()).hexdigest()
            != previous["binary_sha256"]
        ):
            raise RuntimeError("SITL binary changed")
    else:
        shutil.copy2(args.binary, WORK / "arducopter")
        (WORK / "arducopter").chmod(0o755)
        shutil.copy2(args.defaults, WORK / "copter.parm")
        for i in (1, 2):
            # ArduPilot versions use either SYSID_THISMAV or MAV_SYSID. The unused
            # name is ignored by the parameter loader; identity is verified on-link.
            (WORK / f"vehicle-{i}.parm").write_text(
                f"SYSID_THISMAV {i}\nMAV_SYSID {i}\nFS_GCS_ENABLE 1\nWPNAV_SPEED 200\n"
            )
    manifest = dict(
        simulation_only=True,
        binary_sha256=hashlib.sha256((WORK / "arducopter").read_bytes()).hexdigest(),
        configuration_reused=args.reuse_config,
        parameter_sha256={
            p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in WORK.glob("*.parm")
        },
        image=docker("image", "inspect", args.image, "--format", "{{.Id}}"),
        containers=[],
    )
    created = []
    try:
        for i in (1, 2):
            name = f"{PREFIX}-{i}"
            docker(
                "network",
                "create",
                "--opt",
                "com.docker.network.bridge.enable_ip_masquerade=false",
                "--label",
                "safeflight.demo=fleet",
                name,
            )
            created.append(name)
            home = f"41.387{4 + i * 3},2.168{6 + i * 3},30,0"
            docker(
                "run",
                "-d",
                "--init",
                "--name",
                name,
                "--label",
                "safeflight.demo=fleet",
                "--network",
                name,
                "--cap-drop",
                "ALL",
                "--security-opt",
                "no-new-privileges",
                "--cpus",
                "1",
                "--memory",
                "1g",
                "-p",
                f"127.0.0.1:{15759 + i}:5760",
                "--mount",
                f"type=bind,source={WORK},target=/opt/fleet,readonly",
                "--workdir",
                "/tmp",
                "--entrypoint",
                "/opt/fleet/arducopter",
                args.image,
                "-w",
                "--model",
                "+",
                "--speedup",
                "1",
                "--defaults",
                f"/opt/fleet/copter.parm,/opt/fleet/vehicle-{i}.parm",
                "--home",
                home,
                "-I0",
            )
            info = json.loads(docker("inspect", name))[0]
            assert not info["HostConfig"]["Privileged"] and not info["HostConfig"]["Devices"]
            assert all(m["RW"] is False for m in info["Mounts"] if m["Type"] == "bind")
            manifest["containers"].append(
                dict(
                    name=name,
                    id=info["Id"],
                    ports=info["HostConfig"]["PortBindings"],
                    network=name,
                    devices=info["HostConfig"]["Devices"],
                )
            )
        (WORK / "isolation.json").write_text(json.dumps(manifest, indent=2))
        print(json.dumps(manifest, indent=2))
    except Exception:
        for name in created:
            subprocess.run(["docker", "rm", "-f", name], capture_output=True)
            subprocess.run(["docker", "network", "rm", name], capture_output=True)
        raise


if __name__ == "__main__":
    main()
