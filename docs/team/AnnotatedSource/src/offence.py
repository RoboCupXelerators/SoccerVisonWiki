# =====================================================================
# === FILE ROLE ===
#   Main offence strategy: find ball -> contest ball -> carry advance ->
#   shoot when a window opens -> peel away after the shot, plus a defensive
#   branch that blocks the shot lane when an opponent holds the ball.
#   OffenceStep() is called once per control cycle; the decision is written
#   to last_decision for log review.
# === POSITION IN SYSTEM ===
#   Deployment: Raspberry Pi 5 + IceLoong motion controller, one process per
#   robot. systemd runs this file directly at boot (python src/offence.py);
#   main() loops while True at 30 ms per frame.
#   Upstream callers: none (leaf strategy process).
#   Downstream dependencies: the LunaPre facade (UnitedPosition pose
#   solving / chassis drivetrain / peripheral electromagnet and dribbler);
#   BasicFuc's lockball.LockBallSlip() (capture PID, team-wide singleton)
#   and Slipsideshot() (sideline drive-to-goal shot).
# === KEY CONSTANTS ===
#   ATTACK_DIR=1                  Hard-coded +X attack; side switch needs a code change
#   HELD_DEBOUNCE_S=0.18          Ball-held debounce duration
#   SHOT_COOLDOWN_S=1.2           Minimum interval between shots
#   QUICK_CAPTURE_*               Quick-capture window (body frame x∈[-1.5,12.5], |y|≤8)
#   OPPONENT_BALL_MEMORY_S=1.20   Field-frame ball memory after losing sight of the ball
#   OPPONENT_HELD_DISTANCE_CM=32  Enemy this close to the last ball point -> opponent holds
#   OPPONENT_BLOCK_STANDOFF_CM=42 Block standoff: 42 cm from the ball point
# =====================================================================
from BasicFuc import Slipsideshot, lockball
from LunaPre import Settings, UnitedPosition, chassis, peripheral
import math
import time

from LunaPre.strategy_tools import BALL_HELD, BALL_NOT_FOUND, angle_error_deg, clamp, safe_stop, valid_pose


OFFENCE_DT = 0.03  # 30 ms frame period: strategy loop cadence, base for all timers
ATTACK_DIR = 1  # Attack direction hard-coded to +X; side switch needs -1 (not configurable yet, a known pitfall)
SEARCH_SPEED_GAIN = 1.6
ROBOT_BALL_MAX_DISTANCE_CM = 240.0
ROBOT_BALL_MAX_ABS_X_CM = 260.0
ROBOT_BALL_MAX_ABS_Y_CM = 220.0
HELD_DEBOUNCE_S = 0.18  # Held debounce: BALL_HELD must persist this long to count as real possession
SHOT_COOLDOWN_S = 1.2  # Minimum shot interval, more conservative than ShootBall's 0.3 s hardware cooldown

# Quick-capture window (body frame): when the ball is already in front of
# the robot at [-1.5,12.5] cm with lateral ≤8 cm, push forward slowly and
# grab it directly, skipping LockBallSlip's orbiting routine to save time.
QUICK_CAPTURE_FORWARD_MIN_CM = -1.5
QUICK_CAPTURE_FORWARD_MAX_CM = 12.5
QUICK_CAPTURE_LATERAL_CM = 8.0

# When the camera loses the ball, keep the last field-frame observation long
# enough to decide whether an opponent has carried it away.  The chassis
# detector reports robot centres, so the possession radius includes the ball
# and the front of the opponent robot.
OPPONENT_BALL_MEMORY_S = 1.20  # How long the last ball point is kept after losing sight; beyond this it is gone for good
OPPONENT_HELD_DISTANCE_CM = 32.0  # Enemy centre within this of the last ball point -> judged as opponent-held
OPPONENT_BLOCK_STANDOFF_CM = 42.0  # Block standoff: 42 cm from the ball on the opponent->own-goal line
OPPONENT_BLOCK_SPEED_GAIN = 1.65
OPPONENT_BLOCK_MAX_Y_CM = 58.0

# --- Module-level state: one process per robot; these variables form the strategy's cross-frame "memory" ---
state = "boot"
last_decision = {}
_last_free_ball = None
_last_free_ball_ts = 0.0
_last_field_ball = None
_last_field_ball_ts = 0.0
_shot_release_until = 0.0
_held_since = None
_last_shot_ts = -999999.0


# ---------------------------------------------------------------------
# Search point: shift Home 20 cm forward along the attack direction so the
# robot naturally faces the opponent half while re-centring, raising the
# chance of spotting the ball. Pads Home with 0 to 3 dims for the pose format.
# ---------------------------------------------------------------------
def _search_home():
    home = list(Settings.CheckPoints.Home)
    while len(home) < 3:
        home.append(0)
    return [home[0] + 20, home[1], 0]


