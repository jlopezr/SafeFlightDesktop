# SafeFlight served to a web browser (same App_flet.py, Flet web mode).
# Single session: only one browser tab can own the UI at a time (models/SingleSession.py).
FROM python:3.14-slim

COPY --from=ghcr.io/astral-sh/uv:0.13 /uv /bin/uv

WORKDIR /app

# Wheels bundle their native libraries (Pillow, numpy): no apt packages.
# Runtime dependencies from uv.lock plus the web group (flet-web, the browser
# client; fastapi/uvicorn from the runtime dependencies serve it).
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never
COPY pyproject.toml uv.lock .python-version ./
RUN uv sync --locked --no-default-groups --group web --no-cache

COPY . .

ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    FLET_FORCE_WEB_SERVER=true \
    FLET_SERVER_IP=0.0.0.0 \
    FLET_SERVER_PORT=8550

# Web UI
EXPOSE 8550
# MAVLink from ArduPilot / SITL (UDP)
EXPOSE 14560/udp

CMD ["python", "App_flet.py"]
