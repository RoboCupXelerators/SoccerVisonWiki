# =====================================================================================
# === FILE ROLE ===
#   Beat and frame scheduling: RateGate pins a loop precisely to its target
#   frequency; AdaptiveFrameDistributor decides "which cameras' frames deserve to
#   go into the model" in each YOLO tick.
# === POSITION IN SYSTEM ===
#   Each of HybridVision's three threads (_tracker_loop/_yolo_loop/_output_loop)
#   holds a RateGate to control frequency; every tick _yolo_loop calls
#   distributor.select() to pick frames and feeds YoloDetector.detect_batch();
#   after the detector sees a ball it calls observe() to focus that camera.
# === ADAPTIVE SCHEDULING (the key compute-saving design on low-compute platforms) ===
#   Per-camera guaranteed min_hz: an occasional glance, so a ball that ran to
#   another camera can still be rediscovered;
#   after observe() reports "this camera may see the ball", the rate temporarily
#   rises to focus_hz (held for 250ms; the focus score decays x0.75 per event,
#   so focus cools down naturally over time);
#   at most max_frames_per_tick=4 frames per tick (the multi-camera budget cap).
#   Priority: focused > score > preferred camera > longest unselected.
#   Effect: concentrate the precious YOLO budget on the camera "most likely to
#   see the ball"; the rest spend only pocket change.
# =====================================================================================
from __future__ import annotations

import time
from dataclasses import dataclass
from threading import RLock