# ---------------------------------------------------------------------
# Purpose  Map an action name to a coarse phase (acquire/advance/defend/
#          shoot/...); used only for last_decision["phase"] and log search,
#          never for control flow.
# ---------------------------------------------------------------------
def _decision_phase(action) -> str:
    if action in {"search_ball", "quick_capture", "lockballslip_chase", "lockballslip_last_ball"}:
        return "acquire_ball"
    if action in {"own_half_carry", "advance_lane", "corner_recover", "sideline_drive"}:
        return "advance_lane"
    if action == "opponent_shot_block":
        return "defend"
    if action in {
        "direct_shot",
        "back_shot",
        "sideline_shot",
        "quick_shot",
        "shot_guard_hold",
    }:
        return "shoot"
    if action in {"post_goal_reset_hold", "shot_release"}:
        return "recover_lane"
    return "observe"


# ---------------------------------------------------------------------
# Purpose  Replace the global last_decision wholesale and auto-fill the
#          phase field; the only decision outlet in this module — outer
#          dashboards read just this one dict.
# ---------------------------------------------------------------------
def _set_decision(**fields):
    global last_decision
    fields.setdefault("phase", _decision_phase(fields.get("action")))
    last_decision = fields
    return fields


# ---------------------------------------------------------------------
# Post-shot "peel away" timer group: _start_shot_release opens a 0.18 s
# window at the moment of the shot; during it the main loop runs
# _shot_release_step each frame to slide out laterally, preventing the
# robot from staying glued to the ball and dragging it back.
# _clear_shot_release cancels early (e.g. when switching to quick capture).
# ---------------------------------------------------------------------
def _start_shot_release(duration_s: float = 0.18) -> None:
    global _shot_release_until
    _shot_release_until = time.monotonic() + duration_s


def _shot_release_active() -> bool:
    return time.monotonic() <= _shot_release_until


def _clear_shot_release() -> None:
    global _shot_release_until
    _shot_release_until = 0.0


# ---------------------------------------------------------------------
# Held-debounce group: _observe_ball_state records when BALL_HELD is first
# seen; _held_is_stable checks that possession has lasted HELD_DEBOUNCE_S.
#   Pitfall  Vision occasionally flags a robot that is touching the ball but
#            has not secured it as BALL_HELD; without debouncing the robot
#            would kick at empty air too early.
# ---------------------------------------------------------------------
def _observe_ball_state(ball) -> None:
    global _held_since
    if ball == BALL_HELD:
        if _held_since is None:
            _held_since = time.monotonic()
    else:
        _held_since = None


def _held_is_stable() -> bool:
    if HELD_DEBOUNCE_S <= 0.0:
        return True
    return _held_since is not None and time.monotonic() - float(_held_since) >= HELD_DEBOUNCE_S


# ---------------------------------------------------------------------
# Purpose  Pre-shot guard: possession not debounced -> "held_debounce";
#          cooldown not elapsed -> "shot_cooldown". None means cleared to
#          fire; the string helps logs pinpoint why the shot was blocked.
# ---------------------------------------------------------------------
def _shot_guard_reason():
    if not _held_is_stable():
        return "held_debounce"
    if time.monotonic() - float(_last_shot_ts) < SHOT_COOLDOWN_S:
        return "shot_cooldown"
    return None


# ---------------------------------------------------------------------
# Purpose  Target heading: the bearing from field centre to the opponent
#          goal at (ATTACK_DIR*110, 0).
#   Note   The anchor is field centre, not the robot, so the whole field
#          shares one reference line; ball-carry advance closes the loop on
#          this heading, and the live error comes from angle_error_deg.
# ---------------------------------------------------------------------
def _goal_angle() -> float:
    return UnitedPosition.Local2Angle([ATTACK_DIR * 110.0, 0.0]) % 360


# ---------------------------------------------------------------------
# Shot execution: the only path in this module that actually fires
# ShootBall() (direct shots and back-heel shots both funnel here).
#   Flow    Pass the guard first (if blocked, hold the ball in place, stop
#           and record why). If cleared: keep dribbling Dribble(0.85) ->
#           ShootBall() releases the electromagnet -> stop dribbler ->
#           stop chassis -> open the 0.18 s peel-away window and refresh
#           the cooldown timestamp.
#   Return  "shot_guard_hold" (blocked) or "quick_shot" (fired).
# ---------------------------------------------------------------------
def _fire_now() -> str:
    global _last_shot_ts

    guard_reason = _shot_guard_reason()
    if guard_reason:
        # Blocked: snapshot the current decision and record which gate stopped it, for later review.
        blocked = dict(last_decision)
        peripheral.Dribble(0.9)
        chassis.stop()
        _set_decision(
            action="shot_guard_hold",
            mode=guard_reason,
            blocked_action=blocked.get("action"),
            blocked_gate=blocked.get("shot_gate"),
        )
        return "shot_guard_hold"

    _clear_shot_release()
    peripheral.Dribble(0.85)
    peripheral.ShootBall()
    _last_shot_ts = time.monotonic()
    peripheral.Dribble(False)
    chassis.stop()
    _start_shot_release()
    return "quick_shot"


