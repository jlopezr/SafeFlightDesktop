"""Read-only verification of the owned two-container Windows/WSL SITL lab."""

import hashlib
import json
from pathlib import Path
import shutil
import subprocess

ROOT = Path(__file__).resolve().parents[2]


def verify():
    def docker(*args):
        return subprocess.check_output(["docker", *args], text=True)

    manifest = json.loads((ROOT / "build/fleet-sitl/isolation.json").read_text())
    assert manifest["configuration_reused"] is True, "Use preserved configuration"
    owned = {c["name"] for c in manifest["containers"]}
    for line in docker("ps", "--format", "{{.Names}} {{.Image}}").splitlines():
        if any(
            term in line.lower()
            for term in ("ardupilot", "sitl", "gazebo", "mavproxy", "safeflight")
        ):
            assert line.split()[0] in owned, "Another flight experiment is active"
    networks = []
    for i, expected in enumerate(manifest["containers"], 1):
        obj = json.loads(docker("inspect", expected["name"]))[0]
        assert obj["Id"] == expected["id"] and obj["State"]["Running"]
        assert obj["Config"]["Labels"]["safeflight.demo"] == "fleet"
        assert obj["Config"]["Entrypoint"] == ["/opt/fleet/arducopter"]
        config = obj["HostConfig"]
        assert (
            not config["Privileged"] and not config["Devices"] and not config.get("DeviceRequests")
        )
        assert config["CapDrop"] == ["ALL"]
        ports = {"5760/tcp": [{"HostIp": "127.0.0.1", "HostPort": str(15759 + i)}]}
        assert (
            config["PortBindings"] == ports
            and obj["NetworkSettings"]["Ports"]["5760/tcp"] == ports["5760/tcp"]
        )
        assert all(not m["RW"] and m["Destination"] == "/opt/fleet" for m in obj["Mounts"])
        assert not any("/dev" in m["Source"] or "docker.sock" in m["Source"] for m in obj["Mounts"])
        net = json.loads(docker("network", "inspect", expected["network"]))[0]
        assert net["Options"]["com.docker.network.bridge.enable_ip_masquerade"] == "false"
        assert len(net["Containers"]) == 1
        networks.append(net["Id"])
    assert len(networks) == 2 and len(set(networks)) == 2
    for name, digest in manifest["parameter_sha256"].items():
        assert hashlib.sha256((ROOT / "build/fleet-sitl" / name).read_bytes()).hexdigest() == digest
    assert (
        hashlib.sha256((ROOT / "build/fleet-sitl/arducopter").read_bytes()).hexdigest()
        == manifest["binary_sha256"]
    )
    powershell = (
        shutil.which("powershell.exe")
        or "/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe"
    )
    for query in (
        "Get-CimInstance Win32_SerialPort | Select-Object DeviceID,Description | ConvertTo-Json -Compress",
        'Get-CimInstance Win32_Process | Where-Object { $_.Name -match "MissionPlanner|QGroundControl|mavproxy|arducopter" } | Select-Object ProcessId,Name | ConvertTo-Json -Compress',
    ):
        assert not subprocess.check_output(
            [powershell, "-NoProfile", "-Command", query], text=True
        ).strip(), "Hardware or external flight process detected"
    return manifest


if __name__ == "__main__":
    print(json.dumps(verify(), indent=2))
