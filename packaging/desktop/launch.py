"""PyInstaller entry script: the app lives in the safeflight package (src/safeflight)."""

import sys

from safeflight.config.native_lifetime import WATCHDOG_FLAG

if WATCHDOG_FLAG in sys.argv:
    # The packaged app runs itself as the window's lifetime watchdog: no UI.
    from safeflight.config.native_lifetime import watchdog_main

    sys.exit(watchdog_main())

from safeflight.app import run

run()