# ---------------------------------------------------------------------
# One peel-away frame after the shot: slide out laterally (toward the y
# side away from the ball) while keeping the heading toward the opponent
# goal, and cut the dribbler so the just-kicked ball is not sucked back.
# If pose solving fails, fall back to field centre; the peel-away still
# runs (direction is conservative, never toward our own goal).
# ---------------------------------------------------------------------
def _shot_release_step() -> str:
    try:
        pose = UnitedPosition.FieldRobotPose()
    except Exception:
        pose = [0.0, 0.0, 0.0]

    pose_x = float(pose[0])
    pose_y = float(pose[1])
    side = 1.0 if pose_y <= 0.0 else -1.0
    target_yaw = 0.0 if ATTACK_DIR > 0 else 180.0
    speed_x = -ATTACK_DIR * 0.16
    speed_y = side * 0.29

    peripheral.Dribble(False)
    chassis.FieldMoveVector(speed_x, speed_y, target_yaw, KpW=0.7)
    _set_decision(
        action="shot_release",
        mode="post_shot_peel",
        pose=[round(pose_x, 3), round(pose_y, 3), round(float(pose[2]), 3)],
        speed=[round(float(speed_x), 3), round(float(speed_y), 3), round(float(target_yaw), 3)],
    )
    return "shot_release"


# ---------------------------------------------------------------------
# Own-half carry: push slowly toward the goal; lateral speed recentres
# proportionally to -y (field-frame closed loop).
#   Design  0.56 m/s once progress>-35, otherwise 0.49 m/s: the carry phase
#           stays conservative overall; shot timing is left to the ladder
#           logic in _controlled_ball_step.
# ---------------------------------------------------------------------
def _carry_own_half(goal_angle, pose) -> str:
    x, y, _ = pose
    progress = ATTACK_DIR * float(x)
    speed_x = ATTACK_DIR * (0.56 if progress > -35.0 else 0.49)
    speed_y = clamp(-float(y) * 0.005, -0.22, 0.22)
    peripheral.Dribble(0.9)
    chassis.FieldMoveVector(speed_x, speed_y, goal_angle, KpW=0.8)
    _set_decision(
        action="own_half_carry",
        progress=round(float(progress), 3),
        y=round(float(y), 3),
        speed=[round(float(speed_x), 3), round(float(speed_y), 3), round(float(goal_angle), 3)],
    )
    return "own_half_carry"


# ---------------------------------------------------------------------
# Purpose  Validate a body-frame ball observation: not a sentinel value,
#          convertible to float, finite, and within 240 cm / |x|≤260 /
#          |y|≤220. Anything failing is treated as ball-lost so outlier
#          perception values never send the robot roaming the field.
# ---------------------------------------------------------------------
def _valid_free_ball(ball) -> bool:
    if ball in [BALL_NOT_FOUND, BALL_HELD]:
        return False
    if not ball or len(ball) < 2:
        return False
    try:
        bx = float(ball[0])
        by = float(ball[1])
    except Exception:
        return False
    if not math.isfinite(bx) or not math.isfinite(by):
        return False
    if abs(bx) > ROBOT_BALL_MAX_ABS_X_CM or abs(by) > ROBOT_BALL_MAX_ABS_Y_CM:
        return False
    return math.hypot(bx, by) <= ROBOT_BALL_MAX_DISTANCE_CM


# ---------------------------------------------------------------------
# Purpose  Validate a field-frame ball point: usable for interception/
#          blocking if within 20 cm outside the field boundary.
# ---------------------------------------------------------------------
def _valid_field_ball(ball) -> bool:
    """Return whether a field-frame ball point is usable for interception."""
    if ball in [BALL_NOT_FOUND, BALL_HELD] or not ball or len(ball) < 2:
        return False
    try:
        bx = float(ball[0])
        by = float(ball[1])
    except (TypeError, ValueError):
        return False
    if not math.isfinite(bx) or not math.isfinite(by):
        return False
    field_long = float(getattr(Settings.Bounds, "Long", 260.0))
    field_short = float(getattr(Settings.Bounds, "Short", 200.0))
    return abs(bx) <= field_long * 0.5 + 20.0 and abs(by) <= field_short * 0.5 + 20.0


# ---------------------------------------------------------------------
# Purpose  Cache the last field-frame ball point before it gets occluded
#          (paired with the 1.2 s memory window).
# ---------------------------------------------------------------------
def _remember_field_ball(field_ball) -> None:
    """Remember the last absolute ball position before it becomes occluded."""
    global _last_field_ball, _last_field_ball_ts
    if not _valid_field_ball(field_ball):
        return
    _last_field_ball = [float(field_ball[0]), float(field_ball[1])]
    _last_field_ball_ts = time.monotonic()


# ---------------------------------------------------------------------
# Purpose  Fetch the cached field-frame ball point; returns None once
#          OPPONENT_BALL_MEMORY_S has elapsed.
# ---------------------------------------------------------------------
def _recent_field_ball():
    if _last_field_ball is None:
        return None
    if time.monotonic() - _last_field_ball_ts > OPPONENT_BALL_MEMORY_S:
        return None
    return list(_last_field_ball)


