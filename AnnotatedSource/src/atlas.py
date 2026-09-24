# =====================================================================
# === FILE ROLE ===
#   Atlas: continuous-scoring rewrite of Hyperion. While holding the ball,
#   scores Huck (direct shot) vs Uplane (side-lane upper plane) every frame,
#   with switching hysteresis (SWITCH_MARGIN) and a phase machine; before
#   shooting, a dual "geometry + occlusion" permission check fixes
#   Hyperion's change-its-mind-every-frame flaw.
# === POSITION IN SYSTEM ===
#   Deployment: systemd runs python src/atlas.py at boot; main() loops at
#   CONTROL_PERIOD_S=0.03 s. Downstream dependencies: the LunaPre facade
#   (incl. UnitedPosition.ShootWindow/_shoot_blocker_windows), BasicFuc's
#   lockball (capture PID) / Circle / TurnTo_with_ball (orbit turn while
#   holding the ball).
# === KEY CONSTANTS ===
#   Huck weights 0.60/0.25/0.15 (aim/depth/centre), Uplane 0.45/0.35/0.20
#   SWITCH_MARGIN=0.08    Min score gap to switch actions (hysteresis, anti-flicker)
#   Goal geometry: goal line x≈103.7, clear width 58.94 cm, depth 7.45 (from collision mesh)
#   SHOT_CONFIRM_S=0.09   Fire only after ~3 consecutive confirmed frames; SHOT_COOLDOWN_S=0.80 prevents double-fire
#   Uplane phase machine lane→advance→aim; timeout 12 s, cooldown 3 s, ball-lost grace 0.4 s
# =====================================================================
"""Atlas: continuous-scoring rewrite of Hyperion; each logic_step runs one frame.

Keeps the +X attack direction and the orbit-turn-while-holding skill. The
weights are initial values pending tuning on real hardware/scrimmage, not
goal probabilities. Bow/Jump have no complete actions and are not selected.
"""

import math
import time

from BasicFuc import Circle, TurnTo_with_ball, lockball
from LunaPre import Settings, UnitedPosition, chassis, logger, peripheral
from LunaPre.strategy_tools import BALL_NOT_FOUND, angle_error_deg, clamp, safe_stop, valid_pose


# Each term is normalised to [0, 1]; each weight group sums to 1. The closer to the opponent half, the higher the progress term.
HUCK_ALIGNMENT_WEIGHT = 0.60
HUCK_PROGRESS_WEIGHT = 0.25
HUCK_CENTER_WEIGHT = 0.15
UPLANE_ALIGNMENT_WEIGHT = 0.45
UPLANE_LANE_WEIGHT = 0.35
UPLANE_PROGRESS_WEIGHT = 0.20
SWITCH_MARGIN = 0.08  # A new action must lead by at least this gap to switch; bypassed when a direct shot is available.

GOAL_POS = (100.0, 0.0)  # Geometric aim point inherited from Hyperion; used for turning only when no window is available.
UPLANE_REGION = ((75.0, 30.0), (100.0, 90.0))  # Aiming starts once x reaches 75 cm; mirrored per frame on the negative half.
LANE_Y = 60.0
LANE_ENTRY_Y = 50.0
CARRY_SPEED_MPS = 0.60
CARRY_POSITION_KP = 0.02  # Input in cm, output in m/s; decelerates near the target.
LANE_ARRIVAL_CM = 5.0
UPLANE_LOST_GRACE_S = 0.4
UPLANE_TIMEOUT_S = 12.0
UPLANE_RETRY_S = 3.0
CONTROL_PERIOD_S = 0.03
SHOT_GOAL_MARGIN_CM = 5.0  # The direct-shot ray must clear the goal mouth with margin from the posts.
# field_fixed.fbx raw goal mesh: mouth X=103.7, inner back wall X=111.15, clear width 58.94 cm.
# Vision width estimates and the referee's legacy default goal line cannot replace the actual
# collision mesh; the ball must pass through the in-goal channel.
SHOT_GOAL_LINE_X_CM = 103.7
SHOT_GOAL_WIDTH_CM = 58.94
SHOT_GOAL_DEPTH_CM = 7.45
SHOT_CENTER_TOLERANCE_DEG = 3.0  # Aim at the middle of the usable channel; never fire the moment the ray barely clips the window.
SHOT_AIM_TOLERANCE_DEG = 1.0
SHOT_TURN_MIN_GAIN = 0.10  # The final degrees still need torque to overcome friction; reuses Circle's orbit wheel-speed ratio.
SHOT_CONFIRM_S = 0.09  # Conditions must hold for consecutive control cycles; any failure restarts the count.
SHOT_COOLDOWN_S = 0.80  # Guards against retriggering the electromagnet while the held-ball state updates late.

