# ============================================================================
# === FILE ROLE === Runtime assembly layer: selects the backend factory by
#   RoboInfo.Bit (SIM/IL), builds the Bits serial object, chassis/peripherals/
#   sensor/referee inputs, and provides query APIs plus shutdown/release.
#   Importing this module never touches hardware — only ensure_runtime()
#   actually assembles it.
# === POSITION IN SYSTEM === Below the LunaPre facade, above the IceLoongBits
#   serial layer; strategies never import this module directly, they reach
#   runtime objects indirectly through the facade's lazy proxies.
# === KEY CONSTANTS === Module-level global singletons + _runtime_lock (RLock)
#   + _runtime_initialized; referee input: if ROBOCUPX_REFEREE_PORT is set →
#   SerialRefereeProvider (115200), else IoRefereeProvider (Bits pins), all
#   fail-closed (disconnect = STOP); the Bits thread watchdog liveness-checks
#   every 1s; motion permission defaults to denied (fail-close).
# ============================================================================
"""Own SIM/IL providers, initialization and shutdown.

Strategies consume semantic providers through Positions and Sensor. Hardware
construction stays here; imports alone do not start a runtime.
"""

from __future__ import annotations

import os
import threading

from ReasonData import logger, Settings
from .referee import IoRefereeProvider, RefereeSnapshot, SerialRefereeProvider

cfg = Settings

# ---- Module-level global singletons: runtime objects start as None, populated after assembly ----
Bits = None
lidar = None
sensor = None
chassis = None
compass = None
peripheral = None
key = None
Odometer = None
Morse = None
referee = None
vision = None
_field_pose_provider = None
_velocity_provider = None
_referee_status_provider = None
_referee_state_provider = None
_referee_serial_provider = None
# Fast-path flag + reentrant lock: the init failure path re-enters shutdown, so an RLock is required
_runtime_initialized = False
_runtime_lock = threading.RLock()

from .sensor import Sensor, coerce_pose
from .motion.chassis import Peripherals, Key
from .motion.recording_chassis import RecordingCar


# Morse/buzzer status cues: sound only when the backend provides the Morse
# capability (real IL hardware injects bits.MorsePlay; SIM passes None and
# stays silent). The global is read at call time, so restarts are naturally
# tolerated.
def play_morse(message: str) -> None:
    """Play an optional status message when the active backend supports it."""

    callback = Morse
    if callable(callback):
        callback(message)


# ---- Query API: safe entry points for strategies to read field state (all
# exceptions swallowed, never raised) ----
# The field pose is fused and reported by the motion-controller firmware
# (Python does no localization solving); invalid poses uniformly return None,
# which strategies treat as "no localization"
def get_field_pose():
    """Return the valid Bits pose as ``[x_cm, y_cm, yaw_deg]``, or ``None``."""

    if _field_pose_provider is None:
        return None
    try:
        pose = coerce_pose(_field_pose_provider())
    except Exception:
        return None
    if pose is None:
        return None
    x_cm, y_cm, yaw_deg = pose
    return [round(x_cm, 2), round(y_cm, 2), yaw_deg]


def get_referee_status() -> bool:
    """Return referee/unlock state without exposing the concrete Bits object."""

    return bool(get_referee_state().control_enabled)


# Referee snapshot: fail-closed — a missing provider or a provider error both
# return the "not unlocked" snapshot; strategies always see the safe default
# (control forbidden) and never get an exception from a disconnect
def get_referee_state() -> RefereeSnapshot:
    """Return LunaPre's deployment-safe referee snapshot."""

    if _referee_state_provider is None:
        return RefereeSnapshot()
    try:
        return _referee_state_provider()
    except Exception:
        return RefereeSnapshot(source="provider-error")


# Field velocity query: also fail-closed; errors/missing providers return zero velocity with valid=False
def get_robot_velocity():
    """Return field velocity [vx_cm_s, vy_cm_s, wz_deg_s, valid]."""

    if _velocity_provider is None:
        return [0.0, 0.0, 0.0, False]
    try:
        vx, vy, wz = _velocity_provider()
        return [float(vx), float(vy), float(wz), True]
    except Exception:
        return [0.0, 0.0, 0.0, False]