# ---------------------------------------------------------------------
# Purpose  Ball point for tracking: if currently visible, refresh the
#          memory and return it; otherwise fall back to the remembered
#          value within 1.2 s. Keeps the opponent-held judgement fed even
#          at the instant the ball is first occluded.
# ---------------------------------------------------------------------
def _field_ball_for_tracking(ball):
    """Get a current field ball point, or the short-lived occlusion estimate."""
    if ball != BALL_NOT_FOUND and ball != BALL_HELD and _valid_free_ball(ball):
        try:
            field_ball = UnitedPosition.FieldBallPos()
        except Exception:
            field_ball = None
        if _valid_field_ball(field_ball):
            _remember_field_ball(field_ball)
            return [float(field_ball[0]), float(field_ball[1])]
    return _recent_field_ball()


# ---------------------------------------------------------------------
# Purpose  Read opponent chassis field coordinates and drop invalid
#          entries; returns an empty list if the interface throws.
#   Pitfall  Chassis detection reports the opponent's centre, not its nose,
#            so the 32 cm possession radius must absorb the front overhang;
#            the threshold is therefore kept loose.
# ---------------------------------------------------------------------
def _field_enemies() -> list[list[float]]:
    """Read valid opponent chassis positions in the field frame."""
    try:
        enemies = UnitedPosition.FieldChassisPos()
    except Exception:
        return []
    if not isinstance(enemies, list):
        return []

    result = []
    for enemy in enemies:
        if not enemy or len(enemy) < 2:
            continue
        try:
            x = float(enemy[0])
            y = float(enemy[1])
        except (TypeError, ValueError):
            continue
        if math.isfinite(x) and math.isfinite(y):
            result.append([x, y])
    return result


# ---------------------------------------------------------------------
# Possession observation: takes a body-frame ball observation and outputs
# state ∈ {opponent_held, contested_free, free, lost} plus
# field_ball/carrier/enemies.
#   Design  Declare opponent_held only when "we cannot see the ball AND the
#           nearest enemy sits within 32 cm of the last ball point"; while
#           a free ball is visible, keep contested_free and keep contesting
#           even if an enemy is close, so a defensive misjudgement never
#           makes us abandon a ball right in front of us.
# ---------------------------------------------------------------------
def _opponent_ball_observation(ball) -> dict:
    """Estimate the ball state when our attacker no longer has possession.

    A chassis close to the last known ball is treated as the carrier only after
    our own ball observation is lost.  A visible free ball remains a challenge
    target, not an opponent-held ball, so the attacker keeps trying to capture
    it instead of abandoning it for a defensive retreat.
    """
    field_ball = _field_ball_for_tracking(ball)
    enemies = _field_enemies()
    nearest = None
    nearest_distance = math.inf
    if field_ball:
        for enemy in enemies:
            distance = math.hypot(enemy[0] - field_ball[0], enemy[1] - field_ball[1])
            if distance < nearest_distance:
                nearest = enemy
                nearest_distance = distance

    # Opponent-held requires losing the ball first: a visible ball cannot be on an enemy.
    if ball == BALL_NOT_FOUND and field_ball and nearest is not None:
        if nearest_distance <= OPPONENT_HELD_DISTANCE_CM:
            return {
                "state": "opponent_held",
                "field_ball": field_ball,
                "carrier": nearest,
                "carrier_distance": nearest_distance,
                "enemies": enemies,
            }

    if field_ball and nearest is not None and nearest_distance <= OPPONENT_HELD_DISTANCE_CM:
        state_name = "contested_free"
    elif field_ball:
        state_name = "free"
    else:
        state_name = "lost"
    return {
        "state": state_name,
        "field_ball": field_ball,
        "carrier": nearest,
        "carrier_distance": nearest_distance if nearest is not None else None,
        "enemies": enemies,
    }


# ---------------------------------------------------------------------
# Block point: pick a point 42 cm from the ball along the line from the
# opponent carrier to our own goal.
#   Return  [target_x, target_y, target_yaw], yaw facing the opponent half.
#   Design  The ratio cap of 0.75 keeps the block point from landing behind
#           the goal when the ball hugs it; max_progress/max_y then clamp
#           the point back into legal ground — blocking never enters our
#           own goal box either.
# ---------------------------------------------------------------------
def _opponent_block_target(field_ball) -> list[float]:
    """Return a legal point between an opponent carrier and our own goal."""
    bx = float(field_ball[0])
    by = float(field_ball[1])
    field_long = float(getattr(Settings.Bounds, "Long", 260.0))
    field_short = float(getattr(Settings.Bounds, "Short", 200.0))
    own_goal_x = -ATTACK_DIR * field_long * 0.5

    dx = own_goal_x - bx
    dy = -by
    route_length = math.hypot(dx, dy)
    if route_length <= 1e-6:
        target_x = bx - ATTACK_DIR * OPPONENT_BLOCK_STANDOFF_CM
        target_y = by
    else:
        ratio = min(OPPONENT_BLOCK_STANDOFF_CM / route_length, 0.75)
        target_x = bx + dx * ratio
        target_y = by + dy * ratio

    # Do not enter the own goal box while blocking.  The point remains on the
    # goal side of the carrier, but is capped at a legal central guard line.
    # 62 and half-field-38 are hard-coded goal-box buffers: keep at least 38 cm from the end line.
    max_progress = min(62.0, field_long * 0.5 - 38.0)
    target_progress = min(ATTACK_DIR * target_x, max_progress)
    target_x = ATTACK_DIR * target_progress
    max_y = min(OPPONENT_BLOCK_MAX_Y_CM, field_short * 0.5 - 24.0)
    target_y = clamp(target_y, -max_y, max_y)
    target_yaw = 0.0 if ATTACK_DIR > 0 else 180.0
    return [target_x, target_y, target_yaw]