_last_shot = None
_shoot_ready_since = None
_last_kick_at = -math.inf
_last_shot_log_at = -math.inf
_uplane_phase = None
_uplane_side = 1
_uplane_deadline = 0.0
_uplane_retry_after = -math.inf
_last_possession_at = -math.inf


# ---------------------------------------------------------------------
# Alignment normalisation: shortest angular difference mapped linearly to
# [0,1] (aligned 1, opposite 0), continuous across 0/360.
# ---------------------------------------------------------------------
def _alignment(yaw, target_yaw):
    """Shortest angular difference: aligned 1, side 0.5, opposite 0; continuous across 0/360 degrees."""
    return 1.0 - abs(angle_error_deg(yaw, target_yaw)) / 180.0


# ---------------------------------------------------------------------
# Depth normalisation: x=0 (midfield) -> 0.5, attack end -> 1, own end -> 0;
# clamp guards the bounds.
# ---------------------------------------------------------------------
def _progress(x):
    return clamp(0.5 + x / float(Settings.Bounds.Long), 0.0, 1.0)


# ---------------------------------------------------------------------
# Purpose  Absolute heading (0..360) from the robot pose toward the goal
#          point GOAL_POS.
# ---------------------------------------------------------------------
def _goal_yaw(pose):
    return math.degrees(math.atan2(GOAL_POS[1] - pose[1], GOAL_POS[0] - pose[0])) % 360


# ---------------------------------------------------------------------
# Direct-shot score = 0.60*alignment + 0.25*depth + 0.15*central closeness.
#   Param  aim_yaw may pass the window-solved target heading (closer to the
#          real channel than the geometric goal point).
# ---------------------------------------------------------------------
def HuckScore(pose, aim_yaw=None):
    """Direct shot: heading first, then attack depth and central closeness."""
    x, y, yaw = pose
    target = _goal_yaw(pose) if aim_yaw is None else aim_yaw
    center = 1.0 - clamp(abs(y) / (float(Settings.Bounds.Short) / 2.0), 0.0, 1.0)
    return (
        HUCK_ALIGNMENT_WEIGHT * _alignment(yaw, target)
        + HUCK_PROGRESS_WEIGHT * _progress(x)
        + HUCK_CENTER_WEIGHT * center
    )


# ---------------------------------------------------------------------
# Side-lane score = 0.45*lane alignment + 0.35*lane closeness (|y|/60) + 0.20*depth.
#   Design  The lane term replaces Hyperion's hard |y|>50 gate with continuous
#           normalisation, so entry near midfield is smooth with no score jumps.
# ---------------------------------------------------------------------
def UplaneScore(pose):
    """Side lane: face the flank, hug the lane, attack depth; smooth entry near midfield too."""
    x, y, yaw = pose
    side_yaw = 90.0 if y >= 0 else -90.0
    lane = clamp(abs(y) / LANE_Y, 0.0, 1.0)
    return (
        UPLANE_ALIGNMENT_WEIGHT * _alignment(yaw, side_yaw)
        + UPLANE_LANE_WEIGHT * lane
        + UPLANE_PROGRESS_WEIGHT * _progress(x)
    )


