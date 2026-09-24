"""Rule-based defensive role.

The old defence entrypoint was a blocking loop. This version keeps
one `step()` call as one control tick, so
multi-robot runners can sample traces and stop cleanly.

v5 fix: avoid_wall caches recovery target and exits on arrival or stuck timeout.
"""

# === FILE ROLE ===
# Rule-based defensive role: one file covers both "defender + goalie" (the only file in src
# containing goalie blocking logic).
# One step() call = one 30ms control frame (since v5 the blocking while loop became a
# non-blocking single-frame interface, so multi-robot runners can schedule and sample
# frame by frame). The core is the 10-level priority chain inside step().
# === POSITION IN SYSTEM ===
# Called by: the runner/main loop (DefenceStep once per frame; one process per robot,
# systemd autostart at boot).
# It calls: UnitedPosition (pose / ball coordinates / ball landing prediction / go-to /
#   safe projection), chassis, peripheral (kick / dribbler), BasicFuc.lockball (ball grab),
#   strategy_tools (sentinels and utilities).
# === KEY CONSTANTS ===
# Blocking line 58cm in front of the goal line (guard_x_cm); intercept stance 34cm behind
# the ball (intercept_offset_cm); challenge when ball distance <=88cm (chase_distance_cm);
# clear-kick cooldown 0.8s; stuck detection 1.5s / movement <3cm; out-of-bounds recovery
# gate 30cm; ball landing prediction horizon 0.45s / stale after 0.30s / min ball speed 18cm/s.

from __future__ import annotations

from dataclasses import dataclass
import time

from BasicFuc import lockball
from LunaPre import Settings, UnitedPosition, chassis, logger, peripheral
from LunaPre.strategy_tools import (
    BALL_HELD,
    BALL_NOT_FOUND,
    angle_error_deg,
    clamp,
    distance,
    safe_stop,
    valid_pose,
)


def choose_defence_cover(ball_field, attack_dir: float, field_short: float = 200.0):
    """Pick the goalie cover point for direct, wall, and sideline shots."""
    # Goalie cover point (pure geometry helper, reused by the step() fallback and deep guard).
    # Behavior: classifies the cover point into three cases by the ball's lateral position —
    # sideline angle shot / frontal direct shot / middle wall shot.
    # Args: ball_field is the ball's field coordinates [x,y]; attack_dir is the attack
    #       direction (±1); field_short is the field short side (200cm). Returns
    #       (state name, guard_x, cover_y).

    if not ball_field or len(ball_field) < 2:
        return "", 0.0, 0.0

    by = float(ball_field[1])
    attack_dir = 1.0 if float(attack_dir) >= 0 else -1.0
    guard_x = -attack_dir * 58.0  # Blocking line: 58cm in front of own goal line (goal sits on the -attack_dir side)
    max_y = min(float(field_short) / 2.0 - 32.0, 58.0)  # Lateral cap: keep >=32cm from the sideline and <=58cm

    # The closer the ball is to the sideline, the more oblique the shot angle;
    # shift the cover point outward toward the near-post side.
    if abs(by) >= 45.0:  # Sideline ball: scale y by 0.85 outward to cover the shot line
        return "cover_sideline_shot", guard_x, clamp(by * 0.85, -max_y, max_y)
    if abs(by) <= 18.0:  # Frontal ball: track the ball in small steps (0.5x, clamped ±22), hold the middle to block straight shots
        return "cover_direct_shot", guard_x, clamp(by * 0.5, -22.0, 22.0)
    if by > 0.0:  # Middle zone: wall position ±36, blocking the near-post side
        return "cover_wall_shot", guard_x, min(max_y, 36.0)
    return "cover_wall_shot", guard_x, max(-max_y, -36.0)


