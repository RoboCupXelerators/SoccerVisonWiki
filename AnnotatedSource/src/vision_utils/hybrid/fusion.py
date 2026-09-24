# =====================================================================================
# === FILE ROLE ===
#   Fusion core: unifies low-frequency YOLO detections and high-frequency Blob
#   tracking into one stable, smooth ball trajectory; also holds the recent
#   detection caches for chassis/goals, and finally produces the published
#   VisionOutput.
# === POSITION IN SYSTEM ===
#   HybridVision._yolo_loop calls update_yolo(); _tracker_loop calls
#   update_blob(); _output_loop calls output() at output_hz to publish
#   BallPos / MergedChassisList / BlueGoalPos / YellowGoalPos.
# === KEY CONSTANTS ===
#   lost=120ms: no measurement seen beyond this duration counts as lost.
#   object_hold>=0.45s: bbox/target cache lifetime (keeps output "alive" between
#   low-frequency YOLO frames).
#   same_frame=6ms: measurements at the same instant do not drive the filter twice.
#   Stationary threshold 35cm/s: speed below it is zeroed (prevents drift-induced
#   fake velocity).
#   Ball speed cap 420cm/s: anything beyond is clipped as physically impossible.
#   Cross-camera switch penalty 14cm: prevents the ball "teleporting" onto a
#   false detection in another camera's view.
#   Measurement gate allowed=16+360*dt (high confidence >0.98/0.92 can bypass
#   the gate).
#   Blob measurement confidence x0.85: Blob is a color heuristic, inherently less
#   trustworthy than the model, so its weight is reduced during fusion.
# =====================================================================================
#
# Data flow diagram:
#   update_yolo(dets) ──┐  each path runs _choose_ball_detection to pick the ball
#   update_blob(dets) ──┘     │ gating / cross-camera penalty / source discount
#                             ▼
#                  _apply_ball_measurement ──> BallKalman.update + _stabilize_position
#                             │                          + _condition_velocity
#                             ▼
#   _output_loop ──> output(ts) ──> Kalman extrapolation while lost + linear confidence decay ──> VisionOutput
# =====================================================================================
from __future__ import annotations

import math
from typing import Iterable, Optional

from .kalman import BallKalman
from .types import Detection, TrackState, VisionOutput