# ---------------------------------------------------------------------
# Purpose  Pick one of two: the higher score wins; if the gap to last
#          frame's choice is ≤SWITCH_MARGIN(0.08), keep last frame's action
#          (hysteresis) so scores jittering around the threshold cannot make
#          the robot flip-flop between actions.
#   Detail  max returns the first maximum, so an initial tie implicitly
#           favours huck (direct shot).
# ---------------------------------------------------------------------
def select_shot(scores, previous=None):
    """Chooses only between the two implemented actions; initial ties favour the direct shot, then small gaps keep the incumbent."""
    best = max(("huck", "uplane"), key=scores.__getitem__)
    if previous in scores and scores[best] - scores[previous] <= SWITCH_MARGIN:
        return previous
    return best


def can_direct_shoot(pose, yaw, window):
    """Shot permission is not the score; accepts vision- or geometry-solved
    windows and rejects the assumption of a goal straight ahead.

    Keeps Atlas's +X attack direction. Intersects the current heading ray
    with the opponent goal line; the vision window is accepted only if the
    intersection lands inside the posts. This check is not a wall-bounce
    path validation.
    """
    # Gate 1: the window must be "shootable now" and come from a trusted
    # source (vision double-gate or geometry gate); degenerate results that
    # "assume a goal straight ahead" are rejected.
    if not (
        window.get("can_shoot_now")
        and window.get("window_open")
        and (
            (window.get("reason") == "ok" and window.get("goal_key") in ("blue_goal", "yellow_goal"))
            or (window.get("reason") == "geometry_ok" and window.get("goal_key") == "field_opponent_goal")
        )
    ):
        return False
    # Gate 2: pose/heading must be finite and valid so garbage values never enter trajectory math.
    if yaw is None or not valid_pose(pose) or not all(math.isfinite(v) for v in (*pose, yaw)):
        return False
    target = window.get("target_yaw_deg")
    if target is None or not math.isfinite(target) or abs(angle_error_deg(yaw, target)) > SHOT_CENTER_TOLERANCE_DEG:
        return False
    x, y, _ = pose
    goal_x = SHOT_GOAL_LINE_X_CM
    half_field_length = float(Settings.Bounds.Long) / 2.0
    half_field_width = float(Settings.Bounds.Short) / 2.0
    half_goal_width = SHOT_GOAL_WIDTH_CM / 2.0 - SHOT_GOAL_MARGIN_CM
    # Gate 3: must be in front of the goal area (past the line or out of bounds -> never shoot).
    if not (-half_field_length < x < goal_x and abs(y) < half_field_width):
        return False
    forward = math.cos(math.radians(yaw))
    # When the heading's x component is zero (facing sideways at or away from the goal), the shooting ray does not exist.
    if forward <= 1e-6:
        return False
    slope = math.sin(math.radians(yaw)) / forward
    # Crossing the goal line alone can still clip the far frame obliquely; the whole line must stay inside the in-goal channel.
    return half_goal_width > 0 and all(
        abs(y + (plane_x - x) * slope) < half_goal_width
        for plane_x in (goal_x, goal_x + SHOT_GOAL_DEPTH_CM)
    )


