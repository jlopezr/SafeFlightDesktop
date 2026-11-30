"""SafeFlight: ground control station for the SafeFlight drone."""

import collections
import collections.abc

# DroneKit 2.9 still uses collections.MutableMapping, removed in Python 3.10. The
# package runs this before any safeflight module imports dronekit, so the import
# order inside the modules does not matter.
if not hasattr(collections, "MutableMapping"):
    setattr(collections, "MutableMapping", collections.abc.MutableMapping)  # noqa: B010 -- DroneKit compatibility.
