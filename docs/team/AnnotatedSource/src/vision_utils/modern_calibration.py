# ============================================================================
# ===File responsibility===
#   Loading of pixel2cm_v2 calibration files and the "pixel -> ground cm"
#   projection primitives.
#   Only accepts v2 calibrations with complete metadata (version>=2 /
#   format=pixel2cm_v2 / origin=robot_center / homography_space=raw_pixels);
#   any missing item raises an error.
#
# ===Position in the system===
#   Loaded per camera port by PreProcess.VisionPreUntil._init_calibration();
#   Pixel2CM / CM2Pixel rely on this module for projection.
#
# ===Calibration data flow (projection chain)===
#   Model detection box (640 letterbox) --model_bbox_to_raw inverse--> raw pixels
#   Raw pixels ──[optional] cv2.undistortPoints──► undistorted pixels
#            ──H⁻¹ (inverse of world→raw homography)──► ground-plane mm
#              (origin = robot centre)
#            ──/10──► cm ──► handed to the decision layer
#   Reverse: cm ──×10──► mm ──H──► raw pixels (for visualisation / point drawing)
#
# ===Why only pixel2cm_v2 is accepted===
#   Older formats do not declare the origin, coordinate convention, or the
#   space the homography lives in, so the pixel→ground mapping can silently
#   misalign undetected; with v2's strict validation the projection behaviour
#   is fully deterministic — better to fail at startup than to compete with a
#   wrong calibration.
# ============================================================================