# All tunable defence parameters (frozen to prevent runtime mutation; tuned for a
# 260×200cm field at 30ms/frame).
@dataclass(frozen=True)
class DefenceConfig:
    loop_dt: float = 0.03  # control period 30ms/frame
    log_every_s: float = 0.7  # log rate limit for unchanged state, prevents spam
    guard_x_cm: float = 58.0  # goalie guard point: 58cm in front of the goal line
    guard_y_cm: float = 0.0  # guard point lateral position (goal line midpoint)
    intercept_offset_cm: float = 34.0  # intercept stance: stand 34cm behind the ball (own side)
    chase_distance_cm: float = 88.0  # enter challenge/press range only when ball distance <=88cm
    chase_progress_cm: float = 10.0  # intercept only while ball progress <=10cm (ball not deep in opponent half)
    chase_retreat_cm: float = -20.0  # still allow pressing when the ball retreats to within 20cm of own side
    hold_speed_gain: float = 1.25  # speed gain for returning/guarding go-to moves
    intercept_speed_gain: float = 2.05  # speed gain for intercept/press/cover go-to moves
    recovery_speed_gain: float = 1.2  # speed gain for out-of-bounds recovery go-to
    clear_cooldown_s: float = 0.8  # ShootBall cooldown for clearing (real coil takes ~0.3s to charge)
    attack_direction: float = 0.0  # manual attack direction; 0=auto (always +1 on real robot)
    stuck_timeout_s: float = 1.5  # stuck detection time window
    stuck_move_cm: float = 3.0  # movement <3cm within 1.5s means stuck, give up recovery
    wall_margin_cm: float = 30.0  # trigger out-of-bounds recovery only when <30cm from the boundary (gate)
    predict_ball_horizon_s: float = 0.45  # ball landing prediction lookahead 0.45s
    predict_ball_max_age_s: float = 0.30  # velocity data older than 0.30s is stale, fall back to current coordinates
    predict_ball_min_speed_cm_s: float = 18.0  # no prediction when ball speed <18cm/s (slow balls use current coordinates)