# ---- Referee input assembly: serial first, otherwise Bits IO pins ----
# If ROBOCUPX_REFEREE_PORT is set → SerialRefereeProvider (default 115200);
# otherwise fall back to IoRefereeProvider (reads Bits pins). fail-closed
# semantics: whichever input path is used, disconnect/timeout is always
# treated as STOP; an invalid source value raises immediately (foolproofing)
def _configure_referee_provider() -> None:
    """Select serial when configured, otherwise retain the existing IO input."""

    global _referee_state_provider, _referee_serial_provider

    serial_port = os.environ.get("ROBOCUPX_REFEREE_PORT", "").strip()
    source = os.environ.get("ROBOCUPX_REFEREE_SOURCE", "auto").strip().lower()
    if source not in {"auto", "serial", "io"}:
        raise ValueError("ROBOCUPX_REFEREE_SOURCE must be auto, serial, or io")

    if source in {"auto", "serial"} and serial_port:
        _referee_serial_provider = SerialRefereeProvider(
            serial_port,
            baudrate=int(os.environ.get("ROBOCUPX_REFEREE_BAUD", "115200")),
        ).start()
        _referee_state_provider = _referee_serial_provider.snapshot
        logger.info(f"Referee input loaded from serial port {serial_port}")
        return

    if source in {"auto", "io"} and _referee_status_provider is not None:
        provider = IoRefereeProvider(_referee_status_provider)
        _referee_state_provider = provider.snapshot
        logger.info("Referee input loaded from Bits IO")
        return

    _referee_state_provider = None
    # With no referee input at all, the provider stays None →
    # get_referee_state() returns the "not unlocked" snapshot and motion
    # permission stays denied (the last gate of fail-close)
    logger.warning("No referee input configured; control remains STOP")


# Vision switch default: always on for real hardware; SIM enables it only when the env var is explicitly set (simulator branch, not covered in this document)
def default_vision_enabled() -> bool:
    enable_vision_env = os.environ.get("ROBOCUPX_ENABLE_VISION", "").lower() in {"1", "true", "yes"}
    if str(getattr(cfg.RoboInfo, "Bit", "")).upper() == "SIM":
        return enable_vision_env
    return True


# Bits thread monitor variables
_bits_monitor_thread = None
_bits_monitor_stop = None


# ---- Bits thread watchdog (enabled only on real IL hardware) ----
# If the serial tx/rx thread dies unexpectedly, every command silently stops
# working; the watchdog liveness-checks every 1s and restarts it in place —
# a self-healing safety net for the motion chain
def _start_bits_thread_monitor(bits_obj):
    """Start the background thread monitor so a crashed Bits command thread restarts automatically.
    
    Args:
        bits_obj: Bits instance (must provide IsThreadAlive and RestartThreadIfNeeded)
    """
    global _bits_monitor_thread, _bits_monitor_stop
    
    # Check whether the Bits object supports the thread-monitoring interface
    if not hasattr(bits_obj, 'IsThreadAlive') or not hasattr(bits_obj, 'RestartThreadIfNeeded'):
        logger.debug("Bits object does not support thread monitoring interface")
        return
    
    # If a monitor thread is already running, stop it first and wait for it to exit.
    _stop_bits_thread_monitor()

    stop_event = threading.Event()

    def _monitor_loop():
        """Monitor loop: periodically check thread health and restart when needed."""
        while not stop_event.is_set():
            try:
                if not bits_obj.IsThreadAlive():
                    logger.warning("Bits background thread is dead, attempting restart...")
                    bits_obj.RestartThreadIfNeeded()
            except Exception as e:
                logger.exception(f"Bits thread monitor error: {e}")
            # Check every 1 second
            stop_event.wait(1.0)

    _bits_monitor_stop = stop_event
    
    _bits_monitor_thread = threading.Thread(
        target=_monitor_loop,
        daemon=True,
        name="Bits-ThreadMonitor"
    )
    _bits_monitor_thread.start()
    logger.info("Bits thread monitor started")


def _stop_bits_thread_monitor():
    """Stop the Bits thread monitor."""
    global _bits_monitor_stop, _bits_monitor_thread
    
    stop_event = _bits_monitor_stop
    monitor_thread = _bits_monitor_thread
    _bits_monitor_stop = None
    _bits_monitor_thread = None

    if stop_event is not None:
        stop_event.set()

    if monitor_thread is not None:
        try:
            if monitor_thread is not threading.current_thread():
                monitor_thread.join(timeout=2.0)
        except Exception:
            pass
    logger.info("Bits thread monitor stopped")