# ---------------------------------------------------------------------
# Purpose  Opponent-held branch: Pos2Pos toward the block point (non-
#          blocking; the target is re-sent every frame and rolls forward
#          with the remembered ball point). Falls back to search_ball if
#          the ball point goes stale.
# ---------------------------------------------------------------------
def _block_opponent_shot(observation) -> str:
    """Move to the estimated opponent shot lane and publish the trace state."""
    field_ball = observation.get("field_ball")
    if not _valid_field_ball(field_ball):
        return "search_ball"

    target = _opponent_block_target(field_ball)
    peripheral.Dribble(False)
    UnitedPosition.Pos2Pos(target, OPPONENT_BLOCK_SPEED_GAIN)
    carrier = observation.get("carrier")
    _set_decision(
        action="opponent_shot_block",
        mode="opponent_held",
        ball_state="opponent_held",
        ball_field=[round(float(field_ball[0]), 3), round(float(field_ball[1]), 3)],
        carrier=None if carrier is None else [round(float(carrier[0]), 3), round(float(carrier[1]), 3)],
        carrier_distance=(
            None
            if observation.get("carrier_distance") is None
            else round(float(observation["carrier_distance"]), 3)
        ),
        target=[round(float(value), 3) for value in target],
    )
    return "opponent_shot_block"


# ---------------------------------------------------------------------
# Purpose  Write this frame's possession observation back into
#          last_decision for host/log review; silently skipped when
#          last_decision is empty (no decision yet this frame).
# ---------------------------------------------------------------------
def _attach_ball_observation(observation) -> None:
    """Add the perception result to the current strategy trace."""
    if not last_decision:
        return
    last_decision["ball_state"] = observation.get("state")
    field_ball = observation.get("field_ball")
    last_decision["ball_field"] = (
        None
        if not _valid_field_ball(field_ball)
        else [round(float(field_ball[0]), 3), round(float(field_ball[1]), 3)]
    )
    carrier = observation.get("carrier")
    last_decision["opponent_carrier"] = (
        None
        if carrier is None
        else [round(float(carrier[0]), 3), round(float(carrier[1]), 3)]
    )


# ---------------------------------------------------------------------
# Free-ball short-term memory group: at the instant the ball is lost, the
# body-frame ball point is remembered so the robot can chase it by memory
# for 0.35 s, covering brief vision dropouts. The window is much shorter
# than the field-frame memory (1.2 s) — body-frame coordinates skew as the
# robot moves, and chasing them too long only drifts off course.
# ---------------------------------------------------------------------
def _remember_free_ball(ball) -> None:
    global _last_free_ball, _last_free_ball_ts
    if not _valid_free_ball(ball):
        return
    _last_free_ball = [float(ball[0]), float(ball[1])]
    _last_free_ball_ts = time.monotonic()


def _recent_free_ball():
    if _last_free_ball is None:
        return None
    if time.monotonic() - _last_free_ball_ts > 0.35:
        return None
    return _last_free_ball


