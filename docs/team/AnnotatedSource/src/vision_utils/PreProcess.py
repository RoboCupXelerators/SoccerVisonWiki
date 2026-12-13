# ============================================================================
# ===File responsibility===
#   Camera management / UVC exposure control / pixel-ground calibration base class.
#   Provides for all vision backends (Hailo / BPU / Blob):
#     1) Multi-camera capture thread: ReadCams continuously reads frames into
#        self.Frames (fixed 4 slots)
#     2) UVC exposure stabilization: auto-metering warm-up first, then lock
#        manual shutter + brightness bias
#     3) pixel2cm_v2 calibration loading and Pixel2CM / CM2Pixel pixel↔cm
#        projection interface
#     4) Optional segmented multi-camera recording (SegmentedMultiCamRecorder)
#
# ===Position in the system===
#   All vision backend classes inherit VisionPreUntil from this file; config
#   comes uniformly from the merged_settings.Settings singleton, runtime data
#   directories are owned by ReasonData, and calibration parsing is done by
#   modern_calibration.py (ModernCalibration).
#
# ===Key constants at a glance===
#   DATA_DIR                       Runtime data dir: prefers ReasonData/data/,
#                                  falls back to vision_utils/VisionDatas/data/
#   MODEL_DIR                      Model weight directory
#   _CAMERA_AUTO_EXPOSURE=3.0      UVC auto exposure mode value (metering + gain coupled)
#   _CAMERA_MANUAL_EXPOSURE=1.0    UVC manual exposure mode value (locked shutter)
#   _CAMERA_BRIGHTNESS_PER_BIAS=16.0  UVC brightness per 1 step of brightness bias
#
# ===Calibration data flow===
#   CalibrationData{port}.npz (pixel2cm_v2)
#        │  ModernCalibration.load()  strict validation of version>=2 / format /
#        │                            origin / homography_space
#        ▼
#   self.CalibrationProjectors[cam_index]
#        │  Pixel2CM(x, y, cam_index)
#        ▼
#   Raw pixel ──[optional] undistort──► undistorted pixel
#            ──H⁻¹──► ground-plane mm (origin = robot centre)
#            ──/10──► cm ──► decision layer
#
# ===Why exposure must be locked===
#   Indoor light flicker + the shutter/gain coupling of auto exposure keep the
#   frame brightness oscillating, so color-block HSV thresholds flicker between
#   working and failing. Stable mode first lets auto exposure (3.0) meter and
#   warm up for ≤3s, then switches to manual (1.0) to lock a fixed shutter
#   (default 68, range 10-500), and uses the brightness bias bias(-4..4)×16 as
#   absolute brightness compensation — locked exposure is the prerequisite of
#   stable recognition.
# ============================================================================

"""Shared vision preprocessing utilities.

This module is used by multiple vision backends (Hailo / BPU / Blob).

Configuration comes from ``merged_settings`` so backend selection, camera
preprocessing, and projection all see the same system config plus optional
vision overlay. Runtime logging and data-directory ownership remain in
``ReasonData``.
"""

from pathlib import Path

_REASON_DATA_DIR_FALLBACK = Path(__file__).resolve().parents[1] / "ReasonData" / "data"

# All active vision modules import this singleton rather than constructing a
# second Settings object from ReasonData or VisionDatas.
from .merged_settings import Settings
from .modern_calibration import ModernCalibration, ModernCalibrationError

try:
    from ReasonData import logger, DATA_DIR as REASON_DATA_DIR  # type: ignore
except Exception:  # pragma: no cover
    try:
        from src.ReasonData import logger, DATA_DIR as REASON_DATA_DIR  # type: ignore
    except Exception:  # pragma: no cover
        import logging

        logger = logging.getLogger(__name__)
        if not logger.handlers:
            logger.addHandler(logging.NullHandler())
        REASON_DATA_DIR = _REASON_DATA_DIR_FALLBACK
import threading
import queue
import time
from concurrent.futures import ThreadPoolExecutor
import cv2
import numpy as np
import pathlib
from dataclasses import dataclass
import atexit
import signal
import datetime

# Directory containing this file (vision_utils/); MODEL_DIR and other paths are
# built from it.
APP_DIR = Path(__file__).parent

# Local (legacy) data dir shipped with vision_utils.
_VISION_LOCAL_DATA_DIR = APP_DIR / "VisionDatas" / "data"

# Prefer ReasonData's runtime data dir when available, so calibration/config/logs
# live under ONE source of truth: `src/ReasonData/data`.
#
# This fixes a long-standing issue where calibration was accidentally read from:
#   /Software/src/vision_utils/VisionDatas/data/Calibration/
# instead of:
#   /Software/src/ReasonData/data/Calibration/
# Runtime data root: prefer ReasonData/data/ (single source of truth);
# fall back to vision_utils' bundled VisionDatas/data/ (legacy path) when
# ReasonData is unavailable. Fixes calibration being accidentally read from
# the old vision_utils directory.
DATA_DIR = Path(REASON_DATA_DIR) if REASON_DATA_DIR is not None else _VISION_LOCAL_DATA_DIR

# Model weight directory (where backend model files are stored).
MODEL_DIR = APP_DIR / "models"

# Empirically verified UVC controls for the deployed cameras. Auto mode keeps
# exposure and gain coupled; brightness is the repeatable compensation control.
# UVC exposure control values verified on real hardware (V4L2 UVC driver convention):
#   3.0 = auto exposure (auto metering + gain coupled, brightness drifts with ambient light)
#   1.0 = manual exposure (locked shutter, used together with a fixed brightness bias)
#   Each +1 step of brightness bias equals UVC brightness +16 (bias -4..4 → brightness ±64)
_CAMERA_AUTO_EXPOSURE = 3.0
_CAMERA_MANUAL_EXPOSURE = 1.0
_CAMERA_BRIGHTNESS_PER_BIAS = 16.0


# Normalize subfolder names configured like '/Calibration/' → 'Calibration'.
# Prevents pathlib from treating the leading '/' as an absolute-path root.
def _norm_rel_folder(folder: str | None, default: str) -> str:
    """Normalize a folder configured like '/Calibration/' to a relative name.

    Many legacy configs include leading/trailing slashes. When using pathlib,
    a leading '/' would turn it into an absolute path, so we must strip it.
    """

    s = (folder or default).strip()
    # turn '', '/', '////' into default
    if not s or set(s) == {"/"}:
        s = default
    # '/Calibration/' -> 'Calibration'
    s = s.strip("/")
    return s or default.strip("/")


# Detect whether we run on a Jetson Nano: only on this platform is GStreamer
# hardware decoding auto-enabled; other platforms stay conservative (legacy
# V4L2) to avoid cameras failing to open due to missing GStreamer elements.
def _is_jetson_nano() -> bool:
    """Best-effort detection of Jetson Nano.

    We *intentionally* only auto-enable hwaccel for Nano because other platforms
    may not have the same GStreamer elements or behave differently.
    """
    try:
        import os

        if os.path.exists("/etc/nv_tegra_release"):
            # All Jetsons have this, but we only enable for Nano.
            # Try model file first.
            model_paths = [
                "/proc/device-tree/model",
                "/sys/firmware/devicetree/base/model",
            ]
            for p in model_paths:
                try:
                    if os.path.exists(p):
                        s = open(p, "rb").read().decode("utf-8", errors="ignore").lower()
                        if "jetson nano" in s:
                            return True
                except Exception:
                    pass
    except Exception:
        pass
    return False


