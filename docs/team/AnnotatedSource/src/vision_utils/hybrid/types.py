# =====================================================================================
# === FILE ROLE ===
#   Data contracts between the modules of the hybrid pipeline (pure dataclass
#   definitions, no business logic): frame packet, single detection, track
#   state, published output, performance snapshot.
# === POSITION IN SYSTEM ===
#   BlobTracker / YoloDetector produce Detection; FusionEngine maintains
#   TrackState internally and publishes VisionOutput; HybridPerf aggregates
#   PerfSnapshot; FramePacket is the capture-side frame carrier.
# === KEY POINTS ===
#   Detection.source is one of three: "blob" (HSV color blob) / "yolo" (neural
#   network) / "prediction" (Kalman extrapolation). position_cm is the cm
#   coordinate in the robot frame; raw_bbox_xyxy is the box in the original
#   resolution (distinct from the box on the 640 inference image), used by the
#   Blob ROI and visualization.
# =====================================================================================
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal, Optional, Sequence, Tuple


# Detection source enum: blob=HSV blob tracking / yolo=neural network /
# prediction=Kalman extrapolation while lost.
SourceName = Literal["blob", "yolo", "prediction"]


# One frame handed from the capture thread to downstream: camera index + image +
# timestamp + sequence number (to identify stale/out-of-order frames).
@dataclass(slots=True)
class FramePacket:
    camera_index: int
    frame: object
    timestamp: float
    sequence: int = 0


# ---------------------------------------------------------------------
# Detection: one detection result (shared by ball/chassis/goal). Both the blob
# and yolo paths are normalized into this structure so FusionEngine can treat
# them uniformly.
# Key fields: position_cm coordinate projected into the robot frame;
# raw_bbox_xyxy box in original resolution; source marks the origin - both the
# fusion and confidence policies depend on it.
# ---------------------------------------------------------------------
@dataclass(slots=True)
class Detection:
    camera_index: int
    label: str
    confidence: float
    bbox_xyxy: Tuple[int, int, int, int]
    timestamp: float
    source: SourceName
    cls_id: int = -1
    position_cm: Optional[Tuple[float, float]] = None
    raw_bbox_xyxy: Optional[Tuple[int, int, int, int]] = None
    raw_frame_size: Optional[Tuple[int, int]] = None

    # Box center on the 640 inference image (for external drawing/tuning;
    # physical quantities rely on position_cm).
    @property
    def center_xy(self) -> Tuple[float, float]:
        x1, y1, x2, y2 = self.bbox_xyxy
        return (float(x1 + x2) * 0.5, float(y1 + y2) * 0.5)

    @property
    def width(self) -> int:
        return max(0, int(self.bbox_xyxy[2]) - int(self.bbox_xyxy[0]))

    @property
    def height(self) -> int:
        return max(0, int(self.bbox_xyxy[3]) - int(self.bbox_xyxy[1]))

    # Public tuple for ball detections: (camera, x1, y1, x2, y2, conf), for topics/logs.
    def as_bbox_tuple(self):
        x1, y1, x2, y2 = self.bbox_xyxy
        return (int(self.camera_index), int(x1), int(y1), int(x2), int(y2), float(self.confidence))

    # Public tuple for goal detections: carries an extra cls_id (blue/yellow goal
    # share this structure).
    def as_goal_bbox_tuple(self):
        x1, y1, x2, y2 = self.bbox_xyxy
        return (
            int(self.camera_index),
            int(self.cls_id),
            int(x1),
            int(y1),
            int(x2),
            int(y2),
            float(self.confidence),
        )


# Ball track state inside the fusion engine: current position/velocity/
# confidence/source/last observation time and camera index.
# last_observed_ts is the baseline for gating and "how long lost" decisions;
# camera_index is used for cross-camera switch penalties.
@dataclass(slots=True)
class TrackState:
    position_cm: Optional[Tuple[float, float]] = None
    velocity_cm_s: Tuple[float, float] = (0.0, 0.0)
    confidence: float = 0.0
    source: SourceName = "prediction"
    last_observed_ts: float = 0.0
    last_output_ts: float = 0.0
    camera_index: int = -1


# ---------------------------------------------------------------------
# VisionOutput: the final structure published by _output_loop at output_hz.
# ball_pos_cm/ball_confidence is the ball after fusion+Kalman smoothing; each
# *_bboxes holds recently cached boxes per camera slot (4 slots), still briefly
# replayable after loss; goal_pos is the goal position in the robot frame.
# ---------------------------------------------------------------------
@dataclass(slots=True)
class VisionOutput:
    ball_pos_cm: Tuple[float, float] = (0.0, 0.0)
    ball_confidence: float = 0.0
    ball_source: SourceName = "prediction"
    ball_bbox: Optional[Tuple[int, int, int, int, int, float]] = None
    ball_bboxes: Sequence[Optional[Tuple[int, int, int, int, int, float]]] = field(
        default_factory=lambda: [None, None, None, None]
    )
    chassis_positions_cm: Sequence[Sequence[float]] = field(default_factory=list)
    chassis_bboxes: Sequence[Optional[Tuple[int, int, int, int, int, float]]] = field(
        default_factory=lambda: [None, None, None, None]
    )
    goal_bboxes: Sequence[Optional[Tuple[int, int, int, int, int, int, float]]] = field(
        default_factory=lambda: [None, None, None, None]
    )
    blue_goal_pos_cm: Optional[Sequence[float]] = None
    yellow_goal_pos_cm: Optional[Sequence[float]] = None
    timestamp: float = 0.0


# Performance snapshot: per-stage EMA-averaged timings (ms) + actual loop
# frequencies + YOLO backend state, for telemetry topics/debug panels to tell
# whether the bottleneck is capture, the model, or tracking.
@dataclass(slots=True)
class PerfSnapshot:
    preprocess_ms: float = 0.0
    yolo_ms: float = 0.0
    blob_ms: float = 0.0
    fusion_ms: float = 0.0
    output_hz: float = 0.0
    yolo_hz: float = 0.0
    tracker_hz: float = 0.0
    vision_confidence: float = 0.0
    yolo_backend: str = "disabled"
    yolo_error: str = ""

    # Serialize into a publishable/printable dict (values rounded to cut bandwidth).
    def to_dict(self) -> dict:
        return {
            "preprocess_ms": round(float(self.preprocess_ms), 3),
            "yolo_ms": round(float(self.yolo_ms), 3),
            "blob_ms": round(float(self.blob_ms), 3),
            "fusion_ms": round(float(self.fusion_ms), 3),
            "output_hz": round(float(self.output_hz), 2),
            "yolo_hz": round(float(self.yolo_hz), 2),
            "tracker_hz": round(float(self.tracker_hz), 2),
            "vision_confidence": round(float(self.vision_confidence), 3),
            "yolo_backend": self.yolo_backend,
            "yolo_error": self.yolo_error,
        }
