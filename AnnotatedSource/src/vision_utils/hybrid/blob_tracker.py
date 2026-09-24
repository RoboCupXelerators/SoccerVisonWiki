# =====================================================================================
# === FILE ROLE ===
#   High-frequency HSV blob ball tracker: no neural network; finds the ball with
#   "color thresholding + contour shape priors" at extremely low per-frame cost,
#   able to run full speed on rpi5 at tracker_hz (30Hz).
#   This is the core design of "low-compute platforms use Blob+Kalman instead of
#   pure YOLO": YOLO is accurate but expensive, Blob is cheap but only knows
#   color - let Blob provide high-frequency fine-grained measurements, YOLO
#   correct at low frequency, and Kalman fuse the two; overall compute drops by
#   an order of magnitude with almost no accuracy loss.
# === POSITION IN SYSTEM ===
#   HybridVision._tracker_loop calls track_frame() per camera every tick;
#   when _yolo_loop detects a ball it calls reset_roi() to pull the ROI back
#   near the ball; the produced Detection(source="blob") is handed to
#   FusionEngine.update_blob().
# === KEY CONSTANTS ===
#   HSV thresholds (H:5-15, S:128-255, V:150-255): the narrow hue band of the
#   orange match ball.
#   min_area=80px^2, min_fill_ratio=0.35, max_aspect_ratio=1.9, 3px edge rejection.
#   Confidence = 0.45*fill ratio + 0.35*aspect ratio + 0.20*area (pure shape
#   prior scoring).
#   Physical plausibility gates: robot_x>=-10, |robot_y|<=180, distance<=320cm -
#   blobs projecting outside the field/into the stands are dropped outright,
#   preventing spectator clothing or billboards from being taken for the ball.
# =====================================================================================
#
# Small flow diagram of one Blob tracking frame:
#   frame ──> [ROI? crop a small patch] ──> HSV inRange ──> contour/area filter ──> candidate blobs
#        ──> contact point rebuild (ball bottom occluded by the dribbler) ──> shape confidence scoring ──> physical gates
#        ──> pick the best blob ──> pixel->field->robot frame (cm) ──> Detection(source="blob")
#        └─> ROI follows the ball; on repeated loss clear the ROI and re-search the full frame
# =====================================================================================
from __future__ import annotations

import math
from typing import Callable, Optional

from .roi import RoiState, grow_around_bbox
from .types import Detection
try:
    from vision_utils.ball_geometry import reconstruct_ball_contact_point  # type: ignore
except Exception:  # pragma: no cover
    from ..ball_geometry import reconstruct_ball_contact_point  # type: ignore


# Three kinds of injected callbacks (decoupled from camera calibration and the
# coordinate systems, easy to unit test):
#   pixel_to_cm: image pixel -> field plane coordinate (cm); to_robot_frame:
#   field frame -> robot frame (cm);
#   raw_bbox_to_640: original-resolution box -> 640 inference box (aligned with
#   YOLO's coordinate system).
RobotFrameFn = Callable[[float, float, int], tuple[float, float]]
PixelToCmFn = Callable[[float, float, int], tuple[float, float]]
BBoxTo640Fn = Callable[[tuple[int, int, int, int], tuple[int, ...]], Optional[tuple[int, int, int, int]]]


