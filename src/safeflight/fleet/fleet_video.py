"""Synthetic per-vehicle video for the fleet view (``sim:<label>`` sources).

Real cameras are RTSP and are played by the native player (ui/LiveVideo.py);
this class only draws the labelled SIMULADO pictures used by demos and tests.
Frozen/old pictures are labelled and never presented as current telemetry.
Identical pictures may be a static scene, not a proven network fault; their
status explicitly says 'possible freeze'."""

import base64
import hashlib
import io
import threading
import time

from PIL import Image, ImageDraw

from safeflight.config.connection_profiles import redact_url
from safeflight.i18n import t


class FleetVideo:
    def __init__(self, vehicle_id, source, *, clock=time.monotonic, stale_s=2, frozen_s=5):
        self.vehicle_id, self.source = vehicle_id, source
        self.clock, self.stale_s, self.frozen_s = clock, stale_s, frozen_s
        self.lock = threading.Lock()
        self.stop_event = threading.Event()
        self.paused = threading.Event()
        self.frame = None
        self.status = t("SIN SEÑAL")
        self.frame_count = 0
        self.last_frame_at = None
        self.last_change_at = None
        self.digest = None
        self.thread = threading.Thread(target=self._run, daemon=True, name="video-" + vehicle_id)

    def start(self):
        self.thread.start()
        return self

    def snapshot(self):
        with self.lock:
            age = None if self.last_frame_at is None else max(0, self.clock() - self.last_frame_at)
            unchanged = (
                None if self.last_change_at is None else max(0, self.clock() - self.last_change_at)
            )
            stale = age is None or age > self.stale_s
            frozen = not stale and unchanged is not None and unchanged > self.frozen_s
            status = (
                t("CERRADO")
                if self.stop_event.is_set()
                else t("SIN SEÑAL")
                if age is None
                else t("VÍDEO OBSOLETO")
                if stale
                else t("SIN CAMBIOS: posible congelación")
                if frozen
                else self.status
            )
            return dict(
                status=status,
                age_s=age,
                unchanged_s=unchanged,
                stale=stale,
                frozen=frozen,
                frames=self.frame_count,
                vehicle_id=self.vehicle_id,
                source=redact_url(self.source),
            )

    def display_frame(self):
        with self.lock:
            if self.last_frame_at is None or self.clock() - self.last_frame_at > self.stale_s:
                return None
            return self.frame

    def _publish(self, image):
        buffer = io.BytesIO()
        image.thumbnail((640, 360))
        image.save(buffer, format="JPEG", quality=75)
        raw = buffer.getvalue()
        digest = hashlib.sha256(raw).digest()
        with self.lock:
            now = self.clock()
            if digest != self.digest:
                self.last_change_at = now
            self.digest = digest
            self.last_frame_at = now
            self.frame = base64.b64encode(raw).decode()
            self.frame_count += 1
            self.status = t("SIMULADO") if self.source.startswith("sim:") else t("RECIBIENDO")

    def _run(self):
        while not self.stop_event.is_set():
            if self.paused.is_set():
                self.stop_event.wait(0.05)
                continue
            if self.source.startswith("sim:"):
                frame = Image.new(
                    "RGB", (640, 360), "#102d44" if self.vehicle_id.endswith("1") else "#382245"
                )
                draw = ImageDraw.Draw(frame)
                draw.text(
                    (25, 30),
                    t("{vehicle_id} | VIDEO SIMULADO", vehicle_id=self.vehicle_id),
                    fill="white",
                    font_size=28,
                )
                draw.text((25, 85), self.source[4:], fill="cyan", font_size=24)
                draw.text(
                    (25, 280),
                    f"Frame {self.frame_count} | {time.strftime('%H:%M:%S')}",
                    fill="white",
                    font_size=22,
                )
                x = 40 + (self.frame_count * 7) % 540
                draw.ellipse((x, 165, x + 45, 210), fill="#5eead4")
                self._publish(frame)
                self.stop_event.wait(0.2)
            else:
                self.stop_event.wait(1)

    def close(self):
        self.stop_event.set()
        if self.thread.is_alive():
            self.thread.join(timeout=4)
