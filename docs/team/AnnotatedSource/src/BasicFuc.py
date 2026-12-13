"""BasicFuc

Collection of utility functions commonly used by legacy strategies.

Note: this file contains a lot of legacy code. Goals of this revision:
- fix obvious syntax/runtime errors (duplicate definitions, wrong calls)
- stop spreading `from LunaPre import *` outward: it still works inside this
  file, but external consumers should import explicitly
"""

# === FILE ROLE ===
# Collection of utilities used by legacy strategies (skill layer): LinearMap interval
# mapping, LockSeries ball-grab/lock controller (with the global singleton lockball),
# Circle orbit wheel-speed primitive, TurnTo_with_ball held-ball orbit turning,
# Slipsideshot sideline carry-and-shot. Translates strategy intent into chassis/
# peripheral commands.
# === POSITION IN SYSTEM ===
# Called by: offence/defence strategies and others (defence.py relies on
# lockball.LockBallSlip to grab the ball).
# It calls: the LunaPre facade (UnitedPosition/chassis/peripheral/Settings), three
#   simple_pid loops, strategy_tools (sentinel values and angle utilities).
# === KEY CONSTANTS ===
# CatchVal=[8.5,0]cm: ball-hold check point (robot frame); three PID loops forward
# Kp0.020 / lateral Kp0.016 / angle Kp1.30 (Settings.Motion.LockBallSlip);
# TurnOnlyAngleDeg=70° turn in place first; NearDockDecelMps2=0.6 braking curve
# prevents punching the ball out; NearCreepMaxMps=0.10 creep to close the last gap;
# LostHoldSeconds=0.18 keep old coordinates across 0xFFF flicker; BallJumpRejectCm=45
# jumps need 2-frame confirmation.

from __future__ import annotations

from LunaPre import Settings, UnitedPosition, chassis, compass, logger, peripheral
from LunaPre import runtime
from LunaPre.strategy_tools import BALL_HELD, BALL_NOT_FOUND, angle_error_deg, clamp
import math
import simple_pid
import time

# Historical helpers refer to ``cfg``; keep it as an explicit alias rather
# than relying on a wildcard import to leak the name into this module.
cfg = Settings  # legacy alias: old code reads parameters uniformly via cfg.xxx (e.g. cfg.Bounds.Long)

# Interval linear-mapping helper: rescale value from input_range to output_range proportionally (no clamping of out-of-range values).
def LinearMap(value, input_range, output_range):
    """Linearly map ``value`` from one numeric interval to another.
    
    Args:
        value: the value to map
        input_range: input range (min, max)
        output_range: output range (min, max)
    
    Returns:
        the mapped value
    """
    input_min, input_max = input_range
    output_min, output_max = output_range
    if input_min == input_max:
        # A zero-width input interval makes division meaningless; raise instead of
        # silently returning NaN and polluting downstream.
        raise ValueError("input_range 的两个端点不能相同")
    
    # compute the mapping
    input_span = input_max - input_min
    output_span = output_max - output_min
    
    scaled_value = (value - input_min) / input_span
    mapped_value = output_min + (scaled_value * output_span)
    
    return mapped_value