"""Modern camera-to-ground-plane calibration primitives.

The active vision stack accepts only the ``pixel2cm_v2`` calibration format.
Its homography maps the calibrated camera's raw pixels to the ground plane in
millimetres, with the robot centre as the origin.  Model tensors are commonly
letterboxed to 640x640, so detections must be returned to raw camera pixels
before projection.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np


# Raised when a calibration file is missing/corrupt, fails validation, or the
# projection is singular; callers degrade gracefully instead of projecting
# with a wrong calibration.
class ModernCalibrationError(RuntimeError):
    """A calibration cannot safely project a camera observation."""


# Read a string field from npz: scalars are often stored as 0-d arrays,
# so reshape uniformly and take the first value.
def _text(data, key: str) -> str:
    if key not in data.files:
        return ""
    values = np.asarray(data[key]).reshape(-1)
    return str(values[0]) if values.size else ""


# Read a boolean field from npz: strings "1/true/yes/on" count as True;
# missing fields fall back to default.
def _bool(data, key: str, default: bool = False) -> bool:
    if key not in data.files:
        return default
    values = np.asarray(data[key]).reshape(-1)
    if not values.size:
        return default
    value = values[0]
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on"}
    return bool(value)


# Immutable (frozen) calibration record: fields must not be modified after
# loading, preventing accidental runtime edits that would drift projections.
# homography_world_to_raw: homography mapping ground-plane mm → raw pixels
#   (its inverse is used when projecting).
# image_size: raw capture size (width, height) at calibration time; frame
#   sizes are validated against it before projecting.
# camera_matrix/distortion: intrinsics and distortion coefficients
#   (undistortion enabled when undistort_points=True).
@dataclass(frozen=True)
class ModernCalibration:
    path: Path
    homography_world_to_raw: np.ndarray
    image_size: tuple[int, int]
    camera_matrix: np.ndarray
    distortion: np.ndarray
    undistort_points: bool

    # Strictly validated loading: any missing required field / too-low version /
    # convention mismatch / illegal matrix / singular homography raises
    # ModernCalibrationError — better to fail at startup than to project
    # wrong coordinates during a match with a broken calibration.
    @classmethod
    def load(cls, path: str | Path) -> "ModernCalibration":
        calibration_path = Path(path)
        try:
            # allow_pickle=False: calibration files need no object types,
            # which also avoids deserialization risks.
            data = np.load(str(calibration_path), allow_pickle=False)
        except Exception as exc:
            raise ModernCalibrationError(f"cannot load calibration {calibration_path}: {exc}") from exc

        try:
            # Check required fields in one pass; list whichever are missing
            # directly in the error to ease on-site debugging.
            required = {"version", "format", "origin", "coordinate_convention", "homography_space", "image_size", "K", "dist", "H"}
            missing = sorted(required.difference(data.files))
            if missing:
                raise ModernCalibrationError(f"{calibration_path} is not pixel2cm_v2; missing {', '.join(missing)}")
            # Version and format double check: only v2's pixel2cm_v2 has
            # well-defined projection semantics.
            if int(np.asarray(data["version"]).reshape(-1)[0]) < 2 or _text(data, "format") != "pixel2cm_v2":
                raise ModernCalibrationError(f"{calibration_path} is not a pixel2cm_v2 calibration")
            # Origin and coordinate convention: force robot_center so the
            # pixel→cm result is directly comparable to chassis coordinates.
            if _text(data, "origin") != "robot_center" or _text(data, "coordinate_convention") != "robot_center_v2":
                raise ModernCalibrationError(f"{calibration_path} does not use robot_center_v2 coordinates")
            # The homography must be defined in "raw pixel" space; if it lives
            # in the model's 640 letterbox space it must be un-letterboxed first.
            if _text(data, "homography_space") != "raw_pixels":
                raise ModernCalibrationError(f"{calibration_path} homography is not defined in raw pixel space")

            # Size/matrix sanity checks: both shapes and values must be valid.
            image_size = np.asarray(data["image_size"], dtype=np.int64).reshape(-1)
            if image_size.size < 2 or int(image_size[0]) <= 0 or int(image_size[1]) <= 0:
                raise ModernCalibrationError(f"{calibration_path} has invalid image_size")
            homography = np.asarray(data["H"], dtype=np.float64)
            camera_matrix = np.asarray(data["K"], dtype=np.float64)
            distortion = np.asarray(data["dist"], dtype=np.float64)
            if homography.shape != (3, 3) or not np.all(np.isfinite(homography)):
                raise ModernCalibrationError(f"{calibration_path} has invalid homography")
            if camera_matrix.shape != (3, 3) or not np.all(np.isfinite(camera_matrix)):
                raise ModernCalibrationError(f"{calibration_path} has invalid camera matrix")
            # Pre-check homography invertibility: a singular matrix indicates
            # capture errors such as collinear calibration points; projection
            # would inevitably be wrong.
            try:
                np.linalg.inv(homography)
            except np.linalg.LinAlgError as exc:
                raise ModernCalibrationError(f"{calibration_path} has a singular homography") from exc
            return cls(
                path=calibration_path,
                homography_world_to_raw=homography,
                image_size=(int(image_size[0]), int(image_size[1])),
                camera_matrix=camera_matrix,
                distortion=distortion,
                undistort_points=_bool(data, "undistort_points", False),
            )
        finally:
            data.close()

    # Frame size must match the calibration, otherwise the homography mapping
    # is distorted (changing resolution requires recalibration).
    def _validate_frame_size(self, frame_size: tuple[int, int] | None) -> None:
        if frame_size is None:
            return
        observed = (int(frame_size[0]), int(frame_size[1]))
        if observed != self.image_size:
            raise ModernCalibrationError(
                f"calibration {self.path.name} expects raw {self.image_size[0]}x{self.image_size[1]}, got {observed[0]}x{observed[1]}"
            )

    # Apply a homography to homogeneous coordinates: [x,y,1]·M then divide by
    # the third dimension to normalize;
    # a denominator ≈ 0 means the point lies on the homography's vanishing line
    # and maps to infinity — raise immediately.
    @staticmethod
    def _apply_homography(x: float, y: float, matrix: np.ndarray) -> tuple[float, float]:
        point = matrix @ np.array([float(x), float(y), 1.0], dtype=np.float64)
        if abs(float(point[2])) < 1e-12:
            raise ModernCalibrationError("homography mapped observation to infinity")
        point /= point[2]
        return float(point[0]), float(point[1])

    # Raw pixel → ground cm (robot-centre origin), full projection chain:
    #   1) validate the frame size against the calibration (resolution change
    #      requires recalibration);
    #   2) optional undistortion: radial distortion from wide-angle lenses can
    #      shift the homography mapping by several cm;
    #   3) H⁻¹: map pixel coordinates back to the ground-plane mm via the
    #      inverse homography;
    #   4) /10 to convert to cm and keep two decimals for direct use by the
    #      decision layer.
    def pixel_to_cm(self, x: float, y: float, *, frame_size: tuple[int, int] | None = None) -> tuple[float, float]:
        self._validate_frame_size(frame_size)
        raw_x, raw_y = float(x), float(y)
        if self.undistort_points:
            # P=K: undistorted coordinates stay in the original pixel frame,
            # consistent with the space H is defined in.
            point = np.array([[[raw_x, raw_y]]], dtype=np.float64)
            undistorted = cv2.undistortPoints(point, self.camera_matrix, self.distortion, P=self.camera_matrix)
            raw_x, raw_y = float(undistorted[0, 0, 0]), float(undistorted[0, 0, 1])
        # Use the inverse homography to map (undistorted) pixels onto the
        # ground-plane mm, then /10 to cm.
        world_x_mm, world_y_mm = self._apply_homography(raw_x, raw_y, np.linalg.inv(self.homography_world_to_raw))
        return round(world_x_mm / 10.0, 2), round(world_y_mm / 10.0, 2)

    # Inverse projection: cm ──×10──► mm ──H──► raw pixels (rounded),
    # used to draw ground-plane target points back onto the camera image
    # for visualisation / self-check.
    def cm_to_pixel(self, x_cm: float, y_cm: float) -> tuple[int, int]:
        raw_x, raw_y = self._apply_homography(float(x_cm) * 10.0, float(y_cm) * 10.0, self.homography_world_to_raw)
        return int(round(raw_x)), int(round(raw_y))


# Undo the letterbox: model input is a 640×640 aspect-preserving scaled +
# centre-padded image, so detection boxes are in model coordinates. Before
# projecting they must be converted back to raw pixels: subtract the padding,
# divide by the scale, and finally clip to the source image bounds.
def model_bbox_to_raw(
    bbox_xyxy: tuple[float, float, float, float],
    source_size: tuple[int, int],
    model_size: tuple[int, int] = (640, 640),
) -> tuple[float, float, float, float]:
    """Undo the aspect-preserving letterbox used by all detector backends."""

    source_width, source_height = (float(source_size[0]), float(source_size[1]))
    model_width, model_height = (float(model_size[0]), float(model_size[1]))
    if source_width <= 0 or source_height <= 0:
        raise ModernCalibrationError(f"invalid source image size {source_size}")
    # Aspect-preserving scale factor: take the smaller of the width/height
    # ratios (guarantees the whole frame fits inside 640×640).
    scale = min(model_width / source_width, model_height / source_height)
    # Centre padding: number of blank pixels added along the short side
    # after scaling.
    pad_x = (model_width - source_width * scale) / 2.0
    pad_y = (model_height - source_height * scale) / 2.0
    # (model coord - padding) / scale → raw pixel coordinate.
    x1, y1, x2, y2 = bbox_xyxy
    raw = (
        (float(x1) - pad_x) / scale,
        (float(y1) - pad_y) / scale,
        (float(x2) - pad_x) / scale,
        (float(y2) - pad_y) / scale,
    )
    # Clip to [0, source width/height] so the recovered box cannot go out of bounds.
    return (
        max(0.0, min(source_width, raw[0])),
        max(0.0, min(source_height, raw[1])),
        max(0.0, min(source_width, raw[2])),
        max(0.0, min(source_height, raw[3])),
    )