# ---------------------------------------------------------------------
# FusionEngine: lock-free design - blob/yolo/output belong to three threads, but
# the assembler guarantees that calls to the same FusionEngine are serialized /
# frequency-divided by the pipeline rhythm; internally it does pure computation.
# ---------------------------------------------------------------------
class FusionEngine:
    def __init__(self, lost_ms: float = 120.0, predict_ms: float = 50.0):
        self.lost_seconds = float(lost_ms) / 1000.0
        self.predict_seconds = float(predict_ms) / 1000.0
        # Box cache lifetime: at least 0.30s or 2.5x the lost threshold - at low
        # YOLO frequency the output still "sees" boxes between frames (visual
        # life support), but shorter than the ball trajectory lifetime (the ball
        # is the core target).
        self.box_hold_seconds = max(0.30, self.lost_seconds * 2.5)
        # Target-level cache lifetime: longer, so output does not flicker when
        # output_hz exceeds the detection rate.
        self.object_hold_seconds = max(0.45, self.lost_seconds * 3.0)
        # 6ms: same-frame decision window (YOLO and Blob timestamps nearly identical
        # count as the same instant).
        self.same_frame_seconds = 0.006
        # "Speed" below 35cm/s is mostly measurement noise; judge as stationary
        # outright (velocity zeroed).
        self.stationary_speed_cm_s = 35.0
        # 420cm/s ≈ the speed of a full-power shot; beyond that the measurement is
        # treated as wrong.
        self.max_ball_speed_cm_s = 420.0
        # Cross-camera switch penalty: when the ball is truly kicked away there is
        # multi-frame continuous evidence; a single-frame jump to another camera is
        # more likely a false detection. The penalty makes the fuser prefer staying
        # on the current camera's track.
        self.camera_switch_penalty_cm = 14.0
        # Recent detection caches for the four camera slots (one set each for
        # ball/chassis/goals, with timestamps).
        self.kalman = BallKalman()
        self.track = TrackState()
        self.last_ball_bbox: Optional[tuple[int, int, int, int, int, float]] = None
        self.last_ball_bbox_ts = 0.0
        self.ball_bboxes = [None, None, None, None]
        self.ball_bbox_ts = [0.0, 0.0, 0.0, 0.0]
        self.chassis_positions = []
        self.chassis_positions_ts = 0.0
        self.chassis_bboxes = [None, None, None, None]
        self.chassis_bbox_ts = [0.0, 0.0, 0.0, 0.0]
        self.goal_bboxes = [None, None, None, None]
        self.goal_bbox_ts = [0.0, 0.0, 0.0, 0.0]
        self.blue_goal_pos = None
        self.blue_goal_ts = 0.0
        self.yellow_goal_pos = None
        self.yellow_goal_ts = 0.0

    # Pick the highest-confidence detection by label (optionally by source); used
    # for simple cases such as cache writes.
    @staticmethod
    def _best_detection(detections: Iterable[Detection], label: str, source: str | None = None) -> Optional[Detection]:
        best = None
        for det in detections:
            if det.label != label:
                continue
            if source is not None and det.source != source:
                continue
            if best is None or det.confidence > best.confidence:
                best = det
        return best

    # When multiple cameras see the same chassis at once, merge in descending
    # confidence: duplicates within 18cm keep only the best, avoiding several
    # copies of the same car in the chassis list.
    @staticmethod
    def _dedupe_positions(items: list[tuple[float, float, float]], merge_distance_cm: float = 18.0) -> list[list[float]]:
        merged: list[list[float]] = []
        for x, y, conf in sorted(items, key=lambda item: item[2], reverse=True):
            if any(math.hypot(float(x) - float(old[0]), float(y) - float(old[1])) <= merge_distance_cm for old in merged):
                continue
            merged.append([round(float(x), 2), round(float(y), 2), round(float(conf), 3)])
        return merged

    # Generic "filter by lifetime" cache read: expired slots become None
    # (externally that camera appears to see nothing).
    @staticmethod
    def _recent_values(values: list, timestamps: list[float], now: float, hold_seconds: float) -> list:
        recent = []
        for value, ts in zip(values, timestamps):
            if value is not None and ts > 0.0 and (now - float(ts)) <= hold_seconds:
                recent.append(value)
            else:
                recent.append(None)
        return recent

    # The three below: fetch the "recently still valid" box caches per their own
    # lifetimes.
    def _recent_ball_bboxes(self, timestamp: float) -> list:
        return self._recent_values(self.ball_bboxes, self.ball_bbox_ts, timestamp, self.box_hold_seconds)

    def _recent_chassis_bboxes(self, timestamp: float) -> list:
        return self._recent_values(self.chassis_bboxes, self.chassis_bbox_ts, timestamp, self.object_hold_seconds)

    def _recent_goal_bboxes(self, timestamp: float) -> list:
        return self._recent_values(self.goal_bboxes, self.goal_bbox_ts, timestamp, self.object_hold_seconds)

    def _best_recent_ball_bbox(self, timestamp: float):
        recent = [bbox for bbox in self._recent_ball_bboxes(timestamp) if bbox is not None]
        if not recent:
            return None
        return max(recent, key=lambda bbox: float(bbox[5]))

    # -----------------------------------------------------------------
    # Position smoothing: suppress jitter from measurement noise while keeping
    # real large movements.
    #   - deadband: displacements within YOLO 1.8cm / Blob 2.5cm count as jitter
    #     and are ignored outright. Blob's threshold is wider: the HSV centroid is
    #     noisier than a model box.
    #   - alpha grows with confidence (trusts new measurements more); blob's
    #     baseline alpha is lower (echoing the "blob confidence discount" design).
    #   - A jump >=25cm forces alpha>=0.65: if it was truly kicked, do not dawdle.
    # -----------------------------------------------------------------
    def _stabilize_position(self, x: float, y: float, source: str, confidence: float) -> tuple[float, float]:
        previous = self.track.position_cm
        if previous is None or self.track.last_observed_ts <= 0.0:
            return float(x), float(y)

        dx = float(x) - float(previous[0])
        dy = float(y) - float(previous[1])
        jump = math.hypot(dx, dy)
        # Tiny displacements inside the deadband are swallowed outright (output
        # position frozen, steadier downstream control).
        deadband = 1.8 if source == "yolo" else 2.5
        if jump <= deadband:
            return float(previous[0]), float(previous[1])

        # EMA coefficients: yolo baseline 0.35, blob baseline 0.20, both raised
        # with confidence.
        conf = max(0.0, min(1.0, float(confidence)))
        if source == "yolo":
            alpha = 0.35 + 0.25 * conf
        else:
            alpha = 0.20 + 0.22 * conf
        # Final clamp to [0.18, 0.75]: even at worst 18% response; even at best,
        # never accepted wholesale.
        if jump >= 25.0:
            alpha = max(alpha, 0.65)
        alpha = max(0.18, min(0.75, alpha))
        return float(previous[0]) + dx * alpha, float(previous[1]) + dy * alpha

    # -----------------------------------------------------------------
    # Ball selection: among same-source candidates pick the one that "looks most
    # like a continuation of the current track" (not blindly the top score).
    # Gate radius allowed = 16cm + 360cm/s * dt: candidates too far from the
    # predicted position are likely false detections (spectator clothing, another
    # ball); confidence >0.98 / >0.92 gives two exemption tiers - when the model
    # is very confident, a genuinely large displacement is allowed.
    # -----------------------------------------------------------------
    def _choose_ball_detection(self, detections: list[Detection], source: str) -> Optional[Detection]:
        candidates = [
            det
            for det in detections
            if det.label == "ball" and det.source == source and det.position_cm is not None
        ]
        if not candidates:
            return None

        # No track history yet: no gating reference; take the highest-confidence
        # candidate directly.
        if self.track.position_cm is None or self.track.last_observed_ts <= 0.0:
            return max(candidates, key=lambda det: float(det.confidence))

        best = None
        best_score = float("inf")
        for det in candidates:
            x, y = det.position_cm
            # Use forecast() (does not advance the filter) to get the predicted
            # position at the measurement time as the gating center.
            ref_x, ref_y = self.kalman.forecast(float(det.timestamp))
            jump = math.hypot(float(x) - ref_x, float(y) - ref_y)
            dt = max(0.0, float(det.timestamp) - float(self.track.last_observed_ts))
            age = max(0.0, float(det.timestamp) - float(self.track.last_observed_ts))
            # Gate radius grows with dt: the longer lost, the farther the ball may
            # have rolled, so the gate naturally widens.
            allowed = 16.0 + 360.0 * dt
            # Two-tier hard gating: during a short-loss window up close, an abnormal
            # jump with insufficient confidence -> eliminated outright.
            # (>0.98 exempts both gates, >0.92 exempts the second - a good
            # detection should not be killed by mistake.)
            if age <= self.lost_seconds and jump > allowed * 2.0 and det.confidence < 0.98:
                continue
            if age <= self.lost_seconds and jump > allowed and det.confidence < 0.92:
                continue
            # Scoring: the closer to the prediction the better; confidence converts
            # into a 10cm "distance bonus".
            score = jump - float(det.confidence) * 10.0
            # Cross-camera switch penalty 14cm: the ball teleporting to another
            # camera is most likely a false detection, unless the advantage
            # outweighs the penalty.
            if int(det.camera_index) != int(self.track.camera_index):
                score += self.camera_switch_penalty_cm
            # Blob additionally penalizes low-confidence candidates: blobs with a
            # shape score below 0.55 drop sharply in reliability.
            if source == "blob":
                score += max(0.0, 0.55 - float(det.confidence)) * 25.0
            if score < best_score:
                best = det
                best_score = score
        return best

    # -----------------------------------------------------------------
    # Velocity conditioning: keep the filter velocity consistent with the
    # "difference of smoothed positions", plus physical constraints.
    #   - Mix the smoothed difference with the filter velocity at 0.75/0.25 (the
    #     difference is more direct, the filter smoother).
    #   - Speed below the stationary threshold -> zeroed (a stopped ball should
    #     not keep residual drift velocity).
    #   - Beyond the ball speed cap 420cm/s -> scale back proportionally to the cap.
    #   - Low-confidence blob velocity halved again (geometric noise must not
    #     pollute the velocity estimate).
    # -----------------------------------------------------------------
    def _condition_velocity(
        self,
        previous_pos: tuple[float, float] | None,
        smoothed_pos: tuple[float, float],
        timestamp: float,
        previous_ts: float,
        source: str,
        confidence: float,
    ) -> None:
        vx, vy = self.kalman.velocity
        if previous_pos is not None and previous_ts > 0.0:
            dt = float(timestamp) - float(previous_ts)
            if dt > 1e-3:
                svx = (float(smoothed_pos[0]) - float(previous_pos[0])) / dt
                svy = (float(smoothed_pos[1]) - float(previous_pos[1])) / dt
                vx = vx * 0.25 + svx * 0.75
                vy = vy * 0.25 + svy * 0.75
                smooth_speed = math.hypot(svx, svy)
                if smooth_speed < self.stationary_speed_cm_s:
                    vx, vy = 0.0, 0.0

        speed = math.hypot(float(vx), float(vy))
        if speed < self.stationary_speed_cm_s:
            vx, vy = 0.0, 0.0
        elif speed > self.max_ball_speed_cm_s:
            scale = self.max_ball_speed_cm_s / max(1e-6, speed)
            vx *= scale
            vy *= scale

        if source == "blob" and confidence < 0.55:
            vx *= 0.5
            vy *= 0.5
        self.kalman.set_velocity(vx, vy)

    # -----------------------------------------------------------------
    # Actually "feed" one ball measurement into the filter and track state
    # (shared entry for blob/yolo).
    #   confidence_scale: blob callers pass 0.85 - a color heuristic is inherently
    #   less trustworthy than the model, so it is discounted uniformly before
    #   entering the filter, for a fair comparison with yolo measurements.
    # -----------------------------------------------------------------
    def _apply_ball_measurement(self, det: Detection, source: str, confidence_scale: float = 1.0) -> None:
        if det.position_cm is None:
            return
        x, y = det.position_cm
        ts = float(det.timestamp)
        previous_pos = self.track.position_cm
        previous_ts = float(self.track.last_observed_ts)
        # Out-of-order protection: detections older than the latest measurement by
        # more than 6ms are dropped outright.
        if previous_ts > 0.0 and ts < previous_ts - self.same_frame_seconds:
            return

        confidence = max(0.0, min(1.0, float(det.confidence) * float(confidence_scale)))
        same_frame = previous_ts > 0.0 and ts <= previous_ts + self.same_frame_seconds
        # Same-frame arbitration: when YOLO and Blob report nearly simultaneously,
        # trust the model (blob does not overwrite yolo).
        if same_frame and source == "blob" and self.track.source == "yolo":
            return
        if same_frame and self.kalman.initialized:
            # Same frame and the filter is ready: only a smoothing touch-up, no full
            # measurement update pass.
            sx, sy = self._stabilize_position(float(x), float(y), source, det.confidence)
            self.kalman.set_position(sx, sy)
        else:
            # Normal measurement update: a confidence floor (yolo 0.6 / blob 0.2)
            # keeps one extremely poor measurement from dragging the filter state
            # astray; the smoothed result is then written back to the filter.
            confidence_floor = 0.6 if source == "yolo" else 0.2
            fx, fy = self.kalman.update(float(x), float(y), ts, confidence=max(confidence_floor, confidence))
            sx, sy = self._stabilize_position(fx, fy, source, det.confidence)
            self.kalman.set_position(sx, sy)
            self._condition_velocity(previous_pos, (sx, sy), ts, previous_ts, source, det.confidence)

        # Update the track state: last_observed_ts takes the max to guard against
        # timestamp regression.
        self.track = TrackState(
            position_cm=(sx, sy),
            velocity_cm_s=self.kalman.velocity,
            confidence=confidence,
            source=source,
            last_observed_ts=max(ts, previous_ts),
            last_output_ts=max(ts, previous_ts),
            camera_index=int(det.camera_index),
        )

    # -----------------------------------------------------------------
    # YOLO path entry (low frequency): write caches -> merge chassis -> gated ball
    # selection -> feed the filter.
    # Ball/chassis/goal boxes are cached per camera slot so output() can keep them
    # alive externally between YOLO frames.
    # -----------------------------------------------------------------
    def update_yolo(self, detections: list[Detection]) -> None:
        chassis_positions: list[tuple[float, float, float]] = []
        chassis_seen = False
        batch_ts = max((float(det.timestamp) for det in detections), default=0.0)

        for det in detections:
            cam = int(det.camera_index)
            if det.label == "ball":
                # Ball box cache + global recent ball box (higher confidence or
                # newer wins).
                if 0 <= cam < 4:
                    self.ball_bboxes[cam] = det.as_bbox_tuple()
                    self.ball_bbox_ts[cam] = float(det.timestamp)
                if self.last_ball_bbox is None or det.confidence >= self.last_ball_bbox[5] or float(det.timestamp) > self.last_ball_bbox_ts:
                    self.last_ball_bbox = det.as_bbox_tuple()
                    self.last_ball_bbox_ts = float(det.timestamp)
            elif det.label == "chassis":
                # Chassis: box cache + position collection (deduped/merged later).
                chassis_seen = True
                if 0 <= cam < 4:
                    self.chassis_bboxes[cam] = det.as_bbox_tuple()
                    self.chassis_bbox_ts[cam] = float(det.timestamp)
                if det.position_cm is not None:
                    x, y = det.position_cm
                    chassis_positions.append((float(x), float(y), float(det.confidence)))
            elif det.label in ("blue_goal", "yellow_goal"):
                # Goals: box cache + robot-frame coordinates (for localization/aiming).
                if 0 <= cam < 4:
                    self.goal_bboxes[cam] = det.as_goal_bbox_tuple()
                    self.goal_bbox_ts[cam] = float(det.timestamp)
                if det.position_cm is not None:
                    item = [round(det.position_cm[0], 2), round(det.position_cm[1], 2), float(det.confidence)]
                    if det.label == "blue_goal":
                        self.blue_goal_pos = item
                        self.blue_goal_ts = float(det.timestamp)
                    else:
                        self.yellow_goal_pos = item
                        self.yellow_goal_ts = float(det.timestamp)

        # Chassis list maintenance: no car seen in this batch -> clear actively
        # (stale car positions must not mislead decisions); goals are not cleared
        # this way - goals are fixed landmarks whose positions barely change.
        if chassis_seen:
            self.chassis_positions = self._dedupe_positions(chassis_positions)
            self.chassis_positions_ts = batch_ts
        elif detections and batch_ts > 0.0:
            self.chassis_positions = []
            self.chassis_positions_ts = batch_ts

        # After gated ball selection, feed the filter (yolo measurements get no
        # confidence discount, scale=1.0).
        yolo_ball = self._choose_ball_detection(detections, "yolo")
        if yolo_ball is not None:
            self._apply_ball_measurement(yolo_ball, "yolo", confidence_scale=1.0)

    # -----------------------------------------------------------------
    # Blob path entry (high frequency): ball only. Same cache logic as
    # update_yolo, but feeding the filter uses confidence_scale=0.85 - the blob's
    # shape confidence is discounted across the board: it only verifies
    # "color+shape" and cannot rule out color coincidences (ball socks, shin
    # guards, etc.), while the model has semantic capability, so blob is
    # inherently the junior partner on the fusion scale.
    # -----------------------------------------------------------------
    def update_blob(self, detections: list[Detection]) -> None:
        if not detections:
            return
        for det in detections:
            cam = int(det.camera_index)
            if 0 <= cam < 4:
                self.ball_bboxes[cam] = det.as_bbox_tuple()
                self.ball_bbox_ts[cam] = float(det.timestamp)
            if self.last_ball_bbox is None or det.confidence >= self.last_ball_bbox[5] or float(det.timestamp) > self.last_ball_bbox_ts:
                self.last_ball_bbox = det.as_bbox_tuple()
                self.last_ball_bbox_ts = float(det.timestamp)

        # After gated ball selection, feed the filter; the x0.85 factor is where
        # the "blob measurement confidence discount" lands.
        blob = self._choose_ball_detection(detections, "blob")
        if blob is None or blob.position_cm is None:
            return
        self._apply_ball_measurement(blob, "blob", confidence_scale=0.85)

    # -----------------------------------------------------------------
    # Output side: called once per tick at output_hz, translating the internal
    # state into VisionOutput.
    # While the target is lost, the position is extrapolated via Kalman forecast
    # and confidence decays linearly with lost time - the output "fades" instead
    # of "vanishing suddenly", leaving the decision layer reaction time.
    # -----------------------------------------------------------------
    def output(self, timestamp: float) -> VisionOutput:
        ts = float(timestamp)
        # Each kind of box/position is filtered by its own lifetime (expired ones
        # appear externally as "not visible").
        ball_bboxes = self._recent_ball_bboxes(ts)
        ball_bbox = self._best_recent_ball_bbox(ts)
        chassis_bboxes = self._recent_chassis_bboxes(ts)
        goal_bboxes = self._recent_goal_bboxes(ts)
        chassis_positions = (
            list(self.chassis_positions)
            if self.chassis_positions_ts > 0.0 and (ts - self.chassis_positions_ts) <= self.object_hold_seconds
            else []
        )
        blue_goal = self.blue_goal_pos if self.blue_goal_ts > 0.0 and (ts - self.blue_goal_ts) <= self.object_hold_seconds else None
        yellow_goal = self.yellow_goal_pos if self.yellow_goal_ts > 0.0 and (ts - self.yellow_goal_ts) <= self.object_hold_seconds else None

        # Ball never seen: return only the box caches, do not fabricate a position.
        if self.track.last_observed_ts <= 0.0 or self.track.position_cm is None:
            return VisionOutput(
                timestamp=ts,
                ball_bbox=ball_bbox,
                ball_bboxes=ball_bboxes,
                chassis_positions_cm=chassis_positions,
                chassis_bboxes=chassis_bboxes,
                goal_bboxes=goal_bboxes,
                blue_goal_pos_cm=blue_goal,
                yellow_goal_pos_cm=yellow_goal,
            )

        age = max(0.0, ts - self.track.last_observed_ts)
        # Within the lost window: position = original value (just seen) / hold
        # (stationary) / extrapolate (moving).
        if age <= self.lost_seconds:
            speed = math.hypot(*self.kalman.velocity)
            if age <= 0.002:
                pos = self.track.position_cm
                source = self.track.source
            # A stationary ball needs no extrapolation (it would introduce numerical
            # drift); hold the original position directly.
            elif speed < self.stationary_speed_cm_s:
                pos = self.track.position_cm
                source = "prediction"
            # A moving ball is extrapolated linearly at the current velocity
            # (exactly what the constant-velocity model is good at).
            else:
                pos = self.kalman.forecast(ts)
                source = "prediction"
            # Confidence: no discount within predict_ms; afterwards it decays
            # linearly with age down to at least 5%. The fading output lets
            # downstream distinguish "brief occlusion" from "fully lost".
            if age <= self.predict_seconds:
                conf = max(0.0, min(1.0, self.track.confidence))
            else:
                decay = max(0.0, 1.0 - (age - self.predict_seconds) / max(1e-3, self.lost_seconds - self.predict_seconds))
                conf = max(0.05, self.track.confidence * 0.55 * decay)
        # Beyond the lost window: zero everything; no more publishing the ball from
        # "memory".
        else:
            pos = (0.0, 0.0)
            conf = 0.0
            source = "prediction"

        return VisionOutput(
            ball_pos_cm=(round(float(pos[0]), 2), round(float(pos[1]), 2)) if conf > 0.0 else (0.0, 0.0),
            ball_confidence=round(float(conf), 3),
            ball_source=source,
            ball_bbox=ball_bbox,
            ball_bboxes=ball_bboxes,
            chassis_positions_cm=chassis_positions,
            chassis_bboxes=chassis_bboxes,
            goal_bboxes=goal_bboxes,
            blue_goal_pos_cm=blue_goal,
            yellow_goal_pos_cm=yellow_goal,
            timestamp=ts,
        )
