# =====================================================================================
# === FILE ROLE ===
#   Constant-velocity Kalman filter for the ball (robot frame, units cm): state
#   [x, y, vx, vy], measurement [x, y]. Provides current position, predicted
#   position and velocity estimates for the hybrid pipeline.
# === POSITION IN SYSTEM ===
#   FusionEngine owns one BallKalman: blob/yolo measurements both go through
#   update(); while the target is lost, _output_loop uses forecast() to publish
#   extrapolations (without advancing the filter state).
# === KEY CONSTANTS ===
#   process_var=360: large process noise -> the ball maneuvers hard (kicked/
#   accelerated), so the filter trusts measurements more.
#   measurement_var=50: baseline measurement noise; in practice R is scaled by
#   confidence, R<-R/confidence, so low-confidence measurements are "weakened"
#   and the filter automatically trusts them less.
#   dt clamped to [1e-3, 0.25]s: prevents state blow-up from timestamp jumps.
# =====================================================================================
from __future__ import annotations

import numpy as np


# The constant-velocity (CV) model is enough for a ball rolling on the ground:
# over 30~120ms frame gaps the ball moves at near-constant velocity on a line.
class BallKalman:
    """Small constant-velocity Kalman filter for ball x/y in robot-frame cm."""

    # q_base=360: process noise (the ball can be kicked suddenly); r=50: baseline
    # measurement noise (camera/projection error).
    def __init__(self, process_var: float = 360.0, measurement_var: float = 50.0):
        self.x = np.zeros((4, 1), dtype=np.float64)
        # Initial covariance is set large (500): before the first measurement the
        # ball's position is unknown, so measurements pull it over as fast as possible.
        self.p = np.eye(4, dtype=np.float64) * 500.0
        self.q_base = float(process_var)
        self.r = np.eye(2, dtype=np.float64) * float(measurement_var)
        self.initialized = False
        self.last_ts = 0.0

    # Reset to the first observation: velocity zeroed, covariance shrunk to 80
    # (position known, velocity unknown).
    def reset(self, px: float, py: float, ts: float) -> None:
        self.x[:, 0] = [float(px), float(py), 0.0, 0.0]
        self.p = np.eye(4, dtype=np.float64) * 80.0
        self.initialized = True
        self.last_ts = float(ts)

    # Time update (predict): extrapolate the state and inflate the covariance.
    # Every measurement update passes through here first.
    def predict(self, ts: float) -> tuple[float, float]:
        if not self.initialized:
            self.last_ts = float(ts)
            return 0.0, 0.0
        # dt clamped to [1ms, 250ms]: too small is numerically unstable, too large
        # signals a timestamp anomaly; avoids predictions flying off.
        dt = max(1e-3, min(0.25, float(ts) - float(self.last_ts)))
        f = np.array(
            [
                [1.0, 0.0, dt, 0.0],
                [0.0, 1.0, 0.0, dt],
                [0.0, 0.0, 1.0, 0.0],
                [0.0, 0.0, 0.0, 1.0],
            ],
            dtype=np.float64,
        )
        # Process noise Q scales with dt^2: the longer the interval, the more
        # velocity uncertainty accumulates.
        q = np.eye(4, dtype=np.float64) * self.q_base * dt * dt
        self.x = f @ self.x
        self.p = f @ self.p @ f.T + q
        self.last_ts = float(ts)
        return float(self.x[0, 0]), float(self.x[1, 0])

    # Read-only extrapolation: does not advance the filter state (last_ts
    # unchanged); used for gating comparisons and publishing while lost.
    def forecast(self, ts: float) -> tuple[float, float]:
        """Predict position at ``ts`` without advancing the filter state."""
        if not self.initialized:
            return 0.0, 0.0
        dt = max(0.0, min(0.25, float(ts) - float(self.last_ts)))
        return float(self.x[0, 0] + self.x[2, 0] * dt), float(self.x[1, 0] + self.x[3, 0] * dt)

    # Manual state override: used to write the fusion layer's smoothed result
    # (_stabilize_position) back into the filter.
    def set_position(self, px: float, py: float) -> None:
        if not self.initialized:
            return
        self.x[0, 0] = float(px)
        self.x[1, 0] = float(py)

    def set_velocity(self, vx: float, vy: float) -> None:
        if not self.initialized:
            return
        self.x[2, 0] = float(vx)
        self.x[3, 0] = float(vy)

    # Measurement update: predict to the measurement time first, then run the
    # standard Kalman correction and return the filtered position.
    def update(self, px: float, py: float, ts: float, confidence: float = 1.0) -> tuple[float, float]:
        if not self.initialized:
            self.reset(px, py, ts)
            return float(px), float(py)
        self.predict(ts)
        z = np.array([[float(px)], [float(py)]], dtype=np.float64)
        h = np.array([[1.0, 0.0, 0.0, 0.0], [0.0, 1.0, 0.0, 0.0]], dtype=np.float64)
        conf = max(0.05, min(1.0, float(confidence)))
        # Lower confidence -> larger R -> smaller gain -> the measurement is
        # trusted less. This is the mathematical anchor of the "blob measurement
        # discount" and of weakening low-quality detections.
        r = self.r / conf
        # Standard update: y=innovation, S=innovation covariance, K=gain; H takes
        # only the two position rows (constant-velocity model).
        y = z - h @ self.x
        s = h @ self.p @ h.T + r
        k = self.p @ h.T @ np.linalg.inv(s)
        self.x = self.x + k @ y
        self.p = (np.eye(4, dtype=np.float64) - k @ h) @ self.p
        return float(self.x[0, 0]), float(self.x[1, 0])

    # Current velocity estimate (cm/s); the fusion layer uses it for the
    # stationary check and lost extrapolation.
    @property
    def velocity(self) -> tuple[float, float]:
        return float(self.x[2, 0]), float(self.x[3, 0])