# ---------------------------------------------------------------------
# Direct ball chase (two-stage, body frame):
#   1) If the ball is inside the quick-capture window and the pose is
#      trusted -> push forward and grab; if the carry-advance conditions
#      happen to hold as well, hand straight over to _controlled_ball_step
#      (capture and carry linked in one step).
#   2) Otherwise lockball.LockBallSlip() orbits and captures (team-wide
#      singleton PID).
#   Param  stale=True means the ball point comes from the 0.35 s memory;
#          the action name gets a last_ball suffix.
# ---------------------------------------------------------------------
def _direct_chase_ball(ball, *, stale=False) -> str:
    bx = float(ball[0])
    by = float(ball[1])
    dist = math.hypot(bx, by)
    angle = math.degrees(math.atan2(by, bx)) if dist > 1e-6 else 0.0

    if QUICK_CAPTURE_FORWARD_MIN_CM <= bx <= QUICK_CAPTURE_FORWARD_MAX_CM and abs(by) <= QUICK_CAPTURE_LATERAL_CM:
        try:
            pose = UnitedPosition.FieldRobotPose()
            field_long = float(getattr(Settings.Bounds, "Long", 260))
            field_short = float(getattr(Settings.Bounds, "Short", 200))
            if valid_pose(pose) and abs(float(pose[0])) <= field_long * 0.5 + 20.0 and abs(float(pose[1])) <= field_short * 0.5 + 20.0:
                peripheral.Dribble(0.95)
                controlled_state = _controlled_ball_step(pose)
                last_decision["control_source"] = "quick_capture"
                last_decision["contact_ball"] = [round(bx, 3), round(by, 3)]
                last_decision["contact_distance"] = round(float(dist), 3)
                return controlled_state
        except Exception:
            pass

        # Inside the window: slow straight push + small lateral shift + slight
        # heading trim; all three axes kept low so the ball is not knocked away.
        peripheral.Dribble(0.95)
        speed_x = 0.25
        speed_y = clamp(by * 0.011, -0.11, 0.11)
        speed_w = clamp(angle * 0.7, -45.0, 45.0)
        chassis.RobotMoveVector(speed_x, speed_y, speed_w)
        _set_decision(
            action="quick_capture",
            mode="dribbler_window",
            ball=[round(bx, 3), round(by, 3)],
            distance=round(float(dist), 3),
            angle=round(float(angle), 3),
            speed=[round(float(speed_x), 3), round(float(speed_y), 3), round(float(speed_w), 3)],
        )
        return "quick_capture"

    peripheral.Dribble(0.85)
    locked = bool(lockball.LockBallSlip())
    action = "lockballslip_last_ball" if stale else "lockballslip_chase"
    _set_decision(
        action=action,
        mode="lockballslip_chase",
        ball=[round(bx, 3), round(by, 3)],
        distance=round(float(dist), 3),
        angle=round(float(angle), 3),
        locked=locked,
    )
    return action


# ---------------------------------------------------------------------
# Free-ball handling: special-case "ball stuck in the goal net" first,
# then fall through to the ordinary chase.
#   Special case  Cross-check the body-frame ball point against
#                 FieldBallPos after converting to field frame (error
#                 ≤20 cm); if the ball is deep in the opponent goal area
#                 (progress≥108, |y| beyond the drivable half-width +12 cm)
#                 -> it is inside the goal: pull back to x=46 and regroup
#                 instead of ramming the goal.
# ---------------------------------------------------------------------
def _lock_or_chase_free_ball(ball) -> str:
    _remember_free_ball(ball)
    bx = float(ball[0])
    by = float(ball[1])
    try:
        pose = UnitedPosition.FieldRobotPose()
        field_ball = UnitedPosition.FieldBallPos()
        field_long = float(getattr(Settings.Bounds, "Long", 260))
        field_short = float(getattr(Settings.Bounds, "Short", 200))
        field_pose_valid = (
            valid_pose(pose)
            and field_ball not in [BALL_NOT_FOUND, BALL_HELD]
            and len(field_ball) >= 2
            and abs(float(pose[0])) <= field_long * 0.5 + 20.0
            and abs(float(pose[1])) <= field_short * 0.5 + 20.0
            and abs(float(field_ball[0])) <= field_long * 0.5 + 20.0
            and abs(float(field_ball[1])) <= field_short * 0.5 + 20.0
        )
        yaw_rad = math.radians(float(pose[2]))
        expected_ball_x = float(pose[0]) + bx * math.cos(yaw_rad) - by * math.sin(yaw_rad)
        expected_ball_y = float(pose[1]) + bx * math.sin(yaw_rad) + by * math.cos(yaw_rad)
        field_ball_matches_robot = math.hypot(expected_ball_x - float(field_ball[0]), expected_ball_y - float(field_ball[1])) <= 20.0
        # Restricted-area Y half-width: read from config when present; default min(70, half-field-width-30).
        restricted_cfg = getattr(getattr(Settings, "Motion", None), "RestrictedArea", None)
        drivable_half_y = float(
            getattr(restricted_cfg, "YLimit", min(70.0, float(getattr(Settings.Bounds, "Short", 200)) / 2.0 - 30.0))
        )

        if (
            field_pose_valid
            and field_ball_matches_robot
            and ATTACK_DIR * float(field_ball[0]) >= 108.0
            and abs(float(field_ball[1])) >= drivable_half_y + 12.0
        ):
            _clear_shot_release()
            target_x = ATTACK_DIR * 46.0
            target_y = 0.0
            target_yaw = 0.0 if ATTACK_DIR > 0 else 180.0
            speed_x = clamp((target_x - float(pose[0])) * 0.011, -0.42, 0.42)
            speed_y = clamp((target_y - float(pose[1])) * 0.011, -0.40, 0.40)
            peripheral.Dribble(False)
            chassis.FieldMoveVector(speed_x, speed_y, target_yaw, KpW=0.65)
            _set_decision(
                action="post_goal_reset_hold",
                mode="net_ball",
                ball=[round(bx, 3), round(by, 3)],
                field_ball=[round(float(field_ball[0]), 3), round(float(field_ball[1]), 3)],
                pose=[round(float(pose[0]), 3), round(float(pose[1]), 3), round(float(pose[2]), 3)],
                target=[round(float(target_x), 3), round(float(target_y), 3), round(float(target_yaw), 3)],
                speed=[round(float(speed_x), 3), round(float(speed_y), 3), round(float(target_yaw), 3)],
            )
            return "post_goal_reset_hold"
    except Exception:
        pass
    return _direct_chase_ball(ball)