# Single-rate beat gate: hz<=0 means disabled. ready() is a non-blocking probe;
# wait_next() blocks until the next tick.
class RateGate:
    def __init__(self, hz: float):
        self.period = 0.0 if hz <= 0.0 else 1.0 / float(hz)
        self.next_ts = time.perf_counter()

    # Non-blocking version: at the deadline returns True and pushes the next
    # deadline back; returns False otherwise.
    def ready(self, now: float) -> bool:
        if self.period <= 0.0:
            return False
        if now < self.next_ts:
            return False
        self.next_ts = now + self.period
        return True

    def wait_next(self, stop_event) -> bool:
        """Wait until the next deadline using a monotonic clock.

        Returns False when disabled or when `stop_event` is set. If the loop
        falls behind, stale ticks are skipped instead of running a catch-up
        burst that would add latency.
        """
        if self.period <= 0.0:
            stop_event.wait(0.1)
            return False

        now = time.perf_counter()
        remaining = self.next_ts - now
        # Sleep until the deadline; if woken by stop_event, exit the loop.
        if remaining > 0.0 and stop_event.wait(remaining):
            return False

        now = time.perf_counter()
        # Catch-up handling: if behind by more than one period, jump the deadline
        # into the future in one go (skipping the stale ticks), avoiding a
        # "catch-up burst" that keeps accumulating latency.
        if now - self.next_ts > self.period:
            missed = int((now - self.next_ts) // self.period)
            self.next_ts += (missed + 1) * self.period
        else:
            self.next_ts += self.period
        return not stop_event.is_set()


# Per-camera scheduling state: last frame timestamp / last selected time / focus
# deadline / focus score / cumulative selection count.
@dataclass(slots=True)
class _CameraFrameState:
    last_frame_ts: float = 0.0
    last_selected_mono: float = float("-inf")
    focus_until_mono: float = 0.0
    focus_score: float = 0.0
    selected_count: int = 0


# ---------------------------------------------------------------------
# AdaptiveFrameDistributor: the YOLO budget allocator for multiple cameras.
# Parameters: pump_hz scheduling beat; min_hz per-camera guaranteed rate;
# focus_hz focus rate; focus_hold_ms focus hold duration; max_frames_per_tick
# per-tick frame cap; preferred_camera_index fixed priority bonus for the front
# (field-facing) camera.
# ---------------------------------------------------------------------
class AdaptiveFrameDistributor:
    """Select the newest camera frames that deserve the next YOLO tick.

    Every camera keeps a low-rate search budget. A camera that reports a likely
    ball gets a temporary high-rate budget, while the other cameras continue to
    receive occasional frames so a moving ball can be reacquired elsewhere.
    """

    def __init__(
        self,
        camera_count: int = 4,
        pump_hz: float = 20.0,
        min_hz: float = 4.0,
        focus_hz: float = 20.0,
        focus_hold_ms: float = 250.0,
        max_frames_per_tick: int = 4,
        preferred_camera_index: int | None = None,
    ):
        self.camera_count = max(1, int(camera_count))
        self.pump_hz = max(0.0, float(pump_hz))
        self.min_hz = max(0.0, float(min_hz))
        self.focus_hz = max(self.min_hz, float(focus_hz))
        self.focus_hold_seconds = max(0.0, float(focus_hold_ms) / 1000.0)
        self.max_frames_per_tick = max(1, min(self.camera_count, int(max_frames_per_tick)))
        self.preferred_camera_index = (
            int(preferred_camera_index)
            if preferred_camera_index is not None and 0 <= int(preferred_camera_index) < self.camera_count
            else None
        )
        self._states = [_CameraFrameState() for _ in range(self.camera_count)]
        self._lock = RLock()
        self._started_mono = time.monotonic()

    # Called when a detector (YOLO or a cheap Blob pre-check) sees a likely ball:
    # raises that camera's priority.
    def observe(self, camera_index: int, confidence: float, now: float | None = None) -> None:
        """Raise a camera's priority after a cheap or YOLO detector sees a ball."""
        cam = int(camera_index)
        if not 0 <= cam < self.camera_count or float(confidence) <= 0.0:
            return
        now = time.monotonic() if now is None else float(now)
        score = max(0.0, min(1.0, float(confidence)))
        with self._lock:
            state = self._states[cam]
            # x0.75 decay preserves the old score: focus heat cools naturally with
            # event gaps; max() ensures new evidence (a higher score) takes effect
            # immediately.
            state.focus_score = max(state.focus_score * 0.75, score)
            state.focus_until_mono = max(state.focus_until_mono, now + self.focus_hold_seconds)

    # Whether this camera is due right now: focus_hz during the focus period,
    # otherwise the guaranteed min_hz.
    def _is_due(self, state: _CameraFrameState, now: float) -> bool:
        focused = now < state.focus_until_mono
        rate = self.focus_hz if focused else self.min_hz
        if rate <= 0.0:
            return False
        return now - state.last_selected_mono >= (1.0 / rate) - 1e-6

    def select(self, frames, timestamps, now: float | None = None):
        """Return a camera-slot-preserving list with only selected frames."""
        now = time.monotonic() if now is None else float(now)
        selected = [None] * self.camera_count
        selected_ts = [0.0] * self.camera_count
        candidates = []

        with self._lock:
            # First pass: filter out candidates with "a new frame and due".
            for cam in range(self.camera_count):
                frame = frames[cam] if cam < len(frames) else None
                ts = float(timestamps[cam]) if cam < len(timestamps) else 0.0
                state = self._states[cam]
                # Stale frames (timestamp did not advance) are skipped: never process
                # the same frame twice.
                if frame is None or ts <= 0.0 or ts <= state.last_frame_ts:
                    continue
                if not self._is_due(state, now):
                    continue

                focused = now < state.focus_until_mono
                age = now - state.last_selected_mono
                # Priority tuple (larger wins): focused > focus score > preferred
                # camera > longest unselected.
                # Focused cameras win first; otherwise oldest due camera wins.
                priority = (
                    2 if focused else 0,
                    state.focus_score if focused else 0.0,
                    1 if cam == self.preferred_camera_index else 0,
                    age,
                )
                candidates.append((priority, cam, frame, ts))

            # Take only the top N (budget cap); the remaining frames are discarded
            # this tick - this is exactly the compute-saving gate.
            candidates.sort(key=lambda item: item[0], reverse=True)
            for _, cam, frame, ts in candidates[: self.max_frames_per_tick]:
                state = self._states[cam]
                selected[cam] = frame
                selected_ts[cam] = ts
                state.last_frame_ts = ts
                state.last_selected_mono = now
                state.selected_count += 1

        return selected, selected_ts

    # Debug snapshot: each camera's actual YOLO rate/frame count, currently
    # focused cameras, etc.
    def snapshot(self, now: float | None = None) -> dict:
        now = time.monotonic() if now is None else float(now)
        with self._lock:
            elapsed = max(1e-6, now - self._started_mono)
            focused = [
                i for i, state in enumerate(self._states) if now < state.focus_until_mono
            ]
            return {
                "camera_yolo_hz": [round(state.selected_count / elapsed, 2) for state in self._states],
                "camera_yolo_frames": [state.selected_count for state in self._states],
                "focused_cameras": focused,
                "min_hz": round(self.min_hz, 2),
                "focus_hz": round(self.focus_hz, 2),
                "max_frames_per_tick": self.max_frames_per_tick,
            }
