#!/usr/bin/env python3
"""Container-local, read-only second-UART observer. Emits NO GCS heartbeat.

Only REQUEST_DATA_STREAM and PARAM_REQUEST_READ are transmitted. Independent
autopilot boot timestamps distinguish a running failsafe from a paused simulator.
"""

import json
import sys
import time

from pymavlink import mavutil

system = int(sys.argv[1])
link = mavutil.mavlink_connection(
    "tcp:127.0.0.1:5762", source_system=254, source_component=191, autoreconnect=False
)
link.mav.request_data_stream_send(system, 1, 0, 10, 1)
for name in ("FS_GCS_ENABLE", "FS_GCS_TIMEOUT", "FS_OPTIONS", "RTL_ALT_M", "RTL_CLIMB_MIN_M"):
    link.mav.param_request_read_send(system, 1, name.encode(), -1)
print(
    json.dumps(
        dict(
            event="OBSERVER",
            source_system=254,
            heartbeat_sent=False,
            transmitted_message_types=["REQUEST_DATA_STREAM", "PARAM_REQUEST_READ"],
        )
    ),
    flush=True,
)
until = time.monotonic() + 240
while time.monotonic() < until:
    msg = link.recv_match(blocking=True, timeout=1)
    if msg is None or (msg.get_srcSystem(), msg.get_srcComponent()) != (system, 1):
        continue
    if msg.get_type() not in ("HEARTBEAT", "GLOBAL_POSITION_INT", "PARAM_VALUE", "STATUSTEXT"):
        continue
    print(json.dumps(dict(received_at=time.time(), message=msg.to_dict()), default=str), flush=True)
