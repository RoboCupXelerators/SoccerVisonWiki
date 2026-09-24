# ============================================================
# === FILE ROLE ===
# Unified facade for vision post-processing + standalone vision process entry.
# UnitedVision takes the Ball/Goal/Chassis detection queues produced by the
# various detection backends (AI=Hailo YOLO / HV=hybrid fusion / BB=blob) and
# processes them into positions in the robot frame (x_forward/y_left, unit cm)
# for direct use by the strategy layer.
# When run directly as a script it becomes a UDP vision service: at 100Hz it
# sends pickled {ball_pos, chassis_pos, blue_goal, yellow_goal,
# goal_bboxes} to 127.0.0.1:5005, where the strategy process Positions listens.
# === POSITION IN SYSTEM ===
# 4x USB cameras (PreProcess reads frames, ports 0=back 2=left 4=front 6=right)
#   → detection backend threads (ArisuIntelligence etc., output bboxes in 640×640 space)
#   → BallQueue / GoalQueue / ChassisQueue
#   → post-processing in this file: Pixel2CM (calibrated homography projection) →
#     camera frame → robot frame → multi-camera fusion clustering → UDP send → strategy process.
# === KEY CONSTANTS ===
# BALL_NOT_FOUND = [0xFFF, 0xFFF]  sentinel for ball lost (agreed with the strategy side)
# BALL_HELD      = [0xDDD, 0xDDD]  sentinel for ball held in the dribbler
# ball_hold_seconds = 0.25s        hold window for lost-ball coordinates (avoids detection flicker)
# BallDiameterCM = 4.2             ball diameter (cm)
# ChassisWidthCM = 18.0            opponent chassis width (cm)
# ChassisMergeDistanceCM = 14.0    merge radius for multi-camera chassis observations (cm)
# MaxVisibleChassis = 3            max opponent chassis visible on the field
# BlueGoalWidthCM = 90.0 / GoalHeightCM = 18.0   goal dimensions (cm)
# EnableBBoxDistanceEstimate = False  bbox-size distance estimation off by default
# === METHOD MAP ===
# __init__            initializes caches/constants/calibration, starts consumer threads per backend type
# reload_calibration  loads CalibrationData{port}.npz projectors per camera port
# close               stops threads and releases resources
# Pixel2CM / CM2Pixel pixel ↔ camera mount-plane ground coordinates (calibrated projection, cm)
# _camera_direction   camera port → mounting direction (back/left/front/right)
# _to_robot_frame     camera-plane coordinates → robot-frame isometric axis transform
# _merge_chassis_observations  union-find clustering fusing multi-camera chassis observations
# ChassisDetection / GoalDetection / BallDetection  the three queue consumer threads
# GetBallPos / GetBallPosRaw / GetBallPixelPoint    ball position getters
# GetGoalsPos / GetBlueGoalPos / GetYellowGoalPos   goal getters
# GetGoalBBoxes / GetGoalBBox                       goal bbox getters
# GetChassisPos / GetChassisBBox(es)                chassis getters
# BallBBoxUpdate / ChassisBBoxUpdate / GoalBBoxUpdate  pull the detector's latest bboxes
# Get*DistanceEstimate(s)  bbox-size distance estimation (off by default, always returns None/all-None)
# ============================================================
import threading
import math
import numpy as np
import cv2
import time
import sys
from pathlib import Path

BALL_NOT_FOUND = [0xFFF, 0xFFF]  # matches LunaPre.strategy_tools.BALL_NOT_FOUND
BALL_HELD = [0xDDD, 0xDDD]  # matches LunaPre.strategy_tools.BALL_HELD

try:
    from vision_utils.ball_geometry import reconstruct_ball_contact_point  # type: ignore
except Exception:  # pragma: no cover
    try:
        from .ball_geometry import reconstruct_ball_contact_point  # type: ignore
    except Exception:  # pragma: no cover
        from src.vision_utils.ball_geometry import reconstruct_ball_contact_point  # type: ignore

# When run directly as a script (python Vision.py), add src/ and the repo root
# to sys.path so sibling modules in the same package can be imported.
if __package__ in (None, ""):
    _SRC_DIR = Path(__file__).resolve().parents[1]
    _REPO_ROOT = _SRC_DIR.parent
    for _path in (str(_SRC_DIR), str(_REPO_ROOT)):
        if _path not in sys.path:
            sys.path.insert(0, _path)

# Vision configuration is shared with the selected backend and preprocessing
# stack. Runtime data/log ownership remains in ReasonData.
# The multiple try/except imports below support two run modes: in-package relative import / direct script execution.
try:
    from vision_utils.merged_settings import Settings  # type: ignore
except Exception:  # pragma: no cover
    from src.vision_utils.merged_settings import Settings  # type: ignore

try:
    from vision_utils import Detect_Method, DATA_DIR  # type: ignore
except Exception:  # pragma: no cover
    from src.vision_utils import Detect_Method, DATA_DIR  # type: ignore

try:
    from vision_utils.modern_calibration import ModernCalibration, ModernCalibrationError  # type: ignore
except Exception:  # pragma: no cover
    from .modern_calibration import ModernCalibration, ModernCalibrationError  # type: ignore


# Normalize a directory name from config (e.g. '/Calibration/' → 'Calibration'); empty values fall back to the default.
def _norm_rel_folder(folder: str | None, default: str) -> str:
    """Normalize a folder configured like '/Calibration/' to a relative name."""
    s = (folder or default).strip()
    if not s or set(s) == {"/"}:
        s = default
    return s.strip("/") or default.strip("/")


# Safe getattr wrapper: returns default when the config section or field is missing, so config problems never break the import.
def _cfg(section, name: str, default=None):
    if section is None:
        return default
    return getattr(section, name, default)


# Read a field from the Settings.Vision section (structured static config).
def _vision_cfg(name: str, default=None):
    return _cfg(getattr(Settings, "Vision", None), name, default)


# Read a runtime-tunable value from VisionVals (takes priority over the static Vision config for on-field tuning).
def _vision_val(name: str, default=None, *, vision_name: str | None = None):
    vision_vals = getattr(Settings, "VisionVals", None)
    if vision_vals is not None and hasattr(vision_vals, name):
        return getattr(vision_vals, name)
    if vision_name:
        return _vision_cfg(vision_name, default)
    return default


# Resolve a camera port: prefer the named VisionVals slot (Back/Left/Front/Right),
# then index into the CamPorts list, and finally fall back to the default port.
def _vision_port(slot_name: str, slot_index: int, default: int):
    vision_vals = getattr(Settings, "VisionVals", None)
    if vision_vals is not None and hasattr(vision_vals, slot_name):
        return getattr(vision_vals, slot_name)
    ports = _vision_cfg("CamPorts", None)
    try:
        return list(ports)[slot_index]
    except Exception:
        return default


