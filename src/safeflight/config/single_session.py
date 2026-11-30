"""Single active UI session for the web (Docker) mode.

Flet serves one ``Page`` per browser tab, but SafeFlight keeps the vehicle link and
the video receiver in process-wide globals: two tabs would share one vehicle and one
closing tab would tear the link down for the other. Only one tab may own the UI;
the rest are told the application is busy until the owner closes or reloads.
"""

import threading


class SingleSession:
    def __init__(self):
        self._lock = threading.Lock()
        self._owner = None

    def acquire(self, owner) -> bool:
        """Claim the UI for ``owner``. True if it is now (or already was) the owner."""
        with self._lock:
            if self._owner is None or self._owner is owner:
                self._owner = owner
                return True
            return False

    def release(self, owner) -> None:
        """Free the UI, only if ``owner`` holds it (a blocked tab cannot release it)."""
        with self._lock:
            if self._owner is owner:
                self._owner = None

    @property
    def busy(self) -> bool:
        with self._lock:
            return self._owner is not None
