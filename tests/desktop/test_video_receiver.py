"""Desktop video reception driven by connection profiles.

Exercises the real receiver thread of App_flet (PyAV) against the RTSP test
server (scripts/rtsp-test-server, port 18554); skipped when it is not running.
"""

import socket
import threading
import time

import pytest

import App_flet

RTSP_TEST_URL = "rtsp://127.0.0.1:18554/test"


def _wait_frame(after_generation, timeout):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with App_flet._g_frame_lock:
            frame = App_flet._g_latest_frame
            generation = App_flet._g_stream_generation
        if frame is not None and generation == after_generation:
            return frame
        time.sleep(0.1)
    return None


@pytest.fixture
def receiver():
    App_flet._set_global_video_source(None)
    App_flet._g_video_thread_running = True
    thread = threading.Thread(target=App_flet._global_video_worker, daemon=True)
    thread.start()
    yield
    App_flet._g_video_thread_running = False
    App_flet._set_global_video_source(None)
    thread.join(timeout=10)


def _rtsp_server_available():
    try:
        with socket.create_connection(("127.0.0.1", 18554), timeout=1):
            return True
    except OSError:
        return False


@pytest.mark.integration
@pytest.mark.skipif(not _rtsp_server_available(), reason="RTSP test server not running on port 18554")
def test_rtsp_profile(receiver):
    App_flet._set_global_video_source(RTSP_TEST_URL, "tcp", 0.5)
    frame = _wait_frame(App_flet._g_stream_generation, 30)
    assert frame is not None, "no RTSP frame decoded"
    assert frame.shape[2] == 3