def shooting_window(pose, yaw):
    """When no goal is detected, project the posts from the field pose; the
    existing algorithm still subtracts known occlusion.

    The XV simulator provides ball/robot data only, no goal detection. The
    goal here sits on the field's +X goal line, not ShootWindow's original
    "fake goal straight ahead of the robot". No fallback when vision reports
    occlusion.
    """
    window = UnitedPosition.ShootWindow(current_yaw_deg=yaw, use_estimated_goal=False)
    if window.get("reason") != "no_goal_visible":
        # The vision window also aims at the channel centre instead of the default "edge closest to the current heading".
        opened = window.get("open_windows_deg")
        if opened and window.get("window_open"):
            # Among all openings, pick the "widest, centre-closest to current heading" one as the aim target.
            best = max(opened, key=lambda span: (span[1] - span[0], -abs((span[0] + span[1]) / 2.0)))
            window = {**window, "target_yaw_deg": (yaw + (best[0] + best[1]) / 2.0) % 360}
        return window
    if not valid_pose(pose) or not all(math.isfinite(v) for v in (*pose, yaw)):
        return window
    # Geometry fallback: project the four post/inner-wall corners into angle spans and let the occlusion algorithm subtract blocked angles.
    x, y, _ = pose
    dx = SHOT_GOAL_LINE_X_CM - x
    half_width = SHOT_GOAL_WIDTH_CM / 2.0 - SHOT_GOAL_MARGIN_CM
    if dx <= 0 or half_width <= 0:
        return window
    center_yaw = math.degrees(math.atan2(-y, dx))
    center = angle_error_deg(yaw, center_yaw)
    # Expand angles around the goal centre so a mouth spanning +/-180 is not wrongly stretched into the full circle.
    planes = [
        [center + angle_error_deg(center_yaw, math.degrees(math.atan2(post_y - y, plane_dx)))
         for post_y in (-half_width, half_width)]
        for plane_dx in (dx, dx + SHOT_GOAL_DEPTH_CM)
    ]
    raw = [max(span[0] for span in planes), min(span[1] for span in planes)]
    if raw[0] >= raw[1]:
        return {"reason": "geometry_no_corridor", "window_open": False, "can_shoot_now": False}
    # Goal distance converts blocking robots into angular width (3° safety margin).
    distance = math.hypot(dx, y)
    opened, blockers = UnitedPosition._shoot_blocker_windows(raw, center, distance, 3.0)
    best = max(opened, key=lambda span: (span[1] - span[0], -abs((span[0] + span[1]) / 2.0))) if opened else None
    can_shoot = any(lo < 0 < hi for lo, hi in opened)
    reason = "geometry_ok" if can_shoot else "geometry_need_turn" if opened else "geometry_blocked"
    target_yaw = (yaw + (best[0] + best[1]) / 2.0) % 360 if best is not None else None
    return {
        "goal_key": "field_opponent_goal", "reason": reason,
        "window_open": bool(opened), "can_shoot_now": can_shoot,
        "raw_window_deg": raw, "open_windows_deg": opened,
        "target_yaw_deg": target_yaw, "goal_distance_cm": distance, "blockers": blockers,
    }


# ---------------------------------------------------------------------
# Purpose  Align with the shot window: orbit-turn while holding the ball
#          using the window's target_yaw (the only safe way to turn while
#          holding); stop once aligned. Falls back to the geometric goal
#          point heading when the window is missing.
# ---------------------------------------------------------------------
def _turn_to_shot(pose, window):
    target = window.get("target_yaw_deg")
    if target is None or not math.isfinite(target):
        target = _goal_yaw(pose)
    # ShootWindow already receives the chassis yaw and returns an absolute
    # heading; no more negating a relative turn into an absolute angle.
    # Keeps the real-robot orbit-turn skill's original wheel-speed semantics.
    if TurnTo_with_ball(target % 360.0):
        yaw = chassis.GetYaw()
        if (window.get("window_open") or window.get("reason") in ("need_turn", "geometry_need_turn")) and abs(angle_error_deg(yaw, target)) > SHOT_AIM_TOLERANCE_DEG:
            # The legacy skill reports success within 15 degrees, so a narrow
            # distant mouth may still be unaligned. Reuse the same orbit
            # wheel-speed blend and just finish the last small angle here.
            error = angle_error_deg(target, yaw)
            gain = math.copysign(max(abs(error) / 180.0, SHOT_TURN_MIN_GAIN), error)
            Circle(0.6, gain, -1)
            return
        # Aligned but the window is still closed: clear last frame's lane-drive/orbit-turn velocity.
        chassis.stop()


# ---------------------------------------------------------------------
# Phase-machine helpers: _reset_uplane logs the exit reason and clears the
# phase; _set_uplane_phase stops the chassis first when switching, clearing
# residual velocity from the previous phase (the advance->aim handover trap).
# ---------------------------------------------------------------------
def _reset_uplane(reason):
    global _uplane_phase
    if _uplane_phase is not None:
        logger.info("Atlas uplane exit=%s phase=%s" % (reason, _uplane_phase))
    _uplane_phase = None


