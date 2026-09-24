# === FILE ROLE ===
#   Beginner-friendly single-robot example strategy (teaching material, not the
#   primary match entry).  One 30 ms loop drives four skills chosen by ball
#   possession and field position: corner kick (Macon_kick), back-door kick
#   (back_kick), open-goal shot (OpenGoalShoot) and a defence fallback.
# === POSITION IN SYSTEM ===
#   Launched directly (`python src/20260831.py`, systemd example in the docs).
#   Consumes the LunaPre facade: UnitedPosition (semantics), chassis /
#   peripheral (actuation), and BasicFuc.lockball (shared ball-capture skill).
#   Field: 260x200 cm, +X = attack direction; goal line x ~= 104.
# === KEY CONSTANTS ===
#   Side lanes:      |y| > 50;  central corridor: -50 < y < 50
#   Macon zone:      x in [40, 90], y in [30, 80] (mirrored by side)
#   Back-kick point: x >= 80, aim [121.5, -30*side], yaw tolerance 8 deg
#   Open-goal zone:  0 < x <= 95;  deep fallback: x >= 95 -> kick immediately
from LunaPre import *
from BasicFuc import lockball, TurnTo_with_ball
import math


def _read_state():
    """Read a fresh robot pose and ball state for the current control cycle."""
    # FieldRobotPose -> [x_cm, y_cm, yaw_deg] or POSE_NOT_FOUND sentinel.
    # BallState normalises the ball into "held" / "lost" / "free".
    # side mirrors the y sign so every zone/threshold below works on both halves.
    robot_pos = UnitedPosition.FieldRobotPose()
    ball_pos = UnitedPosition.RobotBallPos()
    ball_state = UnitedPosition.BallState(ball_pos)
    side = 1 if robot_pos[1] > 0 else -1
    return robot_pos, ball_state, side


def Macon_kick():
    # Corner-lane shooting skill: dribble to the [40..90]x[30..80]*side zone,
    # orbit the ball until yaw reaches 50 deg off the attack line (mirrored),
    # then kick.  If not yet in the zone, drive to the staging point first.
    # Note: yaw check uses (yaw + 50*side) % 360, i.e. aiming across the field.
    robot_pos, ball_state, side = _read_state()
    if ball_state == "held":
        peripheral.Dribble(0.7)
        TurnTo_with_ball(90 * side)
        threshold = [[40, 30 * side], [90, 80 * side]]
        if UnitedPosition.PointInShape(robot_pos, threshold):
            if abs((robot_pos[2] + 50*side)%360) < 10:
                peripheral.ShootBall()
                return True
            else:
                chassis.FieldTurn(40 * side)
            return False
        else:
            UnitedPosition.Pos2Pos([56, 75 * side, 90])
            return False
    else:
        return False

def back_kick():
    # Back-door shooting skill: carry the ball past x=80, then aim at
    # [121.5, -30*side] (far post) and kick once the yaw error is within 8 deg.
    # TurnTo_with_ball orbits the ball while turning - never spin in place
    # with the ball held or the dribbler will fling it away.
    robot_pos, ball_state, side = _read_state()
    if ball_state == "held":
        peripheral.Dribble(0.7)
        back_point = 80
        if robot_pos[0] > back_point:
            aim = [121.5, -30 * side]
            goal = math.degrees(math.atan2(aim[1] - robot_pos[1],aim[0] - robot_pos[0],)) % 360
            if abs(robot_pos[2] - goal) > 8:
                TurnTo_with_ball(goal)
            else:
                peripheral.ShootBall()
                return True
            return False
        else:
            UnitedPosition.Pos2Pos([back_point, robot_pos[1], robot_pos[2]])
    else:
        return False

def IsOpenGoal():
    # True only when a real (non-estimated) goal is visible, the shoot window
    # is open and NO enemy chassis blocks the lane (3 deg per-blocker margin).
    window = UnitedPosition.ShootWindow(
        target="opponent",
        use_estimated_goal=False,
        blocker_margin_deg=3.0,
    )
    return (
        window["goal_key"] is not None
        and window["window_open"]
        and len(window["blockers"]) == 0
    )