# Resource release (caller must already hold the lock): stop the watchdog
# first, then probe and call each resource's close method (Close/close/stop,
# tolerating different backends), and finally reset every global singleton to
# None and clear the flags — after a runtime restart the facade proxies
# automatically point at the new objects
def _shutdown_runtime_unlocked() -> None:
    """Release runtime-owned resources so a simulator worker can restart cleanly."""

    global Bits, lidar, sensor, chassis, compass, peripheral, key, Odometer, Morse, referee, vision
    global _field_pose_provider, _velocity_provider, _referee_status_provider
    global _referee_state_provider, _referee_serial_provider, _runtime_initialized

    _stop_bits_thread_monitor()
    for resource in (vision, _referee_serial_provider):
        for method_name in ("Close", "close", "stop"):
            method = getattr(resource, method_name, None)
            if callable(method):
                try:
                    method()
                except Exception:
                    pass
                break
    for method_name in ("Close", "close", "shutdown", "stop"):
        method = getattr(Bits, method_name, None)
        if callable(method):
            try:
                method()
            except Exception:
                pass
            break

    Bits = lidar = sensor = chassis = compass = peripheral = key = Odometer = Morse = referee = vision = None
    _field_pose_provider = _velocity_provider = _referee_status_provider = None
    _referee_state_provider = _referee_serial_provider = None
    _runtime_initialized = False


# Public shutdown entry: acquire the lock, then release, avoiding races with initialization (RLock reentrancy-safe)
def shutdown_runtime() -> None:
    """Release runtime-owned resources without racing an initialization."""

    with _runtime_lock:
        _shutdown_runtime_unlocked()


# Simulator backend factory: only assembles the dict, never mutates globals
# (the caller assigns them uniformly). Simulator branch, not covered in this
# document.
def _build_sim_backend(*, auto_start_lidar: bool) -> dict:
    """Assemble the Unity adapter without mutating runtime globals."""

    from utils.XeleratorSimBits import create_bits
    from vision_utils.XeleratorVision import XeleratorVision

    bits = create_bits(cfg)
    return {
        "Bits": bits,
        "vision": XeleratorVision(bits),
        "chassis": RecordingCar(bits.SetWheelSpeed, bits.GetYaw),
        "compass": bits.GetYaw,
        "peripheral": Peripherals(bits.VirtualPorts),
        "key": Key(bits.GetKey),
        "Odometer": None,
        "Morse": None,
        "referee": None,
        "field_pose_provider": bits.GetPose,
        "velocity_provider": bits.GetVelocity,
        "referee_status_provider": bits.GetControlEnabled,
    }


# Local debug bypass: with ROBOCUPX_DEBUG=1, skip the referee unlock gate (bench debugging only!)
def _debug_motion_enabled() -> bool:
    """Allow an explicit local debug run to bypass the referee motion gate."""

    return os.environ.get("ROBOCUPX_DEBUG", "").strip().lower() in {"1", "true", "yes", "on"}


# ---- Motion permission gate (injected into Car.CanMove) ----
# Order: explicit ROBOCUPX_DEBUG bypass → referee unlock pin. A
# GetRefereeUnlockPin() exception or falsy return both count as "not
# unlocked" (fail-close default False) → Car zeroes all motor outputs when denied
def _motion_permission(bits) -> bool:
    """Use the hardware referee gate except during an explicitly enabled debug run."""

    return _debug_motion_enabled() or bool(bits.GetRefereeUnlockPin())


# ---- Real hardware backend factory (IceLoong motion controller, serial /dev/iceloong) ----
# Assembly: IceLoongBits opens the serial port → chassis=RecordingCar (wheel
#   speed output / heading read / permission = referee pin) → peripheral =
#   peripherals (virtual IO ports, same permission gate) → field pose /
#   velocity / referee state all come from firmware-fused reporting (Python
#   does no localization).
# key=None: no button wired on real hardware; vision=None: no vision on real
# hardware (simulator branch only)
def _build_iceloong_backend(*, auto_start_lidar: bool) -> dict:
    """Assemble IceLoong hardware through the active Bits contract only."""

    from utils.IceLoongBits import IceLoongBits

    bits = IceLoongBits(port=getattr(cfg.Ports, "IceLoongPort", "/dev/iceloong"))
    return {
        "Bits": bits,
        "vision": None,
        "chassis": RecordingCar(
            bits.SetWheelSpeed,
            bits.GetYaw,
            permission=lambda: _motion_permission(bits),
        ),
        "compass": bits.GetYaw,
        "peripheral": Peripherals(bits.VirtualPorts, lambda: _motion_permission(bits)),
        "key": None,
        "Odometer": None,
        "Morse": bits.MorsePlay,
        "referee": bits.GetRefereeUnlockPin,
        "field_pose_provider": bits.GetPose,
        "velocity_provider": getattr(bits, "GetVelocity", None),
        "referee_status_provider": bits.GetRefereeUnlockPin,
    }


