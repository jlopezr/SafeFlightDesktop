"""Live RTSP video with the native player (flet_video / libmpv).

Frames never pass through Python: libmpv decodes (hardware decoding where the
platform offers it) and Flutter paints. Python only watches the player:

* a source change replaces the ``Video`` control inside a fixed slot
  (``player_slot``). The slot and everything around it must never be moved to
  another parent or reordered in its parent: moving a ``Video`` control makes
  the Flutter client close the session, and reordering it restarts the player;
* a reconnection reuses the same player (``stop`` + ``play`` reloads the URL and
  aborts a pending open). Disposing a player whose open hangs leaves every new
  player hanging too, so players are only replaced when the source changes;
* the playback position is polled to tell live pictures from a frozen or
  interrupted stream (:class:`models.VideoStatus.VideoStatusTracker`);
* libmpv does not reconnect after the stream ends, so the monitor recreates the
  player when the tracker asks for it.

Browsers cannot play RTSP: in web mode the slot shows a notice instead (a
ground MediaMTX converting to WebRTC is the planned path).
"""

from __future__ import annotations

import asyncio
from typing import Callable, Optional, Sequence

import flet as ft
import flet_video as fv

from models.VideoStatus import VideoSnapshot, VideoStatusTracker

POLL_S = 0.5
WEB_NOTICE = "Vídeo no disponible en la versión web: el navegador no reproduce RTSP."


def player_properties(rtsp_transport: str) -> dict:
    """libmpv options for live, low-latency playback (no buffering, frames shown on arrival)."""
    return {
        "profile": "low-latency",
        "cache": "no",
        "untimed": True,
        "rtsp-transport": rtsp_transport if rtsp_transport in ("tcp", "udp") else "tcp",
        "network-timeout": 5,
        # FFmpeg socket timeout (µs) for the RTSP session: without it an open that the
        # server never answers hangs the player forever.
        "demuxer-lavf-o": "timeout=5000000",
    }


class LiveVideo:
    def __init__(
        self,
        *,
        updater: Callable[[ft.Control], object],
        overlays: Sequence[ft.Control] = (),
        fit: ft.BoxFit = ft.BoxFit.COVER,
        web: bool = False,
    ):
        self._update = updater
        self._fit = fit
        self._web = web
        self.tracker = VideoStatusTracker()
        self._generation = 0
        self._url: Optional[str] = None
        self._transport = "tcp"
        self._reconnect_s = 1.0
        self._stale_s = 2.0
        self._player: Optional[fv.Video] = None
        self.player_slot = ft.Container(expand=True, bgcolor="black", alignment=ft.Alignment.CENTER)
        self.control = ft.Stack(expand=True, fit=ft.StackFit.EXPAND, controls=[self.player_slot, *overlays])

    # -- source -------------------------------------------------------------------
    def set_source(self, url: Optional[str], rtsp_transport: str = "tcp",
                   reconnect_s: float = 1.0, stale_s: float = 2.0) -> None:
        """Play ``url`` (RTSP) or nothing (``None``). Replaces the current player."""
        self._generation += 1
        self._url = url or None
        self._transport = rtsp_transport
        self._reconnect_s = max(0.2, float(reconnect_s))
        self._stale_s = float(stale_s)
        playable = self._url and not self._web
        protocol = f"RTSP/{rtsp_transport.upper()}" if playable else None
        self.tracker.set_source(self._generation, protocol, self._url if playable else None)
        self._open()

    def _open(self) -> None:
        generation = self._generation
        if not self._url or self._web:
            self._player = None
            self.player_slot.content = (
                ft.Text(WEB_NOTICE, color="#9ca3af", size=12, text_align=ft.TextAlign.CENTER)
                if self._web and self._url else None
            )
            self._update(self.player_slot)
            return
        self.tracker.attempt_started(generation)

        def on_error(e, g=generation):
            self.tracker.failed(g, str(e.data or ""))

        def on_complete(e, g=generation):
            if e.data:
                self.tracker.ended(g)

        self._player = fv.Video(
            playlist=[fv.VideoMedia(self._url)],
            autoplay=True,
            muted=True,
            show_controls=False,
            wakelock=False,
            fit=self._fit,
            expand=True,
            configuration=fv.VideoConfiguration(mpv_properties=player_properties(self._transport)),
            on_error=on_error,
            on_complete=on_complete,
        )
        self.player_slot.content = self._player
        self._update(self.player_slot)

    # -- monitoring -----------------------------------------------------------------
    def snapshot(self) -> VideoSnapshot:
        return self.tracker.snapshot(stale_s=self._stale_s)

    async def poll_once(self) -> None:
        """Read the playback position and recreate the player when needed."""
        player, generation = self._player, self._generation
        if player is not None:
            try:
                position = await player.get_current_position()
            except Exception:  # player not mounted yet, or replaced meanwhile
                position = None
            if position is not None and generation == self._generation:
                self.tracker.position(generation, position.in_microseconds / 1_000_000)
        if generation == self._generation and self.tracker.needs_reconnect(self._reconnect_s, self._stale_s):
            await self._reconnect()

    async def _reconnect(self) -> None:
        player, generation = self._player, self._generation
        if player is None:
            self._open()
            return
        self.tracker.attempt_started(generation)
        try:
            await player.stop()  # reopens the playlist paused, aborting a pending load
            await player.play()
        except Exception:  # player gone (source changed or page closing): start afresh
            if generation == self._generation:
                self._open()

    async def run(self, stopped: Callable[[], bool]) -> None:
        """Monitor loop; ends when ``stopped()`` returns True."""
        while not stopped():
            await asyncio.sleep(POLL_S)
            if not stopped():
                await self.poll_once()

    def close(self) -> None:
        """Release the player (the slot stays where it is)."""
        self._generation += 1
        self._url = None
        self._player = None
        self.player_slot.content = None