def OpenGoalShoot():
    # Shoot through the widest unblocked window of the visible opponent goal;
    # otherwise orbit the ball toward the best bearing until a shot opens up.
    robot_pos = UnitedPosition.FieldRobotPose()
    window = UnitedPosition.ShootWindow(
        target="opponent",
        use_estimated_goal=False,
        current_yaw_deg=robot_pos[2],
    )

    if not IsOpenGoal():
        target_yaw = window.get("target_yaw_deg")
        if target_yaw is not None:
            TurnTo_with_ball(target_yaw)
        return False

    if window["can_shoot_now"]:
        peripheral.ShootBall()
        return True

    target_yaw = window.get("target_yaw_deg")
    if target_yaw is not None:
        TurnTo_with_ball(target_yaw)
    return False

def defence():  # defender role (original inline comment translated)
    # Legacy defence skill kept for reference (main loop now uses the
    # defence_points Pos2Pos branch directly).  When holding the ball it
    # kicks immediately (goal-side yaw check first); when the ball is lost
    # it only refreshes the ball-landing predictor - it does not move.
    robot_pos, ball_state, side = _read_state()
    if ball_state == "held":
        # yaw in (90, 270) means facing away from the attack direction.
        if robot_pos[2] < 90 or robot_pos[2] > 270:
            chassis_positions = UnitedPosition.FieldChassisPos()
            if chassis_positions and chassis_positions[0][1] < robot_pos[1]:
                peripheral.Dribble(0.7)
                peripheral.ShootBall()
            else:
                peripheral.Dribble(0.7)
                TurnTo_with_ball(0)
                peripheral.ShootBall()
        else:
            peripheral.Dribble(0.7)
            # Own-goal-area check [-80..-90]x[-75..75]: turn away from the
            # goal line (150*side) to avoid scoring an own goal, else face
            # forward and clear.
            if UnitedPosition.PointInShape(robot_pos, [[-80, 75], [-90, -75]]):
                chassis.FieldTurn(150 * side)
                peripheral.ShootBall()
            else:
                chassis.FieldTurn(0)
                peripheral.ShootBall()
    else:
        UnitedPosition.PredictBallLanding()


if __name__ == "__main__":
    # Main loop: one decision per tick (30 ms style), selected by possession
    # and position.  Behaviour was deduplicated on 2026-09-19: this single
    # block equals the union of the two blocks left behind by an earlier
    # merge (kept branch: held -> Macon/back/open-goal/deep-kick with
    # x <= 95 boundary, lost -> retreat behind the nearest enemy chassis,
    # free -> LockBallSlip).
    try:
        while True:
            # RestrictedArea() gates everything: skip the skill stack entirely
            # when the pose is invalid or inside the restricted zone.
            if UnitedPosition.RestrictedArea():
                robot_pos, ball_state, side = _read_state()
                if ball_state == "held":
                    # Side lanes (|y| > 50): corner skill left of x=56,
                    # back-door kick right of it.
                    if robot_pos[0] < 56 and (robot_pos[1] > 50 or robot_pos[1] < -50):
                        Macon_kick()
                    elif robot_pos[0] >= 56 and (robot_pos[1] > 50 or robot_pos[1] < -50):
                        back_kick()
                    # Central corridor: open-goal shot up to x=95, deep
                    # fallback beyond it (too close for the window solver).
                    elif 0 < robot_pos[0] <= 95 and -50 < robot_pos[1] < 50:
                        OpenGoalShoot()
                    elif robot_pos[0] >= 95 and -50 < robot_pos[1] < 50:
                        peripheral.ShootBall()
                elif ball_state == "lost":
                    # Retreat 20 cm behind the nearest enemy chassis to cover
                    # the lane without pushing (push = foul).
                    defence_points = UnitedPosition.FieldChassisPos()
                    if defence_points:
                        point = defence_points[0]
                        UnitedPosition.Pos2Pos([point[0] - 20 * side, point[1] - 20 * side, 0])
                else:
                    # Free ball anywhere -> shared ball-capture controller.
                    lockball.LockBallSlip()
    finally:
        # Safe stop on exit: chassis stop, dribbler off, positions backend down.
        chassis.stop()
        peripheral.Dribble(False)
        UnitedPosition.Stop()

