# =====================================================================
# === FILE ROLE ===
#   Entry-level experimental strategy for "pick a shot type after securing
#   the ball": once the ball is held, score four candidate actions (Uplane
#   upper-plane advance / Huck direct shot / Bow curve / Jump side-lane
#   jump) and execute the top scorer for one frame. Simple structure, good
#   for demonstrating an early prototype of the scoring framework.
# === POSITION IN SYSTEM ===
#   Deployment: systemd runs python src/Hyperion.py at boot; the main loop
#   has no explicit sleep (pacing is handled inside each API). Superseded
#   by the continuous-scoring version in atlas.py; both share the [100,0]
#   aim point and the UplaneStep approach.
#   Downstream dependencies: the LunaPre facade (UnitedPosition/chassis/
#   peripheral/logger), BasicFuc (lockball.LockBallSlip capture PID,
#   TurnTo_with_ball turn-while-holding).
# === KEY CONSTANTS ===
#   Aim point [100,0]     Shared opponent-goal geometry point for Bow/Huck
#   |y|>50                Hard activation threshold for Uplane/Jump side lanes
#   0.8 / 0.1             Weights of the aim term vs position term in each scorer
# =====================================================================
from BasicFuc import *
from LunaPre import Settings, UnitedPosition, chassis, logger, peripheral
from LunaPre.strategy_tools import BALL_NOT_FOUND, safe_stop

import math
import numpy as np

# ---------------------------------------------------------------------
# Purpose  Step activation: scores <0 map to 0, otherwise 1; scalars in,
#          scalars out; arrays in, arrays out.
#   Design  Acts as a "conditional switch" inside scoring functions, cutting
#           a continuous aim error into score/no-score bands.
# ---------------------------------------------------------------------
def activate_func(input_score):
    """Return the binary activation used by the strategy scoring functions."""
    activation = np.where(np.asarray(input_score) < 0, 0.0, 1.0)
    return activation.item() if activation.ndim == 0 else activation


# ---------------------------------------------------------------------
# Purpose  softmax (function name keeps the legacy "sigmod" spelling):
#          score vector -> probabilities summing to 1.
#   Pitfall  Subtracting max(x) is a numerical-stability trick; defined here
#            but never called by the main flow.
# ---------------------------------------------------------------------
def sigmod(x):
    exp = np.exp(x - np.max(x))
    p = exp / np.sum(exp)
    return list(p)


# ---------------------------------------------------------------------
# Upper-plane score: activates only on the side lanes (|y|>50), else always 0.
#   Composition  depth term (abs(x+120)/240)*0.2 + wider-is-better side term
#                (abs(y)/90)*-0.5 + a sin term for heading alignment with the
#                side lane (mirrored by y sign on the negative half).
#   Note   50/90/240 are empirical magic numbers; tune them as a group.
# ---------------------------------------------------------------------
def UplaneScore(pose):
    """Score an upper-plane shot, favoring a wide position."""
    x, y, w = pose
    x = x + 120
    w = math.sin(math.radians(w))
    if y < 0:
        w = -w
    if abs(y) > 50:
        return round(abs(x / 240) * 0.2 - abs(y / 90) * 0.5 + w, 2)
    return 0


# ---------------------------------------------------------------------
# Curve-shot score: aim term 0.8 (gated by activate_func: score only when
# aimed), penalty shrinks the farther from our own goal (-0.1), bonus grows
# the wider the position (+0.1).
#   Status  The Bow action itself is unimplemented; scores are reference only.
# ---------------------------------------------------------------------
def BowScore(pose):
    """Score a curved shot candidate."""
    x, y, w = pose
    aim = (UnitedPosition.Pos2Angle([x, y], [100, 0]) + 180) % 360
    error_aUw = abs(w - aim)
    return round(
        activate_func((360 - error_aUw) / 360 - 0.5) * 0.8
        - abs(x / 120) * 0.1
        + abs(y / 90) * 0.1,
        2,
    )


# ---------------------------------------------------------------------
# Direct long-shot score: aim term 0.8 (gated) + depth 0.1 - lateral offset 0.1.
#   Design  Mirrors BowScore: the direct shot rewards central depth, the
#           curve shot rewards side-lane width.
# ---------------------------------------------------------------------
def HuckScore(pose):
    """Score a direct long shot based on goal alignment."""
    x, y, w = pose
    aim = UnitedPosition.Pos2Angle([x, y], [100, 0]) % 360
    error_aUw = abs(w - aim)
    return round(
        activate_func((360 - error_aUw) / 360 - 0.5) * 0.8
        + abs(x / 120) * 0.1
        - abs(y / 90) * 0.1,
        2,
    )


