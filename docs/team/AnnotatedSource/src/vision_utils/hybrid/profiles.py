# =====================================================================================
# === FILE ROLE ===
#   Profile configuration module for HybridVision (Rec="HV" backend): defines the
#   HybridConfig dataclass and generates all frequency parameters - capture,
#   output, YOLO, Blob tracking, etc. - per profile (orin / rpi5 / cuda).
# === POSITION IN SYSTEM ===
#   The assembler ../HybridVision.py calls load_hybrid_config() at startup to get
#   the config, then starts the three-thread pipeline: _tracker_loop (tracker_hz,
#   high-frequency Blob) / _yolo_loop (yolo_hz, low-frequency YOLO tick) /
#   _output_loop (output_hz, publishing BallPos / MergedChassisList /
#   BlueGoalPos / YellowGoalPos).
# === KEY CONSTANTS ===
#   Default orin profile: capture 60fps / output 60Hz / yolo 20Hz / batch 4 /
#     roi 2.0 / lost 120ms / min_ball_area 80.
#   rpi5 profile (a bare Raspberry Pi 5 cannot run YOLO -> degrades to pure
#     Blob+Kalman tracking): capture 30fps / output 30Hz / yolo_hz=2.0 /
#     yolo_enabled=False / tracker 30Hz / camera_min_yolo_hz=1.0.
#   cuda profile: yolo 12Hz (balanced tier: has a GPU but limited resources).
#   L72 rule: for non-rpi5 profiles with capture fps <= 30, yolo_hz automatically
#     follows the capture fps.
#
# Small diagram of the hybrid pipeline (assembly in ../HybridVision.py):
#   camera frame ──> _tracker_loop(tracker_hz) ──> BlobTracker.track_frame ────┐
#      │                                                                       ├──> FusionEngine ──> _output_loop(output_hz)
#      └──> _yolo_loop(yolo_hz, adaptive frame distribution) ──> YoloDetector ─┘            │
#                        │ BlobTracker.reset_roi() when a ball is detected                  └─> BallPos / MergedChassisList
#                        └─> (Blob crops a small ROI near the ball, see roi.py)               / BlueGoalPos / YellowGoalPos
# =====================================================================================
from __future__ import annotations

from dataclasses import dataclass
from typing import Any


# ---------------------------------------------------------------------
# HybridConfig: all runtime parameters of hybrid vision (dataclass; the fields
# are the config items).
# Frequency group: capture_fps capture frame rate; output_hz publishing rate;
# yolo_hz neural-network detection rate (expensive); tracker_hz HSV Blob
# tracking rate (cheap).
# Camera group: camera_min_yolo_hz per-camera guaranteed rate;
# camera_focus_yolo_hz focus rate; camera_focus_hold_ms focus hold duration;
# yolo_max_frames_per_tick max frames per tick.
# ---------------------------------------------------------------------
@dataclass(slots=True)
class HybridConfig:
    mode: str = "hybrid"
    profile: str = "orin"
    capture_fps: int = 60
    output_hz: float = 60.0
    yolo_hz: float = 20.0
    tracker_hz: float = 60.0
    yolo_enabled: bool = True
    yolo_model_size: str = "v8s"
    yolo_input_size: int = 640
    yolo_batch: int = 4
    tracker_roi_scale: float = 2.0
    tracker_lost_ms: float = 120.0
    tracker_predict_ms: float = 50.0
    min_ball_area: float = 80.0
    camera_slots: int = 4
    adaptive_frame_distribution: bool = True
    camera_min_yolo_hz: float = 4.0
    camera_focus_yolo_hz: float = 20.0
    camera_focus_hold_ms: float = 250.0
    yolo_max_frames_per_tick: int = 4


# Unified getter for two styles: settings (object attributes) or dict (key-value
# pairs); falls back to default when missing.
def _value(section: Any, name: str, default: Any) -> Any:
    if section is None:
        return default
    if isinstance(section, dict):
        return section.get(name, default)
    return getattr(section, name, default)


