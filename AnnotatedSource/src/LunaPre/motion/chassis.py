# ============================================================================
# === FILE ROLE === Chassis semantic layer (Car): converts strategy velocity
#   commands (m/s + deg/s) into four integer wheel RPMs (mixing formula,
#   clamping, wheel-speed slew) and sends them through hardware callbacks;
#   also contains peripheral control (Peripherals: electromagnet kick/dribble)
#   and the onboard button (Key).
# === POSITION IN SYSTEM === Strategy → LunaPre facade (lazy proxies) →
#   runtime assembly (SIM/IL backend chosen by RoboInfo.Bit) → this file's
#   Car → MotionBackend (pure-computation limiting) → IceLoongBits serial →
#   IceLoong motion controller. Deployment: Raspberry Pi 5 + IceLoong,
#   strategy runs one 30ms frame; the field pose is fused and reported by the
#   motion-controller firmware, Python does no localization solving.
# === KEY CONSTANTS === Kp=1.0, KpW=2.0 (heading proportional gains);
#   Yaw_PID=simple_pid.PID(2.3,0.08,0.05); WheelRadiusM=0.029m (wheel radius),
#   RobotRadiusM=0.09m (robot radius); MaxWheelRPM=500 (wheel speed cap);
#   TractionWheelSlewRate=1800 RPM/s (wheel speed slew).
# ============================================================================
import math
import os
from ReasonData.config import Settings
from ReasonData import logger
import time, threading

from .motion_backend import MotionBackend