# ---------------------------------------------------------------------
# Side-lane jump/rebound score: activates only when |y|>50, aiming at the
# far side-lane point [80,±200].
#   Pitfall  The gate threshold 0.98 is extremely strict — it almost never
#            scores unless the heading points straight at the far lane
#            point; the Jump action itself is unimplemented, so when
#            selected in logic_step it only logs.
# ---------------------------------------------------------------------
def JumpScore(pose):
    """Score a side-lane jump or rebound candidate."""
    x, y, w = pose
    aim_pose = [80, 200] if y > 0 else [80, -200]
    aim_w = UnitedPosition.Pos2Angle([x, y], aim_pose) % 360
    error_aUw = abs(w - aim_w)
    if abs(y) > 50:
        return round(activate_func((360 - error_aUw) / 360 - 0.98), 2)
    return 0


# ---------------------------------------------------------------------
# One upper-plane advance frame: hold the ball on a side lane -> slide into
# the aiming zone -> align with the shot window.
#   Param  thershold defaults to [[50,30],[100,90]], i.e. the aiming zone
#          x∈[50,100], |y|∈[30,90] (legacy spelling kept as-is).
#   Flow   Inside the zone: CanShoot fires directly, otherwise orbit-turn
#          toward the window/goal point; |y|≤50: carry laterally into the
#          side lane; otherwise push x toward the lane direction.
#   Pitfall  thershold is mutated in place with negated values (the classic
#            default-argument-reused-across-frames side effect).
# ---------------------------------------------------------------------
def UplaneStep(thershold=[[50, 30], [100, 90]]):
    """Run one upper-plane shot control tick while carrying the ball."""
    pose = UnitedPosition.FieldRobotPose()
    x, y, _ = pose
    # Mirror the aiming zone on the negative half: mutates list elements in
    # place (this is where the reused-default-argument pitfall bites).
    if y < 0:
        angle_k = -1
        for threshold in thershold:
            threshold[1] = -abs(threshold[1])
    else:
        angle_k = 1

    if UnitedPosition.PointInShape(pose, thershold):
        if UnitedPosition.CanShoot():
            peripheral.ShootBall()
        else:
            try:
                TurnTo_with_ball(-UnitedPosition.ShootWindow()["target_yaw_deg"])
            except Exception:
                TurnTo_with_ball(UnitedPosition.Pos2Angle([x, y], [100, 0]) % 360)
    elif abs(y) <= 50:
        if TurnTo_with_ball(90 * angle_k):
            chassis.FieldMoveVector(0, 1, 90 * angle_k)
    elif TurnTo_with_ball(90 * angle_k):
        chassis.FieldMoveVector(0.91, 0, 90 * angle_k)


# ---------------------------------------------------------------------
# Main decision frame: score -> pick the max -> execute the matching action.
#   Flow   Ball lost -> stop dribbler and return Home; if LockBallSlip has
#          not secured the ball, return immediately; when holding the ball,
#          compute three scores; on ties the if-order implicitly favours Huck.
#   Exec   Huck: CanShoot fires, otherwise turn to the shot window/goal
#          point; Uplane: handed to UplaneStep; Jump: log only, action
#          unimplemented.
# ---------------------------------------------------------------------
def logic_step():
    """Select and execute one shot strategy tick."""
    pose = UnitedPosition.FieldRobotPose()
    logger.success("UplaneScore: %s" % UplaneScore(pose))
    logger.success("HuckScore: %s" % HuckScore(pose))
    logger.success("JumpScore: %s" % JumpScore(pose))
    logger.warning("BowScore: %s" % BowScore(pose))

    # Ball lost: stop the dribbler and go Home, wait for the ball to reappear.
    if UnitedPosition.RobotBallPos() == BALL_NOT_FOUND:
        peripheral.Dribble(False)
        logger.info("Ball not found, moving to home position.")
        UnitedPosition.Pos2Pos(Settings.CheckPoints.Home)
        return

    # While the capture PID has not converged (ball not secured), make no
    # shot decision; retry next frame.
    if not lockball.LockBallSlip():
        return

    uplane_score = UplaneScore(pose)
    huck_score = HuckScore(pose)
    jump_score = JumpScore(pose)
    scores = [uplane_score, huck_score, jump_score]
    logger.debug(scores)

    # On ties Huck wins: an implicit priority from the if-statement order.
    if max(scores) == huck_score:
        if UnitedPosition.CanShoot():
            peripheral.ShootBall()
        else:
            try:
                TurnTo_with_ball(-UnitedPosition.ShootWindow()["target_yaw_deg"])
            except Exception:
                TurnTo_with_ball(UnitedPosition.Pos2Angle(pose, [100, 0]) % 360)
    elif max(scores) == uplane_score:
        UplaneStep()
    else:
        logger.debug("Jump/rebound score selected; shot action is disabled.")

# ---------------------------------------------------------------------
# Entry point: while True with no sleep (pacing handled inside each API);
# Ctrl-C or any exception funnels into safe_stop for shutdown.
# ---------------------------------------------------------------------
if __name__ == "__main__":
    try:
        while True:
            logic_step()
    except KeyboardInterrupt:
        logger.info("Program interrupted by user.")
    finally:
        safe_stop(chassis, peripheral, UnitedPosition)
