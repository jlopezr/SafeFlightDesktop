"""python -m safeflight [--fleet | --self-check]"""

import sys

from safeflight.config.native_lifetime import WATCHDOG_FLAG

if WATCHDOG_FLAG in sys.argv:
    from safeflight.config.native_lifetime import watchdog_main

    sys.exit(watchdog_main())

from safeflight.app import run

run()