# ---------------------------------------------------------------------
# Ball-carry core (shot ladder): progress = ATTACK_DIR * x is attack depth
# in cm. Branches top-down (first match wins):
#   1) progress<-45 and |y|≥58            -> corner_recover, escape the corner;
#   2) progress<0                         -> own-half carry _carry_own_half;
#   3) ≥24 and |y|≥34 and held confirmed  -> Slipsideshot, sideline drive down;
#   4) ≥72 and |y|≤20 and back error ≤28° -> back_shot, back-heel;
#   5) Direct-shot ladder (never shoots when |y|>69.75):
#      ≥38 and |y|≤12 -> open_goal with error ≤46°; ≥65/≥50 -> ≤70°;
#      ≥38 (other lateral bands) -> 36°; ≥35 -> 25°. The deeper the run,
#      the wider the tolerance — near the goal "fast" beats "precise".
#   None matched -> advance_lane, keep pushing and wait for a window.
# ---------------------------------------------------------------------
def _controlled_ball_step(pose) -> str:
    x, y, _ = pose
    progress = ATTACK_DIR * float(x)
    abs_y = abs(float(y))
    goal_angle = _goal_angle()
    yaw_error = angle_error_deg(chassis.GetYaw(), goal_angle)
    abs_yaw_error = abs(float(yaw_error))

    # Own end-line corner (deep and wide): cut diagonally toward midfield (toward x=85)
    # first, then return to the ladder, avoiding getting stuck deeper in the corner.
    if progress < -45.0 and abs_y >= 58.0:
        recover_angle = UnitedPosition.Local2Angle([ATTACK_DIR * 85.0, 0.0]) % 360
        speed_x = ATTACK_DIR * 0.42
        speed_y = clamp(-float(y) * 0.006, -0.40, 0.40)
        peripheral.Dribble(0.9)
        chassis.FieldMoveVector(speed_x, speed_y, recover_angle, KpW=0.9)
        _set_decision(
            action="corner_recover",
            progress=round(float(progress), 3),
            y=round(float(y), 3),
            speed=[round(float(speed_x), 3), round(float(speed_y), 3), round(float(recover_angle), 3)],
        )
        return "corner_recover"

    # Not yet past midfield: play it safe, hand over to the own-half carry.
    if progress < 0.0:
        return _carry_own_half(goal_angle, pose)

    # Along the touchline in the attacking half with possession reconfirmed:
    # the sideline drive-to-goal shot scores more often than a central direct shot.
    if progress >= 24.0 and abs_y >= 34.0 and UnitedPosition.RobotBallPos() == BALL_HELD:
        shot = bool(Slipsideshot(attack_dir=ATTACK_DIR))
        action = "sideline_shot" if shot else "sideline_drive"
        _set_decision(action=action, progress=round(float(progress), 3), y=round(float(y), 3))
        return action

    # Back-to-goal detection: heading faces away from the goal (error vs
    # goal_angle+180) and the run is already deep.
    back_angle = (goal_angle + 180.0) % 360.0
    back_error = angle_error_deg(chassis.GetYaw(), back_angle)
    if progress >= 72.0 and abs_y <= 20.0 and abs(float(back_error)) <= 28.0:
        _set_decision(
            action="back_shot",
            shot_family="back_shot",
            progress=round(float(progress), 3),
            y=round(float(y), 3),
            yaw_error=round(float(yaw_error), 3),
            back_error=round(float(back_error), 3),
            goal_angle=round(float(goal_angle), 3),
        )
        return _fire_now()

    shot_allowed = False
    # 69.75 cm: lateral zone outside the goal-mouth radius; shooting from this wide can only land outside the posts.
    if abs_y > 69.75:
        shot_reason = "too_wide"
    # Before reaching the pressure zone, an overly wide lateral position narrows first to avoid wasteful long-range shots.
    elif abs_y > 45.0 and progress < 50.0:
        shot_reason = "wide_before_pressure_zone"
    # open_goal: shallow central box; shoot once roughly aimed (46° tolerance).
    elif progress >= 38.0 and abs_y <= 12.0:
        shot_allowed = abs_yaw_error <= 46.0
        shot_reason = "open_goal" if shot_allowed else "open_goal_yaw_not_ready"
    # Depth ladder below: the closer to the goal, the larger the allowed heading error (70°/70°/36°/25°).
    elif progress >= 65.0:
        shot_allowed = abs_yaw_error <= 70.0
        shot_reason = "quick_zone" if shot_allowed else "quick_zone_not_ready"
    elif progress >= 50.0:
        shot_allowed = abs_yaw_error <= 70.0
        shot_reason = "pressure_zone" if shot_allowed else "pressure_zone_not_ready"
    elif progress >= 38.0:
        shot_allowed = abs_yaw_error <= 36.0
        shot_reason = "opportunity" if shot_allowed else "opportunity_not_ready"
    elif progress >= 35.0:
        shot_allowed = abs_yaw_error <= 25.0
        shot_reason = "fast_attack_window" if shot_allowed else "fast_attack_not_ready"
    else:
        shot_reason = "advance_more"

    if shot_allowed:
        shot_family = "direct_shot" if shot_reason == "open_goal" else "quick_shot"
        _set_decision(
            action=shot_family,
            shot_family=shot_family,
            shot_gate=shot_reason,
            progress=round(float(progress), 3),
            y=round(float(y), 3),
            yaw_error=round(float(yaw_error), 3),
            goal_angle=round(float(goal_angle), 3),
        )
        return _fire_now()

    # Shot conditions unmet: keep pushing and wait for a window; speed up to
    # 0.59 once depth ≥35, lateral speed recentres via -y.
    speed_x = 0.59 if progress >= 35.0 else 0.47
    speed_y = clamp(-float(y) * 0.009, -0.40, 0.40)
    peripheral.Dribble(0.85)
    chassis.FieldMoveVector(speed_x * ATTACK_DIR, speed_y, goal_angle, KpW=0.9)
    _set_decision(
        action="advance_lane",
        mode="fast" if progress >= 35.0 else "setup",
        shot_gate=shot_reason,
        progress=round(float(progress), 3),
        y=round(float(y), 3),
        yaw_error=round(float(yaw_error), 3),
        speed=[round(float(speed_x * ATTACK_DIR), 3), round(float(speed_y), 3), round(float(goal_angle), 3)],
    )
    return "advance_lane"