def _set_uplane_phase(phase):
    global _uplane_phase
    if _uplane_phase != phase:
        logger.info("Atlas uplane phase=%s -> %s side=%s" % (_uplane_phase, phase, _uplane_side))
        _uplane_phase = phase
        chassis.stop()  # Clear the previous phase's velocity, especially the advance->aim handover.


# ---------------------------------------------------------------------
# Upper-plane phase machine (lane→advance→aim); within one possession the
# phases only move forward, never backward:
#   lane    slide laterally to the |y|=60 side-lane track first;
#   advance push along the track to the aiming zone UPLANE_REGION;
#   aim     orbit-align with the window (crossing the entry line while
#           orbiting never cancels aiming).
#   Timeout  Not done within 12 s -> 3 s cooldown and switch to huck.
# ---------------------------------------------------------------------
def UplaneStep(pose, window):
    """Phases only move forward within one possession; orbiting past the entry line never cancels aiming."""
    global _uplane_side, _uplane_deadline, _uplane_retry_after, _last_shot
    x, y, _ = pose
    now = time.monotonic()
    # First frame: record the half-field side and drop straight into the matching phase from the current position.
    if _uplane_phase is None:
        _uplane_side = -1 if y < 0 else 1
        _uplane_deadline = now + UPLANE_TIMEOUT_S
        region = [(px, _uplane_side * py) for px, py in UPLANE_REGION]
        if UnitedPosition.PointInShape(pose, region):
            _set_uplane_phase("aim")
        elif LANE_ENTRY_Y < abs(y) <= UPLANE_REGION[1][1]:
            _set_uplane_phase("advance")
        else:
            _set_uplane_phase("lane")

    # Timeout: abandon this uplane attempt; huck is forced during cooldown so a stuck phase cannot burn the rest of the match.
    if now >= _uplane_deadline:
        _reset_uplane("timeout")
        _uplane_retry_after = now + UPLANE_RETRY_S
        _last_shot = "huck"
        chassis.stop()
        return

    # Phase advance: lane reached -> advance; aiming zone entered -> aim (forward only, no regression).
    if _uplane_phase == "lane" and abs(y - _uplane_side * LANE_Y) <= LANE_ARRIVAL_CM:
        _set_uplane_phase("advance")
    if _uplane_phase == "advance":
        region = [(px, _uplane_side * py) for px, py in UPLANE_REGION]
        if UnitedPosition.PointInShape(pose, region):
            _set_uplane_phase("aim")

    if _uplane_phase == "aim":
        _turn_to_shot(pose, window)
        return

    facing = (90.0 * _uplane_side) % 360.0
    if not TurnTo_with_ball(facing):
        return

    speed_y = clamp((_uplane_side * LANE_Y - y) * CARRY_POSITION_KP, -CARRY_SPEED_MPS, CARRY_SPEED_MPS)
    if _uplane_phase == "lane":
        chassis.FieldMoveVector(0.0, speed_y, facing)
    else:
        target_x = (UPLANE_REGION[0][0] + UPLANE_REGION[1][0]) / 2.0
        speed_x = clamp((target_x - x) * CARRY_POSITION_KP, -CARRY_SPEED_MPS, CARRY_SPEED_MPS)
        # Keep correcting lateral error while advancing instead of dropping back to the lane phase once y=50 is crossed.
        chassis.FieldMoveVector(speed_x, speed_y, facing)