# ---------------------------------------------------------------------
# BlobTracker: cv2/numpy are injected as parameters (no direct import, easier to
# mock and to trim dependencies).
# roi_scale: ROI magnification relative to the ball; lost_ms: ROI timeout beyond
# which it counts as lost; min_area: minimum candidate blob area (px^2) to
# filter out noise and distant clutter.
# ---------------------------------------------------------------------
class BlobTracker:
    def __init__(
        self,
        cv2_module,
        np_module,
        pixel_to_cm: PixelToCmFn,
        to_robot_frame: RobotFrameFn,
        raw_bbox_to_640: BBoxTo640Fn,
        roi_scale: float = 2.0,
        lost_ms: float = 120.0,
        min_area: float = 80.0,
    ):
        self.cv2 = cv2_module
        self.np = np_module
        self.pixel_to_cm = pixel_to_cm
        self.to_robot_frame = to_robot_frame
        self.raw_bbox_to_640 = raw_bbox_to_640
        self.roi_scale = float(roi_scale)
        self.lost_seconds = float(lost_ms) / 1000.0
        self.min_area = float(min_area)
        self.threshold = (5, 15, 128, 255, 150, 255)
        # The narrow H band (5-15) matches only the orange ball; S>=128 excludes
        # dull gray objects; V>=150 excludes shadows and dark clothing.
        self.min_fill_ratio = 0.35
        # Elongated blobs with aspect ratio >1.9 are mostly field markings/pole-like
        # objects, not the ball.
        self.max_aspect_ratio = 1.9
        # Blobs touching the frame edge are most likely truncated background objects
        # (goal posts, white lines); reject outright.
        self.edge_margin_px = 3
        # One ROI state per camera (up to 4 cameras), independent of each other.
        self._rois = [RoiState() for _ in range(4)]

    # Called by _yolo_loop after YOLO hits the ball: grow an roi_scale-times
    # window around the ball's raw box. From then on Blob only searches inside
    # the window - low-frequency YOLO does the "finding", high-frequency Blob
    # does the "watching".
    def reset_roi(self, detection: Detection) -> None:
        cam = int(detection.camera_index)
        if not (0 <= cam < len(self._rois)):
            return
        if detection.raw_bbox_xyxy is None:
            return
        x1, y1, x2, y2 = detection.raw_bbox_xyxy or detection.bbox_xyxy
        if detection.raw_frame_size is not None:
            frame_width, frame_height = detection.raw_frame_size
        else:
            frame_width, frame_height = x2 + 1, y2 + 1
        frame_width = max(1, int(frame_width))
        frame_height = max(1, int(frame_height))
        self._rois[cam].rect = grow_around_bbox((x1, y1, x2, y2), frame_width, frame_height, self.roi_scale)
        self._rois[cam].last_ts = float(detection.timestamp)
        self._rois[cam].lost_count = 0

    # HSV thresholding + connected component extraction, returns a list of
    # (x, y, w, h, area) candidates.
    # With a ROI only the cropped patch is processed (saves compute), and the
    # coordinates are shifted back by the full-frame offset.
    def _find_blobs(self, frame, roi: Optional[tuple[int, int, int, int]]):
        cv2 = self.cv2
        np = self.np
        offset_x = 0
        offset_y = 0
        src = frame
        if roi is not None:
            x, y, w, h = roi
            src = frame[y : y + h, x : x + w]
            offset_x = x
            offset_y = y
            # Fallback for out-of-bounds/empty ROI: return to the full frame;
            # better a bit slower than dropping frames.
            if src is None or src.size == 0:
                src = frame
                offset_x = 0
                offset_y = 0

        # After binarization only outer contours are taken; those meeting the area
        # bar become candidates (coordinates already converted back to full frame).
        hsv = cv2.cvtColor(src, cv2.COLOR_BGR2HSV)
        lower = np.array((self.threshold[0], self.threshold[2], self.threshold[4]))
        upper = np.array((self.threshold[1], self.threshold[3], self.threshold[5]))
        mask = cv2.inRange(hsv, lower, upper)
        contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        blobs = []
        for contour in contours:
            area = float(cv2.contourArea(contour))
            if area < self.min_area:
                continue
            x, y, w, h = cv2.boundingRect(contour)
            x += offset_x
            y += offset_y
            blobs.append((x, y, w, h, area))
        return blobs

    # Shape confidence scoring: a blob carries no semantic information, so scoring
    # relies only on the geometric prior of "does it look like a ball".
    def _shape_confidence(self, blob, frame_shape) -> float:
        x, y, w, h, area = blob
        bbox_area = float(max(1, w * h))
        if area < self.min_area or bbox_area < self.min_area:
            return 0.0
        # Aspect ratio: a ball is close to 1:1. Bottom occlusion by the dribbler
        # squashes the box, so the hard rejection line is relaxed to 2.4;
        # extreme elongated shapes beyond 2.4 are still rejected as noise
        # (field markings/pole-like objects).
        aspect = max(w, h) / max(1, min(w, h))
        # Allow moderately wide boxes (bottom occlusion by dribbler). Extreme
        # aspect ratios are still rejected as non-ball noise.
        if aspect > max(self.max_aspect_ratio, 2.4):
            return 0.0
        # Fill ratio = contour area / bounding box area: a round ball should be
        # near π/4≈0.785; too low means a broken shape.
        fill = float(area) / bbox_area
        if fill < self.min_fill_ratio:
            return 0.0
        frame_h, frame_w = frame_shape[:2]
        edge = self.edge_margin_px
        if x <= edge or y <= edge or (x + w) >= frame_w - edge:
            return 0.0

        # Three weighted terms: fill ratio weighted highest (the most stable
        # ball-like feature), area as backstop (a distant ball is small but still
        # a ball).
        aspect_score = max(0.0, 1.0 - (aspect - 1.0) / max(0.01, self.max_aspect_ratio - 1.0))
        fill_score = min(1.0, fill / 0.75)
        area_score = min(1.0, math.sqrt(area / max(1.0, self.min_area * 6.0)))
        return float(max(0.0, min(1.0, 0.45 * fill_score + 0.35 * aspect_score + 0.20 * area_score)))

    # Main entry: track one frame of one camera. Returns None with no candidates;
    # otherwise the best Detection.
    def track_frame(self, camera_index: int, frame, timestamp: float) -> Optional[Detection]:
        if frame is None:
            return None
        cam = int(camera_index)
        # ROI not refreshed by YOLO/Blob for more than lost_ms -> the ball is
        # assumed to have left the window; clear it and re-search.
        roi_state = self._rois[cam] if 0 <= cam < len(self._rois) else RoiState()
        if roi_state.rect is not None and (float(timestamp) - roi_state.last_ts) > self.lost_seconds:
            roi_state.clear()

        # If nothing is found inside the ROI, immediately re-search the full frame
        # once: a ball rolling quickly out of the window is not lost.
        blobs = self._find_blobs(frame, roi_state.rect)
        if not blobs and roi_state.rect is not None:
            roi_state.lost_count += 1
            blobs = self._find_blobs(frame, None)

        # Per candidate: rebuild the contact point -> score -> physical gates ->
        # pick the best.
        best = None
        for blob in blobs:
            x, y, w, h, area = blob
            # Contact point rebuild: box center x bottom edge is not the true
            # projection point of the ball on the ground (especially when the
            # bottom is occluded by the dribbler); use the geometric model to
            # rebuild the "ball-ground contact point" from the box and project
            # that for more accurate localization.
            px_x = float(x + w * 0.5)
            bottom_y = float(y + h)
            contact_x, contact_y, geom = reconstruct_ball_contact_point(px_x, bottom_y, w, h)
            conf = self._shape_confidence(blob, frame.shape)
            # Bottom-occluded wide boxes are still valid balls near the dribbler.
            # Wide box with the bottom occluded by the dribbler: the shape score
            # falls short, but geometry confirms the typical "ball against the
            # dribbler" pattern, so keep conf=0.35 to retain tracking (otherwise
            # the ball is lost exactly when it is right up close).
            if conf <= 0.0:
                if geom.get("occlusion") == "bottom" and geom.get("reconstructed"):
                    conf = 0.35
                else:
                    continue
            elif geom.get("reconstructed"):
                conf = max(0.05, conf * 0.95)
            # Physical plausibility gates: the projection must land within the
            # reachable field area (robot frame). This hard-blocks off-field blobs
            # like "spectator clothing/billboards" - however similar the color,
            # they cannot be on the field. robot_x>=-10 allows the ball to roll
            # slightly behind the robot.
            plane_x, plane_y = self.pixel_to_cm(contact_x, contact_y, cam)
            robot_x, robot_y = self.to_robot_frame(float(plane_x), float(plane_y), cam)
            if robot_x < -10.0 or abs(robot_y) > 180.0:
                continue
            dist = float(math.hypot(robot_x, robot_y))
            # Beyond 320cm a ball blob's pixel area is too small and false positives
            # are frequent; leave confirmation to low-frequency YOLO.
            if dist > 320.0:
                continue
            # Preference order: confidence first; on ties prefer the closer one,
            # then the larger area.
            score = (conf, -dist, area)
            if best is None or score > best[0]:
                best = (score, blob, robot_x, robot_y, conf)

        if best is None:
            if 0 <= cam < len(self._rois):
                self._rois[cam].lost_count += 1
            return None

        _, blob, robot_x, robot_y, conf = best
        x, y, w, h, _area = blob
        raw_bbox = (int(x), int(y), int(x + w), int(y + h))
        bbox_640 = self.raw_bbox_to_640((int(x), int(y), int(w), int(h)), frame.shape)
        if bbox_640 is None:
            return None

        if 0 <= cam < len(self._rois):
            frame_h, frame_w = frame.shape[:2]
            # Self-scrolling ROI: the farther the ball, the larger the extra margin
            # (up to 80px), preemptively covering the ball's speed.
            extra = min(80.0, max(0.0, math.hypot(robot_x, robot_y) * 0.08))
            self._rois[cam].rect = grow_around_bbox(raw_bbox, int(frame_w), int(frame_h), self.roi_scale, extra_px=extra)
            self._rois[cam].last_ts = float(timestamp)
            self._rois[cam].lost_count = 0

        # Output: bbox in the 640 frame (consistent with YOLO); position_cm in the
        # robot frame.
        return Detection(
            camera_index=cam,
            label="ball",
            confidence=conf,
            bbox_xyxy=tuple(int(v) for v in bbox_640),
            timestamp=float(timestamp),
            source="blob",
            cls_id=0,
            position_cm=(round(float(robot_x), 2), round(float(robot_y), 2)),
            raw_bbox_xyxy=raw_bbox,
        )
