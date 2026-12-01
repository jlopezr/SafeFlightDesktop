#!/usr/bin/env python3
"""Start, stop and list simulated vehicles from docker/sitl (ArduCopter SITL). SIMULATION ONLY.

  python scripts/sitl/docker_sitl.py up            # first free vehicle number
  python scripts/sitl/docker_sitl.py up 3          # vehicle 3
  python scripts/sitl/docker_sitl.py up -n 2       # the next two free numbers
  python scripts/sitl/docker_sitl.py ls
  python scripts/sitl/docker_sitl.py down 2        # one vehicle;  "down" alone stops all

Vehicle N is container safeflight-sitl-N with SYSID N, MAVLink TCP on 127.0.0.1:(15759+N)
(what fleet mode expects by default) and 127.0.0.1:(5752+10N). Only vehicle 1 also sends
UDP to 14560 (profile "SITL / SIMULACIÓN"). The image is built by the first "up".
Every start wipes the stored parameters and mission; SITL_KEEP_EEPROM=1 keeps them.
"""

import argparse
import os
import subprocess
import sys
from pathlib import Path

COMPOSE = Path(__file__).resolve().parents[2] / "docker" / "sitl" / "compose.yaml"
LABEL = "org.safeflight.sitl.instance"


def ports(n):
    return 15759 + n, 5752 + 10 * n


def running():
    """Vehicle numbers of existing containers (running or stopped) -> status."""
    out = subprocess.check_output(
        [
            "docker",
            "ps",
            "-a",
            "--filter",
            f"label={LABEL}",
            "--format",
            f'{{{{.Label "{LABEL}"}}}}\t{{{{.Status}}}}',
        ],
        text=True,
    )
    found = {}
    for line in out.splitlines():
        number, _, status = line.partition("\t")
        if number.isdigit():
            found[int(number)] = status
    return found


def compose(n, *args):
    fleet, tcp = ports(n)
    env = os.environ | {
        "SITL_INSTANCE": str(n),
        "SITL_FLEET_PORT": str(fleet),
        "SITL_TCP_PORT": str(tcp),
    }
    subprocess.run(["docker", "compose", "-f", str(COMPOSE), *args], env=env, check=True)


def main():
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("action", choices=["up", "down", "ls"])
    parser.add_argument(
        "vehicle", nargs="?", type=int, help="vehicle number 1-254 (default: first free / all)"
    )
    parser.add_argument(
        "-n", "--count", type=int, default=1, help="with up: how many free numbers to start"
    )
    args = parser.parse_args()
    if args.vehicle is not None and not 1 <= args.vehicle <= 254:
        parser.error("vehicle number must be 1-254")
    existing = running()

    if args.action == "ls":
        for n, status in sorted(existing.items()):
            fleet, tcp = ports(n)
            udp = ", UDP -> 14560" if n == 1 else ""
            print(f"safeflight-sitl-{n}  SYSID {n}  tcp:127.0.0.1:{fleet} / :{tcp}{udp}  {status}")
        if not existing:
            print("no SITL vehicles")
        return

    if args.action == "down":
        for n in [args.vehicle] if args.vehicle else sorted(existing):
            compose(n, "down")
        return

    if args.vehicle:
        if args.count != 1:
            parser.error("give either a vehicle number or --count")
        wanted = [args.vehicle]
    else:
        free = (n for n in range(1, 255) if n not in existing)
        wanted = [next(free) for _ in range(args.count)]
    for n in wanted:
        fleet, tcp = ports(n)
        print(f"vehicle {n}: SYSID {n}, tcp:127.0.0.1:{fleet} and tcp:127.0.0.1:{tcp}", flush=True)
        compose(n, "up", "-d", *(["--build"] if n == wanted[0] else []))


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as e:
        sys.exit(e.returncode)
