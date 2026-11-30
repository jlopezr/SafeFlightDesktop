# ArduCopter SITL (software in the loop), for testing SafeFlight without hardware.
# SIMULATION ONLY: there is no serial/USB device and nothing leaves this computer.
#
# Built from the official ArduPilot source at a pinned release tag (GPLv3:
# https://github.com/ArduPilot/ardupilot). The first build compiles ArduCopter
# (about 10-20 min); later builds reuse the cache.
#
#   docker compose -f docker/sitl/compose.yaml up -d --build

ARG ARDUPILOT_TAG=Copter-4.7.3

# --- build: compile the SITL binary ---------------------------------------------
FROM ubuntu:24.04 AS build
ARG ARDUPILOT_TAG
RUN apt-get update \
 && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
      ca-certificates git g++ make python3 python3-venv \
 && rm -rf /var/lib/apt/lists/*
# Python packages the ArduPilot build needs (code generators).
RUN python3 -m venv /opt/build-venv
ENV PATH="/opt/build-venv/bin:$PATH"
RUN pip install --no-cache-dir empy==3.3.4 future pexpect dronecan setuptools
RUN git clone --depth 1 --branch "$ARDUPILOT_TAG" --recurse-submodules --shallow-submodules \
      https://github.com/ArduPilot/ardupilot.git /ardupilot
WORKDIR /ardupilot
RUN ./waf configure --board sitl && ./waf copter \
 && git rev-parse HEAD > /ardupilot/COMMIT

# --- runtime: only the binary and its parameters ---------------------------------
# No MAVProxy: the SITL itself sends MAVLink to the computer over UDP and also
# listens on TCP (see launch.sh).
FROM ubuntu:24.04
ARG ARDUPILOT_TAG
COPY --from=build /ardupilot/build/sitl/bin/arducopter /opt/sitl/arducopter
COPY --from=build /ardupilot/Tools/autotest/default_params/copter.parm /opt/sitl/copter.parm
COPY --from=build /ardupilot/COMMIT /opt/sitl/COMMIT
COPY safeflight.parm launch.sh /opt/sitl/
RUN chmod +x /opt/sitl/launch.sh && echo "$ARDUPILOT_TAG" > /opt/sitl/VERSION

LABEL org.opencontainers.image.title="SafeFlight ArduCopter SITL" \
      org.opencontainers.image.source="https://github.com/ArduPilot/ardupilot" \
      org.opencontainers.image.version="$ARDUPILOT_TAG" \
      org.opencontainers.image.licenses="GPL-3.0-or-later"

WORKDIR /var/sitl
# 5762: SITL serial port 1, MAVLink over TCP, for direct connections.
EXPOSE 5762
ENTRYPOINT ["/opt/sitl/launch.sh"]