# Build candidate GStreamer pipelines for the Jetson Nano: the MJPG source tries
# in order nvv4l2decoder (V4L2 hw decode) → nvjpegdec → jpegdec (CPU fallback);
# element availability depends on the JetPack version, and if all fail the
# caller falls back to V4L2.
def _build_gst_v4l2_pipelines(
    dev_index: int,
    width: int,
    height: int,
    fps: int,
    codec: str = "mjpg",
) -> list[str]:
    """Build candidate gstreamer pipeline strings for Jetson Nano.

    Notes:
      - For USB MJPEG cameras, `v4l2src ! image/jpeg ! jpegdec` is CPU.
        Some systems have `nvjpegdec`/`nvv4l2decoder mjpeg=1`, but availability
        depends on JetPack build.
      - We keep this conservative: try a Nano-friendly path first, and rely on
        runtime fallback to legacy V4L2 if it fails.
    """
    codec = (codec or "mjpg").lower()
    if codec in ("mjpg", "mjpeg", "jpeg"):
        # MJPEG cameras: different JetPack images may provide different decoders.
        # Try in order:
        #   1) nvv4l2decoder mjpeg=1 (V4L2 HW decode, best when available)
        #   2) nvjpegdec (NVJPEG HW decode, often available)
        #   3) jpegdec (CPU fallback but still via gstreamer; may still help piping)
        base = f"v4l2src device=/dev/video{dev_index} ! image/jpeg,width={width},height={height},framerate={fps}/1 ! "
        tail = " nvvidconv ! video/x-raw,format=BGRx ! videoconvert ! video/x-raw,format=BGR ! appsink drop=1 sync=false"
        return [
            base + "nvv4l2decoder mjpeg=1 !" + tail,
            base + "nvjpegdec !" + tail,
            base + "jpegdec !" + tail,
        ]
    else:
        # Raw YUYV (no decode step needed)
        return [
            (
                f"v4l2src device=/dev/video{dev_index} ! "
                f"video/x-raw,format=YUY2,width={width},height={height},framerate={fps}/1 ! "
                "nvvidconv ! video/x-raw,format=BGRx ! "
                "videoconvert ! video/x-raw,format=BGR ! appsink drop=1 sync=false"
            )
        ]


# Try candidate pipelines in order to open a camera; returns (working handle,
# pipeline used) or (None, None) if all fail.
def _try_open_gstreamer(dev_index: int, width: int, height: int, fps: int, codec: str, logger):
    """Try to open a camera with multiple gstreamer pipelines, return (cap, pipeline) or (None, None)."""
    for pipeline in _build_gst_v4l2_pipelines(dev_index, width, height, fps, codec=codec):
        try:
            cap = cv2.VideoCapture(pipeline, cv2.CAP_GSTREAMER)
            if cap is not None and cap.isOpened():
                return cap, pipeline
        except Exception:
            pass
    return None, None
# Recording config: enable switch, output directory, segment seconds, fps,
# codec/muxer, list of cameras to record (cams), output size (may be
# independent of the capture size, e.g. the default 320×320).
@dataclass
class _RecordConfig:
    enabled: bool
    record_dir: Path
    segment_seconds: int
    fps: int
    codec: str
    ext: str
    cams: list[int] | None = None
    # Writer output size (width, height). If None, use source frame size.
    record_size: tuple[int, int] | None = None