# ============================================================
# UnitedVision: unified vision post-processing facade (inherits the Detect_Method base class).
# It does not care which backend (AI/HV/BB) produced the ball; it only converts detection
# queues into robot-frame positions: pixel → calibrated projection (cm) → axis transform →
# multi-camera fusion. The strategy layer only reads this class's getters, hiding backend differences.
# ============================================================
class UnitedVision(Detect_Method):
    def __init__(self):

        # Must initialize parent class FIRST to get CamPorts
        super().__init__()

        # ---- Runtime caches/params (must be set before starting threads) ----
        # Ball bbox (xyxy in 640x640 resized space from detector)
        self._ball_bbox = None  # (cam, x1,y1,x2,y2,conf)
        self._ball_bbox_ts = 0.0
        self._ball_bboxes = None  # list[ (cam,x1,y1,x2,y2,conf) | None ] length=4
        self._ball_bboxes_ts = 0.0
        self._ball_distance_bbox = None  # best bbox-based distance estimate in cm
        self._ball_distance_bboxes = None  # per-camera bbox distance estimates in cm
        self._ball_distance_ts = 0.0

        # Chassis bbox (xyxy in 640x640 resized space from detector)
        self._chassis_bbox = None  # (cam, x1,y1,x2,y2,conf)
        self._chassis_bbox_ts = 0.0
        self._chassis_bboxes = None  # list len=4
        self._chassis_bboxes_ts = 0.0
        self._chassis_distance_bbox = None
        self._chassis_distance_bboxes = None
        self._chassis_distance_ts = 0.0

        # Goal bbox (xyxy in 640x640 resized space from detector)
        # Store both the best overall bbox and per-camera top1 bbox.
        self._goal_bbox = None  # (cam, cls, x1,y1,x2,y2,conf)
        self._goal_bbox_ts = 0.0
        self._goal_bboxes = None  # list len=4 of (cam, cls, x1,y1,x2,y2,conf) | None
        self._goal_bboxes_ts = 0.0
        self._goal_distance_bbox = None
        self._goal_distance_bboxes = None
        self._goal_distance_ts = 0.0

        # Ball position timestamp
        self._ball_pos_ts = 0.0
        # Hold last seen ball for a short time to avoid flickering to [0,0]
        # when the detector occasionally misses 1-2 frames.
        # Why 0.25s: the detector occasionally dropping 1-2 frames is normal; zeroing to [0,0]
        # immediately would make the strategy think the ball was lost and oscillate. 0.25s is
        # long enough to cover sporadic dropped frames, yet short enough that the "stale
        # position" does not linger and drive the robot into a ball that has already moved.
        self.ball_hold_seconds = 0.25

        # BlobBased backend does not provide chassis/ball queues.
        # In that mode, BlobBased updates self.BallPos directly in its own thread.
        self._queue_backend = hasattr(self, "BallQueue") and hasattr(self, "ChassisQueue")
        self.PostProcessMs = float(getattr(self, "PostProcessMs", 0.0) or 0.0)
        self._postprocess_lock = threading.Lock()

        # Calibration for Pixel2CM/CM2Pixel. BlobBased already loads calibration
        # via VisionPreUntil, but AI/TI pipelines historically relied on this class.
        self.reload_calibration()
        # bbox-size distance estimation is off by default: the apparent size of field targets
        # (ball/chassis/goal) is not constant, so inferring distance from box size is
        # error-prone; direction/position rely on the calibrated projection instead.
        self.EnableBBoxDistanceEstimate = False
        # Ball diameter (cm): reference for bbox distance estimation / geometric correction.
        self.BallDiameterCM = float(_vision_val("BallDiameterCM", 4.2, vision_name="BallDiameter"))
        self.BallOffsetXCM = float(_vision_cfg("BallOffsetXCM", 0.0) or 0.0)
        self.BallOffsetYCM = float(_vision_cfg("BallOffsetYCM", 0.0) or 0.0)
        # Opponent chassis dimensions (cm): reference for bbox distance estimation (currently off by default).
        self.ChassisWidthCM = float(_vision_val("ChassisWidthCM", 18.0, vision_name="ChassisWidth"))
        self.ChassisHeightCM = float(_vision_val("ChassisHeightCM", 3.5, vision_name="ChassisHeight"))
        # Merge radius (cm) for multi-camera chassis observations: projections of the same
        # chassis from different cameras count as one target only if they are ≤14cm apart;
        # the 5.0 floor prevents a too-small config from splitting one chassis into several.
        self.ChassisMergeDistanceCM = max(
            5.0,
            float(_vision_cfg("ChassisMergeDistanceCM", 14.0) or 14.0),
        )
        # Max opponent chassis visible on the field (rules allow at most 3); fusion keeps only the top N clusters.
        self.MaxVisibleChassis = max(
            1,
            min(3, int(_vision_cfg("MaxVisibleChassis", 3) or 3)),
        )
        self.BBoxFusionStrength = float(_vision_val("BBoxFusionStrength", 0.5))
        self.BBoxLegacyReferenceAreaPx = float(_vision_val("BBoxLegacyReferenceAreaPx", 12000.0))
        # Goal dimensions (cm): blue/yellow goals share the same spec (width 90, height 18), reused when building parameters.
        self.BlueGoalWidthCM = float(_vision_val("BlueGoalWidthCM", 90.0, vision_name="GoalWidth"))
        self.BlueGoalHeightCM = float(_vision_val("BlueGoalHeightCM", 18.0, vision_name="GoalHeight"))
        self.YellowGoalWidthCM = float(_vision_val("YellowGoalWidthCM", 90.0, vision_name="GoalWidth"))
        self.YellowGoalHeightCM = float(_vision_val("YellowGoalHeightCM", 18.0, vision_name="GoalHeight"))

        # For AI/TI-style queue backends, run queue consumers to compute robot-frame positions.
        # For BlobBased, its own FindBall thread updates self.BallPos directly.
        # ---- Public result slots: written by consumer threads, read by strategy via getters/UDP ----
        self.MergedChassisList = []
        self.MergedGoalList = []  # list of all goal detections
        self.BlueGoalPos = None    # best blue goal detection in robot frame: [x, y, conf]
        self.YellowGoalPos = None   # best yellow goal detection in robot frame: [x, y, conf]
        self.BallPos = [0, 0]
        self.BallPosRaw = [0, 0]
        self.BallPixelPoint = None
        self.BallOcclusion = {"reconstructed": False, "kind": "none", "bbox_wh": [0.0, 0.0]}
        self.ChassisPosRaw = []
        self.BlueGoalPosRaw = None
        self.YellowGoalPosRaw = None
        if self._queue_backend:
            # Queue backends (AI/TI/HV): start dedicated threads that consume detection queues
            # and compute robot-frame coordinates; daemon=True ensures these threads never
            # block main-process exit.
            self.ChassisDetectionThread = threading.Thread(target=self.ChassisDetection)
            self.ChassisDetectionThread.daemon = True
            self.ChassisDetectionThread.start()

            self.BallDetectionThread = threading.Thread(target=self.BallDetection)
            self.BallDetectionThread.daemon = True
            self.BallDetectionThread.start()

        # Optional: goals (BlueGoal/YellowGoal) available in AI backends.
        # self._goal_backend = hasattr(self, "GoalQueue")
        # if self._goal_backend:
        #     self.GoalDetectionThread = threading.Thread(target=self.GoalDetection)
        #     self.GoalDetectionThread.daemon = True
        #     self.GoalDetectionThread.start()

    # ==========================================================
    # reload_calibration: load calibration per camera port.
    # Reads DATA_DIR/<CalibrationFolder>/CalibrationData{port}.npz in turn
    # (port is the real V4L2 port number, e.g. 0/2/4/6) and builds
    # ModernCalibration projectors. A missing calibration for one camera is
    # only logged as an error and its projector set to None — later Pixel2CM
    # calls for that camera raise ModernCalibrationError while the others keep working.
    # ==========================================================
    def reload_calibration(self):
        projectors = []
        calibration_errors = []

        calib_sub = _norm_rel_folder(_vision_val("CalibrationFolder", None, vision_name="CalibrationFolder"), "Calibration")
        calib_dir = None
        try:
            if DATA_DIR is not None:
                from pathlib import Path

                calib_dir = Path(str(DATA_DIR)) / calib_sub
        except Exception:
            calib_dir = None

        for i in range(4):
            if calib_dir is not None:
                npz = str(calib_dir / f"CalibrationData{self.CamPorts[i]}.npz")
            else:
                npz = str(DATA_DIR) + "/" + calib_sub + "/CalibrationData" + str(self.CamPorts[i]) + ".npz"
            try:
                projectors.append(ModernCalibration.load(npz))
            except Exception as e:
                self.logger.error(f"UnitedVision: modern calibration required for camera {self.CamPorts[i]}: {e}")
                projectors.append(None)
                calibration_errors.append(str(e))

        self.CalibrationProjectors = projectors
        self.CalibrationModes = ["modern" if projector is not None else "missing" for projector in projectors]
        self.CalibrationImageSizes = [None if projector is None else projector.image_size for projector in projectors]
        self.CalibrationErrors = calibration_errors
        return {"modes": list(self.CalibrationModes), "errors": list(calibration_errors)}

    # Shutdown: stop the base class first (camera/detection threads), then join this class's
    # post-processing threads; exceptions are swallowed throughout so the cleanup path itself
    # never deadlocks the process.
    def close(self, join_timeout: float = 1.0):
        """Stop all background threads and release resources."""
        try:
            # stop detector/camera threads (from base class)
            super().close(join_timeout=join_timeout)
        except Exception:
            pass

        # join our postprocess threads (they should exit once stop_event is set)
        for t in (
            getattr(self, "ChassisDetectionThread", None),
            getattr(self, "BallDetectionThread", None),
            getattr(self, "GoalDetectionThread", None),
        ):
            try:
                if t is not None and t.is_alive():
                    t.join(timeout=join_timeout)
            except Exception:
                pass

    # Post-processing timing: 0.8/0.2 exponential moving average smooths per-call jitter so
    # transient spikes do not mislead the reading.
    def _record_postprocess_ms(self, start_time):
        elapsed_ms = (time.perf_counter() - start_time) * 1000.0
        lock = getattr(self, "_postprocess_lock", None)
        if lock is None:
            self.PostProcessMs = elapsed_ms
            return

        with lock:
            previous = float(getattr(self, "PostProcessMs", 0.0) or 0.0)
            if previous <= 0.0:
                self.PostProcessMs = elapsed_ms
            else:
                self.PostProcessMs = previous * 0.8 + elapsed_ms * 0.2

    # ==========================================================
    # Pixel2CM: the homography projection core. Converts a pixel point in a camera's
    # image (usually the midpoint of a target's box bottom edge, i.e. the ground contact
    # point) into ground coordinates (cm) on that camera's mount plane.
    # The projection comes entirely from offline calibration files; missing calibration or
    # internal failure raises ModernCalibrationError for the caller to catch. frame_size is
    # passed through to the projector to reconcile the detection resolution (640×640
    # letterbox) with the calibration resolution.
    # ==========================================================
    def Pixel2CM(self, px_x, px_y, CamIndex, frame_size: tuple[int, int] | None = None):
        cam_i = int(CamIndex)
        try:
            projector = self.CalibrationProjectors[cam_i]
            if projector is None:
                raise ModernCalibrationError(f"camera {CamIndex} has no modern calibration")
            return projector.pixel_to_cm(px_x, px_y, frame_size=frame_size)
        except Exception as e:
            raise ModernCalibrationError(f"Pixel2CM failed for camera {CamIndex}: {e}") from e

    # CM2Pixel: inverse of Pixel2CM (ground cm → camera pixels), used for debug overlays
    # or drawing desired landing points back onto the image.
    def CM2Pixel(self, plane_x_cm, plane_y_cm, CamIndex):
        cam_i = int(CamIndex)
        try:
            projector = self.CalibrationProjectors[cam_i]
            if projector is None:
                raise ModernCalibrationError(f"camera {CamIndex} has no modern calibration")
            return projector.cm_to_pixel(plane_x_cm, plane_y_cm)
        except Exception as e:
            raise ModernCalibrationError(f"CM2Pixel failed for camera {CamIndex}: {e}") from e

    # ==========================================================
    # _camera_direction: inference batch slot → physical mounting direction.
    # Real-machine port convention 0=back / 2=left / 4=front / 6=right (overridable via VisionVals).
    # Maps the slot to a real port through CamPorts first, then looks it up; if the port is
    # not in the table, falls back to the default slot order [back, left, front, right].
    # ==========================================================
    def _camera_direction(self, cam_index: int) -> str:
        try:
            port = int(self.CamPorts[int(cam_index)])
        except Exception:
            port = int(cam_index)

        direction_by_port = {
            int(_vision_port("Back", 0, 0)): "back",
            int(_vision_port("Left", 1, 2)): "left",
            int(_vision_port("Front", 2, 4)): "front",
            int(_vision_port("Right", 3, 6)): "right",
        }
        if port in direction_by_port:
            return direction_by_port[port]

        # Default CamPorts order is [back, left, front, right].
        return ("back", "left", "front", "right")[int(cam_index) % 4]

    def _to_robot_frame(self, plane_x_cm: float, plane_y_cm: float, cam_index: int) -> tuple[float, float]:
        """Convert per-camera plane cm into robot-frame cm.

        Robot frame convention used across the codebase:
        - x_forward_cm: forward distance
        - y_left_cm: leftward distance

        Note: the sign/axis mapping depends on the camera mounting direction.
        """
        # CameraIndex is the inference batch slot. Resolve it through CamPorts,
        # whose physical order is back/left/front/right on the real machine.
        # Pixel2CM returns a camera-local plane: plane_y is outward distance and
        # plane_x is lateral displacement for the mounted camera.  Robot-frame Y
        # is y_left; keep the second component positive on the robot's left.
        direction = self._camera_direction(cam_index)
        # Each camera faces a different way, so an isometric axis transform per direction
        # (equivalent to rotating multiples of 90° about the robot center) aligns the
        # "camera-plane coordinates" with the robot frame:
        if direction == "front":
            # Front camera: plane y=forward distance, plane x=lateral offset → (x_forward=y, y_left=-x)
            return plane_y_cm, -plane_x_cm
        if direction == "left":
            # Left camera: plane axes happen to align with robot (forward/left) → (x_forward=x, y_left=y)
            return plane_x_cm, plane_y_cm
        if direction == "back":
            # Back camera: plane y points behind the robot → (x_forward=-y, y_left=x)
            return -plane_y_cm, plane_x_cm
        if direction == "right":
            # Right camera: both components negated → (x_forward=-x, y_left=-y)
            return -plane_x_cm, -plane_y_cm
        # Fallback for unknown direction: treat as "front camera"; a doubtful orientation beats returning garbage coordinates.
        return plane_x_cm, -plane_y_cm

    # bbox-size fusion placeholder: historically a "box size → distance" heuristic pulled on
    # the projection result; now reduced to returning the calibrated projection as-is
    # (planar_xy, None). The interface is kept for caller compatibility.
    def _fuse_detection_position(
        self,
        planar_xy: tuple[float, float],
        cam_index: int,
        conf: float,
        bbox_w_px: float,
        bbox_h_px: float,
        real_w_cm: float | None,
        real_h_cm: float | None,
        strength: float = 0.35,
    ):
        """Use the calibrated ground anchor without a bbox-size range heuristic."""
        return planar_xy, None

    # Called after each new bbox: clears the bbox distance caches (the feature is off by
    # default, caches stay None → getters return None directly, so stale distance values
    # can never be misused).
    def _update_bbox_distance_caches(self):
        """Disable bbox-size distance estimates for heterogeneous field objects."""
        self._ball_distance_bboxes = [None, None, None, None]
        self._chassis_distance_bboxes = [None, None, None, None]
        self._goal_distance_bboxes = [None, None, None, None]
        self._ball_distance_bbox = None
        self._chassis_distance_bbox = None
        self._goal_distance_bbox = None
        self._ball_distance_ts = time.time()
        self._chassis_distance_ts = time.time()
        self._goal_distance_ts = time.time()
    # Uniform scaling + centered black padding (letterbox), matching the detector's 640×640
    # input convention; aspect ratio is preserved so bbox coordinates round-trip to the original image.
    def Resize(self,Frame, TargetSize=(640, 640)):
        Height, Width = Frame.shape[:2]
        TargetHeight, TargetWidth = TargetSize

        Scale = min(TargetWidth/Width, TargetHeight/Height)

        NewWidth = int(Width * Scale)
        NewHeight = int(Height * Scale)

        ResizedImage = cv2.resize(Frame, (NewWidth, NewHeight))

        PaddedImage = np.zeros((TargetHeight, TargetWidth, 3), dtype=np.uint8)

        YOffset = (TargetHeight - NewHeight) // 2
        XOffset = (TargetWidth - NewWidth) // 2

        PaddedImage[YOffset:YOffset+NewHeight, XOffset:XOffset+NewWidth] = ResizedImage

        return PaddedImage


    # ==========================================================
    # _merge_chassis_observations: multi-camera opponent chassis observation fusion.
    # Motivation: the same chassis is seen by 2-3 cameras at once, each projecting its own
    # (x,y); without fusion the strategy would think the field is full of chassis. Steps:
    #   1) Clean: drop dirty observations with NaN/non-finite values/confidence ≤ 0;
    #   2) Union-find merges observations whose robot-frame distance is ≤ ChassisMergeDistanceCM
    #      into clusters (union-find chosen because "close = same" is transitive and no cluster
    #      count needs to be preset);
    #   3) Within each cluster compute a confidence-weighted average representative point;
    #      confidence is taken as the cluster max;
    #   4) Output only the top MaxVisibleChassis(3) clusters by size/confidence.
    # The result feeds the held-ball judgment / blocking stance logic.
    # ==========================================================
    def _merge_chassis_observations(self, observations):
        """Fuse spatially coincident multi-camera chassis observations.

        The field can contain up to three opponent chassis. Observations are
        grouped by robot-frame distance, never by an assumption of uniqueness.
        """
        # Step 1: clean. Parse each observation defensively; skip bad data instead of discarding the whole frame.
        candidates = []
        for observation in observations:
            try:
                x_cm, y_cm, width_px, height_px, confidence, camera_index = observation
                values = (x_cm, y_cm, width_px, height_px, confidence)
                if not all(math.isfinite(float(value)) for value in values):
                    continue
                if float(confidence) <= 0:
                    continue
                candidates.append((
                    float(x_cm), float(y_cm), float(width_px),
                    float(height_px), float(confidence), int(camera_index),
                ))
            except (TypeError, ValueError, IndexError):
                continue
        if not candidates:
            return []

        # Step 2: union-find clustering. find uses path compression; pairs within the radius are unioned.
        radius_cm = max(5.0, float(getattr(self, "ChassisMergeDistanceCM", 14.0)))
        parent = list(range(len(candidates)))

        def find(index):
            while parent[index] != index:
                parent[index] = parent[parent[index]]
                index = parent[index]
            return index

        def union(left, right):
            left_root = find(left)
            right_root = find(right)
            if left_root != right_root:
                parent[right_root] = left_root

        for left, first in enumerate(candidates):
            for right in range(left + 1, len(candidates)):
                second = candidates[right]
                if math.hypot(first[0] - second[0], first[1] - second[1]) <= radius_cm:
                    union(left, right)

        # Step 3: group by root; sort key = cluster size (larger first) → highest in-cluster
        # confidence → first observation index, keeping fusion results stable and reproducible.
        clusters = {}
        for index, candidate in enumerate(candidates):
            clusters.setdefault(find(index), []).append((index, candidate))
        groups = sorted(
            clusters.values(),
            key=lambda group: (
                -len(group),
                -max(candidate[4] for _index, candidate in group),
                min(index for index, _candidate in group),
            ),
        )

        # Step 4: keep only the first max_chassis clusters; confidence-weighted average within
        # a cluster (weight floor 0.05 keeps near-zero confidences from skewing the mean);
        # confidence is the cluster max, not the average — "one camera is certain" is more
        # trustworthy than "several cameras are all unsure".
        max_chassis = max(1, min(3, int(getattr(self, "MaxVisibleChassis", 3))))
        merged = []
        for group in groups[:max_chassis]:
            total_weight = sum(max(0.05, candidate[4]) for _index, candidate in group)
            weight = lambda candidate: max(0.05, candidate[4])
            x_cm = sum(candidate[0] * weight(candidate) for _index, candidate in group) / total_weight
            y_cm = sum(candidate[1] * weight(candidate) for _index, candidate in group) / total_weight
            width_px = sum(candidate[2] * weight(candidate) for _index, candidate in group) / total_weight
            height_px = sum(candidate[3] * weight(candidate) for _index, candidate in group) / total_weight
            confidence = max(candidate[4] for _index, candidate in group)
            merged.append((x_cm, y_cm, width_px, height_px, confidence))
        return merged

    # ==========================================================
    # ChassisDetection: opponent chassis post-processing thread.
    # Consumes ChassisQueue (entries [cam, cx, bottom_y, w, h, conf(, W, H)]),
    # projects each entry via Pixel2CM + axis transform into robot-frame coordinates, then
    # hands them to _merge_chassis_observations for clustering, producing MergedChassisList.
    # ==========================================================
    def ChassisDetection(self):
        # 0.1s timeout polling: exits promptly once _stop_event is set without busy-burning CPU.
        while not getattr(self, "_stop_event", threading.Event()).is_set():
            try:
                OutputBuffer = self.ChassisQueue.get(timeout=0.1)
            except Exception:
                continue

            post_start = time.perf_counter()
            self.PostProcessTF = self.PostProcessTF + 1
            ChassisList = []
            # Hailo can publish several candidates per camera, so process every
            # queue entry before clustering cross-camera observations.
            # Parse entry by entry: cx/bottom_y is the box bottom-edge midpoint (the ground
            # contact point, the correct anchor for pixel→cm projection); padded boxes/
            # zero-size boxes/parse failures are all dropped.
            for item in OutputBuffer or []:
                try:
                    CameraIndex, CenterX, BottomY, ChassisWidth, ChassisHeight, Confidence = item[:6]
                    frame_size = (int(item[6]), int(item[7])) if len(item) >= 8 else None
                    # Ignore padded/dummy outputs and clipped edge boxes.
                    if Confidence is None or Confidence <= 0 or ChassisWidth <= 0 or ChassisHeight <= 0:
                        continue
                    plane_x_cm, plane_y_cm = self.Pixel2CM(CenterX, BottomY, CameraIndex, frame_size=frame_size)
                    (CX, CY), _ = self._fuse_detection_position(
                        self._to_robot_frame(plane_x_cm, plane_y_cm, CameraIndex),
                        int(CameraIndex),
                        float(Confidence),
                        float(ChassisWidth),
                        float(ChassisHeight),
                        self.ChassisWidthCM,
                        self.ChassisHeightCM,
                        strength=0.45,
                    )
                    ChassisList.append((
                        CX, CY, ChassisWidth, ChassisHeight, Confidence, CameraIndex))
                except (TypeError, ValueError, IndexError):
                    continue

            # Raw keeps per-camera original observations (for debugging); Merged* is the public fused result.
            self.ChassisPosRaw = ChassisList
            self.MergedChassisList = self._merge_chassis_observations(ChassisList)
            self._record_postprocess_ms(post_start)
            time.sleep(0.01)

    # getter: fused opponent chassis list [(x_cm, y_cm, w_px, h_px, conf), ...].
    def GetChassisPos(self):
        # 20251118 already changed X,Y dimension
        return self.MergedChassisList

    # ==========================================================
    # GoalDetection: goal post-processing thread.
    # Consumes GoalQueue with entries [cam, cls, cx, bottom_y, w, h, conf],
    # cls 1=blue goal / 2=yellow goal. Per frame, only the highest-confidence entry of each
    # class is written to BlueGoalPos/YellowGoalPos (robot frame [x, y, conf]) — the strategy
    # only needs "the most credible goal"; multiple low-confidence candidates would just
    # disturb decision-making.
    # Also keeps each camera's best bbox for dashboard overlay display.
    # ==========================================================
    def GoalDetection(self):
        """Consume GoalQueue and compute goal positions in robot frame.

        GoalQueue item formats supported:
        - TunaIntelligence: list length=4, each entry: [cam, cls, cx, bottom_y, w, h, conf]
        - ArisuIntelligence: list variable length, each entry: [cam, cls, cx, bottom_y, w, h, conf]
        """
        q = getattr(self, "GoalQueue", None)
        if q is None:
            return
        while not getattr(self, "_stop_event", threading.Event()).is_set():
            try:
                out = q.get(timeout=0.1)
            except Exception:
                continue

            post_start = time.perf_counter()
            # Recompute from scratch each round: goal detection holds no history; not seen this frame means None.
            goals = []
            blue_goal = None
            yellow_goal = None
            goal_bboxes = [None, None, None, None]
            best_goal = None
            # out is list of detections
            for item in (out or []):
                try:
                    if item is None:
                        continue
                    CameraIndex, cls_id, CenterX, BottomY, W, H, Confidence = item[:7]
                    frame_size = (int(item[7]), int(item[8])) if len(item) >= 9 else None
                    if Confidence is None or Confidence <= 0:
                        continue
                    if cls_id is None or int(cls_id) < 0:
                        continue
                    cam_i = int(CameraIndex)
                    cls_i = int(cls_id)

                    # Cache bbox for dashboard overlay.
                    x1 = int(round(float(CenterX) - float(W) / 2.0))
                    y1 = int(round(float(BottomY) - float(H)))
                    x2 = int(round(float(CenterX) + float(W) / 2.0))
                    y2 = int(round(float(BottomY)))
                    # Rebuild the xyxy bbox from center + bottom edge (640×640 space) for dashboard drawing.
                    bbox = (cam_i, cls_i, x1, y1, x2, y2, float(Confidence))
                    # Keep the best bbox per camera.
                    if goal_bboxes[cam_i] is None or bbox[6] > goal_bboxes[cam_i][6]:
                        goal_bboxes[cam_i] = bbox
                    if best_goal is None or bbox[6] > best_goal[6]:
                        best_goal = bbox

                    plane_x_cm, plane_y_cm = self.Pixel2CM(CenterX, BottomY, int(CameraIndex), frame_size=frame_size)
                    # Match BallDetection axis conventions: output must be robot-frame (x_forward, y_left).
                    robot_xy = self._to_robot_frame(plane_x_cm, plane_y_cm, cam_i)
                    fused, _ = self._fuse_detection_position(
                        robot_xy,
                        cam_i,
                        float(Confidence),
                        float(W),
                        float(H),
                        self.BlueGoalWidthCM if cls_i == 1 else self.YellowGoalWidthCM,
                        self.BlueGoalHeightCM if cls_i == 1 else self.YellowGoalHeightCM,
                        strength=0.55,
                    )
                    robot_x_cm, robot_y_cm = fused
                    self.logger.debug(
                        f"Goal Processed ER: robot_x={robot_x_cm:.2f}, robot_y={robot_y_cm:.2f}, "
                        f"plane_x={plane_x_cm:.2f}, plane_y={plane_y_cm:.2f}, cls_id={cls_id}, conf={Confidence}"
                    )

                    goal_item = [round(robot_x_cm, 2), round(robot_y_cm, 2), float(Confidence)]
                    goals.append(goal_item)
                    # cls 1=blue goal / 2=yellow goal: keep only the highest-confidence entry per class.
                    if int(cls_id) == 1:
                        if blue_goal is None or goal_item[2] > blue_goal[2]:
                            blue_goal = goal_item
                    elif int(cls_id) == 2:
                        if yellow_goal is None or goal_item[2] > yellow_goal[2]:
                            yellow_goal = goal_item
                except Exception:
                    continue

            # Commit this round's results to the slots; Raw and non-Raw are identical (no hold for lost goals).
            self.MergedGoalList = goals
            self.BlueGoalPos = blue_goal
            self.YellowGoalPos = yellow_goal
            self.BlueGoalPosRaw = blue_goal
            self.YellowGoalPosRaw = yellow_goal
            self._goal_bboxes = goal_bboxes
            self._goal_bboxes_ts = time.time()
            if best_goal is not None:
                self._goal_bbox = best_goal
                self._goal_bbox_ts = time.time()
            self._update_bbox_distance_caches()
            self._record_postprocess_ms(post_start)
            time.sleep(0.01)

    # getter: [blue goal, yellow goal], each [x, y, conf] or None (robot frame, unit cm).
    def GetGoalsPos(self):
        """Return last blue/yellow goal positions as a list.

        Returns:
            list: [blue_goal, yellow_goal]
                  where each item is [x, y, conf] or None
        """
        return [
            getattr(self, "BlueGoalPos", None),
            getattr(self, "YellowGoalPos", None),
        ]

    # getter: blue goal position [x, y, conf] (robot frame); None if not detected.
    def GetBlueGoalPos(self):
        return getattr(self, "BlueGoalPos", None)

    # getter: yellow goal position [x, y, conf] (robot frame); None if not detected.
    def GetYellowGoalPos(self):
        return getattr(self, "YellowGoalPos", None)

    # getter: per-camera best goal bboxes (640×640 space); old values are held for 0.25s by
    # default, and all None is returned after timeout to keep the dashboard from flickering.
    def GetGoalBBoxes(self, hold_seconds: float | None = None):
        """Return last per-camera goal bboxes.

        Returns:
            list of length 4: each is None or (cam, cls, x1, y1, x2, y2, conf)
        """
        self.GoalBBoxUpdate()
        hs = self.ball_hold_seconds if hold_seconds is None else float(hold_seconds)
        if self._goal_bboxes is None:
            return [None, None, None, None]
        if (time.time() - self._goal_bboxes_ts) > hs:
            return [None, None, None, None]
        return self._goal_bboxes

    # getter: best goal bbox across the field (highest confidence across cameras), with timeout hold.
    def GetGoalBBox(self, hold_seconds: float | None = None):
        """Return last best goal bbox (cam, cls, x1, y1, x2, y2, conf)."""
        hs = self.ball_hold_seconds if hold_seconds is None else float(hold_seconds)
        if self._goal_bbox is None:
            return None
        if (time.time() - self._goal_bbox_ts) > hs:
            return None
        return self._goal_bbox

    # ==========================================================
    # BallDetection: ball post-processing thread (the core of this file).
    # Consumes the 4-camera BallQueue; per entry: small-box filter → occluded contact-point
    # reconstruction → Pixel2CM projection → robot-frame transform → multi-ball selection →
    # write BallPos.
    # Multi-ball selection deliberately avoids pure confidence: in cluttered scenes confidence
    # hops between different balls, causing jittery ball chasing. Scoring is dominated by
    # "close to the robot", plus a continuity bias toward the previous frame; confidence only
    # adds a small bonus.
    # ==========================================================
    def BallDetection(self):
        # 0.1s timeout polling + _stop_event checks so the thread exits cleanly.
        while not getattr(self, "_stop_event", threading.Event()).is_set():
            try:
                OutputBuffer = self.BallQueue.get(timeout=0.1)
            except Exception:
                continue

            post_start = time.perf_counter()
            # Update bbox cache if backend provides it (TunaIntelligence)
            self.BallBBoxUpdate()

            Balls = []
            # OutputBuffer is aligned by camera index (0..3); parse this frame's ball observations per camera.
            for i in range(4):
                try:
                    item = OutputBuffer[i]
                    CameraIndex, CenterX, BottomY, BallWidth, BallHeight, Confidence = item[:6]
                    frame_size = (int(item[6]), int(item[7])) if len(item) >= 8 else None
                    # Ignore padded/dummy outputs and clipped edge boxes.
                    # Small-box filter (default area ≥40px²): distant noise boxes / partial balls
                    # would project to absurd coordinates — better to treat them as unseen.
                    min_ball_bbox_area = _vision_cfg("MinBallBBoxArea", 40)
                    if (
                        Confidence is None
                        or Confidence <= 0
                        or BallWidth <= 0
                        or BallHeight <= 0
                        or BallWidth * BallHeight < min_ball_bbox_area
                    ):
                        continue
                    # The dribbler mouth occludes the lower half of the ball, making the detection
                    # box too small / too high; this step back-derives the "true ground contact
                    # point" from the box via circle geometry, reducing the systematic coordinate
                    # offset while dribbling.
                    contact_x, contact_y, geom = reconstruct_ball_contact_point(
                        CenterX,
                        BottomY,
                        BallWidth,
                        BallHeight,
                    )
                    plane_x_cm, plane_y_cm = self.Pixel2CM(contact_x, contact_y, CameraIndex, frame_size=frame_size)
                    # print(f"BallDetection raw plane_x_cm={plane_x_cm:.2f}, plane_y_cm={plane_y_cm:.2f} from pixel ({CenterX}, {BottomY}) on cam {CameraIndex}")
                    robot_x_cm, robot_y_cm = self._to_robot_frame(plane_x_cm, plane_y_cm, CameraIndex)
                    conf = float(Confidence)
                    if geom.get("reconstructed"):
                        # Occluded boxes are useful but slightly less trustworthy.
                        # Reconstructed contact = position is inferred, so confidence is discounted
                        # (×0.92): the occluded ball stays usable while yielding to clean
                        # observations in multi-ball selection.
                        conf = max(0.05, conf * 0.92)
                    BallTuple = (
                        round(robot_x_cm, 2),
                        round(robot_y_cm, 2),
                        BallWidth,
                        BallHeight,
                        conf,
                        int(CameraIndex),
                        int(round(contact_x)),
                        int(round(contact_y)),
                        bool(geom.get("reconstructed")),
                        str(geom.get("occlusion") or "none"),
                    )
                    Balls.append(BallTuple)
                except:
                    continue
            if Balls:
                # Pick the closest plausible ball, with a small continuity bias.
                # Confidence alone hops between different balls in cluttered scenes.
                # Score = robot-to-ball distance + frame-to-frame jump distance ×0.4 − confidence ×5;
                # pick the minimum. Distance dominates; continuity is only a light bias (0.4 is far
                # below the distance scale, preventing lock-in onto the wrong ball); each 1.0 of
                # confidence offsets only 5cm, so a far ball cannot win on high confidence alone —
                # together the three terms guarantee "stable, nearest-first ball chasing".
                last_pos = getattr(self, "BallPosRaw", [0, 0])
                last_recent = (time.time() - getattr(self, "_ball_pos_ts", 0.0)) <= self.ball_hold_seconds
                def ball_score(ball):
                    robot_dist = math.hypot(float(ball[0]), float(ball[1]))
                    continuity = 0.0
                    if last_recent and last_pos not in ([0, 0], BALL_NOT_FOUND, BALL_HELD):
                        continuity = math.hypot(float(ball[0]) - float(last_pos[0]), float(ball[1]) - float(last_pos[1]))
                    return robot_dist + continuity * 0.4 - float(ball[4]) * 5.0
                Balls = sorted(Balls, key=ball_score)
                Ball = Balls[0]
                raw_robot_x_cm = float(Ball[0])
                raw_robot_y_cm = float(Ball[1])
                # BallOffsetX/Y: mounting-offset correction for the dribbler mouth relative to the
                # robot center, aligning "ball position" semantics with the contact point the strategy expects.
                robot_x_cm = raw_robot_x_cm + self.BallOffsetXCM
                robot_y_cm = raw_robot_y_cm + self.BallOffsetYCM
                self.BallPosRaw = [round(raw_robot_x_cm, 2), round(raw_robot_y_cm, 2)]
                self.BallPixelPoint = [int(Ball[5]), int(Ball[6]), int(Ball[7])]
                self.BallOcclusion = {
                    "reconstructed": bool(Ball[8]) if len(Ball) > 8 else False,
                    "kind": str(Ball[9]) if len(Ball) > 9 else "none",
                    "bbox_wh": [float(Ball[2]), float(Ball[3])],
                }
                # Pull the position slightly toward the bbox-derived distance.
                # This keeps the direction from pixel2cm while correcting long-range drift.
                cam = int(Ball[5])
                bbox_w = float(Ball[2])
                bbox_h = float(Ball[3])
                fused, _ = self._fuse_detection_position(
                    (robot_x_cm, robot_y_cm),
                    cam,
                    float(Ball[4]),
                    bbox_w,
                    bbox_h,
                    self.BallDiameterCM,
                    self.BallDiameterCM,
                    strength=max(0.55, self.BBoxFusionStrength),
                )
                self.BallPos = [round(float(fused[0]), 2), round(float(fused[1]), 2)]
                # Refresh timestamp = moment the ball was last seen; the 0.25s hold window is based on it.
                self._ball_pos_ts = time.time()
            else:
                # hold last position briefly to reduce flicker
                # No valid ball this frame: keep the old coordinates within the hold window (the
                # strategy does not notice single-frame loss); only zero to [0,0] after the window
                # expires, letting the strategy decide the ball is lost.
                if (time.time() - getattr(self, "_ball_pos_ts", 0.0)) > self.ball_hold_seconds:
                    self.BallPos = [0, 0]
            self._record_postprocess_ms(post_start)
            time.sleep(0.01)

    # getter: ball position (robot-frame cm, including the 0.25s lost-ball hold and mounting-offset correction).
    def GetBallPos(self):
        return getattr(self, "BallPos", [0, 0])

    # getter: raw projected coordinates without offset correction (for debugging / calibration comparison).
    def GetBallPosRaw(self):
        return getattr(self, "BallPosRaw", [0, 0])

    # getter: (camera index, contact point pixel x, y) for reproducing the ball on image overlays.
    def GetBallPixelPoint(self):
        return getattr(self, "BallPixelPoint", None)

    # Pull the latest ball bboxes from the detector bbox queue (640×640 space): cache per
    # camera + pick the highest confidence across cameras; only effective for backends that
    # provide this queue, such as TunaIntelligence.
    def BallBBoxUpdate(self):
        """Read TunaIntelligence.BallBBoxQueue if available and keep latest bbox."""
        q = getattr(self, "BallBBoxQueue", None)
        if q is None:
            return
        try:
            out = q.get_nowait()
        except Exception:
            return

        # store per-cam
        bboxes = [None, None, None, None]
        for i in range(4):
            try:
                cam, x1, y1, x2, y2, conf = out[i]
                if conf is None or conf <= 0:
                    continue
                bboxes[int(cam)] = (int(cam), int(x1), int(y1), int(x2), int(y2), float(conf))
            except Exception:
                continue
        self._ball_bboxes = bboxes
        self._ball_bboxes_ts = time.time()

        # pick best conf bbox among 4 cams
        best = None
        for i in range(4):
            try:
                cam, x1, y1, x2, y2, conf = out[i]
                if conf is None or conf <= 0:
                    continue
                cand = (int(cam), int(x1), int(y1), int(x2), int(y2), float(conf))
                if best is None or cand[5] > best[5]:
                    best = cand
            except Exception:
                continue
        if best is not None:
            self._ball_bbox = best
            self._ball_bbox_ts = time.time()
        self._update_bbox_distance_caches()

    # Same as BallBBoxUpdate: pulls the latest chassis bboxes, maintaining both "per-camera" and "global best" caches.
    def ChassisBBoxUpdate(self):
        """Read TunaIntelligence.ChassisBBoxQueue if available and keep latest bbox."""
        q = getattr(self, "ChassisBBoxQueue", None)
        if q is None:
            return
        try:
            out = q.get_nowait()
        except Exception:
            return

        bboxes = [None, None, None, None]
        for i in range(4):
            try:
                cam, x1, y1, x2, y2, conf = out[i]
                if conf is None or conf <= 0:
                    continue
                bboxes[int(cam)] = (int(cam), int(x1), int(y1), int(x2), int(y2), float(conf))
            except Exception:
                continue
        self._chassis_bboxes = bboxes
        self._chassis_bboxes_ts = time.time()

        best = None
        for i in range(4):
            try:
                cam, x1, y1, x2, y2, conf = out[i]
                if conf is None or conf <= 0:
                    continue
                cand = (int(cam), int(x1), int(y1), int(x2), int(y2), float(conf))
                if best is None or cand[5] > best[5]:
                    best = cand
            except Exception:
                continue
        if best is not None:
            self._chassis_bbox = best
            self._chassis_bbox_ts = time.time()
        self._update_bbox_distance_caches()

    # Same as above: pulls the latest goal bboxes ([cam, cls, x1..y2, conf], cls 1=blue goal 2=yellow goal).
    def GoalBBoxUpdate(self):
        """Read GoalBBoxQueue if available and keep latest goal bboxes."""
        q = getattr(self, "GoalBBoxQueue", None)
        if q is None:
            return
        try:
            out = q.get_nowait()
        except Exception:
            return

        bboxes = [None, None, None, None]
        best = None
        for i in range(4):
            try:
                # Goal bbox format: [cam, cls, x1, y1, x2, y2, conf]
                # cls: 1=BlueGoal, 2=YellowGoal
                item = out[i]
                if item is None or len(item) < 7:
                    continue
                cam, cls, x1, y1, x2, y2, conf = item[0], item[1], item[2], item[3], item[4], item[5], item[6]
                if conf is None or conf <= 0:
                    continue
                if cls is None or int(cls) < 0:
                    continue
                bbox = (int(cam), int(cls), int(x1), int(y1), int(x2), int(y2), float(conf))
                bboxes[int(cam)] = bbox
                if best is None or conf > best[6]:
                    best = bbox
            except Exception:
                continue
        self._goal_bboxes = bboxes
        self._goal_bboxes_ts = time.time()
        if best is not None:
            self._goal_bbox = best
            self._goal_bbox_ts = time.time()
        self._update_bbox_distance_caches()

    # getter: global best chassis bbox (640×640 space), with timeout hold.
    def GetChassisBBox(self, hold_seconds: float | None = None):
        """Return last chassis bbox (cam,x1,y1,x2,y2,conf)."""
        self.ChassisBBoxUpdate()
        hs = self.ball_hold_seconds if hold_seconds is None else float(hold_seconds)
        if self._chassis_bbox is None:
            return None
        if (time.time() - self._chassis_bbox_ts) > hs:
            return None
        return self._chassis_bbox

    # getter: per-camera chassis bbox list (len=4, may contain None); all None after timeout.
    def GetChassisBBoxes(self, hold_seconds: float | None = None):
        """Return last per-camera chassis bbox list."""
        self.ChassisBBoxUpdate()
        hs = self.ball_hold_seconds if hold_seconds is None else float(hold_seconds)
        if self._chassis_bboxes is None:
            return [None, None, None, None]
        if (time.time() - self._chassis_bboxes_ts) > hs:
            return [None, None, None, None]
        return self._chassis_bboxes

    # getter: global best ball bbox; note the coordinates are in 640×640 detection space, not original-image pixels.
    def GetBallBBox(self, hold_seconds: float | None = None):
        """Return last ball bbox (cam,x1,y1,x2,y2,conf).

        Note: bbox is in 640x640 resized space (same as detector input).
        """
        self.BallBBoxUpdate()
        hs = self.ball_hold_seconds if hold_seconds is None else float(hold_seconds)
        if self._ball_bbox is None:
            return None
        if (time.time() - self._ball_bbox_ts) > hs:
            return None
        return self._ball_bbox

    # getter: per-camera ball bbox list (len=4) for the dashboard to draw boxes per camera.
    def GetBallBBoxes(self, hold_seconds: float | None = None):
        """Return last per-camera ball bbox list.

        Returns:
            list of length 4: each is None or (cam,x1,y1,x2,y2,conf)
        """
        self.BallBBoxUpdate()
        hs = self.ball_hold_seconds if hold_seconds is None else float(hold_seconds)
        if self._ball_bboxes is None:
            return [None, None, None, None]
        if (time.time() - self._ball_bboxes_ts) > hs:
            return [None, None, None, None]
        return self._ball_bboxes

    # ---- bbox-size distance estimation family (EnableBBoxDistanceEstimate defaults to False) ----
    # The Get*DistanceEstimate(s) methods below share the same structure: pull the latest bbox →
    # check the master switch → check cache and timeout; while the switch is off the caches
    # are continuously cleared, equivalent to a hard disable.
    def GetBallDistanceEstimate(self, hold_seconds: float | None = None):
        """Return best ball distance estimate in cm using bbox size + calibration intrinsics."""
        self.BallBBoxUpdate()
        if not self.EnableBBoxDistanceEstimate:
            return None
        hs = self.ball_hold_seconds if hold_seconds is None else float(hold_seconds)
        if self._ball_distance_bbox is None:
            return None
        if (time.time() - self._ball_distance_ts) > hs:
            return None
        return self._ball_distance_bbox

    # getter: per-camera ball distance list (off by default, always all None).
    def GetBallDistanceEstimates(self, hold_seconds: float | None = None):
        self.BallBBoxUpdate()
        if not self.EnableBBoxDistanceEstimate:
            return [None, None, None, None]
        hs = self.ball_hold_seconds if hold_seconds is None else float(hold_seconds)
        if self._ball_distance_bboxes is None:
            return [None, None, None, None]
        if (time.time() - self._ball_distance_ts) > hs:
            return [None, None, None, None]
        return self._ball_distance_bboxes

    # getter: global best chassis distance (off by default, always None).
    def GetChassisDistanceEstimate(self, hold_seconds: float | None = None):
        self.ChassisBBoxUpdate()
        if not self.EnableBBoxDistanceEstimate:
            return None
        hs = self.ball_hold_seconds if hold_seconds is None else float(hold_seconds)
        if self._chassis_distance_bbox is None:
            return None
        if (time.time() - self._chassis_distance_ts) > hs:
            return None
        return self._chassis_distance_bbox

    # getter: per-camera chassis distance list (off by default, always all None).
    def GetChassisDistanceEstimates(self, hold_seconds: float | None = None):
        self.ChassisBBoxUpdate()
        if not self.EnableBBoxDistanceEstimate:
            return [None, None, None, None]
        hs = self.ball_hold_seconds if hold_seconds is None else float(hold_seconds)
        if self._chassis_distance_bboxes is None:
            return [None, None, None, None]
        if (time.time() - self._chassis_distance_ts) > hs:
            return [None, None, None, None]
        return self._chassis_distance_bboxes

    # getter: global best goal distance (off by default, always None).
    def GetGoalDistanceEstimate(self, hold_seconds: float | None = None):
        if not self.EnableBBoxDistanceEstimate:
            return None
        hs = self.ball_hold_seconds if hold_seconds is None else float(hold_seconds)
        if self._goal_distance_bbox is None:
            return None
        if (time.time() - self._goal_distance_ts) > hs:
            return None
        return self._goal_distance_bbox

    # getter: per-camera goal distance list (off by default, always all None).
    def GetGoalDistanceEstimates(self, hold_seconds: float | None = None):
        if not self.EnableBBoxDistanceEstimate:
            return [None, None, None, None]
        hs = self.ball_hold_seconds if hold_seconds is None else float(hold_seconds)
        if self._goal_distance_bboxes is None:
            return [None, None, None, None]
        if (time.time() - self._goal_distance_ts) > hs:
            return [None, None, None, None]
        return self._goal_distance_bboxes

