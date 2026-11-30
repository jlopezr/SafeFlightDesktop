"""Live RTSP video with the native player (flet_video / libmpv).

Frames never pass through Python: libmpv decodes (hardware decoding where the
platform offers it) and Flutter paints. Python only watches the player.

Rules learnt the hard way with flet-video (desktop client), first with 0.82
and checked again with 1.1.4:

* **One player per slot, for the whole life of the client.** Disposing a
  ``Video`` (removing or replacing the control) leaves the client's player
  engine unreliable: later players may never answer (1.1.4) or the Flutter
  client closes the session (0.82). So the player is created once, the first
  time a playable source is set, and is never removed:
  - a source change updates the playlist of the same player and reloads it
    (``stop`` + ``play``);
  - "no video" pauses it and covers it with an opaque layer;
  - a reconnection reloads the same player (``stop`` + ``play``).
* The ``Video`` control is kept in a fixed place and callers only change its
  geometry. With 0.82, moving it to another parent broke the session and
  reordering it restarted playback; 1.1.4 survives a move, but a fixed place
  costs nothing and keeps playback uninterrupted.
* The player is created only once :attr:`control` is on the page.
* libmpv options are applied when the player is created, so a change of RTSP
  transport (tcp/udp) takes effect the next time the application starts.

Status comes from the polled playback position and the player's error and
end-of-stream events (:class:`safeflight.video.video_status.VideoStatusTracker`), which
also decides when to reconnect. Browsers cannot play RTSP: in web mode the
slot shows a notice instead (a ground MediaMTX converting to WebRTC is the
planned path).
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence

import flet as ft
import flet_video as fv

from safeflight.i18n import t
from safeflight.video.video_status import VideoSnapshot, VideoStatusTracker

POLL_S = 0.5
# Calls into the player wait at most this long: Flet waits forever by default, and a
# player that never answers must not freeze the loop that polls every video.
CALL_TIMEOUT_S = 1.5
# Time for the client to dispose a removed player before the window closes.
RELEASE_WAIT_S = 0.7
WEB_NOTICE = t("Vídeo no disponible en la versión web: el navegador no reproduce RTSP.")


def player_properties(rtsp_transport: str) -> dict:
    """libmpv options for live, low-latency playback (no buffering, frames shown on arrival)."""
    return {
        "profile": "low-latency",
        "cache": "no",
        "untimed": True,
        "rtsp-transport": rtsp_transport if rtsp_transport in ("tcp", "udp") else "tcp",
        "network-timeout": 5,
        # FFmpeg socket timeout (µs) for the RTSP session, so an unanswered open fails.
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
        self._url: str | None = None
        self._transport = "tcp"
        self._reconnect_s = 1.0
        self._stale_s = 2.0
        self._player: fv.Video | None = None
        self._player_transport: str | None = None
        self._load_pending = False
        self._closed = False
        self.player_slot = ft.Container(expand=True, bgcolor="black", alignment=ft.Alignment.CENTER)
        # Opaque layer over a paused player when there is no source.
        self._cover = ft.Container(bgcolor="black", visible=False)
        self.control = ft.Stack(
            expand=True, fit=ft.StackFit.EXPAND, controls=[self.player_slot, self._cover, *overlays]
        )

    # -- source ---------------------------------------------------------------------
    @property
    def playing_source(self) -> bool:
        return bool(self._url) and not self._web

    def set_source(
        self,
        url: str | None,
        rtsp_transport: str = "tcp",
        reconnect_s: float = 1.0,
        stale_s: float = 2.0,
    ) -> None:
        """Play ``url`` (RTSP) or nothing (``None``). Call once :attr:`control` is on the page."""
        self._generation += 1
        self._url = url or None
        self._transport = rtsp_transport
        self._reconnect_s = max(0.2, float(reconnect_s))
        self._stale_s = float(stale_s)
        protocol = f"RTSP/{rtsp_transport.upper()}" if self.playing_source else None
        self.tracker.set_source(
            self._generation, protocol, self._url if self.playing_source else None
        )

        if self._web:
            self.player_slot.content = (
                ft.Text(WEB_NOTICE, color="#9ca3af", size=12, text_align=ft.TextAlign.CENTER)
                if self._url
                else None
            )
            self._update(self.player_slot)
            return
        self._cover.visible = not self.playing_source
        self._update(self._cover)
        if not self.playing_source:
            self._load_pending = self._player is not None  # pause it on the next poll
            return
        if self._player is None:
            self._create_player()
        else:
            url = self._url
            if url is None:
                return
            self._player.playlist = [fv.VideoMedia(url)]
            self._update(self._player)
            self._load_pending = True  # reloaded on the next poll (async)

    def _create_player(self) -> None:
        self.tracker.attempt_started(self._generation)
        url = self._url
        if url is None:
            return

        def on_error(e):
            self.tracker.failed(self._generation, str(e.data or ""))

        def on_complete(e):
            if e.data:
                self.tracker.ended(self._generation)

        self._player_transport = self._transport
        self._player = fv.Video(
            playlist=[fv.VideoMedia(url)],
            autoplay=True,
            muted=True,
            controls=None,
            wakelock=False,
            fit=self._fit,
            expand=True,
            configuration=fv.VideoConfiguration(mpv_properties=player_properties(self._transport)),
            on_error=on_error,
            on_complete=on_complete,
        )
        self.player_slot.content = self._player
        self._update(self.player_slot)

    async def _call(self, method) -> object:
        return await asyncio.wait_for(method(), CALL_TIMEOUT_S)

    async def _reload(self) -> None:
        """(Re)open the current playlist on the same player; pause when there is no source."""
        player, generation = self._player, self._generation
        if player is None:
            return
        try:
            if not self.playing_source:
                await self._call(player.pause)
                return
            self.tracker.attempt_started(generation)
            # stop() reopens the playlist paused (aborting a pending load); play() starts it.
            await self._call(player.stop)
            await self._call(player.play)
        except Exception:
            pass  # not answering: the tracker asks for another reload later

    # -- monitoring -----------------------------------------------------------------------
    def snapshot(self) -> VideoSnapshot:
        return self.tracker.snapshot(stale_s=self._stale_s)

    @property
    def transport_pending_restart(self) -> bool:
        """True when the profile's RTSP transport differs from the one the player was created with."""
        return (
            self._player is not None
            and self.playing_source
            and self._transport != self._player_transport
        )

    async def poll_once(self) -> None:
        """Apply a pending source change, read the playback position and reconnect when needed."""
        if self._closed or self._player is None:
            return
        if self._load_pending:
            self._load_pending = False
            await self._reload()
            return
        if not self.playing_source:
            return
        generation = self._generation
        try:
            position = await self._call(self._player.get_current_position)
        except Exception:  # not mounted yet or not answering
            position = None
        if position is not None and generation == self._generation:
            microseconds = getattr(position, "in_microseconds", None)
            if isinstance(microseconds, int | float):
                self.tracker.position(generation, microseconds / 1_000_000)
        if generation == self._generation and self.tracker.needs_reconnect(
            self._reconnect_s, self._stale_s
        ):
            await self._reload()

    async def run(self, stopped: Callable[[], bool]) -> None:
        """Monitor loop; ends when ``stopped()`` returns True."""
        while not stopped():
            await asyncio.sleep(POLL_S)
            if not stopped():
                await self.poll_once()

    def close(self) -> None:
        """Stop monitoring. The player stays in place (removing it would break the client)."""
        self._closed = True

    async def release(self) -> None:
        """Dispose the player right before the window closes; the slot is unusable afterwards.

        A Flutter client that exits with a live player can crash in libmpv's
        thread while the engine unloads (about 1 in 4 closes on macOS with
        flet-video 1.1.4). Removing the player first lets media_kit dispose it.
        """
        self._closed = True
        if self._player is None:
            return
        self._player = None
        self.player_slot.content = ft.Container()
        self._update(self.player_slot)
        await asyncio.sleep(RELEASE_WAIT_S)