# Backend registry: RoboInfo.Bit / the env var ROBOCUPX_BITS (priority) selects the factory
_BACKEND_FACTORIES = {
    "SIM": _build_sim_backend,
    "IL": _build_iceloong_backend,
}


# Backend selection: env var ROBOCUPX_BITS overrides the configured RoboInfo.Bit, handy for temporary debug switching
def _selected_backend_name() -> str:
    """Return the requested active backend after honoring the env override."""

    override = os.environ.get("ROBOCUPX_BITS", "").strip().upper()
    if override:
        return override
    return str(getattr(cfg.RoboInfo, "Bit", "")).strip().upper()


# Initialization entry: lock + flag guarantee idempotency (repeat calls are
# harmless); auto_start_lidar is retained only for old callers, new code
# should not depend on it
def _init_runtime(*, auto_start_lidar: bool = True):
    """Initialize once. auto_start_lidar is retained for older callers only."""

    with _runtime_lock:
        return _init_runtime_unlocked(auto_start_lidar=auto_start_lidar)


def _init_runtime_unlocked(*, auto_start_lidar: bool = True):
    """Initialize the selected SIM or IceLoong runtime and semantic sensor."""

    global Bits, lidar, sensor, chassis, compass, peripheral, key, Odometer, Morse, referee, vision
    global _field_pose_provider, _velocity_provider, _referee_status_provider, _runtime_initialized

    if _runtime_initialized:
        return  # Idempotent: already initialized, return directly

    backend_name = _selected_backend_name()
    factory = _BACKEND_FACTORIES.get(backend_name)
    if factory is None:
        supported = ", ".join(_BACKEND_FACTORIES)
        raise RuntimeError(f"Unknown Bits model: {backend_name!r}. Supported: {supported}")

    try:
        assembly = factory(auto_start_lidar=auto_start_lidar)
        Bits = assembly["Bits"]
        chassis = assembly["chassis"]
        compass = assembly["compass"]
        peripheral = assembly["peripheral"]
        key = assembly["key"]
        Odometer = assembly["Odometer"]
        Morse = assembly["Morse"]
        referee = assembly["referee"]
        vision = assembly["vision"]
        bits_pose_provider = assembly["field_pose_provider"]
        _velocity_provider = assembly["velocity_provider"]
        _referee_status_provider = assembly["referee_status_provider"]
        # Semantic sensor: pose comes from the backend provider; the field
        # bounds 260×200cm (long×short edge) are used for coordinate validity
        # checks. The lidar global is just a compatibility alias of sensor
        # (not a second localization owner); legacy references to
        # lidar.GetPose keep working.
        sensor = Sensor(
            pose_provider=bits_pose_provider,
            bounds_long_cm=float(getattr(cfg.Bounds, "Long", 260.0)),
            bounds_short_cm=float(getattr(cfg.Bounds, "Short", 200.0)),
        )
        _field_pose_provider = sensor.GetPose
        # ``lidar`` stays as a compatibility global, but is now the semantic
        # Sensor facade instead of a second localization owner.
        lidar = sensor
        # Field pose queries go through the Sensor facade (bounds checks included), not raw Bits data
        _configure_referee_provider()
        if backend_name == "IL":
            _start_bits_thread_monitor(Bits)  # watchdog needed only on real hardware
        _runtime_initialized = True
        logger.info(f"LunaPre runtime loaded: backend={backend_name}")
    except Exception as e:
        # A failed assembly must roll back completely: clear the half-initialized globals to avoid a leftover half-usable state
        shutdown_runtime()
        logger.error(f"Failed to init runtime: {e}")
        raise RuntimeError(
            f"Runtime initialization failed for Bits={backend_name!r}. Supported: SIM, IL. Error: {e}"
        ) from e


# Trigger point for the facade's lazy proxies: the flag check is the fast path; only an uninitialized runtime enters the lock and assembles
def ensure_runtime(*, auto_start_lidar: bool = True) -> None:
    """Initialize the selected runtime before a command path uses its objects."""

    if not _runtime_initialized:
        _init_runtime(auto_start_lidar=auto_start_lidar)


# Master switch for Beta debug mode: affects FieldMoveVector's heading control path (PID vs pure proportional)
Beta_Func = False

# Thread start flags (avoid NameError)
# Legacy placeholder flags: the main branch has no matching threads; kept only so old code does not hit NameError
SendstatusThreadFuncStarted = False
PeerstatusThreadFuncStarted = False
