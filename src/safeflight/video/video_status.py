"""Video reception status for the VIDEO panel (pure logic, no Flet).

The video is played by the native player (flet_video / libmpv), so Python does
not see frames. Status comes from what the player reports: each (re)created
player is an *attempt*, the polled playback position tells whether pictures
keep arriving, and the player's error / end-of-stream events give the reason.
Each event carries the source generation so that events of a previous source
are ignored. The tracker also decides when the player must be recreated, since
libmpv does not reconnect by itself after a stream ends.

States: En directo, Conectando, Sin señal, Error de recepción (and Sin vídeo
when the profile has no video). A position that stops advancing for more than
``stale_s`` is reported as Sin señal (frozen or interrupted stream).
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass

from safeflight.i18n import t

LIVE = "live"
CONNECTING = "connecting"
NO_SIGNAL = "no_signal"
ERROR = t("error")
DISABLED = "disabled"

LABELS = {
    LIVE: t("En directo"),
    CONNECTING: t("Conectando"),
    NO_SIGNAL: t("Sin señal"),
    ERROR: t("Error de recepción"),
    DISABLED: t("Sin vídeo"),
}
COLORS = {
    LIVE: "#4ade80",
    CONNECTING: "#facc15",
    NO_SIGNAL: "#fb7185",
    ERROR: "#f97316",
    DISABLED: "#9ca3af",
}

# A source that never played is "Conectando" for this many failed attempts, then "Sin señal".
CONNECTING_ATTEMPTS = 2
# A player that has not shown a picture after this long is recreated.
OPEN_TIMEOUT_S = 8.0
# libmpv adds this after a specific error; it says nothing new.
GENERIC_PLAYER_ERROR = "failed to recognize file format"


def classify_error(message: str) -> tuple:
    """(state, short Spanish reason) for an error message of the native player (libmpv/FFmpeg)."""
    low = (message or "").lower()
    if "connection refused" in low:
        return ERROR, t("conexión rechazada (¿servidor RTSP arrancado?)")
    if any(k in low for k in ("401", "unauthorized", "403", "forbidden")):
        return ERROR, t("el servidor RTSP exige credenciales")
    if "404" in low or "not found" in low:
        return ERROR, t("ruta RTSP no encontrada en el servidor")
    if "timed out" in low or "timeout" in low:
        return NO_SIGNAL, t("sin datos dentro del tiempo de espera")
    if any(k in low for k in ("no route to host", "network is unreachable", "host is down")):
        return ERROR, t("equipo inalcanzable en la red")
    if GENERIC_PLAYER_ERROR in low:
        return ERROR, t("no se pudo abrir el flujo (¿URL o ruta RTSP correctas?)")
    return ERROR, (message or "").strip() or t("error del reproductor")


@dataclass
class VideoSnapshot:
    state: str
    label: str
    color: str
    protocol: str
    reason: str | None
    source: str | None = None
    attempts: int = 0
    last_error: str | None = None
    # Time since the playback position last advanced (None before the first picture).
    age_ms: float | None = None
    live_for_s: float | None = None

    def summary(self) -> str:
        """Compact line: protocol · time live (only what is known)."""
        parts = [self.protocol]
        if self.state == LIVE and self.live_for_s is not None:
            parts.append(t("en directo {live_for_s:.0f} s", live_for_s=self.live_for_s))
        return " · ".join(parts)


class VideoStatusTracker:
    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self._lock = threading.Lock()
        self._reset(-1, None, None)

    def _reset(self, generation, protocol, source):
        self._generation = generation
        self._protocol = protocol or "—"
        self._source = source
        self._attempts = 0
        self._failures_without_picture = 0
        self._ever_live = False
        self._last_advance_at = None
        self._live_since = None
        self._error_state = None
        self._reason = None
        self._last_error = None
        self._new_attempt()

    def _new_attempt(self):
        self._attempt_started_at = self._clock()
        self._attempt_position = None
        self._attempt_advanced_at = None
        self._attempt_over_at = None  # error or end of stream
        self._attempt_error = None  # message kept for this attempt

    # -- events (player) -------------------------------------------------------
    def set_source(self, generation: int, protocol: str | None, source: str | None) -> None:
        with self._lock:
            self._reset(generation, protocol, source)

    def attempt_started(self, generation: int) -> None:
        """A new player instance opens the source."""
        with self._lock:
            if generation == self._generation:
                self._attempts += 1
                self._new_attempt()

    def position(self, generation: int, seconds: float) -> None:
        """Polled playback position; an advancing position means pictures are arriving."""
        with self._lock:
            if generation != self._generation or self._attempt_over_at is not None:
                return
            previous = self._attempt_position
            self._attempt_position = seconds
            if seconds > 0 and (previous is None or seconds > previous):
                now = self._clock()
                if self._live_since is None:
                    self._live_since = now
                self._last_advance_at = self._attempt_advanced_at = now
                self._ever_live = True
                self._failures_without_picture = 0
                self._error_state = self._reason = None

    def failed(self, generation: int, message: str) -> None:
        """Error event of the player. The first specific message of an attempt is kept."""
        with self._lock:
            if generation != self._generation:
                return
            generic = GENERIC_PLAYER_ERROR in (message or "").lower()
            if self._attempt_error is not None and generic:
                return
            if self._attempt_over_at is None:
                self._failures_without_picture += 1
                self._attempt_over_at = self._clock()
            self._attempt_error = message
            self._live_since = None
            if generic and self._error_state is not None:
                return  # same outage: keep the specific reason of a previous attempt
            self._error_state, self._reason = classify_error(message)
            self._last_error = message

    def ended(self, generation: int) -> None:
        """End-of-stream event: the server closed or stopped sending."""
        with self._lock:
            if generation == self._generation and self._attempt_over_at is None:
                self._attempt_over_at = self._clock()
                self._reason = t("el flujo se interrumpió")
                self._live_since = None

    # -- queries (UI) -------------------------------------------------------------
    def snapshot(self, stale_s: float = 2.0) -> VideoSnapshot:
        with self._lock:
            now = self._clock()
            age = None if self._last_advance_at is None else max(0.0, now - self._last_advance_at)
            if self._source is None:
                state = DISABLED
            elif age is not None and age <= stale_s and self._attempt_over_at is None:
                state = LIVE
            elif self._error_state == ERROR:
                state = ERROR
            elif (
                self._ever_live
                or self._error_state == NO_SIGNAL
                or self._failures_without_picture >= CONNECTING_ATTEMPTS
            ):
                state = NO_SIGNAL
            else:
                state = CONNECTING
            if state != LIVE:
                self._live_since = None
            reason = None
            if state in (NO_SIGNAL, ERROR):
                reason = self._reason or (t("no llegan imágenes") if self._ever_live else None)
            return VideoSnapshot(
                state=state,
                label=LABELS[state],
                color=COLORS[state],
                protocol=self._protocol,
                reason=reason,
                source=self._source,
                attempts=self._attempts,
                last_error=self._last_error,
                age_ms=None if age is None else age * 1000.0,
                live_for_s=None if self._live_since is None else now - self._live_since,
            )

    def needs_reconnect(
        self, reconnect_s: float, stale_s: float, open_timeout_s: float = OPEN_TIMEOUT_S
    ) -> bool:
        """True when the player must be recreated: the attempt failed or ended
        ``reconnect_s`` ago, its picture froze for twice ``stale_s``, or it never
        showed a picture within ``open_timeout_s``."""
        with self._lock:
            if self._source is None:
                return False
            now = self._clock()
            if self._attempt_over_at is not None:
                return now - self._attempt_over_at >= reconnect_s
            if self._attempt_advanced_at is not None:
                return now - self._attempt_advanced_at > max(2 * stale_s, reconnect_s)
            return now - self._attempt_started_at > open_timeout_s