# Chassis class: the final entry point for all motion commands. Hardware
# capabilities are provided entirely via constructor-injected callbacks; this
# class performs no direct IO, easing SIM/IL backend swapping and unit tests.
class Car:
    def __init__(self, SetMotorFunc=None, GetYaw=None, permission=None, motor_encoder=None,
                 MotorEncoder=None, SetChassisTwistFunc=None,
                 GetChassisTelemetryFunc=None, ShutdownFunc=None,
                 StopFunc=None, DisableFunc=None, EmergencyStopFunc=None,
                 IsIMUHealthyFunc=None, GetIMUStateFunc=None):
        # Injected hardware callbacks: SetMotorFunc = four-wheel RPM output;
        # SetChassisTwistFunc = SI passthrough (m/s+rad/s, only backends with
        # wheel-speed closed loop provide it); GetYaw = heading read; the rest
        # are telemetry/stop/emergency-stop/IMU-health callbacks, optional by
        # backend capability.
        self.SetMotorFunc = SetMotorFunc
        self.SetChassisTwistFunc = SetChassisTwistFunc
        self.GetChassisTelemetryFunc = GetChassisTelemetryFunc
        self.ShutdownFunc = ShutdownFunc
        self.StopFunc = StopFunc
        self.DisableFunc = DisableFunc
        self.EmergencyStopFunc = EmergencyStopFunc
        self.IsIMUHealthyFunc = IsIMUHealthyFunc
        self.GetIMUStateFunc = GetIMUStateFunc
        self.GetYaw = GetYaw
        # Motion permission gate: real hardware injects _motion_permission
        # (referee unlock pin, or the ROBOCUPX_DEBUG env bypass); when not
        # injected it defaults to allow (SIM-only simplified scenario).
        # Permission denied → all motor outputs zeroed.
        if permission is None:
            self.Permission = lambda: True
        else:
            self.Permission = permission
        self.MotorEncoder = motor_encoder if motor_encoder is not None else MotorEncoder
        # Default heading-control gains: Kp translation proportional, KpW angular-rate proportional (deg/s granted per 1 deg of error)
        self.Kp = 1.0
        self.KpW = 2.0
        self.cfg = Settings
        self.speedCache = [0,0,0,0]
        self._motion_backend = MotionBackend(self.cfg)
        import simple_pid
        # Heading PID (used only in Beta debug mode): P=2.3/I=0.08/D=0.05,
        # output clamped to the physically reachable max angular rate (derived
        # from MaxWheelRPM) so the PID output stays within the wheel-speed budget
        max_wz = self._max_physical_wz_degps()
        self.Yaw_PID = simple_pid.PID(2.3, 0.08, 0.05, setpoint=0,output_limits=(-max_wz, max_wz),auto_mode=True)
        # Always use the unified project logger (ReasonData.logger)
        # to avoid AttributeError when FullLog=False.
        self.logger = logger

        # Latest command cache (m/s + deg/s), read by the recording layer / replay analysis
        self._last_vx = 0
        self._last_vy = 0
        self._last_wz = 0
        # Motor output hook list: lets the recording layer (RecordingCar)
        # side-channel-record the actually sent wheel speeds without touching
        # the control path
        self._motor_output_hooks = []
        # Flag so the permission-denied warning logs only once: avoids log spam at the 30ms frame rate
        self._permission_denied_logged = False

    # ---- Motor output hooks (observer pattern) ----
    # Notifies the recording layer at the moment values are "actually sent to
    # hardware"; hook exceptions are swallowed so recording failures can never
    # affect motion control.
    def add_motor_output_hook(self, hook):
        if hook not in self._motor_output_hooks:
            self._motor_output_hooks.append(hook)

    def remove_motor_output_hook(self, hook):
        if hook in self._motor_output_hooks:
            self._motor_output_hooks.remove(hook)

    def _notify_motor_output(self, speed):
        for hook in list(self._motor_output_hooks):
            try:
                hook(speed, self)
            except Exception as e:
                if self.cfg.Debug.FullLog:
                    self.logger.debug(f"[Car] motor output hook failed: {e}")

    # ---- Unit conversion chain: strategy m/s → wheel RPM ----
    # Pitfall: wheel radius / robot radius come from config; clamp to a 1e-6 floor to prevent division by zero.
    def _wheel_radius_m(self):
        return max(1e-6, self._motion_backend._chassis_float("WheelRadiusM", 0.029))

    def _robot_radius_m(self):
        return max(1e-6, self._motion_backend._chassis_float("RobotRadiusM", 0.09))

    # Linear speed → wheel RPM: v(m/s) = 2πr·RPM/60  →  RPM/(m/s) = 60/(2πr)
    def _rpm_per_mps(self):
        return 60.0 / (2.0 * math.pi * self._wheel_radius_m())

    # Spin rate → wheel RPM: wheels are driven by the robot's self-rotation; wheel-center linear speed contribution = wz(rad/s)·R_robot
    def _rpm_per_radps(self):
        return self._robot_radius_m() * self._rpm_per_mps()

    def _rpm_per_degps(self):
        return self._rpm_per_radps() * math.pi / 180.0

    # Maximum physically reachable spin rate: back-computed from
    # MaxWheelRPM with the entire budget spent on rotation; used as the
    # Yaw_PID output limit so the PID cannot command an unexecutable rate
    def _max_physical_wz_degps(self):
        max_rpm = abs(self._motion_backend._chassis_float("MaxWheelRPM", 500))
        return max_rpm / self._rpm_per_degps()

    # Motion permission query: even an exception from the check counts as
    # "not allowed" (fail-close) —
    # referee unlock pin not granted → all motor outputs zeroed
    def CanMove(self) -> bool:
        """Return whether the referee/backend currently permits motion output."""

        try:
            permitted = bool(self.Permission())
        except Exception as error:
            self.logger.warning(f"Motion permission check failed: {error}")
            permitted = False
        if permitted:
            self._permission_denied_logged = False
        return permitted

    # Clear all closed-loop state (PID integral, command filter, wheel slew
    # baseline, speed cache).
    # Pitfall: stale integrals/slew baselines surviving a permission recovery
    # would make the robot lurch the instant motion resumes
    def _reset_closed_loop_state(self) -> None:
        """Discard controller state after a command cannot reach the motors."""

        self.Yaw_PID.reset()
        self._motion_backend.reset_command_filter()
        self._motion_backend.reset_motor_output()
        self.speedCache = [0, 0, 0, 0]
        self._last_vx = 0.0
        self._last_vy = 0.0
        self._last_wz = 0.0

    # Permission-denied path: clear closed-loop state first, then send zero speed, so the hardware side truly stops too
    def _deny_motor_output(self) -> bool:
        """Force a zero command without retaining any stale controller state."""

        self._reset_closed_loop_state()
        self.SetMotorFunc(0, 0, 0, 0)
        if not self._permission_denied_logged:
            self.logger.warning("Permission Denied: Unable to set motor speeds.")
            self._permission_denied_logged = True
        return False

    # Send four-wheel RPM directly (speedCache order: front-left, rear-left, front-right, rear-right).
    # immediate=True skips the wheel-speed slew (emergency stop/zero speed must take effect instantly, not be dragged by the slew).
    def SetMotor(self,speedCache:list[int,int,int,int], immediate=False):
        if self.SetMotorFunc is None:
            raise RuntimeError("wheel-speed output is unavailable for this chassis backend")
        if self.CanMove():
            self.speedCache = speedCache
            # Reorder wheels per the port mapping: the caller passes
            # [front-left,rear-left,front-right,rear-right]; number holds the
            # hardware port ids (LeftFront=1,LeftBack=2,RightFront=4,
            # RightBack=3), -1 converts to an index. Pitfall: the right-rear
            # wheel is 3, not 4.
            number = [self.cfg.Ports.LeftFront,self.cfg.Ports.LeftBack,self.cfg.Ports.RightFront,self.cfg.Ports.RightBack]
            ordered = [0,0,0,0]
            for n in range(4):
                ordered[n] = float(speedCache[number[n]-1])
            # Three-step pipeline: clamp (MaxWheelRPM=500, optional peak-based
            # proportional scaling to preserve direction)
            # → wheel-speed slew (TractionWheelSlewRate=1800 RPM/s, prevents slip/overcurrent) → round to int and send
            speed = self._motion_backend.clamp_motor_vector(ordered)
            speed = self._motion_backend.apply_wheel_slew_limit(speed, immediate=immediate)
            speed = [int(round(v)) for v in speed]
            if self.cfg.Debug.FullLog:
                if self.MotorEncoder:
                    EncoderCache = self.MotorEncoder()
                    Encoder =[0,0,0,0]
                    for n in number:
                        Encoder[n-1] = int(EncoderCache[n-1])
                    self.logger.debug("SetMotorVals: (%s, %s, %s, %s) | With feedbackVals %s" %
                                    (speed[0], speed[1], speed[2], speed[3],Encoder)
                                    )
                else:
                    self.logger.debug("SetMotorVals: %s, %s, %s, %s" % (speed[0], speed[1], -speed[2], -speed[3]))

            # Notify recording/observer hooks before sending to hardware: hooks see the actually sent values
            self._notify_motor_output(speed)

            self.SetMotorFunc(speed[0], speed[1], speed[2], speed[3])
            return True
        else:
            # Permission denied (referee not unlocked etc.): zero closed-loop state and send zero speed — fail-close
            return self._deny_motor_output()

    def SetKp(self,Kp):
        self.Kp = Kp

    def Compass(self):
        return self.GetYaw()

    # IMU readiness gate for field-frame motion: reject outright when there is
    # no heading source; treated as always ready when no health-check callback
    # is injected (the real IL backend injects none — it trusts the
    # firmware-fused pose quality)
    def _field_imu_ready(self):
        if self.GetYaw is None:
            return False
        if self.IsIMUHealthyFunc is None:
            return True
        try:
            return bool(self.IsIMUHealthyFunc())
        except Exception as error:
            self.logger.warning(f"IMU health check failed: {error}")
            return False

    def IsFieldIMUReady(self):
        """Public health gate for non-chassis field-coordinate controllers."""
        return self._field_imu_ready()

    def _reject_field_motion(self):
        self.logger.warning("Field-frame motion rejected: IMU is stale, unhealthy, or axis-unverified.")
        self.stop()
        return False

    # Robot-frame mixed-control main entry (+X forward, +Y left, +Z counterclockwise; m/s + deg/s).
    def RobotMoveVector(self, SpeedX, SpeedY, SpeedZ):
        """Move in the robot frame.

        Positive X is forward, positive Y is left, and positive Z is
        counterclockwise. Linear values use m/s and angular values use deg/s.
        """
        # When the backend supports chassis SI passthrough (m/s + rad/s),
        # prefer RobotMoveTwist: skip the Python-side RPM conversion and leave
        # the speed closed loop to the firmware
        if self.SetChassisTwistFunc is not None:
            return self.RobotMoveTwist(
                float(SpeedX),
                float(SpeedY),
                math.radians(float(SpeedZ)),
            )
        # Cache the speed for recording
        SpeedX, SpeedY, SpeedZ = self._motion_backend.filter_chassis_command(SpeedX, SpeedY, SpeedZ)
        self._last_vx = SpeedX
        self._last_vy = SpeedY
        self._last_wz = SpeedZ

        rpm_per_mps = self._rpm_per_mps()
        rpm_per_degps = self._rpm_per_degps()
        # Mecanum/omni mixing formula: planar components
        # [(vx−vy),(vx+vy),(vx+vy),(vx−vy)]×rpm_per_mps
        # (order: front-left, rear-left, front-right, rear-right), i.e. the
        # sign pattern of an X-type wheel layout
        planar = [
            (SpeedX - SpeedY) * rpm_per_mps,
            (SpeedX + SpeedY) * rpm_per_mps,
            (SpeedX + SpeedY) * rpm_per_mps,
            (SpeedX - SpeedY) * rpm_per_mps,
        ]
        # Spin component: left wheels reversed, right wheels forward → body rotates counterclockwise (+Z)
        turn = [
            -SpeedZ * rpm_per_degps,
            -SpeedZ * rpm_per_degps,
            SpeedZ * rpm_per_degps,
            SpeedZ * rpm_per_degps,
        ]
        # Joint saturation allocation: when translation+spin exceed MaxWheelRPM, scale by mode to keep the attitude undistorted
        output = self._motion_backend.allocate_wheel_mix(planar, turn, SpeedZ)
        self.SetMotor(output)

    # SI passthrough entry (m/s + rad/s): only finite-value validation and the permission gate; no unit conversion
    def RobotMoveTwist(self, vx_mps, vy_mps, wz_rad_s):
        """Move in the robot frame using m/s and rad/s."""
        values = (float(vx_mps), float(vy_mps), float(wz_rad_s))
        # NaN/Inf would reach the firmware and cause undefined behavior; block them here
        if not all(math.isfinite(value) for value in values):
            raise ValueError("chassis twist must be finite")
        self._last_vx, self._last_vy, self._last_wz = values
        if not self.CanMove():
            self._reset_closed_loop_state()
            values = (0.0, 0.0, 0.0)
            self.logger.warning("Permission Denied: chassis twist forced to zero.")
        if self.SetChassisTwistFunc is not None:
            return self.SetChassisTwistFunc(*values)
        # Wheel-based backends consume the public degree-per-second API.
        return self.RobotMoveVector(values[0], values[1], math.degrees(values[2]))

    # Robot-frame angle move: 0 deg = heading direction. SpeedX=sin(rad)·Speed,
    # SpeedY=cos(rad)·Speed; no heading closed loop (the translation direction
    # holds even while turning).
    # Pitfall: X/Y are swapped versus the usual xy convention (sin pairs with
    # X); this is a historical contract — do not "fix" it casually.
    def RobotMoveAngle(self,Angle,Speed,Kp:float|None = 1):
        '''
        angle movement (Angle,Speed) without YawCorrect
        '''
        rad = math.radians(Angle)
        SpeedX = math.sin(rad) * Speed
        SpeedY = math.cos(rad) * Speed
        self.RobotMoveVector(SpeedY,SpeedX,0)

    # Field-frame angle move: converting the field direction to the robot
    # frame requires rotating by (MovingAngle−Yaw+FacingAngle);
    # FacingAngle also serves as the desired heading handed to FieldMoveVector
    # for closed-loop control
    def FieldMoveAngle(self,FacingAngle,MovingAngle,Speed,Kp:float|None = None):
        '''
        angle movement (FacingAngle,MovingAngle,speed) with YawCorrect
        '''
        if not self._field_imu_ready():
            return self._reject_field_motion()
        Yaw = self.GetYaw()
        rad = math.radians((MovingAngle-Yaw+FacingAngle))
        SpeedX = math.cos(rad) * Speed
        SpeedY = math.sin(rad) * Speed
        self.FieldMoveVector(SpeedX,SpeedY,FacingAngle,Kp)

    # Field-frame move + heading closed-loop core: SpeedX/SpeedY are
    # "field-frame" velocities (m/s),
    # FacingAngle is the desired heading (deg). The strategy layer calls this once per 30ms frame to close the loop
    def FieldMoveVector(self,SpeedX,SpeedY,FacingAngle,Kp:float|None = None,KpW:float|None = None):
        """Field-frame command with yaw correction.

        SpeedX and SpeedY use m/s. FacingAngle is in degrees. Field motion is
        rejected while IMU axis mapping is unverified.
        """
        if not self._field_imu_ready():
            return self._reject_field_motion()
        # Permission denied (referee not unlocked): clear closed-loop state and stop — fail-close
        if not self.CanMove():
            # Do not run the yaw PID while the command is being rejected;
            # otherwise its integral term would be applied on re-enable.
            self._reset_closed_loop_state()
            self.stop()
            return False
        # A heading read failure (serial timeout etc.) is likewise a rejection: no field-frame motion without a reliable Yaw
        try:
            Yaw = self.GetYaw()
        except (RuntimeError, ValueError):
            return self._reject_field_motion()
        # TODO change facing
        # FacingAngle = 360 - FacingAngle
        # Heading error uses the shortest angular difference (within ±180), so crossing the 0 deg/360 deg boundary never takes the long way
        Error = MotionBackend.angle_error_deg(Yaw, FacingAngle)
        Normaled_Yaw =  ( (Yaw + 180) % 360 - 180 )
        Normaled_Facing =  ( (FacingAngle + 180) % 360 - 180 )
        if not Kp:
            Kp = self.Kp
        explicit_kpw = KpW is not None
        if KpW is None:
            KpW = self.KpW
        # Two heading closed-loop paths: Beta debug mode uses the full
        # Yaw_PID (with integral/derivative);
        # release mode uses pure proportional SpeedZ=Error×KpW (no integral windup/overshoot risk)
        if Settings.Debug.Beta:
            if explicit_kpw:
                # A caller that translates while turning can request a bounded
                # proportional heading rate. The old Beta path ignored KpW and
                # always used the aggressive chassis PID.
                SpeedZ = Error * float(KpW)
            else:
                # Feed shortest angular error to PID; raw angle PID breaks near +/-180.
                self.Yaw_PID.setpoint = 0
                SpeedZ = self.Yaw_PID(-Error)
            if getattr(Settings.Debug, "FullLog", False):
                logger.debug(f"Yaw PID output: {SpeedZ}, Yaw: {Normaled_Yaw}, FacingAngle: {Normaled_Facing}, Error: {Error}")
        else:
            # Release path: pure proportional, angular rate = heading error×KpW
            SpeedZ = Error * KpW
        # Reset the PID when the error enters the deadband (ErrorRange, default 10 deg), preventing the integral from pushing the car past the target
        if abs(Error) < Settings.Motion.ErrorRange:
            self.Yaw_PID.reset()  # Reset PID when within acceptable error range
        # Rotate the velocity vector from the field frame to the robot frame:
        # 2D rotation by the current Yaw, [cosθ sinθ; −sinθ cosθ] (θ=Yaw),
        # turning "field-frame forward/left" into "heading forward/left"
        WheelX = SpeedX * math.cos(math.radians(Yaw)) + SpeedY * math.sin(math.radians(Yaw))
        WheelY = - SpeedX * math.sin(math.radians(Yaw)) + SpeedY * math.cos(math.radians(Yaw))
        # Only print high-frequency motion logs when FullLog is enabled
        if getattr(self.cfg.Debug, "FullLog", False):
            self.logger.info(f"used FieldMoveVector: {WheelX, WheelY, SpeedZ}")
        self.RobotMoveVector(WheelX, WheelY, SpeedZ)
        return True

    def RobotXMove(self,Angle,Speed):
        self.RobotMoveAngle(Angle, Speed)

    def RobotYMove(self,Angle,Speed,Kp=None):
        self.RobotMoveAngle(Angle, Speed, Kp)

    def FieldTurn(self,Angle):
        if not self._field_imu_ready():
            return self._reject_field_motion()
        return self.FieldMoveVector(0,0,Angle)

    def RobotTurn(self,Speed): # spin in place
        self.RobotMoveVector(0,0,Speed)

    # Blocking turn: calls FieldMoveVector once per 30ms (strategy frame
    # period) and returns only when the error < 5 deg.
    # Pitfall: the endless polling loop blocks the calling thread; suitable
    # only for simple calibration routines.
    def TurnTo(self,Angle,Kp=None):
        while True:
            Error = self.GetYaw() - Angle
            if not abs(Error) < 5:
                self.FieldMoveVector(0,0,Angle)
            else:
                self.stop()
                break
            time.sleep(0.03)
        return True

    # ---- Four-level stop chain: stop → disable → emergency_stop → shutdown ----
    # Each level clears the command filter first, then prefers the matching
    # backend-injected callback; when absent it degrades level by level to
    # zero speed / disable. Zero speed uses immediate=True, skipping the slew
    # to take effect instantly.
    def stop(self):
        self._motion_backend.reset_command_filter()
        if self.StopFunc is not None:
            return self.StopFunc()
        if self.SetChassisTwistFunc is not None:
            return self.SetChassisTwistFunc(0.0, 0.0, 0.0)
        return self.SetMotor([0,0,0,0], immediate=True)

    def disable(self):
        self._motion_backend.reset_command_filter()
        if self.DisableFunc is not None:
            return self.DisableFunc()
        return self.stop()

    def emergency_stop(self):
        self._motion_backend.reset_command_filter()
        if self.EmergencyStopFunc is not None:
            return self.EmergencyStopFunc()
        return self.disable()

    def shutdown(self):
        self._motion_backend.reset_command_filter()
        if self.ShutdownFunc is not None:
            return self.ShutdownFunc()
        return self.disable()

    # Chassis telemetry (wheel speeds/voltage etc., format defined by the backend); returns None when not injected
    def GetChassisTelemetry(self):
        if self.GetChassisTelemetryFunc is None:
            return None
        return self.GetChassisTelemetryFunc()