# Ball-grab/lock controller: closed-loop skill that drives the ball to the CatchVal
# hold point in the robot frame.
# Strategies such as defence/offence all call LockBallSlip() via the global lockball singleton.
class LockSeries:
    """Ball-grab/lock controller in the robot frame."""

    def __init__(self):
        # Three simple_pid loops (forward / lateral / angular) drive the robot-frame ball
        # coordinates to CatchVal=[8.5,0]cm.
        # All parameters come from Settings.Motion.LockBallSlip with getattr fallbacks —
        # runs directly even without a config file.
        catch_val = getattr(Settings.Motion, "CatchVal", [8.5, 0])
        self.catch_x = catch_val[0] if len(catch_val) > 0 else 8.5  # hold point: ball at robot-frame x=8.5cm
        self.catch_y = catch_val[1] if len(catch_val) > 1 else 0  # lateral centering y=0
        tuning = getattr(Settings.Motion, "LockBallSlip", None)
        self.forward_kp = float(getattr(tuning, "ForwardKp", 0.020))  # forward PID: ball_x→forward speed (output negated)
        self.forward_ki = max(0.0, float(getattr(tuning, "ForwardKi", 0.006)))
        self.forward_kd = max(0.0, float(getattr(tuning, "ForwardKd", 0.005)))
        self.lateral_kp = float(getattr(tuning, "LateralKp", 0.016))  # lateral PID: ball_y→side-slip speed
        self.lateral_ki = max(0.0, float(getattr(tuning, "LateralKi", 0.0005)))
        self.lateral_kd = max(0.0, float(getattr(tuning, "LateralKd", 0.005)))
        self.angular_kp = float(getattr(tuning, "AngularKp", 1.30))  # angular PID: ball bearing→angular speed (large Kp for fast alignment)
        self.angular_ki = max(0.0, float(getattr(tuning, "AngularKi", 0.06)))
        self.angular_kd = max(0.0, float(getattr(tuning, "AngularKd", 0.15)))
        self.forward_max = max(0.0, float(getattr(tuning, "ForwardMaxMps", 0.80)))
        self.lateral_max = max(0.0, float(getattr(tuning, "LateralMaxMps", 0.65)))
        self.angular_max = max(0.0, float(getattr(tuning, "AngularMaxDegS", 85.0)))
        self.turn_only_angle = max(10.0, float(getattr(tuning, "TurnOnlyAngleDeg", 70.0)))  # heading error >=70°: turn in place first, no translation
        self.turn_only_kp = float(getattr(tuning, "TurnOnlyKp", 0.75))
        self.turn_only_max = max(0.0, float(getattr(tuning, "TurnOnlyMaxDegS", 55.0)))  # in-place turn speed cap <=55°/s
        self.rear_forward_kp = float(getattr(tuning, "RearForwardKp", 0.012))
        self.rear_forward_max = max(0.0, float(getattr(tuning, "RearForwardMaxMps", 0.55)))
        self.rear_lateral_kp = float(getattr(tuning, "RearLateralKp", 0.016))
        self.rear_lateral_max = max(0.0, float(getattr(tuning, "RearLateralMaxMps", 0.65)))
        self.rear_angular_kp = float(getattr(tuning, "RearAngularKp", 1.80))  # rear-ball angular Kp 1.80 (more aggressive than the front-ball 1.30; rear balls need fast turning)
        self.rear_angular_max = max(0.0, float(getattr(tuning, "RearAngularMaxDegS", 85.0)))
        self.lost_hold_seconds = max(0.0, float(getattr(tuning, "LostHoldSeconds", 0.18)))  # keep old coordinates for 0.18s after vision flickers 0xFFF
        self.near_creep_max = max(0.0, float(getattr(tuning, "NearCreepMaxMps", 0.10)))  # creep speed cap for the final ~1cm gap
        # Docking: a fast approach carries too much momentum for the low-power
        # dribbler to hold, so the ball gets punched back out right before it
        # seats. The forward speed is capped on a continuous constant-deceleration
        # braking curve v = sqrt(2 a d) once the required stopping distance is
        # reached, so the far field still runs at its configured limit while the
        # last centimetres slow down smoothly instead of stepping at a fixed
        # range. A lower deceleration brakes earlier and docks more gently.
        self.near_dock_decel = max(0.0, float(getattr(tuning, "NearDockDecelMps2", 0.6)))  # braking deceleration 0.6 m/s²: smaller = brakes earlier, gentler capture
        self.ball_jump_reject_cm = max(0.0, float(getattr(tuning, "BallJumpRejectCm", 45.0)))  # reject single-frame jumps >45cm first
        self.ball_jump_confirm_frames = max(  # accept a new target only after 2 consecutive confirmed frames (guards against scene-reset glitches)
            1, int(getattr(tuning, "BallJumpConfirmFrames", 2))
        )
        self._lockball_last_seen = None
        self._lockball_last_seen_ts = 0.0
        self._lockball_jump_candidate = None
        self._lockball_jump_candidate_frames = 0
        self._pose_revision = None
        self.pan_x = simple_pid.PID(  # forward loop: setpoint=catch_x, output limited to (-max,0);
            # negated it becomes the forward speed — the farther the ball, the more negative
            # the output and the faster the approach; once the ball is inside the hold point, output tops out at 0.
            self.forward_kp,
            self.forward_ki,
            self.forward_kd,
            setpoint=self.catch_x,
            output_limits=(-self.forward_max, 0),
            auto_mode=True,
        )
        self.pan_y = simple_pid.PID(
            self.lateral_kp,
            self.lateral_ki,
            self.lateral_kd,
            setpoint=self.catch_y,
            output_limits=(-self.lateral_max, self.lateral_max),
            auto_mode=True,
        )
        self.pan_w = simple_pid.PID(  # angular loop: converge the ball bearing to 0° (ball dead ahead)
            self.angular_kp,
            self.angular_ki,
            self.angular_kd,
            setpoint=0,
            output_limits=(-self.angular_max, self.angular_max),
            auto_mode=True,
        )

    def _reset_lockball_pid(self):
        # Reset all three PID loops (clear integral/derivative history) to prevent jumps from stale errors.
        self.pan_x.reset()
        self.pan_y.reset()
        self.pan_w.reset()

    @staticmethod
    def _chassis_can_move() -> bool:
        # Query chassis movement permission (move only if the referee/system allows); default to allowed when the legacy chassis lacks this interface.
        can_move = getattr(chassis, "CanMove", None)
        if not callable(can_move):
            return True
        try:
            return bool(can_move())
        except Exception:
            return False

    def _reset_on_pose_change(self):
        # Self-localization jump detection: a pose revision change = full localization reset
        # (relocalization / changed reference frame).
        # PID state and the ball-coordinate cache are invalidated then, otherwise the robot charges off in the wrong direction.
        bits = getattr(runtime, "Bits", None)
        getter = getattr(bits, "GetPoseRevision", None)
        if not callable(getter):
            return
        revision = int(getter())
        if self._pose_revision is not None and revision != self._pose_revision:
            self._reset_lockball_pid()
            self._lockball_last_seen = None
            self._lockball_last_seen_ts = 0.0
            self._clear_ball_jump_candidate()
        self._pose_revision = revision

    def _clear_ball_jump_candidate(self):
        self._lockball_jump_candidate = None
        self._lockball_jump_candidate_frames = 0

    def _current_or_recent_ball(self):
        """Return the current ball coordinates; if the ball was lost only briefly,
        temporarily reuse the previous frame's coordinates.

        Vision occasionally flickers [0xfff, 0xfff]; stopping dead would make the
        ball-chasing motion jitter, so a very short cache window is kept here.
        The cache is cleared once the ball is truly held ([0xddd, 0xddd]).
        """
        ball = UnitedPosition.RobotBallPos()
        now = time.time()
        if ball == BALL_NOT_FOUND:
            self._clear_ball_jump_candidate()
            if (
                self._lockball_last_seen is not None
                and now - self._lockball_last_seen_ts <= self.lost_hold_seconds
            ):
                # Within the flicker window (0.18s): keep chasing on the old coordinates, no jitter.
                return self._lockball_last_seen, False
            return ball, False
        if ball == BALL_HELD:
            # Truly holding: clear the coordinate cache and the jump candidate together.
            self._lockball_last_seen = None
            self._lockball_last_seen_ts = 0.0
            self._clear_ball_jump_candidate()
            return ball, True

        # A scene reset or delayed simulator packet can briefly report a stale
        # ball position hundreds of centimetres away from the previous frame.
        # Reject a single impossible jump, but do not keep rejecting forever:
        # a genuine target change must be accepted after a few consecutive
        # observations and the PID state must be restarted for the new target.
        candidate = list(ball)
        if self._lockball_last_seen is not None:
            jump_cm = math.hypot(
                float(candidate[0]) - float(self._lockball_last_seen[0]),
                float(candidate[1]) - float(self._lockball_last_seen[1]),
            )
            if jump_cm > self.ball_jump_reject_cm:  # reject an "impossible" >45cm jump first
                # Count consecutive observations that remain far from the
                # previous accepted target.  The ball can move between those
                # observations, so comparing the candidate lists for exact
                # equality would reject a real moving target forever.
                self._lockball_jump_candidate = candidate
                self._lockball_jump_candidate_frames += 1

                if self._lockball_jump_candidate_frames < self.ball_jump_confirm_frames:
                    return self._lockball_last_seen, False

                self._lockball_last_seen = candidate
                self._lockball_last_seen_ts = now
                self._clear_ball_jump_candidate()
                self._reset_lockball_pid()
                return candidate, False

        self._clear_ball_jump_candidate()

        self._lockball_last_seen = candidate
        self._lockball_last_seen_ts = now
        return ball, False

    def LockBallSlip(self):
        """Chase until the ball reaches the hold position given by ``CatchVal``."""
        # Main grab control (called once per frame): drive the robot-frame ball coordinates to (8.5,0).
        # Returns True=ball held; False=still chasing. Internally dispatches by case:
        # turn in place (error>=70°) / dedicated rear-ball control (ball_x<=0) / normal three-PID chase.
        self._reset_on_pose_change()
        if not self._chassis_can_move():
            # PID output must not accumulate while referee permission blocks
            # wheel commands, or it will surge when permission returns.
            self._reset_lockball_pid()
            chassis.stop()
            return False

        ball, caught = self._current_or_recent_ball()
        if caught:
            peripheral.Dribble(0.3)  # ball held: keep it with normal suction
            chassis.stop()
            self._reset_lockball_pid()
            return True
        elif ball == BALL_NOT_FOUND:
            peripheral.Dribble(0.2)  # ball lost: weak suction standby, stop and wait for vision to recover
            chassis.stop()
            self._reset_lockball_pid()
            return False
        else:
            peripheral.Dribble(0.3)  # chasing: suction on the whole time so the ball is grabbed on arrival

        ball_x, ball_y = ball[0], ball[1]
        # Ball bearing in the robot frame (degrees): positive=ball to the left, negative=ball to the right.
        if ball_x == 0 and ball_y == 0:
            ball_angle = 0
        else:
            ball_angle = int(math.degrees(math.atan2(ball_y, ball_x)))

        # Large heading errors and translation create an orbit: the ball moves
        # across the camera while the robot keeps turning, then the controller
        # reverses direction on the next frame. For a ball in front of the
        # robot, align in place first. The rear-ball controller below has its
        # own sign and speed limits, so it must keep priority for ball_x <= 0.
        if ball_x > 0 and abs(ball_angle) >= self.turn_only_angle:
            # Ball ahead but heading error >=70°: turn in place first (<=55°/s).
            # Pitfall: turning while translating stacks with the lateral motion into an
            # "orbit" — the ball sweeps across the view and the direction flips next frame.
            self._reset_lockball_pid()
            speed_w = max(
                -self.turn_only_max,
                min(self.turn_only_max, float(ball_angle) * self.turn_only_kp),
            )
            peripheral.Dribble(0.3)
            chassis.RobotMoveVector(0.0, 0.0, speed_w)
            return False

        # A rear ball cannot be reached by forward PID. Turn toward it quickly
        # while using a small lateral correction, then hand control back to the
        # normal capture loop once the ball is in front of the robot.
        if ball_x <= 0:
            # Ball behind: forward PID is useless here, so use dedicated control — fast
            # turning + small lateral correction, handing back to the normal chase branch
            # once the ball is in front again (angular Kp 1.80 is more aggressive than the front-ball one).
            self._reset_lockball_pid()
            speed_x = max(-self.rear_forward_max, min(0.0, float(ball_x) * self.rear_forward_kp))
            speed_y = max(-self.rear_lateral_max, min(self.rear_lateral_max, float(ball_y) * self.rear_lateral_kp))
            speed_w = max(-self.rear_angular_max, min(self.rear_angular_max, float(ball_angle) * self.rear_angular_kp))
            peripheral.Dribble(0.3)
            chassis.RobotMoveVector(speed_x, speed_y, speed_w)
            return False

        # Negating the three PID outputs gives the control commands (the PIDs target catch_x; the farther the ball, the more negative the output).
        speed_x = -self.pan_x(ball_x)
        speed_y = -self.pan_y(ball_y)
        speed_w = -self.pan_w(ball_angle)

        # If the ball is already closer than CatchVal but still free, keep a
        # small forward creep so a ~1cm shortfall still gets eaten into the
        # dribbler instead of freezing with speed_x=0.
        if ball_x < self.catch_x and abs(ball_y - self.catch_y) < 2.5:
            # Ball past the hold point but not yet grabbed (~1cm short): creep at <=0.10m/s
            # to close the gap, preventing a stop right in front of the ball with
            # "one centimetre forever out of reach" once the PID output zeroes out.
            creep = min(self.near_creep_max, max(0.04, (self.catch_x - float(ball_x)) * 0.05))
            speed_x = max(float(speed_x), creep)

        # Gentle final dock: cap the forward speed on a continuous v = sqrt(2 a d)
        # braking curve so the robot does not punch a low-power-held ball back out
        # on contact while still approaching at full speed from far away. The
        # cruise limit comes from the live pan_x output limit so tuning one knob
        # (ForwardMaxMps) automatically moves where braking starts.
        if self.near_dock_decel > 0.0:
            # Final-dock braking: the continuous v=sqrt(2ad) speed cap prevents ramming
            # the ball at full speed and punching out the weakly-held ball. The cruise
            # limit is taken directly from the pan_x output limit — tuning the single knob
            # ForwardMaxMps automatically moves the braking start point.
            cruise = abs(float(self.pan_x.output_limits[0]))
            remaining_m = max(0.0, float(ball_x) - self.catch_x) / 100.0
            brake_start_m = (cruise * cruise) / (2.0 * self.near_dock_decel)
            if cruise > 0.0 and remaining_m < brake_start_m:
                speed_x = min(
                    float(speed_x),
                    math.sqrt(2.0 * self.near_dock_decel * remaining_m),
                )

        peripheral.Dribble(0.3)
        chassis.RobotMoveVector(speed_x, speed_y, speed_w)
        return False

    def slip(self):
        return self.LockBallSlip()


