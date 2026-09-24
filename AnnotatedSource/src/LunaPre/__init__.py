# ============================================================================
# === FILE ROLE === LunaPre compatibility facade package: exposes every symbol
#   reachable via `from LunaPre import *` to the strategy layer. The core
#   mechanism is "lazy proxies" — importing this package never initializes
#   hardware; ensure_runtime() assembly only fires on first access to runtime
#   objects such as Bits/sensor/chassis.
# === POSITION IN SYSTEM === Second layer of the layering: strategy → this
#   facade → runtime.py (assembly) → IceLoongBits serial. Importing this
#   package costs zero hardware work; importing submodules (e.g.
#   LunaPre.motion.chassis) stays lightweight too.
# === KEY CONSTANTS === _RUNTIME_NAMES = the set of names resolved lazily via
#   the module-level __getattr__; UnitedPosition = the global position
#   recorder singleton (constructed at import); __all__ also exposes
#   standard-library shortcuts, semantic classes, and lifecycle functions.
# ============================================================================
"""LunaPre compatibility facade package.

External strategy code can keep using ``from LunaPre import *``. Importing
submodules such as ``LunaPre.motion.chassis`` stays lightweight; hardware/SIM
runtime objects are lazily initialized only when accessed through this package.
"""

from __future__ import annotations

import csv
import errno
import math
import os
import pickle
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, TYPE_CHECKING

import simple_pid

from ReasonData import Settings, logger

from . import runtime as _runtime
from .communication import Communication
from .motion.chassis import Car, Key, Peripherals
from .motion.recording_chassis import RecordingCar
from .position_recorder import RecordingPositions
from .positions import Positions
from .referee import RefereeSnapshot
from .sensor import Sensor

# Pure config/flag values that are "usable on import"; no need to wait for hardware init
cfg = _runtime.cfg
Beta_Func = _runtime.Beta_Func
# Legacy placeholder flags: the main branch has no matching threads; kept only so old code does not hit NameError
SendstatusThreadFuncStarted = _runtime.SendstatusThreadFuncStarted
PeerstatusThreadFuncStarted = _runtime.PeerstatusThreadFuncStarted


# Global position recorder singleton: active on construction (no hardware involved), for strategies to log positions on demand
UnitedPosition = RecordingPositions()

# Names resolved lazily via the module-level __getattr__ (unlike the resident
# proxy objects below): Odometer/Morse/referee/vision are "optional backend
# capabilities" that may not exist; they are initialized and looked up only
# on explicit access
_RUNTIME_NAMES = {
    "Bits",
    "lidar",
    "sensor",
    "chassis",
    "compass",
    "peripheral",
    "key",
    "Odometer",
    "Morse",
    "referee",
    "vision",
}


# Lazy proxy mechanism: top-level names such as Bits/sensor/chassis are
# "hollow shell proxies" here; any attribute access/call/assignment first
# triggers ensure_runtime() to assemble the real object, then forwards.
# Pitfall: isinstance/identity checks on proxy objects break; first access
# pays a one-time hardware init cost, and every later access adds one
# getattr forwarding hop.
class _RuntimeObjectProxy:
    """Lazy proxy for a historical LunaPre top-level runtime object."""

    def __init__(self, runtime_name: str):
        """Record the name of the runtime object to proxy."""
        object.__setattr__(self, "_runtime_name", runtime_name)

    def _resolve(self):
        """Ensure the runtime is initialized and return the real object."""
        # The real "lazy" trigger point: hardware is assembled here on first attribute access
        _runtime.ensure_runtime()
        return getattr(_runtime, self._runtime_name)

    def __getattr__(self, name: str):
        """Forward attribute reads to the real runtime object."""
        return getattr(self._resolve(), name)

    def __setattr__(self, name: str, value) -> None:
        """Forward attribute writes to the real runtime object."""
        # Exception: the proxy's own metadata must go through object.__setattr__, otherwise infinite recursion
        if name == "_runtime_name":
            object.__setattr__(self, name, value)
            return
        setattr(self._resolve(), name, value)

    def __delattr__(self, name: str) -> None:
        """Forward attribute deletion to the real runtime object."""
        delattr(self._resolve(), name)

    def __call__(self, *args, **kwargs):
        """Forward the call when the real object is callable."""
        return self._resolve()(*args, **kwargs)

    def __bool__(self) -> bool:
        """Treat the proxy as valid according to the real object's truthiness."""
        return bool(self._resolve())

    def __repr__(self) -> str:
        """Return a debug representation of the proxy or the real object."""
        runtime_name = object.__getattribute__(self, "_runtime_name")
        if getattr(_runtime, "_runtime_initialized", False):
            return repr(getattr(_runtime, runtime_name))
        return f"<lazy LunaPre.{runtime_name}>"


# Static checks (IDE/mypy) only see the type annotations; real lazy proxy instances are created at runtime
if TYPE_CHECKING:
    Bits: Any
    lidar: Sensor
    sensor: Sensor
    chassis: RecordingCar
    compass: Callable[[], float]
    peripheral: Peripherals
    key: Any
    Odometer: Any | None
    Morse: Any | None
    referee: Any | None
    vision: Any | None
else:
    Bits = _RuntimeObjectProxy("Bits")
    lidar = _RuntimeObjectProxy("lidar")
    sensor = _RuntimeObjectProxy("sensor")
    chassis = _RuntimeObjectProxy("chassis")
    compass = _RuntimeObjectProxy("compass")
    peripheral = _RuntimeObjectProxy("peripheral")
    key = _RuntimeObjectProxy("key")


# Compatibility with old LunaPre's `from LunaPre import *`: besides the
# semantic classes/lifecycle functions, common standard-library modules
# (math/os/time/...) are deliberately exposed so old strategy code no longer
# needs its own imports
__all__ = [
    "math",
    "errno",
    "os",
    "pickle",
    "csv",
    "socket",
    "subprocess",
    "sys",
    "threading",
    "time",
    "Path",
    "simple_pid",
    "logger",
    "Settings",
    "Sensor",
    "Car",
    "Peripherals",
    "Key",
    "RecordingCar",
    "cfg",
    "_init_runtime",
    "Beta_Func",
    "SendstatusThreadFuncStarted",
    "PeerstatusThreadFuncStarted",
    "Positions",
    "RecordingPositions",
    "RefereeSnapshot",
    "Communication",
    "Bits",
    "lidar",
    "sensor",
    "chassis",
    "compass",
    "peripheral",
    "key",
    "UnitedPosition",
    "ensure_runtime",
    "shutdown_runtime",
]


# Stable proxies keep previously imported objects valid across runtime restarts.
# Lifecycle functions pass straight through the runtime implementation (locking semantics included); _init_runtime is a compatibility alias
ensure_runtime = _runtime.ensure_runtime
_init_runtime = ensure_runtime
shutdown_runtime = _runtime.shutdown_runtime


# Module-level __getattr__ (PEP 562): lazily resolves the optional objects in
# _RUNTIME_NAMES; unlike the resident proxies above, every access here fetches
# the real object straight from runtime
def __getattr__(name: str):
    """Resolve optional runtime objects only when explicitly requested."""
    if name in _RUNTIME_NAMES:
        _runtime.ensure_runtime()
        return getattr(_runtime, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