# Peripheral control: electromagnet kick + dribbler. SetIO(port, duty) is provided by the Bits virtual IO ports.
class Peripherals:
    def __init__(self,IOFunc,permission=None):
        if permission is None:
            self.Permission = lambda: True
        else:
            self.Permission = permission
        self.SetIO = IOFunc
        from ReasonData import Settings
        self.cfg = Settings
        from ReasonData import logger
        self.logger = logger
        # Energize the electromagnet on construction (ElecMagnet=3 port set to 1): keeps the ball from falling out of the kicker
        self.SetIO(self.cfg.Ports.ElecMagnet,1)
        # Dribble state cache: avoids rewriting the IO every frame at the 30ms frame rate, saving serial bandwidth
        self.DribbleStatus = False

    # Kick = release the electromagnet (SetIO(3,0)); the kicker fires the
    # instant power drops.
    # Real hardware needs the 0.3s pulse width held (blocking cooldown); SIM
    # is an edge-triggered event and the sleep only caps its peak
    # (simulator branch, not covered in this document).
    def ShootBall(self):
        if self.Permission():
            self.SetIO(self.cfg.Ports.ElecMagnet,0)
            self.logger.info("ShootBall Activated")
            # TODO implement the skill cooldown more elegantly
            # Physical kickers need the electromagnet pulse width. The SIM port
            # is an edge-triggered UDP event, so sleeping only hides its peak.
            if os.environ.get("ROBOCUPX_BITS", "").strip().upper() != "SIM":
                time.sleep(0.3)
        else:
            self.logger.warning("Permission Denied: Unable to set dribble status.")

    # Dribbler: Dribble=4 port, duty 0.5 on / 0.0 off; custom duty values are
    # also accepted.
    # Permission denial force-stops the dribbler (fail-close) so the ball
    # cannot be carried without permission.
    def Dribble(self,Status):
        if self.Permission():
            if not self.DribbleStatus == Status:
                if Status == True:
                    self.SetIO(self.cfg.Ports.Dribble,0.5)
                elif Status == False:
                    self.SetIO(self.cfg.Ports.Dribble,0.0)
                else:
                    self.SetIO(self.cfg.Ports.Dribble,Status)
                self.DribbleStatus = Status
                self.logger.info("Dribble set to %s" % str(Status))
            # self.logger.info("Dribble set to %s" % ("ON" if Status else "OFF"))
        else:
            self.SetIO(self.cfg.Ports.Dribble,0.0)
            self.logger.warning("Permission Denied: Unable to set dribble status.")

