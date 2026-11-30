#!/bin/sh
# Start ArduCopter SITL for SafeFlight. SIMULATION ONLY.
#   SERIAL0 -> UDP to the computer (MAVLINK_HOST:MAVLINK_PORT, default host.docker.internal:14560,
#              what SafeFlight's "SITL / SIMULACIÓN" profile listens on: udpin:0.0.0.0:14560)
#   SERIAL1 -> TCP 5762 inside the container (published on 127.0.0.1 by compose.yaml)
set -eu
HOST=${MAVLINK_HOST:-host.docker.internal}
PORT=${MAVLINK_PORT:-14560}
HOME_LOC=${HOME_LOC:--35.3632621,149.1652374,584,0}   # ArduPilot's default test field (Canberra)
SPEEDUP=${SPEEDUP:-1}
# SITL's UDP client needs an IP address.
IP=$(getent ahostsv4 "$HOST" | awk 'NR == 1 { print $1 }')
[ -n "$IP" ] || { echo "cannot resolve $HOST" >&2; exit 2; }
echo "ArduCopter SITL $(cat /opt/sitl/VERSION) ($(cat /opt/sitl/COMMIT)): UDP -> $IP:$PORT, TCP 5762"
exec /opt/sitl/arducopter --model + --speedup "$SPEEDUP" --home "$HOME_LOC" -I0 \
  --defaults /opt/sitl/copter.parm,/opt/sitl/safeflight.parm \
  --serial0 "udpclient:$IP:$PORT" --serial1 tcp:2
