# SafeFlight served to a web browser (same App_flet.py, Flet web mode).
# Single session: only one browser tab can own the UI at a time (models/SingleSession.py).
FROM python:3.12-slim

WORKDIR /app

# Wheels bundle their native libraries (FFmpeg in av, Pillow, numpy): no apt packages.
# flet-web is the browser client; fastapi/uvicorn from requirements.txt serve it.
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt flet-web==0.82.0

COPY . .

ENV PYTHONUNBUFFERED=1 \
    FLET_FORCE_WEB_SERVER=true \
    FLET_SERVER_IP=0.0.0.0 \
    FLET_SERVER_PORT=8550

# Web UI
EXPOSE 8550
# MAVLink from ArduPilot / SITL (UDP)
EXPOSE 14560/udp
# RTP/UDP video stream
EXPOSE 5004/udp

CMD ["python", "App_flet.py"]