# Onboard button: a daemon thread polls the level every 10ms and counts
# pressed frames.
# Note: the real IL backend leaves key=None (unwired); used only by SIM /
# specific hardware.
class Key:
    def __init__(self,GetKeyFunc):
        self.KeyCount = 0
        self.LastPressed = False

        self.GetKey = GetKeyFunc

        # Daemon polling thread: ends automatically when the main process exits, never blocks shutdown
        self.KeyEventThread = threading.Thread(target=self.KeyEvent)
        self.KeyEventThread.daemon = True
        self.KeyEventThread.start()

    # Polling loop: LastPressed distinguishes "held" from "newly pressed";
    # while held, KeyCount increments every 10ms, i.e. hold duration ≈ KeyCount×10ms
    def KeyEvent(self):
        while True:
            if self.LastPressed == True:
                if self.GetKey():
                    self.KeyCount = self.KeyCount + 1
                else:
                    self.LastPressed = False
            else:
                if self.GetKey():
                    self.LastPressed = True
                    self.KeyCount = self.KeyCount + 1
            time.sleep(0.01)

    # Long-press test: KeyCount>=500 ≈ held for 5s (500×10ms)
    def LongPress(self):
        if self.KeyCount >= 500:
            return True
        else:
            return False

    # Instant level read (not event-based): taps shorter than 10ms may be missed by polling
    def Press(self):
        return self.GetKey()