# Segmented multi-camera recorder: one file per camera, rotating every
# segment_seconds (close old, open new). Frames are fed by the external frame
# reading thread (VisionPreUntil.ReadCams); this class only writes to disk,
# decoupled from capture/inference threads, so a slow disk never blocks the
# vision pipeline.
class SegmentedMultiCamRecorder:
    """Write multi-camera frames to segmented video files.

    - One file per camera.
    - Automatically rotates (closes current writers and opens new ones)
      every `segment_seconds`.

    This is designed to be fed by an external camera reading thread
    (i.e. VisionPreUntil.ReadCams), so it only handles writing.
    """

    def __init__(self, logger, cam_ports: list[int], cfg: _RecordConfig):
        self.logger = logger
        self.cam_ports = cam_ports
        self.cfg = cfg

        cam_count = len(self.cam_ports)
        if self.cfg.cams is None:
            self.cams = list(range(cam_count))
        else:
            # sanitize
            self.cams = sorted({int(i) for i in self.cfg.cams if 0 <= int(i) < cam_count})
        if not self.cams:
            self.logger.warning("Recording enabled but RecordCams is empty; nothing will be recorded")

        # index-aligned with camera indices; disabled cams keep None.
        self._writers: list[cv2.VideoWriter | None] = [None] * cam_count
        self._segment_start_ts: float | None = None
        self._frame_size: tuple[int, int] | None = None  # (w, h)
        self._current_paths_tmp: list[Path | None] = [None] * cam_count
        self._current_paths_final: list[Path | None] = [None] * cam_count

        # Prepare directories: {RecordDir}/{cam_index}
        for cam_index in self.cams:
            (self.cfg.record_dir / str(cam_index)).mkdir(parents=True, exist_ok=True)

    def _fourcc(self) -> int:
        codec = (self.cfg.codec or "mp4v").strip()
        if len(codec) != 4:
            self.logger.warning(f"RecordCodec should be 4 chars, got '{codec}', fallback to mp4v")
            codec = "mp4v"
        return cv2.VideoWriter_fourcc(*codec)

    # Open a new segment: probe for a working codec first, then create a writer
    # for each camera to record. File name = datetime prefix + incrementing
    # segment number, guaranteeing no collisions across segments.
    def _open_writers(self, frame_size: tuple[int, int]):
        self._close_writers()
        self._frame_size = frame_size
        # File name prefix: YYYY-MM-DD-HH-MM
        # Add a per-segment increasing number to avoid collision.
        ts_prefix = datetime.datetime.now().strftime("%Y-%m-%d-%H-%M")
        if not hasattr(self, "_segment_index"):
            self._segment_index = 0
        self._segment_index += 1
        seg_no = int(self._segment_index)
        fourcc = self._fourcc()

        # Try open with preferred codec/ext; if fails, fallback.
        # Fallback order:
        #   1) mp4/mp4v (preferred; might fail on some OpenCV builds)
        #   2) mp4/avc1 (H.264; might fail without extra deps)
        #   3) avi/MJPG (usually works almost everywhere)
        candidates: list[tuple[str, str]] = []
        candidates.append((self.cfg.codec, self.cfg.ext))
        # add a couple common fallbacks (avoid duplicates)
        for c in [("mp4v", "mp4"), ("avc1", "mp4"), ("MJPG", "avi")]:
            if (c[0], c[1]) not in candidates:
                candidates.append(c)

        chosen: tuple[str, str] | None = None
        # Recording output size can be configured independently from camera capture size.
        w, h = frame_size
        if self.cfg.record_size is not None:
            w, h = self.cfg.record_size
        for codec, ext in candidates:
            # Probe codecs one by one with a temporary probe file so the real
            # segment file is never corrupted.
            try_fourcc = cv2.VideoWriter_fourcc(*codec)
            # Use a unique probe file name to avoid collision with real segment.
            probe_cam = self.cams[0] if self.cams else 0
            test_path = self.cfg.record_dir / str(probe_cam) / f"{ts_prefix}-{seg_no}._probe_.{ext}"
            test_writer = cv2.VideoWriter(str(test_path), try_fourcc, float(self.cfg.fps), (w, h))
            ok = test_writer.isOpened()
            test_writer.release()
            try:
                # remove empty probe file if created
                if test_path.exists():
                    test_path.unlink(missing_ok=True)  # py>=3.8
            except Exception:
                pass
            if ok:
                chosen = (codec, ext)
                break

        if chosen is None:
            chosen = (self.cfg.codec, self.cfg.ext)
            self.logger.warning(
                f"No working codec found among {candidates}; will still try codec={chosen[0]} ext={chosen[1]}"
            )

        # Persist chosen for the rest of the run
        self.cfg.codec, self.cfg.ext = chosen
        fourcc = cv2.VideoWriter_fourcc(*self.cfg.codec)

        # IMPORTANT:
        # MP4 usually becomes playable only after writer.release() (moov atom is written at the end).
        # To avoid users opening an in-progress file and thinking it is "stuck",
        # we write to "*.tmp.ext" and rename to "*.ext" when the segment is finalized.
        # In short: write to .tmp first and rename at segment finalization — the MP4
        # moov index is only written at release(), so writing directly to the final
        # name yields a file that looks "stuck/corrupt".
        cam_count = len(self.cam_ports)
        self._current_paths_tmp = [None] * cam_count
        self._current_paths_final = [None] * cam_count
        self._writers = [None] * cam_count

        for cam_index in self.cams:
            out_dir = self.cfg.record_dir / str(cam_index)
            final_path = out_dir / f"{ts_prefix}-{seg_no}.{self.cfg.ext}"
            tmp_path = out_dir / f"{ts_prefix}-{seg_no}.tmp.{self.cfg.ext}"
            writer = cv2.VideoWriter(str(tmp_path), fourcc, float(self.cfg.fps), (w, h))
            if not writer.isOpened():
                self.logger.warning(
                    f"VideoWriter open failed: {tmp_path} codec={self.cfg.codec} fps={self.cfg.fps} size={frame_size}"
                )
                # IMPORTANT: store None so `any(self._writers)` reflects actual availability.
                try:
                    writer.release()
                except Exception:
                    pass
                self._writers[cam_index] = None
                self._current_paths_tmp[cam_index] = None
                self._current_paths_final[cam_index] = None
            else:
                self._writers[cam_index] = writer
                self._current_paths_tmp[cam_index] = tmp_path
                self._current_paths_final[cam_index] = final_path
        self._segment_start_ts = time.time()
        self.logger.info(
            f"Recording started: dir={self.cfg.record_dir} segment={self.cfg.segment_seconds}s codec={self.cfg.codec} ext={self.cfg.ext}"
        )

    def _close_writers(self):
        for w in getattr(self, "_writers", []):
            if w is None:
                continue
            try:
                w.release()
            except Exception:
                pass
        # keep structure
        self._writers = [None] * len(self.cam_ports)
        self._segment_start_ts = None

        # Finalize segment by renaming tmp files to final names.
        # Segment finalization: batch-rename the .tmp files to their final
        # names (i.e. "seal" the current segment).
        try:
            for tmp_path, final_path in zip(self._current_paths_tmp, self._current_paths_final):
                try:
                    if tmp_path is None or final_path is None:
                        continue
                    if tmp_path.exists():
                        tmp_path.rename(final_path)
                except Exception as e:
                    self.logger.warning(f"Finalize record segment rename failed: {tmp_path} -> {final_path}: {e}")
        finally:
            self._current_paths_tmp = [None] * len(self.cam_ports)
            self._current_paths_final = [None] * len(self.cam_ports)

    # When the segment duration is reached, close the writers first (the next
    # write reopens on demand), implementing rotation.
    def maybe_rotate(self):
        if self._segment_start_ts is None:
            return
        if time.time() - self._segment_start_ts >= float(self.cfg.segment_seconds):
            # rotation will happen on next write with known size
            self._close_writers()

    def write_frames(self, frames: list[np.ndarray | None]):
        """Write a batch of frames (one per camera)."""

        if not self.cfg.enabled:
            return

        # Determine source frame size from the first valid frame.
        if self._frame_size is None:
            for fr in frames:
                if fr is not None:
                    h, w = fr.shape[:2]
                    self._frame_size = (w, h)
                    break

        if self._frame_size is None:
            # no frames yet
            return

        # Open a segment on first write (or when no writers exist), sized by
        # the first valid frame.
        if not any(self._writers):
            self._open_writers(self._frame_size)

        self.maybe_rotate()
        if not any(self._writers):
            # rotated (closed) above; reopen now
            self._open_writers(self._frame_size)

        # Write each camera frame.
        # Precompute resize target (writer size)
        # The recording output size can be independent of the capture size
        # (default 320×320); resize per frame when configured.
        target_size: tuple[int, int] | None = None
        if self.cfg.record_size is not None:
            target_size = self.cfg.record_size

        for cam_index in self.cams:
            if cam_index >= len(frames):
                continue
            writer = self._writers[cam_index]
            if writer is None:
                continue
            fr = frames[cam_index]
            if fr is None:
                continue
            if target_size is not None:
                try:
                    fr = cv2.resize(fr, target_size)
                except Exception as e:
                    self.logger.warning(f"Record resize failed cam={cam_index} target={target_size}: {e}")
            try:
                writer.write(fr)
            except Exception as e:
                self.logger.warning(f"VideoWriter.write failed cam={cam_index}: {e}")

    def close(self):
        self._close_writers()