# ============================================================
# Standalone vision process entry: when run as a resident service, pickles
# {ball_pos, chassis_pos, blue_goal, yellow_goal, goal_bboxes} at 100Hz
# (0.01s loop) and sends it via UDP to 127.0.0.1:5005, where the strategy
# process Positions listens on the same machine. UDP is connectionless and
# low-latency; sporadic packet loss is naturally overwritten by the next frame.
# ============================================================
if __name__ == "__main__":
    import socket
    import pickle
    import signal

    # UDP socket setup
    UDP_IP = "127.0.0.1"
    UDP_PORT = 5005
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)

    vision = UnitedVision()
    running = {"value": True}

    def _shutdown(*_args):
        running["value"] = False

    # Ctrl-C / kill signals only set the running flag so the main loop exits naturally and cleanup runs via finally.
    try:
        signal.signal(signal.SIGINT, _shutdown)
        signal.signal(signal.SIGTERM, _shutdown)
    except Exception:
        pass

    try:
        while running["value"]:
            try:
                ball_pos = vision.GetBallPos()
                chassis_pos = vision.GetChassisPos()
                blue_goal = None
                yellow_goal = None
                goal_bboxes = [None, None, None, None]
                try:
                    goals_pos = vision.GetGoalsPos()
                    if isinstance(goals_pos, (list, tuple)):
                        if len(goals_pos) >= 1:
                            blue_goal = goals_pos[0]
                        if len(goals_pos) >= 2:
                            yellow_goal = goals_pos[1]
                    elif isinstance(goals_pos, dict):
                        blue_goal = goals_pos.get("blue_goal")
                        yellow_goal = goals_pos.get("yellow_goal")
                except Exception:
                    blue_goal = None
                    yellow_goal = None
                try:
                    goal_bboxes = vision.GetGoalBBoxes()
                except Exception:
                    goal_bboxes = [None, None, None, None]
                # Packet assembly: field names are the strategy-side deserialization contract; do not rename them casually.
                data = {
                    "ball_pos": ball_pos,
                    "chassis_pos": chassis_pos,
                    "blue_goal": blue_goal,
                    "yellow_goal": yellow_goal,
                    "goal_bboxes": goal_bboxes,
                }
                # vision.logger.info(data)
                pickled_data = pickle.dumps(data)
                # print(data)
                sock.sendto(pickled_data, (UDP_IP, UDP_PORT))
            except Exception as e:
                print(f"Error in vision server: {e}")
            time.sleep(0.01)  # Adjust sleep time as needed for performance
    finally:
        # Always release cameras / background threads so the next process can open V4L2 devices.
        # Key pitfall: if V4L2 devices are not released, the next startup fails to open the cameras (Device busy).
        try:
            close = getattr(vision, "close", None)
            if callable(close):
                close(join_timeout=1.0)
        except Exception as e:
            print(f"Vision cleanup failed: {e}")
        try:
            sock.close()
        except Exception:
            pass