class RuleDefenceStrategy:
    """Conservative defender: guard own box, challenge danger balls, clear if held."""
    # Conservative defensive state machine: hold own box → challenge dangerous balls → clear when holding.
    # step() is the only control entry; it dispatches via a 10-level priority chain (see step() comments).

    def __init__(self, config: DefenceConfig | None = None):
        # Init: store config; precompute own goal x, clear aim x, and the home guard point;
        # _last_clear_ts=-999 ensures the first held-ball clear can kick immediately (no cooldown).
        self.cfg = config or DefenceConfig()
        self.state = "boot"  # state machine label, for log observation only
        self._last_log_ts = 0.0
        self._last_logged_state = None
        self._last_dribble = None  # None=dribbler command never sent yet
        self._last_clear_ts = -999.0  # tiny value: first-frame clear is not cooldown-limited

        # v5: avoid_wall recovery state
        self._recovery_target: list[float] | None = None
        self._recovery_arrived = False
        self._recovery_start_ts: float | None = None
        self._recovery_start_pose: list[float] | None = None

        self.field_long = float(getattr(Settings.Bounds, "Long", 260))
        self.field_short = float(getattr(Settings.Bounds, "Short", 200))
        self.attack_dir = self._resolve_attack_direction()
        self.own_goal_x = -self.attack_dir * self.field_long / 2.0  # own goal line x
        self.clear_x = self.attack_dir * (self.field_long / 2.0 - 20.0)  # clear aim point: middle of the opponent end line, 20cm in front
        # Home guard point: guard_x in front of the goal line, facing the opponent half;
        # project into the safe area before storing.
        self.home = self._project_target(
            [
                -self.attack_dir * abs(self.cfg.guard_x_cm),
                self.cfg.guard_y_cm,
                0.0 if self.attack_dir > 0 else 180.0,
            ]
        )

    def _resolve_attack_direction(self) -> float:
        # Attack direction resolution: manual config takes priority over auto detection.
        # Real robot is always +1 (attacking +X); only SIM with RobotId>=3 returns -1
        # (for reversed-direction practice in the simulator); any failure falls back to +1.
        if self.cfg.attack_direction > 0:
            return 1.0
        if self.cfg.attack_direction < 0:
            return -1.0

        try:
            bit_mode = str(getattr(Settings.RoboInfo, "Bit", "")).upper()
            robot_id = int(getattr(getattr(Settings, "Sim", object()), "RobotId", getattr(Settings.RoboInfo, "number", 1)))
            if bit_mode == "SIM" and robot_id >= 3:
                return -1.0
        except Exception:
            pass
        return 1.0

    def step(self) -> None:
        # Main control entry (one frame every 30ms). Priority chain:
        # (1) out-of-bounds recovery (2) ball invisible → hold goal line (3) held-ball clear (4)(5) dead-ball goal cover
        # (6) contested blocking (7) near-ball challenge (8) press (9) intercept (10) fallback goalie cover.
        # Principle: handle safety first (possible out-of-bounds / stuck), then the ball.
        pose = UnitedPosition.FieldRobotPose()

        # 1. Boundary recovery has priority over all ball behavior.
        # Keep the selected recovery target stable until arrival or stuck timeout.
        if self._recovery_target is not None and not self._recovery_arrived:
            if self._recovery_is_stuck(pose):
                self._reset_recovery()
                self._hold_home()
                return

            arrived = UnitedPosition.Pos2Pos(self._recovery_target, self.cfg.recovery_speed_gain)
            if arrived:
                self._reset_recovery(arrived=True)
            self._set_state("avoid_wall")
            self._set_dribble(False)
            return

        safe_target = self._project_recovery_pose(pose)
        if safe_target is not None:
            self._recovery_target = safe_target
            self._recovery_arrived = False
            self._recovery_start_ts = time.time()
            self._recovery_start_pose = list(pose) if valid_pose(pose) else None
            self._set_state("avoid_wall")
            self._set_dribble(False)
            UnitedPosition.Pos2Pos(safe_target, self.cfg.recovery_speed_gain)
            return

        # 2. Ball state decides the defensive mode.
        ball = UnitedPosition.RobotBallPos()
        if ball == BALL_NOT_FOUND:
            # (2) Ball invisible: hold the goal line, never wander off chasing the ball (keep the goalie spot).
            self._hold_home()
            return

        if ball == BALL_HELD:
            # (3) This robot holds the ball: clear immediately (see _clear_ball).
            self._clear_ball(pose)
            return

        # 3. Visible loose ball: challenge danger, otherwise intercept lane or hold.
        ball_field = UnitedPosition.FieldBallPos()
        if not valid_pose(pose) or ball_field in [BALL_NOT_FOUND, BALL_HELD]:
            self._hold_home()
            return

        ball_distance = distance(ball, [0, 0])  # robot-frame distance from ball to this robot
        defence_ball_field = self._predicted_defence_ball(ball_field)  # prefer the 0.45s landing prediction
        ball_progress = self.attack_dir * float(defence_ball_field[0])  # ball's attack progress: >0 means the ball is in the opponent half
        enemies = self._field_enemies()
        contested_ball = self._enemy_near_ball(ball_field, enemies)  # enemy within 48cm of the ball counts as contested
        central_ball = abs(float(defence_ball_field[1])) <= min(self.field_short / 2.0 - 40.0, 58.0)  # whether the ball is in the central corridor
        deep_guard = abs(self.cfg.guard_x_cm) >= 68.0  # layered covering enabled when configured as deep goalie mode (guard_x>=68)

        if self._own_goal_mouth_dead_ball(ball_field):
            # (4) Dead ball dead-center in front of the goal mouth (most dangerous): hold the covering line at (±58, ∓30).
            target = self._goal_mouth_dead_ball_cover_target(ball_field)
            self._set_state("cover_goal_mouth_dead_ball")
            self._set_dribble(False)
            UnitedPosition.Pos2Pos(target, self.cfg.hold_speed_gain)
            return

        if self._wide_own_goal_dead_ball(ball_field):
            # (5) Wide dead ball: fall back to (guard_x, ball_y*0.28); prioritize the middle, do not chase the sideline.
            target = self._wide_dead_ball_cover_target(ball_field)
            self._set_state("cover_wide_dead_ball")
            self._set_dribble(False)
            UnitedPosition.Pos2Pos(target, self.cfg.hold_speed_gain)
            return

        if deep_guard:
            state, target = self._deep_guard_cover_target(defence_ball_field)
            if state:
                self._set_state(state)
                self._set_dribble(False)
                UnitedPosition.Pos2Pos(target, self.cfg.hold_speed_gain)
                return

        if contested_ball and ball_distance <= self.cfg.chase_distance_cm * 1.75:
            # (6) Enemy contesting beside the ball: block the shot line from 62cm behind the ball
            # instead of grabbing, to avoid head-on contact turning into a pushing foul
            # (see the opposite-shoulder stance in _pressure_target).
            target = self._pressure_target(defence_ball_field, contested=True)
            self._set_state("block_contested_ball")
            self._set_dribble(False)
            UnitedPosition.Pos2Pos(target, self.cfg.intercept_speed_gain)
            return

        # Close loose balls should be challenged instead of waiting on the
        # goal line; otherwise the attacker gets repeated free direct shots.
        if ball_distance <= min(self.cfg.chase_distance_cm, 42.0) and (central_ball or not contested_ball):
            # (7) Ball within 42cm (and central or uncontested): challenge directly.
            # Waiting on the goal line would gift the opponent repeated free direct shots; go active.
            self._set_state("challenge_ball")
            lockball.LockBallSlip()
            return

        # If the ball is still too far to grab, step forward onto the
        # goal-ball lane. This makes 1v1 defence apply pressure at midfield.
        if ball_distance <= self.cfg.chase_distance_cm * 1.55 and ball_progress >= self.cfg.chase_retreat_cm:
            # (8) Ball close but not grabbable yet: press to 62cm behind the ball to cut off the shot lane, applying 1v1 pressure at midfield.
            target = self._pressure_target(defence_ball_field)
            self._set_state("press_ball")
            self._set_dribble(False)
            UnitedPosition.Pos2Pos(target, self.cfg.intercept_speed_gain)
            return

        # Ball near midfield and close enough: occupy the defensive lane.
        if ball_distance <= self.cfg.chase_distance_cm and ball_progress <= self.cfg.chase_progress_cm:
            # (9) Ball in own half and close enough: stand 34cm behind the ball to occupy the defensive lane and prepare the intercept.
            target = self._intercept_target(defence_ball_field)
            self._set_state("intercept_lane")
            self._set_dribble(False)
            UnitedPosition.Pos2Pos(target, self.cfg.intercept_speed_gain)
            return

        # (10) Fallback: none of the above matched → use the goalie cover point from choose_defence_cover.
        state, target = self._cover_shot_target(defence_ball_field)
        if state:
            self._set_state(state)
            self._set_dribble(False)
            UnitedPosition.Pos2Pos(target, self.cfg.intercept_speed_gain)
            return

        self._hold_home()

    def _hold_home(self) -> None:
        # Goal-line guard point: safe stance for abnormal states such as invisible ball / invalid pose.
        self._set_state("hold_home")
        self._set_dribble(False)
        UnitedPosition.Pos2Pos(self.home, self.cfg.hold_speed_gain)

    def _clear_ball(self, pose: list | tuple | None) -> None:
        # (3) Clear: dribbler at 0.65 medium-strong suction; first align the body to [clear_x, 0]
        # (middle of the opponent end line). Only drive straight at 0.82m/s + ShootBall when
        # heading error <10°; with a large error just align without kicking, to avoid kicking
        # toward the own goal or whiffing and losing possession. ShootBall: 0.3s hardware cooldown, 0.8s in code.
        self._set_state("clear_ball")
        self._set_dribble(0.65)

        if not valid_pose(pose):
            lockball.LockBallSlip()
            return

        target_yaw = UnitedPosition.Pos2Angle([pose[0], pose[1]], [self.clear_x, 0.0]) % 360.0
        lockball.LockBallSlip()
        yaw = float(chassis.GetYaw())
        yaw_err = angle_error_deg(yaw, target_yaw)
        if abs(yaw_err) < float(getattr(Settings.Motion, "ErrorRange", 10)):  # kick only when alignment error <10°
            chassis.RobotMoveVector(0.82, 0, 0)  # 0.82m/s uses momentum to carry the ball out before kicking
            if time.time() - self._last_clear_ts >= self.cfg.clear_cooldown_s:
                peripheral.ShootBall()
                self._last_clear_ts = time.time()
        else:
            chassis.FieldMoveVector(0, 0, target_yaw, KpW=0.65)

    def _intercept_target(self, ball_field: list | tuple) -> list[float]:
        # (9) Intercept point: stand 34cm behind the ball (own side), y converged to 0.75x the
        # ball's y (yielding toward the middle), heading closed-loop onto the ball; progress
        # floor pushed down to guard_x-8cm so the robot always stays between goal and ball.
        ball_progress = self.attack_dir * float(ball_field[0])
        guard_progress = -abs(self.cfg.guard_x_cm)
        target_progress = min(guard_progress, ball_progress - abs(self.cfg.intercept_offset_cm))
        target_progress = max(target_progress, -abs(self.cfg.guard_x_cm) - 8.0)

        max_y = min(self.field_short / 2.0 - 32.0, 58.0)
        target_y = clamp(float(ball_field[1]) * 0.75, -max_y, max_y)
        target_x = self.attack_dir * target_progress
        target_yaw = UnitedPosition.Pos2Angle([target_x, target_y], [float(ball_field[0]), float(ball_field[1])]) % 360
        return self._project_target([target_x, target_y, target_yaw])

    def _predicted_defence_ball(self, ball_field: list | tuple) -> list[float]:
        # Replace the ball's current coordinates with the short-horizon landing prediction
        # from EMA velocity (0.45s lookahead) to pre-position. Invalid prediction / stale
        # data / slow ball / any exception all fall back to current coordinates: defence
        # prefers to stay conservative.
        try:
            prediction = UnitedPosition.PredictBallLanding(
                field_ball_pos=ball_field,
                horizon_s=self.cfg.predict_ball_horizon_s,
                max_age_s=self.cfg.predict_ball_max_age_s,
                min_speed_cm_s=self.cfg.predict_ball_min_speed_cm_s,
            )
        except Exception:
            return [float(ball_field[0]), float(ball_field[1])]

        if not isinstance(prediction, dict) or not prediction.get("valid", False):
            return [float(ball_field[0]), float(ball_field[1])]

        field_pos = prediction.get("field_pos")
        if not field_pos or field_pos in (BALL_NOT_FOUND, BALL_HELD) or len(field_pos) < 2:
            return [float(ball_field[0]), float(ball_field[1])]
        try:
            return [float(field_pos[0]), float(field_pos[1])]
        except Exception:
            return [float(ball_field[0]), float(ball_field[1])]

    def _field_enemies(self) -> list:
        try:
            enemies = UnitedPosition.FieldChassisPos()
        except Exception:
            return []
        return enemies if isinstance(enemies, list) else []

    def _enemy_near_ball(self, ball_field: list | tuple, enemies: list) -> bool:
        # Contested check: enemy within 48cm of the ball counts as contested. The threshold
        # is deliberately generous — reacting only when the enemy truly reaches the ball
        # would let our own press crowd into the same lane and cause a pushing foul.
        for enemy in enemies or []:
            if not enemy or len(enemy) < 2:
                continue
            # Treat an attacker who is closing on the ball as contested before
            # body contact. Waiting for a 30 cm overlap made R3 press into the
            # same lane, then trigger pushing during 1v2 starts.
            if distance([float(enemy[0]), float(enemy[1])], ball_field) <= 48.0:
                return True
        return False

    def _wide_own_goal_dead_ball(self, ball_field: list | tuple) -> bool:
        # (5) Wide dead-ball check: ball hugging the own end line (within 34cm) and laterally 28~64cm from the sideline.
        own_goal_progress = -self.attack_dir * float(ball_field[0])
        wide_y = abs(float(ball_field[1])) >= min(self.field_short / 2.0 - 28.0, 64.0)
        deep_x = own_goal_progress >= self.field_long / 2.0 - 34.0
        return bool(deep_x and wide_y)

    def _own_goal_mouth_dead_ball(self, ball_field: list | tuple) -> bool:
        # (4) Goal-mouth dead-ball check: ball hugging the own end line (within 34cm) with |y|<=34 (straight in front of goal).
        own_goal_progress = -self.attack_dir * float(ball_field[0])
        central_y = abs(float(ball_field[1])) <= 34.0
        deep_x = own_goal_progress >= self.field_long / 2.0 - 34.0
        return bool(deep_x and central_y)

    def _goal_mouth_dead_ball_cover_target(self, ball_field: list | tuple) -> list[float]:
        # (4) Goal-mouth cover stance (±58, ∓30): 58cm in front of the goal line, 30cm on
        # the side opposite to the ball's half; blocks the near corner while leaving no gap
        # for the opponent to chip toward the far corner; heading aimed at the dead ball.
        guard_x = -self.attack_dir * min(abs(self.cfg.guard_x_cm), 58.0)
        ball_y = float(ball_field[1])
        target_y = -30.0 if ball_y >= 0.0 else 30.0  # opposite side of the ball: shut down the shot line
        target_yaw = UnitedPosition.Pos2Angle([guard_x, target_y], [float(ball_field[0]), ball_y]) % 360
        return self._project_target([guard_x, target_y, target_yaw])

    def _wide_dead_ball_cover_target(self, ball_field: list | tuple) -> list[float]:
        # (5) Wide dead-ball stance (guard_x, ball_y*0.28): only a slight offset toward the
        # ball side (clamped ±24); rather concede the sideline than leave the middle of the goal line.
        guard_x = -self.attack_dir * min(abs(self.cfg.guard_x_cm), 58.0)
        target_y = clamp(float(ball_field[1]) * 0.28, -24.0, 24.0)
        target_yaw = UnitedPosition.Pos2Angle([guard_x, target_y], [float(ball_field[0]), float(ball_field[1])]) % 360
        return self._project_target([guard_x, target_y, target_yaw])

    def _pressure_target(self, ball_field: list | tuple, *, contested: bool = False) -> list[float]:
        # (6)(8) Pressure stance: from max(62, 34+24)=62cm behind the ball, x clamped within
        # guard_x±16/18, always staying on the own-goal side. Deliberately not hugging the
        # ball: body contact would turn into a pushing reset.
        ball_progress = self.attack_dir * float(ball_field[0])
        # Keep contested-ball defence on the goal side of the ball. With the
        # current ball friction, a close pressure target turns into a pushing
        # reset instead of a useful block.
        offset = max(62.0, abs(self.cfg.intercept_offset_cm) + 24.0)
        target_progress = ball_progress - offset
        target_progress = clamp(target_progress, -abs(self.cfg.guard_x_cm) - 16.0, abs(self.cfg.guard_x_cm) - 18.0)

        max_y = min(self.field_short / 2.0 - 34.0, 54.0)
        ball_y = float(ball_field[1])
        if contested and abs(ball_y) <= 28.0:
            # Do not stand directly behind a contested central ball: the goal-box
            # projection pulls the defender to x~=52, so a same-lane target turns
            # into a pushing call. Use the opposite shoulder to block without ramming.
            # For a contested central ball never stand directly behind it: the goal-box
            # projection pulls the robot to x≈52 and a same-lane target always collides.
            # Stand at the "opposite shoulder" ±44 instead: blocks the lane at an angle
            # without ramming the ball.
            side = -1.0 if ball_y > 0.0 else 1.0
            target_y = side * 44.0
        else:
            target_y = clamp(ball_y * 0.70, -max_y, max_y)
        target_x = self.attack_dir * target_progress
        target_yaw = UnitedPosition.Pos2Angle([target_x, target_y], [float(ball_field[0]), float(ball_field[1])]) % 360
        return self._project_target([target_x, target_y, target_yaw])

    def _cover_shot_target(self, ball_field: list | tuple):
        # (10) Fallback cover: directly reuse the classification from the pure function
        # choose_defence_cover, then add a ball-facing yaw and project into the safe area.
        state, target_x, target_y = choose_defence_cover(ball_field, self.attack_dir, self.field_short)
        if not state:
            return "", None
        target_yaw = UnitedPosition.Pos2Angle([target_x, target_y], [float(ball_field[0]), float(ball_field[1])]) % 360
        return state, self._project_target([target_x, target_y, target_yaw])

    def _deep_guard_cover_target(self, ball_field: list | tuple):
        # Deep goalie cover: if the cover point sits too deep inside the penalty box,
        # ProjectSafePose pushes it back and instead shoves the goalie into the driving
        # lane. Force the point back onto the guard_x=58 blocking line; for frontal shots
        # (cover_direct_shot) shift laterally to ±34 on the opposite side of the ball,
        # otherwise compress y.
        state, target = self._cover_shot_target(ball_field)
        if not state or target is None:
            return state, target

        # Staying too deep inside the goal/penalty mouth makes ProjectSafePose
        # push the goalie back into the lane. Keep the layered guard outside
        # that restricted box, and separate it laterally from the ball carrier.
        guard_x = -self.attack_dir * min(abs(self.cfg.guard_x_cm), 58.0)
        max_y = min(self.field_short / 2.0 - 38.0, 46.0)
        ball_y = float(ball_field[1])
        if state == "cover_direct_shot":
            target_y = -34.0 if ball_y > 0.0 else 34.0
        else:
            target_y = clamp(float(target[1]) * 0.82, -max_y, max_y)
        target_yaw = UnitedPosition.Pos2Angle([guard_x, target_y], [float(ball_field[0]), float(ball_field[1])]) % 360
        return state, self._project_target([guard_x, target_y, target_yaw])

    def _recovery_is_stuck(self, pose: list | tuple | None) -> bool:
        # Stuck detection: recovery running longer than 1.5s with movement still <3cm →
        # considered stuck (e.g. pinned by a wall or another robot); the caller gives up
        # recovery and returns home instead, avoiding an endless recovery loop.
        if self._recovery_start_ts is None or self._recovery_start_pose is None:
            return False
        if time.time() - self._recovery_start_ts <= self.cfg.stuck_timeout_s:
            return False
        if not valid_pose(pose) or not valid_pose(self._recovery_start_pose):
            return False
        return distance(pose, self._recovery_start_pose) < self.cfg.stuck_move_cm

    def _reset_recovery(self, *, arrived: bool = False) -> None:
        # Clear the recovery state machine (called on arrival or when giving up).
        self._recovery_target = None
        self._recovery_arrived = arrived
        self._recovery_start_ts = None
        self._recovery_start_pose = None

    def _project_recovery_pose(self, pose: list | tuple | None):
        # (1) Out-of-bounds recovery entry: pre-check with "<30cm from the boundary" first,
        # and only then call ProjectSafePose. Pitfall: ProjectSafePose's penalty-box check
        # is over-aggressive and false-positives on legitimate defensive spots like x=-67,
        # y=50; calling it unconditionally every frame would push the goalie off the
        # defensive spot, so the boundary gate is required.
        if not valid_pose(pose):
            return None
        # Only trigger ProjectSafePose when truly near field boundary.
        # ProjectSafePose's goal-box check is too aggressive for defensive
        # positions (e.g. x=-67, y=50 triggers a false positive), so we
        # gate it with a simple boundary proximity check first.
        x, y = float(pose[0]), float(pose[1])
        half_long = self.field_long / 2.0
        half_short = self.field_short / 2.0
        margin = max(20.0, float(self.cfg.wall_margin_cm))
        near_boundary = abs(x) > (half_long - margin) or abs(y) > (half_short - margin)
        if not near_boundary:
            return None
        try:
            return UnitedPosition.ProjectSafePose(pose)
        except Exception:
            return None

    def _project_target(self, target: list[float]) -> list[float]:
        # Safe projection fallback for targets: on projection failure/exception return the
        # target as-is; never stop just because projection crashed.
        try:
            projected = UnitedPosition.ProjectSafePose(target)
        except Exception:
            projected = None
        return projected if projected is not None else target

    def _set_state(self, state: str) -> None:
        # State recording + rate-limited logging: log immediately on state change, otherwise once every 0.7s.
        self.state = state
        now = time.time()
        if state != self._last_logged_state or now - self._last_log_ts >= self.cfg.log_every_s:
            logger.info("[defence] state={}", state)
            self._last_logged_state = state
            self._last_log_ts = now

    def _set_dribble(self, status) -> None:
        # Dribbler debounce: skip sending when unchanged, avoiding redundant peripheral serial writes every frame.
        if self._last_dribble == status:
            return
        peripheral.Dribble(status)
        self._last_dribble = status

    def stop(self) -> None:
        # Exit cleanup: dribbler off + chassis stop + positioning Stop (see strategy_tools.safe_stop).
        safe_stop(chassis, peripheral, UnitedPosition)


_defence_strategy = None  # module-level singleton: keeps the state machine across frames; the runner just calls it per frame


def DefenceStep() -> None:
    """Legacy non-blocking defence entry: called once per tick."""
    # Lazy construction: RuleDefenceStrategy is created on the first frame,
    # then the same instance is reused.

    global _defence_strategy
    if _defence_strategy is None:
        _defence_strategy = RuleDefenceStrategy()
    _defence_strategy.step()


def DefenceStop() -> None:
    global _defence_strategy
    if _defence_strategy is not None:
        _defence_strategy.stop()
        _defence_strategy = None


def main() -> None:
    # Standalone entry: while True at 30ms/frame; finally ensures DefenceStop also runs on Ctrl+C/exceptions.
    try:
        while True:
            DefenceStep()
            time.sleep(_defence_strategy.cfg.loop_dt if _defence_strategy else DefenceConfig().loop_dt)
    finally:
        DefenceStop()


if __name__ == "__main__":
    main()