# ---------------------------------------------------------------------
# Main decision frame: find ball -> capture -> pose check -> window solve
# (once per frame) -> direct-shot permission (SHOT_CONFIRM_S consecutive
# confirmations + cooldown) -> otherwise score and execute the chosen action.
# ---------------------------------------------------------------------
def logic_step():
    """See ball -> hold ball -> confirm shot permission -> continuous scoring with hysteresis -> execute."""
    global _last_shot, _shoot_ready_since, _last_kick_at, _last_shot_log_at
    global _last_possession_at
    now = time.monotonic()

    # Ball lost: freeze in place during the 0.4 s grace period (the ball may just be briefly occluded); only after that go Home.
    if UnitedPosition.RobotBallPos() == BALL_NOT_FOUND:
        _shoot_ready_since = None
        if _uplane_phase is not None and now - _last_possession_at <= UPLANE_LOST_GRACE_S:
            chassis.stop()
            return
        _reset_uplane("ball_lost")
        _last_shot = None
        peripheral.Dribble(False)
        UnitedPosition.Pos2Pos(Settings.CheckPoints.Home)
        return

    # Capture not secured: keep phase state within the grace period (avoid wiping progress by mistake); clear only after it expires.
    if not lockball.LockBallSlip():
        _shoot_ready_since = None
        if now - _last_possession_at > UPLANE_LOST_GRACE_S:
            _reset_uplane("possession_lost")
            _last_shot = None
        return
    _last_possession_at = now

    pose = UnitedPosition.FieldRobotPose()
    if not valid_pose(pose) or not all(math.isfinite(value) for value in pose):
        _last_shot = None
        _shoot_ready_since = None
        _reset_uplane("pose_lost")
        chassis.stop()
        return

    # The window is solved once per frame; shot permission and aim target come from the same result.
    yaw = None
    try:
        yaw = chassis.GetYaw()
        window = shooting_window(pose, yaw)
    except Exception as exc:
        logger.warning("Atlas shooting window unavailable: %s" % exc)
        window = {}

    approved = can_direct_shoot(pose, yaw, window)
    now = time.monotonic()
    if now - _last_shot_log_at >= 0.5:
        logger.debug("Atlas shot_allowed=%s source=%s pose=%s yaw=%s target=%s" %
                     (approved, window.get("reason", "window_unavailable"), pose, yaw, window.get("target_yaw_deg")))
        _last_shot_log_at = now
    # Shot permission chain: single-frame glitches do not count; SHOT_CONFIRM_S must hold continuously and the cooldown must have elapsed.
    if approved:
        if _shoot_ready_since is None:
            _shoot_ready_since = now
        chassis.stop()
        if now - _shoot_ready_since >= SHOT_CONFIRM_S and now - _last_kick_at >= SHOT_COOLDOWN_S:
            peripheral.ShootBall()
            logger.info("Atlas shot fired source=%s pose=%s yaw=%s" % (window.get("reason"), pose, yaw))
            _last_kick_at = time.monotonic()
            _shoot_ready_since = None
            _last_shot = None
            _reset_uplane("shot")
        return
    _shoot_ready_since = None

    # When not shooting: the window's target heading joins the scoring, then huck/uplane is chosen with hysteresis and executed.
    aim_yaw = window.get("target_yaw_deg")
    if aim_yaw is not None and not math.isfinite(aim_yaw):
        aim_yaw = None
    scores = {"huck": HuckScore(pose, aim_yaw), "uplane": UplaneScore(pose)}
    # Priority: while the phase machine runs, lock uplane (no re-election)
    # -> during the huck cooldown, lock huck -> otherwise re-select by
    # score (with hysteresis).
    if _uplane_phase is not None:
        _last_shot = "uplane"  # Heading changes do not trigger re-election before the current action completes.
    elif now < _uplane_retry_after:
        _last_shot = "huck"
    else:
        _last_shot = select_shot(scores, _last_shot)
    logger.debug("Atlas scores=%s selected=%s" % (scores, _last_shot))
    if _last_shot == "huck":
        _turn_to_shot(pose, window)
    else:
        UplaneStep(pose, window)


# ---------------------------------------------------------------------
# Entry point: 30 ms frame loop; Ctrl-C/exit funnels into safe_stop.
# ---------------------------------------------------------------------
def main():
    try:
        while True:
            logic_step()
            time.sleep(CONTROL_PERIOD_S)
    except KeyboardInterrupt:
        logger.info("Atlas interrupted by user.")
    finally:
        safe_stop(chassis, peripheral, UnitedPosition)


if __name__ == "__main__":
    main()