# ============================================================================
# Base class of all vision backends, responsibilities at a glance:
#   1) Initialize and hold 4 V4L2 cameras; a background thread continuously
#      reads frames into self.Frames (4 slots)
#   2) UVC exposure stabilization: auto-metering warm-up ≤3s first, then lock
#      manual shutter + brightness bias
#   3) Load pixel2cm_v2 calibration, provide Pixel2CM / CM2Pixel pixel↔cm
#      projection
#   4) Process-level camera cleanup hooks (atexit + SIGINT/SIGTERM): release
#      camera handles no matter how the process exits, preventing "Device or
#      resource busy" on V4L2 devices which would stop cameras opening on the
#      next run.
#   Unit tests / offline inference can skip camera init with init_cams=False.
# ============================================================================
class VisionPreUntil:
    '''
    Base vision pre-utility.

    Notes
    -----
    Historically this class always initialized 4 V4L2 cameras and started
    background threads immediately. For unit-tests / offline inference we also
    support disabling camera initialization via `init_cams=False`.
    '''

    # Process-level registry so SIGINT/SIGTERM/atexit can release cameras even
    # when callers forget to call close(), or when a capture thread is stuck in
    # a blocking VideoCapture.read().
    # Process-level table of live instances: iterated one by one close() during
    # unified SIGINT/SIGTERM/atexit cleanup, covering "caller forgot close()"
    # or "frame reading thread blocked inside read()".
    _active_instances = set()
    _lifecycle_lock = threading.RLock()
    _process_hooks_installed = False
    _prev_sigint = None
    _prev_sigterm = None

    # Process exit hook installation (only once per process):
    # - atexit registers the unified cleanup so cameras are also released on
    #   normal exit as a safety net;
    # - takes over SIGINT/SIGTERM: clean up cameras with a time limit first,
    #   then forward to the previous handler, ensuring the V4L2 devices are
    #   not held after Ctrl+C / kill so they can open immediately next time.
    @classmethod
    def _install_process_hooks(cls) -> None:
        """Register atexit + signal cleanup once per process."""
        with cls._lifecycle_lock:
            if cls._process_hooks_installed:
                return
            cls._process_hooks_installed = True
            try:
                atexit.register(cls._cleanup_all_instances)
            except Exception:
                pass

            def _make_handler(previous):
                # Custom signal handler: best-effort camera cleanup (limited to 0.3s),
                # then the previous handler, finally falling back to the default
                # interrupt behaviour / normal exit code.
                def _handler(signum, frame):
                    try:
                        cls._cleanup_all_instances(join_timeout=0.3)
                    except Exception:
                        pass
                    if callable(previous):
                        try:
                            previous(signum, frame)
                            return
                        except Exception:
                            pass
                    if signum == signal.SIGINT:
                        try:
                            signal.default_int_handler(signum, frame)
                            return
                        except Exception:
                            pass
                    raise SystemExit(128 + int(signum))

                return _handler

            try:
                cls._prev_sigint = signal.getsignal(signal.SIGINT)
                signal.signal(signal.SIGINT, _make_handler(cls._prev_sigint))
            except Exception:
                # signal may fail in non-main threads / embedded interpreters
                pass
            try:
                cls._prev_sigterm = signal.getsignal(signal.SIGTERM)
                signal.signal(signal.SIGTERM, _make_handler(cls._prev_sigterm))
            except Exception:
                pass

    @classmethod
    def _register_instance(cls, instance) -> None:
        cls._install_process_hooks()
        with cls._lifecycle_lock:
            cls._active_instances.add(instance)

    @classmethod
    def _unregister_instance(cls, instance) -> None:
        with cls._lifecycle_lock:
            cls._active_instances.discard(instance)

    @classmethod
    def _cleanup_all_instances(cls, join_timeout: float = 0.5) -> None:
        # Snapshot all live instances and close them one by one (with a join
        # time limit), swallowing per-instance exceptions so one failing camera
        # never blocks the cleanup of the others.
        with cls._lifecycle_lock:
            instances = list(cls._active_instances)
        for instance in instances:
            try:
                instance.close(join_timeout=join_timeout)
            except Exception:
                pass

    # Parameters:
    #   init_cams=True starts cameras normally; False is for unit tests /
    #                  offline inference (no hardware touched).
    #   cam_ports      camera device number list, defaults to Settings.Vision.CamPorts,
    #                  default [0, 2, 4, 6], meaning: 0=rear 2=left 4=front 6=right
    #                  (a UVC camera occupies two video nodes per physical device;
    #                  only the even nodes carry the video stream, hence even ports).
    # When Record is enabled an extra recording thread is created: default output
    # 320×320, one segment per 60s.
    def __init__(self, init_cams: bool = True, cam_ports=None):
        # Allow subclasses to pre-create a stop event.
        # If not provided, create one so we can shutdown gracefully in tests.
        if not hasattr(self, "_stop_event") or self._stop_event is None:
            self._stop_event = threading.Event()

        # Guard against re-entrant/double close (common on signal + atexit + __del__).
        self._close_lock = threading.RLock()
        self._closed = False
        self._cams_lock = threading.RLock()

        self.cfg = Settings
        self.logger = logger

        # TODO put into settings
        # self.CamPorts = [8,10,1,5]
        self.CamPorts = cam_ports or list(getattr(Settings.Vision, "CamPorts", [0, 2, 4, 6]))
        self.StopRecord = 0

        self.Cams = []
        # Always keep 4 slots, even when cameras are not initialized.
        # Fixed 4-slot frame buffer: consumers index frames by slot; slots that
        # are uninitialized or failed to read hold None.
        self.Frames = [None, None, None, None]
        self.Videos = []

        self.BallPos = [0,0]

        # thread lifecycle (for clean shutdown)
        self.ReadCamsThread = None
        self.VideoRecordThread = None

        # recorder (optional)
        self._recorder: SegmentedMultiCamRecorder | None = None

        if init_cams:
            self.InitCam(self.CamPorts)

        self.ReadCamTF = 0
        self.PreProcessTF = 0
        self.InferTF = 0
        self.PostProcessTF = 0
        self.PreProcessMs = 0.0
        self.InferMs = 0.0
        self.InferBatchMs = 0.0
        self.InferBatchSize = 0
        self.PostProcessMs = 0.0


        if init_cams:
            self.ReadCamsThread = threading.Thread(target=self.ReadCams)
            self.ReadCamsThread.daemon = True
            # Start the resident frame reading thread (daemon: dies when the main
            # process exits), and register it in the process-level cleanup table
            # so cameras are released even on abnormal exit.
            self.ReadCamsThread.start()
            # Always track live camera owners so unexpected process exit can
            # still release V4L2/GStreamer handles.
            self._register_instance(self)

        # Recording initialization (isolated; does not affect non-record runs)
        # Recording initialization is fully isolated from camera init; runs
        # without Record enabled are unaffected.
        # Relative paths ("./Records") are anchored under ReasonData/data/ so
        # recordings do not scatter across working directories.
        vision_vals = getattr(self.cfg, "VisionVals", object())
        vision_cfg = getattr(self.cfg, "Vision", object())
        if getattr(vision_vals, "Record", getattr(vision_cfg, "Record", False)):
            # Default: store recordings next to ReasonData log file (ReasonData/data).
            record_dir_val = str(getattr(vision_vals, "RecordDir", getattr(vision_cfg, "RecordDir", "./Records")))
            record_dir_path = Path(record_dir_val)
            if not record_dir_path.is_absolute() and REASON_DATA_DIR is not None:
                # Normalize "./xxx" -> "xxx" so it becomes {DATA_DIR}/xxx
                if record_dir_val.startswith("./"):
                    record_dir_path = Path(record_dir_val[2:])
                record_dir_path = Path(REASON_DATA_DIR) / record_dir_path

            self._recorder = SegmentedMultiCamRecorder(
                logger=self.logger,
                cam_ports=self.CamPorts,
                cfg=_RecordConfig(
                    enabled=True,
                    record_dir=record_dir_path,
                    cams=list(getattr(vision_vals, "RecordCams", [0, 1, 2, 3])),
                    record_size=(
                        int(getattr(vision_vals, "RecordWidth", 320)),
                        int(getattr(vision_vals, "RecordHeight", 320)),
                    ),
                    segment_seconds=int(getattr(vision_vals, "RecordSegmentSeconds", 60)),
                    fps=int(getattr(vision_vals, "RecordFPS", 30)),
                    codec=str(getattr(vision_vals, "RecordCodec", "mp4v")),
                    ext=str(getattr(vision_vals, "RecordExt", "mp4")),
                ),
            )

            self.VideoRecordThread = threading.Thread(target=self.VideoRecord)
            self.VideoRecordThread.daemon = True
            self.VideoRecordThread.start()


    def close(self, join_timeout: float = 1.0):
        """Stop background threads and release camera/video resources.

        Important ordering note:
        OpenCV `VideoCapture.read()` can block indefinitely. We therefore
        release cameras *before* joining the reader thread so a stuck read is
        interrupted by the handle teardown whenever the backend allows it.
        """
        close_lock = getattr(self, "_close_lock", None)
        if close_lock is None:
            close_lock = threading.RLock()
            self._close_lock = close_lock

        with close_lock:
            if getattr(self, "_closed", False):
                return
            self._closed = True

            self.stop()

            # Release cameras first so blocked reader threads can observe errors
            # and exit instead of holding device nodes forever.
            # Release order matters: release cameras before joining the reader thread.
            # VideoCapture.read() may block indefinitely; once the handle is
            # released a blocked read errors out and returns so the thread can
            # exit; the reverse order may block forever and hold the device.
            self._release_cameras()

            for t in (getattr(self, "ReadCamsThread", None), getattr(self, "VideoRecordThread", None)):
                try:
                    if t is not None and t.is_alive():
                        t.join(timeout=join_timeout)
                except Exception:
                    pass

            # release videos / segment headers
            try:
                self.CloseVideo()
            except Exception:
                pass

            self._unregister_instance(self)

    def _release_cameras(self) -> None:
        """Release all owned VideoCapture handles and clear the camera list."""
        cams_lock = getattr(self, "_cams_lock", None)
        if cams_lock is None:
            cams_lock = threading.RLock()
            self._cams_lock = cams_lock

        with cams_lock:
            cams = list(getattr(self, "Cams", []) or [])
            self.Cams = []

        for cam in cams:
            try:
                if cam is None:
                    continue
                cam.release()
            except Exception:
                pass

    def _camera_snapshot(self) -> list:
        """Thread-safe snapshot of current camera handles."""
        cams_lock = getattr(self, "_cams_lock", None)
        if cams_lock is None:
            return list(getattr(self, "Cams", []) or [])
        try:
            with cams_lock:
                return list(getattr(self, "Cams", []) or [])
        except Exception:
            return list(getattr(self, "Cams", []) or [])

    # Read the configured exposure mode and normalize to 0/1: 1=stable (locked
    # manual shutter), 0=flexible (auto).
    # Legacy config compatibility: when no ExposureMode field exists, infer
    # from AutoExposure (1.0 = manual).
    def _configured_exposure_mode(
        self,
        legacy_auto_exposure: float = _CAMERA_AUTO_EXPOSURE,
    ) -> int:
        """Return normalized exposure mode from settings."""

        vision_vals = getattr(self.cfg, "VisionVals", object())
        exposure_mode = getattr(vision_vals, "ExposureMode", None)
        if exposure_mode is None:
            legacy_auto_exposure = getattr(
                vision_vals,
                "AutoExposure",
                legacy_auto_exposure,
            )
            try:
                exposure_mode = 1 if int(legacy_auto_exposure) == 1 else 0
            except (TypeError, ValueError):
                exposure_mode = 0
        else:
            try:
                exposure_mode = 1 if int(exposure_mode) == 1 else 0
            except (TypeError, ValueError):
                exposure_mode = 0

        return exposure_mode

    # Brightness compensation steps: clamped to -4..4; each step equals UVC
    # brightness 16 (see the constant definitions).
    # Absolute value instead of an increment: after restart/reopen the same
    # absolute value is written again, so no compounding drift.
    def _configured_exposure_bias(self) -> int:
        """Return the persistent camera brightness compensation step."""

        value = getattr(getattr(self.cfg, "VisionVals", object()), "ExposureBias", 0)
        try:
            return max(-4, min(4, int(value)))
        except (TypeError, ValueError):
            return 0

    # Shutter value locked in stable mode (UVC absolute exposure), clamped to
    # 10..500, default 68.
    def _configured_manual_exposure(self, fallback: float = 68.0) -> float:
        """Return the fixed, persistent stable-mode UVC exposure value."""

        vision_vals = getattr(self.cfg, "VisionVals", object())
        value = getattr(vision_vals, "ManualExposure", None)
        if value is None:
            value = getattr(vision_vals, "Exposure", fallback)
        try:
            return max(10.0, min(500.0, float(value)))
        except (TypeError, ValueError):
            return float(fallback)

    # Apply one exposure configuration to an already-opened V4L2 camera (core method).
    #
    # Why exposure must be locked: indoor light flicker + the continuous
    # shutter/gain coupling of auto exposure make color-block HSV thresholds
    # flicker between working and failing; locked exposure is the prerequisite
    # of stable recognition.
    #
    # Stable mode (mode=1) flow:
    #   1) Switch to auto exposure (3.0) first so the camera meters itself,
    #      warming up to at most 3s until brightness settles;
    #   2) Lock manual exposure (1.0), writing a fixed shutter (default 68,
    #      range 10-500);
    #   3) Write the brightness bias (bias -4..4 → brightness = bias×16,
    #      absolute compensation, never compounds across restarts);
    #   4) After each step verify with a get() read-back; warn if any step
    #      did not take effect.
    # Note: never use the exposure read back in auto mode as a manual target —
    # it excludes the automatic gain.
    def _apply_camera_exposure(
        self,
        cam,
        port: int,
        exposure_mode: int,
        exposure_bias: int,
        manual_exposure: float,
    ) -> dict:
        """Apply one exposure profile to an already-opened V4L2 camera.

        Flexible mode keeps continuous auto exposure. Stable mode gives auto
        metering time to settle, then locks a configured absolute shutter
        value. Bias is an absolute brightness compensation, so it cannot
        compound across restarts.
        """

        if cam is None:
            return {"port": int(port), "success": False, "error": "camera unavailable"}

        metered_exposure = None
        metering_auto_exposure = None
        target_brightness = max(
            -64.0,
            min(64.0, float(exposure_bias) * _CAMERA_BRIGHTNESS_PER_BIAS),
        )
        target_manual_exposure = max(10.0, min(500.0, float(manual_exposure)))
        applied_manual_exposure = None
        try:
            if exposure_mode == 1:
                # The device accepts stable exposure only after auto (3) has
                # warmed up, then manual (1).  Never use the auto-reported
                # exposure as a new target: it excludes the auto gain value.
                cam.set(cv2.CAP_PROP_AUTO_EXPOSURE, _CAMERA_AUTO_EXPOSURE)
                # Warm-up window ≤3s: if the frame reading thread is already
                # running just wait (two threads cannot read the same device
                # concurrently), otherwise actively read-and-drop frames to
                # help metering converge.
                deadline = time.monotonic() + 3.0
                reader = getattr(self, "ReadCamsThread", None)
                while time.monotonic() < deadline:
                    if reader is not None and reader.is_alive():
                        # The existing reader supplies frames to the camera;
                        # do not read concurrently from this thread.
                        time.sleep(0.1)
                    else:
                        ok, _frame = cam.read()
                        if not ok:
                            time.sleep(0.02)
                # Record the metering result (logging only, never used as a target value).
                metered_exposure = float(cam.get(cv2.CAP_PROP_EXPOSURE))
                metering_auto_exposure = float(cam.get(cv2.CAP_PROP_AUTO_EXPOSURE))
                auto_exposure_set = bool(
                    abs(metering_auto_exposure - _CAMERA_AUTO_EXPOSURE) <= 0.25
                )
                # Switch to manual mode, then write the fixed shutter and the
                # brightness bias in sequence, verifying each step by read-back.
                cam.set(cv2.CAP_PROP_AUTO_EXPOSURE, _CAMERA_MANUAL_EXPOSURE)
                time.sleep(0.05)
                manual_auto_exposure = float(cam.get(cv2.CAP_PROP_AUTO_EXPOSURE))
                cam.set(cv2.CAP_PROP_EXPOSURE, target_manual_exposure)
                time.sleep(0.05)
                applied_manual_exposure = float(cam.get(cv2.CAP_PROP_EXPOSURE))
                cam.set(cv2.CAP_PROP_BRIGHTNESS, target_brightness)
                applied_brightness = float(cam.get(cv2.CAP_PROP_BRIGHTNESS))
                exposure_set = bool(
                    abs(manual_auto_exposure - _CAMERA_MANUAL_EXPOSURE) <= 0.25
                    and abs(applied_manual_exposure - target_manual_exposure) <= 1.0
                    and abs(applied_brightness - target_brightness) <= 1.0
                )
            else:
                # Flexible mode: keep auto exposure continuously adjusting, only
                # apply the brightness bias as absolute compensation.
                cam.set(cv2.CAP_PROP_AUTO_EXPOSURE, _CAMERA_AUTO_EXPOSURE)
                metering_auto_exposure = float(cam.get(cv2.CAP_PROP_AUTO_EXPOSURE))
                auto_exposure_set = bool(
                    abs(metering_auto_exposure - _CAMERA_AUTO_EXPOSURE) <= 0.25
                )
                cam.set(cv2.CAP_PROP_BRIGHTNESS, target_brightness)
                applied_brightness = float(cam.get(cv2.CAP_PROP_BRIGHTNESS))
                exposure_set = bool(abs(applied_brightness - target_brightness) <= 1.0)
            actual_auto_exposure = float(cam.get(cv2.CAP_PROP_AUTO_EXPOSURE))
            actual_exposure = float(cam.get(cv2.CAP_PROP_EXPOSURE))
            actual_brightness = float(cam.get(cv2.CAP_PROP_BRIGHTNESS))
        except Exception as e:
            self.logger.warning(f"Camera exposure apply failed: /dev/video{port}: {e}")
            return {"port": int(port), "success": False, "error": str(e)}

        success = bool(auto_exposure_set and exposure_set)
        if not success:
            self.logger.warning(
                f"Camera exposure control unsupported: /dev/video{port} "
                f"mode={exposure_mode}"
            )
        else:
            self.logger.info(
                f"Camera exposure configured: /dev/video{port} "
                f"mode={exposure_mode} auto={actual_auto_exposure} "
                f"exposure={actual_exposure} brightness={actual_brightness} "
                f"manual={target_manual_exposure if exposure_mode == 1 else None} "
                f"bias={exposure_bias} metered={metered_exposure} "
                f"meter_auto={metering_auto_exposure}"
            )
        return {
            "port": int(port),
            "success": success,
            "mode": exposure_mode,
            "auto_exposure": actual_auto_exposure,
            "exposure": actual_exposure,
            "brightness": actual_brightness,
            "metered_exposure": metered_exposure,
            "metering_auto_exposure": metering_auto_exposure,
            "manual_exposure": applied_manual_exposure,
            "target_manual_exposure": target_manual_exposure if exposure_mode == 1 else None,
            "target_brightness": target_brightness,
        }

    # Hot-update exposure without restarting vision: parameters default to the
    # current config and are validated/clamped when passed explicitly;
    # then synchronously write back into the Settings singleton (guaranteeing
    # consistency for later camera reopens), finally applying to each camera.
    def ApplyExposureSettings(
        self,
        exposure_mode: int | None = None,
        exposure_bias: int | None = None,
        manual_exposure: float | None = None,
    ) -> list[dict]:
        """Apply exposure settings to active cameras without restarting vision."""

        configured_mode = self._configured_exposure_mode()
        configured_bias = self._configured_exposure_bias()
        configured_manual_exposure = self._configured_manual_exposure()
        if exposure_mode is None:
            exposure_mode = configured_mode
        else:
            try:
                exposure_mode = 1 if int(exposure_mode) == 1 else 0
            except (TypeError, ValueError):
                exposure_mode = configured_mode
        if exposure_bias is None:
            exposure_bias = configured_bias
        else:
            try:
                exposure_bias = max(-4, min(4, int(exposure_bias)))
            except (TypeError, ValueError):
                exposure_bias = configured_bias
        if manual_exposure is None:
            manual_exposure = configured_manual_exposure
        else:
            try:
                manual_exposure = max(10.0, min(500.0, float(manual_exposure)))
            except (TypeError, ValueError):
                manual_exposure = configured_manual_exposure
        # Keep the in-memory singleton coherent with the setting just saved by
        # the control panel, including any later camera reopen.
        for section_name in ("Vision", "VisionVals"):
            section = getattr(self.cfg, section_name, None)
            if section is not None:
                setattr(section, "ExposureMode", exposure_mode)
                setattr(section, "ExposureBias", exposure_bias)
                setattr(section, "ManualExposure", manual_exposure)
                setattr(section, "Exposure", manual_exposure)
                setattr(section, "ExposeVal", manual_exposure)
                setattr(
                    section,
                    "AutoExposure",
                    _CAMERA_MANUAL_EXPOSURE
                    if exposure_mode == 1
                    else _CAMERA_AUTO_EXPOSURE,
                )

        ports = list(getattr(self, "CamPorts", []) or [])
        results = []
        for index, cam in enumerate(self._camera_snapshot()):
            port = ports[index] if index < len(ports) else index
            result = self._apply_camera_exposure(
                cam,
                port,
                exposure_mode,
                exposure_bias,
                manual_exposure,
            )
            results.append(result)
        return results

    def _safe_cam_read(self, cam):
        """Read one frame, tolerating released/invalid captures during shutdown."""
        if cam is None:
            return False, None
        try:
            if hasattr(cam, "isOpened") and not cam.isOpened():
                return False, None
        except Exception:
            return False, None
        try:
            return cam.read()
        except Exception:
            return False, None

    # Force-release and reopen cameras: used to recover when the device state
    # is dirty after an unclean previous exit or when the capture path is stuck;
    # after reopening, ensure the frame reading thread is running (rebuild and
    # re-register with the cleanup table if absent).
    def reopen_cameras(self, cam_ports=None, **init_kwargs) -> None:
        """Force-release then re-open cameras.

        Useful after an unclean previous run or when a capture path gets stuck.
        """
        ports = list(cam_ports) if cam_ports is not None else list(getattr(self, "CamPorts", []) or [])
        self.CamPorts = ports
        self._release_cameras()
        if not ports:
            return
        try:
            self.InitCam(ports, **init_kwargs)
        except Exception as e:
            self.logger.error(f"reopen_cameras failed: {e}")

        # Ensure a reader is running after a forced reopen.
        thread = getattr(self, "ReadCamsThread", None)
        if thread is None or not thread.is_alive():
            if not hasattr(self, "_stop_event") or self._stop_event is None:
                self._stop_event = threading.Event()
            else:
                try:
                    self._stop_event.clear()
                except Exception:
                    self._stop_event = threading.Event()
            self._closed = False
            self.ReadCamsThread = threading.Thread(target=self.ReadCams, daemon=True)
            self.ReadCamsThread.start()
            self._register_instance(self)

    def __del__(self):
        try:
            self.close(join_timeout=0.2)
        except Exception:
            pass

    # Initialize calibration: load {DATA_DIR}/{CalibrationFolder}/CalibrationData{port}.npz
    # per camera port.
    #
    # Why only pixel2cm_v2 is accepted: older formats lack a version number /
    # origin convention / homography space declaration, making it impossible to
    # safely determine "which ground patch a pixel maps to and where the origin
    # is", so projections can silently misalign; the v2 format enforces
    # version>=2, format=pixel2cm_v2, origin=robot_center and
    # homography_space=raw_pixels — all four checks must pass, ruling out old
    # files being mixed in.
    # Cameras whose calibration fails to load keep a None placeholder and are
    # recorded in CalibrationErrors, so a single bad calibration never takes
    # down the whole vision process.
    def _init_calibration(self):
        """Load only pixel2cm_v2 raw-pixel-to-ground-plane calibrations."""

        projectors: list[ModernCalibration | None] = []
        calibration_errors: list[str] = []

        vision_vals = getattr(self.cfg, "VisionVals", object())
        vision_cfg = getattr(self.cfg, "Vision", object())
        calib_sub = _norm_rel_folder(
            getattr(vision_vals, "CalibrationFolder", getattr(vision_cfg, "CalibrationFolder", None)),
            "Calibration",
        )
        # The calibration directory likewise treats ReasonData/data as the single
        # source of truth (see the DATA_DIR comments).
        calib_dir = DATA_DIR / calib_sub
        for port in self.CamPorts:
            npz_path = calib_dir / f"CalibrationData{port}.npz"
            try:
                projectors.append(ModernCalibration.load(npz_path))
            except Exception as e:
                self.logger.error(f"Modern calibration required for camera port {port} ({npz_path}): {e}")
                projectors.append(None)
                calibration_errors.append(str(e))

        self.CalibrationProjectors = projectors
        self.CalibrationModes = ["modern" if projector is not None else "missing" for projector in projectors]
        self.CalibrationImageSizes = [None if projector is None else projector.image_size for projector in projectors]
        self.CalibrationErrors = calibration_errors

    # Hot-reload calibration (called after the control panel saves a new
    # calibration); returns per-camera modes and the error list.
    def reload_calibration(self):
        self._init_calibration()
        return {"modes": list(getattr(self, "CalibrationModes", [])), "errors": list(getattr(self, "CalibrationErrors", []))}


    # Apply a 3x3 perspective matrix to a single pixel point with homogeneous
    # division; returns integer (row, col) = (y, x).
    def ApplyPerspectiveTransform(self, X, Y, Matrix):
        """Apply a 3x3 perspective matrix on a pixel point."""
        point = np.array([X, Y, 1], dtype=np.float64)
        transformed = Matrix @ point
        transformed /= transformed[2]
        return int(transformed[1]), int(transformed[0])

    # Same as above but returns floats; when the denominator is too small
    # (mapped to infinity, point on the homography's vanishing line) the input
    # is returned unchanged.
    def _apply_homography_float(self, X, Y, Matrix):
        point = np.array([float(X), float(Y), 1.0], dtype=np.float64)
        transformed = Matrix @ point
        if abs(float(transformed[2])) < 1e-12:
            return float(X), float(Y)
        transformed /= transformed[2]
        return float(transformed[0]), float(transformed[1])

    # Undistort a single pixel point with intrinsics + distortion coefficients
    # (P=K keeps the pixel frame unshifted/unscaled).
    @staticmethod
    def _undistort_point(X, Y, K, dist):
        pt = np.array([[[float(X), float(Y)]]], dtype=np.float64)
        und = cv2.undistortPoints(pt, K, dist, P=K)
        return float(und[0, 0, 0]), float(und[0, 0, 1])


    # Raw pixel → robot-centre ground coordinates (cm). Coordinate chain:
    #   Raw pixel ──[optional] cv2.undistortPoints──► undistorted pixel
    #            ──H⁻¹ inverse homography──► ground-plane mm (origin = robot centre)
    #            ──/10──► cm
    # Raises ModernCalibrationError when this camera port has no valid
    # calibration; callers can degrade accordingly.
    def Pixel2CM(self, X, Y, CamIndex: int, frame_size: tuple[int, int] | None = None):
        """Project a raw camera pixel to the calibrated robot-centred ground plane."""

        if not hasattr(self, "CalibrationProjectors"):
            self._init_calibration()
        try:
            projector = self.CalibrationProjectors[int(CamIndex)]
            if projector is None:
                raise ModernCalibrationError(f"camera {CamIndex} has no modern calibration")
            return projector.pixel_to_cm(X, Y, frame_size=frame_size)
        except Exception as exc:
            raise ModernCalibrationError(f"Pixel2CM failed (CamIndex={CamIndex}, X={X}, Y={Y}): {exc}") from exc


    # Reverse of the chain above: robot-centre ground cm ──×10──► mm ──H──► raw
    # pixels, used to draw desired ground waypoints back onto the camera image
    # for visualisation / self-check.
    def CM2Pixel(self, X, Y, CamIndex: int):
        """Project a robot-centred ground-plane point into raw camera pixels."""

        if not hasattr(self, "CalibrationProjectors"):
            self._init_calibration()
        try:
            projector = self.CalibrationProjectors[int(CamIndex)]
            if projector is None:
                raise ModernCalibrationError(f"camera {CamIndex} has no modern calibration")
            return projector.cm_to_pixel(X, Y)
        except Exception as exc:
            raise ModernCalibrationError(f"CM2Pixel failed (CamIndex={CamIndex}, X={X}, Y={Y}): {exc}") from exc


    # Empty implementation kept for the legacy interface: recording is now
    # handled by SegmentedMultiCamRecorder.
    def InitVideo(self):
        """Backward-compatible stub.

        Recording is now handled by SegmentedMultiCamRecorder.
        Kept to avoid breaking external code that may call InitVideo/CloseVideo.
        """
        return

    def CloseVideo(self):
        """Backward-compatible stub. See InitVideo."""
        if getattr(self, "_recorder", None) is not None:
            try:
                self._recorder.close()
            except Exception:
                pass

    # Recording thread: feeds the current 4-slot Frames to the recorder at the
    # RecordFPS period. A separate thread + shallow copy of Frames avoids races
    # with the frame reading thread and never blocks inference.
    def VideoRecord(self):
        """Recording loop.

        The actual file writing is handled by `SegmentedMultiCamRecorder`.
        We keep this thread separate from camera reading/inference to avoid
        blocking the pipeline when filesystem is slow.
        """
        fps = int(getattr(getattr(self.cfg, "VisionVals", object()), "RecordFPS", 30))
        period = 1.0 / float(max(1, fps))
        while not self._stop_event.is_set():
            if getattr(self, "_recorder", None) is not None:
                try:
                    # copy to avoid race with ReadCams updating the list
                    frames = list(getattr(self, "Frames", []))
                    self._recorder.write_frames(frames)
                except Exception as e:
                    self.logger.warning(f"Recorder write_frames failed: {e}")
            time.sleep(period)


    # Open cameras and apply the exposure configuration.
    # Default 640×480@30fps (overridable via Settings.VisionVals.CamWidth/Height/Fps);
    # the V4L2 backend forces the MJPG fourcc: under USB bandwidth limits only
    # MJPG sustains full native resolution frame rate;
    # GStreamer hw decode is auto-enabled only on Jetson Nano (CaptureBackend=auto);
    # on failure fall back per camera to V4L2.
    # Exposure is applied concurrently via a thread pool: each camera's metering
    # warm-up takes 2-3s, so serializing would cost the sum of all cameras.
    def InitCam(self, CamPorts, Width=640, Height=480, AutoExposure=3, Exposure=157, Brightness=0, Contrast=32, Saturation=64):
        """Initialize cameras.

        Backward compatible behavior:
          - still exposes `self.Cams` as a list of cv2.VideoCapture
          - still supports all existing callers without changes

        New behavior (isolated by platform/config):
          - When Settings.VisionVals.CaptureBackend == 'auto' and device is Jetson Nano,
            try to open cameras via GStreamer pipeline (hw accel).
          - If GStreamer fails, fallback to legacy V4L2 VideoCapture.
        """

        # Read config with safe defaults (old configs won't have these keys)
        backend = getattr(getattr(self.cfg, "VisionVals", object()), "CaptureBackend", "auto")
        codec = getattr(getattr(self.cfg, "VisionVals", object()), "CaptureCodec", "mjpg")
        Width = int(getattr(getattr(self.cfg, "VisionVals", object()), "CamWidth", Width))
        Height = int(getattr(getattr(self.cfg, "VisionVals", object()), "CamHeight", Height))
        fps = int(getattr(getattr(self.cfg, "VisionVals", object()), "CamFps", 30))
        exposure_mode = self._configured_exposure_mode(AutoExposure)
        exposure_bias = self._configured_exposure_bias()
        manual_exposure = self._configured_manual_exposure(Exposure)
        camera_entries = []

        # Whether to use GStreamer: gstreamer=force on / v4l2=force off / auto=only on Nano.
        use_gst = False
        if isinstance(backend, str):
            b = backend.lower()
            if b == "gstreamer":
                use_gst = True
            elif b == "v4l2":
                use_gst = False
            else:  # auto
                use_gst = _is_jetson_nano()

        for Port in CamPorts:
            Cam = None
            is_v4l2 = False

            # Try gstreamer first (Jetson Nano only by default)
            if use_gst:
                try:
                    Cam, pipeline = _try_open_gstreamer(Port, Width, Height, fps, codec=codec, logger=self.logger)
                    if Cam is None:
                        self.logger.warning(
                            f"GStreamer open failed for /dev/video{Port} codec={codec}, fallback to V4L2"
                        )
                    else:
                        self.logger.info(
                            f"Camera opened with GStreamer: /dev/video{Port} codec={codec} {Width}x{Height}@{fps}"
                        )
                        if pipeline:
                            self.logger.debug(f"GStreamer pipeline: {pipeline}")
                except Exception as e:
                    self.logger.warning(f"GStreamer init exception for /dev/video{Port}: {e}. Fallback to V4L2")
                    Cam = None

            # Legacy V4L2 backend
            # Legacy V4L2 backend: MJPG + target resolution; on failure release
            # and set None, keeping camera_entries slots one-to-one with ports.
            if Cam is None:
                Cam = cv2.VideoCapture(Port, cv2.CAP_V4L2)
                is_v4l2 = True
                Cam.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
                Cam.set(cv2.CAP_PROP_FRAME_WIDTH, Width)
                Cam.set(cv2.CAP_PROP_FRAME_HEIGHT, Height)
                if not Cam.isOpened():
                    self.logger.error(f"Camera open failed: /dev/video{Port} (index={Port})")
                    try:
                        Cam.release()
                    except Exception:
                        pass
                    Cam = None

            camera_entries.append((Port, Cam, is_v4l2))

        # Every V4L2 camera has an independent file descriptor. Metering them
        # serially made startup take the sum of all warm-up windows; configure
        # them concurrently while preserving the configured camera order.
        # Concurrent exposure application: each V4L2 camera has an independent
        # file descriptor; serial metering warm-up would take the sum of all
        # warm-up windows, while a thread pool brings the total down to ≈ the
        # slowest camera, still collecting results in configured order.
        v4l2_entries = [
            (index, port, cam)
            for index, (port, cam, is_v4l2) in enumerate(camera_entries)
            if is_v4l2 and cam is not None
        ]
        if v4l2_entries:
            workers = min(len(v4l2_entries), 4)
            with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="CameraExposure") as executor:
                futures = {
                    executor.submit(
                        self._apply_camera_exposure,
                        cam,
                        port,
                        exposure_mode,
                        exposure_bias,
                        manual_exposure,
                    ): index
                    for index, port, cam in v4l2_entries
                }
                for future, index in futures.items():
                    port = camera_entries[index][0]
                    try:
                        future.result()
                    except Exception as error:
                        self.logger.warning(
                            f"Camera exposure worker failed: /dev/video{port}: {error}"
                        )

        # Contrast/saturation need no metering; set them uniformly after opening,
        # then write the handles into self.Cams in order.
        for _port, Cam, is_v4l2 in camera_entries:
            if Cam is not None and is_v4l2:
                Cam.set(cv2.CAP_PROP_CONTRAST, Contrast)
                Cam.set(cv2.CAP_PROP_SATURATION, Saturation)
            cams_lock = getattr(self, "_cams_lock", None)
            if cams_lock is None:
                self.Cams.append(Cam)
            else:
                with cams_lock:
                    self.Cams.append(Cam)

    # Resident frame reading thread: read one frame per camera into the 4-slot
    # self.Frames (failed slots are None). Warn once at failure counts
    # 10/30/100 (prevents log flooding); sleep 10ms when a whole round fails to
    # avoid busy-waiting that would eat CPU and starve inference threads;
    # log the frame rate once per second.
    def ReadCams(self):
        FrameCount = 0
        warn_flag = False
        LastTime = time.time()
        fail_counts = []
        while not self._stop_event.is_set():
            cams = self._camera_snapshot()
            if not cams:
                # Cameras were released during shutdown/reopen; wait for stop or reinit.
                self._stop_event.wait(0.02)
                continue

            if len(fail_counts) != len(cams):
                fail_counts = [0] * len(cams)

            Frames = []
            any_ok = False
            for idx, Cam in enumerate(cams):
                ret, Frame = self._safe_cam_read(Cam)
                if (not ret) or Frame is None:
                    fail_counts[idx] += 1
                    Frames.append(None)
                    if fail_counts[idx] in (10, 30, 100):
                        port = self.CamPorts[idx] if idx < len(self.CamPorts) else idx
                        self.logger.warning(f"Camera read failed /dev/video{port} count={fail_counts[idx]}")
                else:
                    any_ok = True
                    fail_counts[idx] = 0
                    Frames.append(Frame)

            # Keep a stable 4-slot Frames list for consumers.
            while len(Frames) < 4:
                Frames.append(None)
            self.Frames = Frames[: max(4, len(Frames))]
            FrameCount += 1
            CurrentTime = time.time()
            if CurrentTime - LastTime >= 1.0:
                if self.cfg.Debug.FullLog and not warn_flag:
                    warn_flag = True
                    self.logger.debug("Camera FPS: "+str(FrameCount))
                FrameCount = 0
                LastTime = CurrentTime
            self.ReadCamTF = self.ReadCamTF + 1

            # If all cameras are failing, avoid a busy-loop that will eat CPU and
            # starve inference threads.
            if not any_ok:
                self._stop_event.wait(0.01)



    # def BinaryObjectDetection(self):
    #     Binarize-detect the opponent
    #     Frame = self.Frames[0]
    #     Pos = [self.GetPos()[0], self.GetPos()[1]]
    #     Yaw = self.GetPos()[2]
    #     DistToCorner = int(math.sqrt((Pos[0] - 10) ** 2 + (Pos[1] - 13) ** 2))
    #     VisionAngle = math.degrees(math.atan2(Pos[0] - 10, Pos[1] - 13))
    #     Theta = VisionAngle - Yaw
    #     VisionCornerX = int(DistToCorner * math.sin(math.radians(Theta)))
    #     VisionCornerY = int(DistToCorner * math.cos(math.radians(Theta)))
    #     VisionCornerX, VisionCornerY = self.CM2Pixel(VisionCornerX, VisionCornerY, 0)
    #     print(VisionCornerX, VisionCornerY)

    def stop(self):
        """Request background threads to stop (non-blocking)."""
        try:
            self._stop_event.set()
        except Exception:
            pass

    def __exit__(self, *args, **kwargs):
        self.close(join_timeout=0.5)
