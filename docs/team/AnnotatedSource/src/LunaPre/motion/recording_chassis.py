# ============================================================================
# === FILE ROLE === Recording wrapper for Car: inherits all of Car's motion
#   capabilities and only side-channel-records the actually sent wheel speeds
#   via "motor output hooks"; reimplements no motion logic.
# === POSITION IN SYSTEM === Used by the runtime to replace the bare Car when
#   assembling chassis (both SIM/IL);
#   recorded data feeds replay/debugging and has zero impact on the control
#   path (hook exceptions are swallowed by Car).
# === KEY CONSTANTS === Gated by the Debug.RecordMotion switch; RecordSessionId
#   groups sessions.
# ============================================================================
"""Optional recording wrapper for chassis.Car."""

from __future__ import annotations

from ReasonData import logger

from .chassis import Car
from .motion_recorder import get_motion_recorder


# Recording chassis: structurally identical to Car, with one extra output hook that writes the motion database
class RecordingCar(Car):
    """Car with motion recording attached as an external side-channel."""

    def __init__(self, *args, recorder=None, **kwargs):
        super().__init__(*args, **kwargs)
        self._recorder = recorder or get_motion_recorder()
        # Key mechanism: no motion method is overridden; only a "motor output
        # hook" is attached — Car calls back _record_motor_output right before
        # sending to hardware, so recorded values match sent values by construction
        self.add_motor_output_hook(self._record_motor_output)
        self._check_recording_config()

    # Auto-start recording per config; on failure degrade to "not recording" (debug log), never affecting motion
    def _check_recording_config(self):
        """Check whether the config enables recording"""
        try:
            if getattr(self.cfg.Debug, "RecordMotion", False):
                session_id = getattr(self.cfg.Debug, "RecordSessionId", None)
                if not self._recorder.is_recording:
                    self._recorder.start_recording(session_id)
                    self.logger.info("[RecordingCar] Motion recording enabled from config")
        except Exception as e:
            self.logger.debug(f"[RecordingCar] Recording config check failed: {e}")

    # Hook signature (speed, car): speed is the actually sent, already-rounded
    # RPM; vx/vy/wz are read from Car's command cache; robot_id distinguishes
    # multiple robots
    def _record_motor_output(self, speed, car):
        self._recorder.record_output(
            motor1=speed[0],
            motor2=speed[1],
            motor3=speed[2],
            motor4=speed[3],
            vx=getattr(car, "_last_vx", 0),
            vy=getattr(car, "_last_vy", 0),
            wz=getattr(car, "_last_wz", 0),
            robot_id=getattr(self.cfg.RoboInfo, "number", 1),
        )