# Global singleton: one process per robot; the whole team shares this single lock
# controller, and PID/cache state survives strategy switches.
# Every module must use `from BasicFuc import lockball`; creating own LockSeries instances is forbidden.
lockball = LockSeries()

def Circle(r, k = 1,d = 1):
    # Orbit wheel-speed primitive (serves only TurnTo_with_ball): differential orbit with
    # a fixed wheel-speed ratio.
    # r=orbit radius factor, k=speed multiplier, d=orbit direction (±1). The wheel ratio
    # 0.1:-0.9:3/r is a real-robot measured constant — the body orbits the held ball while
    # rotating to align, without flinging the ball off.
    chassis.RobotMoveTwist(0.1*r*d*k,-0.9*r*d*k,3/r*d*k)

# TurnTo_with_ball tuning. The orbit radius matches the historical wheel mix;
# the align tolerance is the heading band inside which the skill reports done.
TURN_ORBIT_RADIUS = 0.6  # orbit radius factor (from the historical measured wheel mix)
TURN_ALIGN_TOLERANCE_DEG = 15.0  # alignment done when heading error <15°


# Held-ball orbit turning: "escort" the held ball around while turning to the target heading.
# Args: Aim_Angle target heading (degrees), SpeedK orbit speed multiplier (None=1.0).
# Returns True=aligned and stopped, False=not done (call every frame).
def TurnTo_with_ball(Aim_Angle, SpeedK: float | None = 1):
    """Orbit with the held ball to turn toward the target angle.

    This is not a plain in-place turn. It deliberately uses four-wheel differential
    drive to rotate the robot around the already-controlled ball, which is more
    stable on the real robot than direct FieldTurn/RobotTurn; it may behave poorly
    when the simulator physics are inaccurate.

    Semantics: without the ball it only chases and returns False; once holding the
    ball it orbits until the heading enters ``TURN_ALIGN_TOLERANCE_DEG`` and only
    then returns True (actively stopping at that point). ``SpeedK`` scales the
    orbit speed (None equals 1.0); the gain is clamped to [-1, 1].

    TODO: later, refactor the wheel-speed constants, angle error, and speed
    multiplier into readable parameters, and document real-robot vs simulator
    differences separately. Do not change this to a plain rotation without
    real-robot validation.
    """
    yaw = chassis.GetYaw()
    Aim_Angle = Aim_Angle % 360

    # Not holding the ball yet: keep chasing this tick and report "not done".
    # The old code called LockBallSlip() twice and returned the second result,
    # which could report success without ever aligning.
    if not lockball.LockBallSlip():
        # Not holding yet: this tick only chase and return False (fixes the legacy double
        # LockBallSlip() call that could report success without ever aligning).
        return False
    peripheral.Dribble(0.2)  # lower suction while orbiting so the held ball is not stirred loose

    # Shortest signed heading error to the aim, normalized to [-180, 180).
    error = angle_error_deg(Aim_Angle, yaw)
    if abs(error) < TURN_ALIGN_TOLERANCE_DEG:
        # Aligned: stop rather than let the previous orbit command keep turning.
        # Aligned: stop actively, otherwise the previous orbit command would keep rotating past the target.
        chassis.stop()
        return True

    # Intentional raw wheel mix: orbit around the held ball while turning.
    # LinearMap(error) gives the signed gain in [-1, 1]; the fixed d=-1 keeps
    # the historical sign convention (positive error turns counter-clockwise).
    speed_k = 1.0 if SpeedK is None else float(SpeedK)
    gain = LinearMap(error, [-180, 180], [-1, 1]) * speed_k
    gain = max(-1.0, min(1.0, gain))
    # Orbit-to-align: real-robot-specific implementation; never convert to an in-place
    # spin — spinning flings the held ball away with a tangential force (see the TODO
    # in the function docstring).
    Circle(TURN_ORBIT_RADIUS, gain, -1)
    return False


