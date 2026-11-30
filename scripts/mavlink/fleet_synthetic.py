#!/usr/bin/env python3
"""Two explicitly synthetic loopback peers. Records flight commands but NEVER
executes them, forwards traffic, or sends to hardware. Used before any SITL.
"""

import argparse
import socket
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from scripts.mavlink.mavlink_test_sender import TelemetrySimulator
from pymavlink.dialects.v20 import ardupilotmega as mav


class SyntheticPeer(TelemetrySimulator):
    def __init__(self, sysid, local_port, target_port):
        super().__init__("127.0.0.1", target_port, rate_hz=10, custom_mode=4)
        self.sock.bind(("127.0.0.1", local_port))
        self.mav.srcSystem = sysid
        self.sysid = sysid
        self.wire = []

    def _drain_incoming(self):
        while True:
            try:
                data, addr = self.sock.recvfrom(65535)
            except BlockingIOError, OSError:
                return
            messages = self._parser.parse_buffer(data) or []
            self.wire.extend(messages)
            for message in messages:
                if message.get_type() == "COMMAND_LONG" and message.command == 178:
                    self.mav.command_ack_send(178, 0)  # synthetic ACK only; no motion is simulated
            self.mav.param_value_send(b"SIM_SPEEDUP", 1, mav.MAV_PARAM_TYPE_REAL32, 2, 0)
            self.mav.param_value_send(b"FS_GCS_ENABLE", 1, mav.MAV_PARAM_TYPE_REAL32, 2, 1)

    def _send_cycle(self, tick, elapsed, base_lat, base_lon):
        # Constant and far enough apart to detect telemetry mixing.
        lat, lon = 41.3874 + self.sysid * 0.0003, 2.1686 + self.sysid * 0.0003
        self.mav.heartbeat_send(
            2, 3, 129 if self.armed else 1, self.custom_mode, 4 if self.armed else 3, 3
        )
        self.mav.global_position_int_send(
            tick * 100, int(lat * 1e7), int(lon * 1e7), 10000, 3000, 0, 0, 0, self.sysid * 4500
        )
        self.mav.gps_raw_int_send(
            tick * 100000, 3, int(lat * 1e7), int(lon * 1e7), 10000, 100, 100, 0, 0, 12
        )
        self.mav.sys_status_send(0, 0, 0x10000000, 100, 16000, 0, 90, 0, 0, 0, 0, 0, 0)
        self.mav.autopilot_version_send(0, 0, 0, 0, 0, bytes(8), bytes(8), bytes(8), 0, 0, 0)
        self.mav.param_value_send(b"SIM_SPEEDUP", 1, mav.MAV_PARAM_TYPE_REAL32, 2, 0)
        self.mav.param_value_send(b"FS_GCS_ENABLE", 1, mav.MAV_PARAM_TYPE_REAL32, 2, 1)
        parameters = {
            "RTL_ALT_M": 15.0,
            "RTL_CLIMB_MIN_M": 2.0,
            "RTL_ALT_TYPE": 0.0,
            "RTL_CONE_SLOPE": 3.0,
            "RALLY_TOTAL": 0.0,
            "FENCE_ENABLE": 0.0,
            "WP_SPD": 5.0,
            "FENCE_TYPE": 7.0,
            "FENCE_ALT_MAX": 100.0,
            "FENCE_MARGIN": 2.0,
        }
        for index, (name, value) in enumerate(parameters.items()):
            self.mav.param_value_send(
                name.encode(), value, mav.MAV_PARAM_TYPE_REAL32, len(parameters), index
            )
        if tick % 30 == 0:
            self.mav.statustext_send(6, f"SYNTHETIC ONLY drone_{self.sysid:02d}".encode())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-port", type=int, default=15860)
    args = parser.parse_args()
    peers = [
        SyntheticPeer(i, args.base_port + i - 1, args.base_port + 10 + i - 1).start()
        for i in (1, 2)
    ]
    print(
        "SYNTHETIC: peer UDP 15860/15861; SafeFlight local 15870/15871. Ctrl+C para cerrar.",
        flush=True,
    )
    try:
        while True:
            time.sleep(0.2)
    except KeyboardInterrupt:
        pass
    finally:
        for peer in peers:
            peer.stop()


if __name__ == "__main__":
    main()
