#!/bin/sh
# Start ArduCopter SITL for SafeFlight. SIMULATION ONLY.
#   SITL_INSTANCE=N -> vehicle N of a fleet: MAV_SYSID N, home N-1 x 10 m east of HOME_LOC.
#   SERIAL0 -> UDP to the computer (MAVLINK_HOST:MAVLINK_PORT). Instance 1 defaults to
#              host.docker.internal:14560, what SafeFlight's "SITL / SIMULACIÓN" profile
#              listens on (udpin:0.0.0.0:14560). Other instances send UDP only if
#              MAVLINK_PORT is set, so two vehicles never share one UDP listener.
#   SERIAL1 -> TCP 5762 inside the container (published on 127.0.0.1 by compose.yaml)
set -eu
N=${SITL_INSTANCE:-1}
case "$N" in '' | *[!0-9]*) echo "SITL_INSTANCE must be 1-254" >&2; exit 2 ;; esac
[ "$N" -ge 1 ] && [ "$N" -le 254 ] || { echo "SITL_INSTANCE must be 1-254" >&2; exit 2; }
HOST=${MAVLINK_HOST:-host.docker.internal}
if [ "$N" -eq 1 ]; then PORT=${MAVLINK_PORT:-14560}; else PORT=${MAVLINK_PORT:-}; fi
SPEEDUP=${SPEEDUP:-1}
# ArduPilot's default test field (Canberra); each instance 10 m further east.
HOME_LOC=${HOME_LOC:-$(awk -v n="$N" 'BEGIN { printf "-35.3632621,%.7f,584,0", 149.1652374 + (n - 1) * 0.00011 }')}

# Identity: MAV_SYSID is the 4.7 name (SYSID_THISMAV no longer exists).
printf 'MAV_SYSID %s\n' "$N" > /tmp/instance.parm

if [ -n "$PORT" ]; then
  # SITL's UDP client needs an IP address.
  IP=$(getent ahostsv4 "$HOST" | awk 'NR == 1 { print $1 }')
  [ -n "$IP" ] || { echo "cannot resolve $HOST" >&2; exit 2; }
  SERIAL0="udpclient:$IP:$PORT"
else
  SERIAL0="tcp:0"   # 5760, not published: no UDP traffic to the computer
fi
# -w wipes the stored EEPROM (parameters, mission, fence, rally) on every start, so each
# start uses only the --defaults below. SITL_KEEP_EEPROM=1 keeps what was changed before.
WIPE=-w
[ "${SITL_KEEP_EEPROM:-0}" = 1 ] && WIPE=
echo "ArduCopter SITL $(cat /opt/sitl/VERSION) ($(cat /opt/sitl/COMMIT)): instance $N, SYSID $N," \
  "home $HOME_LOC, SERIAL0 $SERIAL0, TCP 5762, EEPROM $([ -n "$WIPE" ] && echo wiped || echo kept)"
exec /opt/sitl/arducopter $WIPE --model + --speedup "$SPEEDUP" --home "$HOME_LOC" -I0 \
  --defaults /opt/sitl/copter.parm,/opt/sitl/safeflight.parm,/tmp/instance.parm \
  --serial0 "$SERIAL0" --serial1 tcp:2
