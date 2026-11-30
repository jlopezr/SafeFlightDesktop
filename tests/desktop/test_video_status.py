import pytest

from safeflight.video import video_status as vs

URL = "rtsp://127.0.0.1:18554/test"
REFUSED = "tcp: Connection to tcp://127.0.0.1:18555?timeout=0 failed: Connection refused"
GENERIC = "Failed to recognize file format."


class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def tracker(clock):
    t = vs.VideoStatusTracker(clock=clock)
    t.set_source(1, "RTSP/TCP", URL)
    t.attempt_started(1)
    return t


def play(tracker, clock, seconds, step=0.5, start=0.0):
    pos = start
    for _ in range(int(seconds / step)):
        clock.t += step
        pos += step
        tracker.position(1, pos)
    return pos


def test_no_source_is_disabled(clock):
    t = vs.VideoStatusTracker(clock=clock)
    t.set_source(1, None, None)
    assert t.snapshot().state == vs.DISABLED
    assert not t.needs_reconnect(1.0, 2.0)


def test_connecting_until_the_position_advances(tracker, clock):
    tracker.position(1, 0.0)
    assert tracker.snapshot().state == vs.CONNECTING
    play(tracker, clock, 3)
    snap = tracker.snapshot()
    assert snap.state == vs.LIVE and snap.label == "En directo"
    assert snap.live_for_s == pytest.approx(2.5) and snap.age_ms == 0
    assert snap.summary() == "RTSP/TCP · en directo 2 s"


def test_frozen_position_means_no_signal(tracker, clock):
    pos = play(tracker, clock, 2)
    for _ in range(6):  # the player keeps reporting the same position
        clock.t += 0.5
        tracker.position(1, pos)
    snap = tracker.snapshot(stale_s=2.0)
    assert snap.state == vs.NO_SIGNAL and snap.reason == "no llegan imágenes"
    assert snap.live_for_s is None


def test_refused_connection_keeps_the_specific_reason(tracker):
    tracker.failed(1, REFUSED)
    tracker.failed(1, GENERIC)  # libmpv's follow-up message adds nothing
    snap = tracker.snapshot()
    assert snap.state == vs.ERROR
    assert snap.reason == "conexión rechazada (¿servidor RTSP arrancado?)"
    assert snap.last_error == REFUSED


def test_specific_reason_survives_later_attempts_of_the_same_outage(tracker):
    tracker.failed(1, REFUSED)
    tracker.attempt_started(1)
    tracker.failed(1, GENERIC)
    snap = tracker.snapshot()
    assert snap.reason == "conexión rechazada (¿servidor RTSP arrancado?)" and snap.attempts == 2


def test_generic_error_alone_is_reported(tracker):
    tracker.failed(1, GENERIC)
    assert tracker.snapshot().reason == "no se pudo abrir el flujo (¿URL o ruta RTSP correctas?)"


def test_end_of_stream_after_live_is_no_signal(tracker, clock):
    play(tracker, clock, 2)
    tracker.ended(1)
    snap = tracker.snapshot()
    assert snap.state == vs.NO_SIGNAL and snap.reason == "el flujo se interrumpió"


def test_picture_clears_previous_error(tracker, clock):
    tracker.failed(1, REFUSED)
    tracker.attempt_started(1)
    play(tracker, clock, 1)
    snap = tracker.snapshot()
    assert snap.state == vs.LIVE and snap.reason is None and snap.attempts == 2


def test_events_of_previous_source_are_ignored(tracker, clock):
    tracker.set_source(2, "RTSP/TCP", "rtsp://10.0.0.1/cam")
    tracker.attempt_started(2)
    tracker.failed(1, REFUSED)
    tracker.position(1, 5.0)
    snap = tracker.snapshot()
    assert (
        snap.state == vs.CONNECTING and snap.source == "rtsp://10.0.0.1/cam" and snap.attempts == 1
    )


def test_timeouts_without_picture_become_no_signal(tracker):
    tracker.failed(1, "tcp: Connection timed out")
    assert tracker.snapshot().state == vs.NO_SIGNAL


@pytest.mark.parametrize(
    "message,state",
    [
        (REFUSED, vs.ERROR),
        ("method DESCRIBE failed: 404 Not Found", vs.ERROR),
        ("method DESCRIBE failed: 401 Unauthorized", vs.ERROR),
        ("Connection timed out", vs.NO_SIGNAL),
        ("No route to host", vs.ERROR),
        (GENERIC, vs.ERROR),
    ],
)
def test_player_error_messages(message, state):
    assert vs.classify_error(message)[0] == state


# -- reconnection decisions -----------------------------------------------------
def test_reconnect_after_error_waits_the_interval(tracker, clock):
    tracker.failed(1, REFUSED)
    assert not tracker.needs_reconnect(reconnect_s=1.0, stale_s=2.0)
    clock.t += 1.0
    assert tracker.needs_reconnect(reconnect_s=1.0, stale_s=2.0)
    tracker.attempt_started(1)
    assert not tracker.needs_reconnect(reconnect_s=1.0, stale_s=2.0)


def test_reconnect_after_end_of_stream(tracker, clock):
    play(tracker, clock, 2)
    tracker.ended(1)
    clock.t += 1.0
    assert tracker.needs_reconnect(reconnect_s=1.0, stale_s=2.0)


def test_reconnect_when_picture_freezes(tracker, clock):
    pos = play(tracker, clock, 2)
    clock.t += 3.9
    tracker.position(1, pos)
    assert not tracker.needs_reconnect(reconnect_s=1.0, stale_s=2.0)
    clock.t += 0.2
    assert tracker.needs_reconnect(reconnect_s=1.0, stale_s=2.0)


def test_reconnect_when_nothing_ever_plays(tracker, clock):
    clock.t += vs.OPEN_TIMEOUT_S - 0.1
    assert not tracker.needs_reconnect(reconnect_s=1.0, stale_s=2.0)
    clock.t += 0.2
    assert tracker.needs_reconnect(reconnect_s=1.0, stale_s=2.0)


def test_live_stream_is_not_reconnected(tracker, clock):
    play(tracker, clock, 30)
    assert not tracker.needs_reconnect(reconnect_s=1.0, stale_s=2.0)