# ---------------------------------------------------------------------
# Three-step flow to build the config per profile:
#   1) Pick the preset defaults by Profile (orin / rpi5 / cuda);
#   2) Apply user overrides from settings item by item;
#   3) Clamp normalization so no config combination can produce physically
#      impossible frequencies in the pipeline.
# ---------------------------------------------------------------------
def load_hybrid_config(settings: Any, overrides: dict | None = None) -> HybridConfig:
    vision = getattr(settings, "Vision", None)
    vision_vals = getattr(settings, "VisionVals", None)
    profile = str(_value(vision, "Profile", "orin")).lower()

    # rpi5 profile: a bare Raspberry Pi 5 lacks compute, so YOLO is turned off
    # outright (yolo_enabled=False -> pure Blob tracking + Kalman fusion).
    # Capture/output/tracker all drop to 30; camera_min_yolo_hz keeps only 1.0,
    # so even an external accelerator stick could still correct at a very low rate.
    if profile == "rpi5":
        defaults = HybridConfig(
            profile="rpi5",
            capture_fps=30,
            output_hz=30.0,
            yolo_hz=2.0,
            tracker_hz=30.0,
            yolo_enabled=False,
            camera_min_yolo_hz=1.0,
            camera_focus_yolo_hz=2.0,
        )
    # cuda profile: has a GPU (Jetson etc.); YOLO runs at 12Hz; performance sits
    # between orin and rpi5.
    elif profile == "cuda":
        defaults = HybridConfig(
            profile="cuda",
            capture_fps=60,
            output_hz=60.0,
            yolo_hz=12.0,
            tracker_hz=60.0,
            yolo_enabled=True,
            camera_min_yolo_hz=3.0,
            camera_focus_yolo_hz=12.0,
        )
    # Default orin profile: 60fps / 60Hz output / YOLO 20Hz / batch4, the
    # highest-performance recommended tier.
    else:
        defaults = HybridConfig(profile="orin")

    cam_fps = _value(vision, "CamFps", _value(vision_vals, "CamFps", defaults.capture_fps))
    capture_fps = int(_value(vision, "CaptureFps", cam_fps))
    explicit_yolo_hz = _value(vision, "YoloHz", None)
    # When YoloHz is not set explicitly and (non-rpi5) capture fps <= 30, let
    # YOLO match the capture fps: at low frame rates every frame deserves a
    # model pass, the model is no longer the bottleneck, so no downscaling.
    # Exception: the rpi5 profile - YOLO is off there by default; a 2Hz
    # ultra-low-rate fallback is enough.
    if explicit_yolo_hz is None and profile not in ("rpi5",) and capture_fps <= 30:
        yolo_hz = float(capture_fps)
    else:
        yolo_hz = float(_value(vision, "YoloHz", defaults.yolo_hz))

    cfg = HybridConfig(
        mode=str(_value(vision, "Mode", defaults.mode)).lower(),
        profile=profile,
        capture_fps=capture_fps,
        output_hz=float(_value(vision, "OutputHz", defaults.output_hz)),
        yolo_hz=yolo_hz,
        tracker_hz=float(_value(vision, "TrackerHz", defaults.tracker_hz)),
        yolo_enabled=bool(_value(vision, "YoloEnabled", defaults.yolo_enabled)),
        yolo_model_size=str(_value(vision, "YoloModelSize", defaults.yolo_model_size)),
        yolo_input_size=int(_value(vision, "YoloInputSize", defaults.yolo_input_size)),
        yolo_batch=int(_value(vision, "YoloBatch", defaults.yolo_batch)),
        tracker_roi_scale=float(_value(vision, "TrackerRoiScale", defaults.tracker_roi_scale)),
        tracker_lost_ms=float(_value(vision, "TrackerLostMs", defaults.tracker_lost_ms)),
        tracker_predict_ms=float(_value(vision, "TrackerPredictMs", defaults.tracker_predict_ms)),
        min_ball_area=float(_value(vision, "MinBallBBoxArea", _value(vision_vals, "BlobMinBallArea", defaults.min_ball_area))),
        camera_slots=4,
        adaptive_frame_distribution=bool(
            _value(vision, "AdaptiveFrameDistribution", defaults.adaptive_frame_distribution)
        ),
        camera_min_yolo_hz=float(_value(vision, "CameraMinYoloHz", defaults.camera_min_yolo_hz)),
        camera_focus_yolo_hz=float(_value(vision, "CameraFocusYoloHz", defaults.camera_focus_yolo_hz)),
        camera_focus_hold_ms=float(_value(vision, "CameraFocusHoldMs", defaults.camera_focus_hold_ms)),
        yolo_max_frames_per_tick=int(_value(vision, "YoloMaxFramesPerTick", defaults.yolo_max_frames_per_tick)),
    )

    # overrides: the last-resort override from code/tests; higher priority than settings.
    if overrides:
        for key, value in overrides.items():
            if hasattr(cfg, key) and value is not None:
                setattr(cfg, key, value)
    # ---- clamp normalization: keep each parameter in a physically/logically
    # ---- sane range so a config slip cannot drag down the pipeline ----
    cfg.capture_fps = max(1, int(cfg.capture_fps))
    cfg.output_hz = max(1.0, float(cfg.output_hz))
    # The YOLO rate cannot exceed the capture frame rate (the model cannot
    # process frames that do not exist).
    cfg.yolo_hz = min(float(cfg.capture_fps), max(0.0, float(cfg.yolo_hz)))
    # Blob tracking must at least keep up with the capture frame rate, otherwise
    # high-frequency tracking loses its point.
    cfg.tracker_hz = max(float(cfg.capture_fps), float(cfg.tracker_hz), 1.0)
    cfg.yolo_batch = max(1, int(cfg.yolo_batch))
    # Per-camera guaranteed rate <= yolo_hz; focus rate sits between the
    # guaranteed rate and the total budget (see scheduler.py).
    cfg.camera_min_yolo_hz = min(cfg.yolo_hz, max(0.0, float(cfg.camera_min_yolo_hz)))
    cfg.camera_focus_yolo_hz = min(cfg.yolo_hz, max(cfg.camera_min_yolo_hz, float(cfg.camera_focus_yolo_hz)))
    cfg.camera_focus_hold_ms = max(0.0, float(cfg.camera_focus_hold_ms))
    # Process at most camera_slots (=4) frames per tick: the YOLO budget cap for
    # multiple cameras.
    cfg.yolo_max_frames_per_tick = max(1, min(cfg.camera_slots, int(cfg.yolo_max_frames_per_tick)))
    return cfg