def Slipsideshot(attack_dir=1): # sideline carry
    """One tick of sideline carry and shot."""
    # Sideline carry-and-shot tactic (called once per frame): dribble along the sideline
    # toward the opponent end line, then shoot, avoiding the central defence.
    # Flow: chase ball → carry along the edge → align at the end line → ShootBall. Returns True=shot taken.
    robot_ball = UnitedPosition.RobotBallPos()
    close_ball = False
    try:
        close_ball = 0.0 <= float(robot_ball[0]) <= 24.0 and abs(float(robot_ball[1])) <= 16.0
    except Exception:
        close_ball = False
    if not close_ball and robot_ball != BALL_HELD:
        # Ball outside the controllable window (24×16cm straight ahead) and not held: chase first, no advance this frame.
        return lockball.LockBallSlip()
    try:
        local_x, local_y, _ = UnitedPosition.FieldRobotPose()
    except Exception:
        return False
    peripheral.Dribble(1.0)  # full suction during the carry phase
    attack_dir = 1 if attack_dir >= 0 else -1
    side = 1.0 if local_y >= 0.0 else -1.0  # which half of the field this robot is on (top/bottom sideline)
    half_long = float(getattr(cfg.Bounds, "Long", 260)) * 0.5
    half_short = float(getattr(cfg.Bounds, "Short", 200)) * 0.5
    edge_y = side * min(68.0, half_short - 24.0)  # hug the sideline: 24cm margin from the edge, at most 68cm out
    corner_progress = half_long - 30.0  # "end line reached" threshold: 30cm before the end line
    progress = attack_dir * local_x
    edge_error = edge_y - local_y
    forward_yaw = 0.0 if attack_dir > 0 else 180.0
    hide_yaw = (forward_yaw + side * attack_dir * 20.0) % 360.0
    near_corner = progress >= corner_progress - 16.0
    edge_tolerance = 24.0 if near_corner else 9.0  # edge tolerance 9cm, relaxed to 24cm near the corner
    if abs(edge_error) > edge_tolerance and progress < corner_progress - 14.0:
        # Phase 1: well off the sideline → approach at an angle (hide_yaw tucks slightly toward the edge), starting at 0.16.
        carry_yaw = hide_yaw
        yaw_error = angle_error_deg(compass(), carry_yaw)
        speed_x = attack_dir * (0.16 if progress < corner_progress - 12.0 else 0.07)
        speed_y = max(-0.13, min(0.13, edge_error * 0.0027))
        if abs(yaw_error) > 25.0:
            # Large heading deviation: slow down overall to avoid drifting off course and losing the ball.
            speed_x *= 0.55
            speed_y *= 0.35
        chassis.FieldMoveVector(speed_x, speed_y, carry_yaw, KpW=max(0.18, min(0.55, abs(yaw_error) / 80.0)))
        return False
    if progress < corner_progress:
        # Phase 2: hugging the edge, not yet at the end line → push straight along the sideline (0.25 far / 0.16 near).
        carry_yaw = hide_yaw
        yaw_error = angle_error_deg(compass(), carry_yaw)
        speed_x = attack_dir * (0.25 if progress < corner_progress - 28.0 else 0.16)
        speed_y = max(-0.05, min(0.05, edge_error * 0.0016))
        if abs(yaw_error) > 25.0:
            speed_x *= 0.55
            speed_y *= 0.35
        chassis.FieldMoveVector(speed_x, speed_y, carry_yaw, KpW=max(0.18, min(0.50, abs(yaw_error) / 85.0)))
        return False
    # At the end line: aim at [opponent end line, 18cm on the far side] (small-angle shot); decelerate and fine-adjust before aligning.
    aim = UnitedPosition.Pos2Angle([local_x, local_y], [attack_dir * half_long, -side * 18.0]) % 360
    yaw_error = angle_error_deg(compass(), aim)
    if abs(yaw_error) <= 18.0 and abs(edge_error) <= 34.0:
        # Shoot only when heading error <=18° and edge distance <=34cm: a badly angled kick is effectively a clearance for the opponent.
        peripheral.ShootBall()
        peripheral.Dribble(False)
        logger.success("Slipsideshot shot.")
        return True
    speed_x = -attack_dir * 0.03 if progress > corner_progress + 8.0 else 0.0
    speed_y = max(-0.02, min(0.02, edge_error * 0.0005))
    chassis.FieldMoveVector(speed_x, speed_y, aim, KpW=max(0.22, min(0.60, abs(yaw_error) / 80.0)))
    return False
