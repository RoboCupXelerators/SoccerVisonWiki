"""Small shared helpers for strategy modules."""

# === FILE ROLE ===
# Pure utility set shared by the strategy layer: sentinel values, clamping/angle/distance
# math, pose and ball-coordinate validity checks, safe stop. Everything except safe_stop
# is a side-effect-free pure function; it never touches hardware or global state.
# === POSITION IN SYSTEM ===
# Called by: defence.py, BasicFuc.py, the offence strategy family, and each runner — shared team-wide.
# It calls: only the standard library math; no dependency on the LunaPre facade — the
# lowest-level common module in the dependency chain.
# === KEY CONSTANTS ===
# BALL_NOT_FOUND=[0xFFF,0xFFF] ball invisible / BALL_HELD=[0xDDD,0xDDD] ball held /
# POSE_NOT_FOUND=[0xFFF]*3 self-localization lost; 0xFFF=4095 is the conventional "invalid data" value.

from __future__ import annotations

import math

# Sentinel convention: vision/localization return these special coordinates when data is
# unavailable. Callers must check sentinels before computing distance/PID, otherwise 4095
# pollutes every geometric calculation. Compare by value (== / not in).
BALL_NOT_FOUND = [0xFFF, 0xFFF]  # ball invisible (vision flicker, occlusion)
BALL_HELD = [0xDDD, 0xDDD]  # ball held by this robot's dribbler (0xDDD kept distinct from 0xFFF)
POSE_NOT_FOUND = [0xFFF, 0xFFF, 0xFFF]  # robot pose (x,y,yaw) entirely invalid


def clamp(value: float, lo: float, hi: float) -> float:
    # Clamp value into [lo, hi]: the standard way to limit targets/speeds, preventing out-of-range and overspeed.
    return max(lo, min(hi, value))


def angle_error_deg(current: float, target: float) -> float:
    # Shortest signed angle difference (degrees), normalized to [-180, 180).
    # Pitfall: never subtract directly — 359° and -1° are the same turn; add 180, take
    # modulo, then subtract 180, otherwise PID/steering takes the long way or even reverses.
    return ((float(target) - float(current) + 180.0) % 360.0) - 180.0


def nearest_angle(candidates, target: float):
    # Pick the candidate angle with the smallest difference to target (in the shortest-angle sense).
    return min(candidates, key=lambda angle: abs(angle_error_deg(angle, target)))


def distance(p1, p2) -> float:
    # Euclidean distance between two points, unit follows the input (cm for field coordinates). Ensure inputs are not sentinel values first.
    dx = float(p1[0]) - float(p2[0])
    dy = float(p1[1]) - float(p2[1])
    return math.hypot(dx, dy)


def valid_pose(pose) -> bool:
    # Pose validity: non-empty, at least 3 dimensions (x,y,yaw), and not equal to POSE_NOT_FOUND.
    # Every FieldRobotPose() return value should pass this check before use.
    return bool(pose) and len(pose) >= 3 and list(pose[:3]) != POSE_NOT_FOUND


def known_robot_ball(ball) -> bool:
    # "Known ball coordinates" = non-empty and not a 0xFFF/0xDDD sentinel (i.e. vision reported real coordinates).
    return bool(ball) and ball not in (BALL_NOT_FOUND, BALL_HELD)


def robot_ball_distance(ball):
    # Distance from the ball to this robot (robot-frame origin); returns None instead of
    # raising when the ball is unknown, so callers express "ball not visible" via "if dist is None".
    if not known_robot_ball(ball):
        return None
    try:
        return math.hypot(float(ball[0]), float(ball[1]))
    except Exception:
        return None


def safe_stop(chassis, peripheral=None, position=None) -> None:
    # Safe-stop triple: dribbler off → chassis stop → positioning Stop. Every strategy
    # exit / foul / exception fallback goes through here; each step swallows exceptions so
    # an earlier failure never blocks the remaining cleanup.
    # Arguments are passed duck-typed (real chassis/peripheral/UnitedPosition), keeping zero dependencies.
    if peripheral is not None:
        try:
            peripheral.Dribble(False)
        except Exception:
            pass
    try:
        chassis.stop()
    except Exception:
        pass
    if position is not None:
        try:
            position.Stop()
        except AttributeError:
            # Legacy positioning objects only provide the lowercase stop(): one compatibility fallback.
            try:
                position.stop()
            except Exception:
                pass
        except Exception:
            pass