# ---------------------------------------------------------------------
# Main decision frame (priority top-down):
#   0) Invalid ball observations always collapse to BALL_NOT_FOUND;
#   1) Within the 0.18 s post-shot peel-away window -> peel away;
#   2) Opponent holds the ball -> block the shot lane (defend a step early);
#   3) Ball lost within the last 0.35 s -> chase by the remembered point;
#   4) Ball gone for good -> return to Home and search;
#   5) Free ball visible -> contest it;
#   6) We hold the ball -> enter the shot ladder.
# ---------------------------------------------------------------------
def OffenceStep():
    global state

    ball = UnitedPosition.RobotBallPos()
    # Outlier guard: observations outside the trusted range are treated as ball-lost so phantom coordinates never trigger a chase.
    if ball != BALL_HELD and ball != BALL_NOT_FOUND and not _valid_free_ball(ball):
        ball = BALL_NOT_FOUND
    _observe_ball_state(ball)
    search_home = _search_home()

    # Just shot: peel-away has top priority so the robot does not suck the ball back in.
    if _shot_release_active():
        state = _shot_release_step()
        return state

    # This branch is deliberately before ordinary search/chase.  Once the
    # ball disappears, a nearby opponent at the last ball point is the best
    # available indication that the opponent has possession and may shoot.
    if ball != BALL_HELD:
        # Opponent-held judgement outranks every chase/search; the observation is reused by later branches.
        ball_observation = _opponent_ball_observation(ball)
        if ball_observation["state"] == "opponent_held":
            state = _block_opponent_shot(ball_observation)
            # Keep the decision trace complete: the early return would otherwise
            # skip _attach_ball_observation, losing the opponent_carrier entry.
            _attach_ball_observation(ball_observation)
            return state

    if ball == BALL_NOT_FOUND or (ball != BALL_HELD and not _valid_free_ball(ball)):
        recent_ball = _recent_free_ball()
        if recent_ball is not None:
            state = _direct_chase_ball(recent_ball, stale=True)
            _attach_ball_observation(ball_observation)
            return state
        # Memory expired too: search near Home; gain 1.6 keeps the field sweep smooth.
        peripheral.Dribble(0.7)
        UnitedPosition.Pos2Pos(search_home, SEARCH_SPEED_GAIN)
        _set_decision(
            action="search_ball",
            target=search_home,
            speed_gain=round(float(SEARCH_SPEED_GAIN), 3),
            ball_state=ball_observation["state"],
            ball_field=ball_observation["field_ball"],
        )
        state = "search_ball"
        return state

    if ball != BALL_HELD:
        state = _lock_or_chase_free_ball(ball)
        _attach_ball_observation(ball_observation)
        return state

    try:
        pose = UnitedPosition.FieldRobotPose()
    except Exception:
        pose = [0, 0, 0]
    state = _controlled_ball_step(pose)
    return state


# ---------------------------------------------------------------------
# Purpose  Shutdown: safe_stop parks the chassis, stops the dribbler and
#          resets perception state; state set to "stopped".
# ---------------------------------------------------------------------
def OffenceStop():
    global state
    safe_stop(chassis, peripheral, UnitedPosition)
    state = "stopped"


# ---------------------------------------------------------------------
# Process entry: while True at 30 ms per frame; the finally clause makes sure
# OffenceStop also runs when systemd/Ctrl-C interrupts, leaving no runaway
# chassis behind.
# ---------------------------------------------------------------------
def main():
    try:
        while True:
            OffenceStep()
            time.sleep(OFFENCE_DT)
    finally:
        OffenceStop()


if __name__ == "__main__":
    main()
