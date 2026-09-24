# ============================================================================
# === FILE ROLE === The "pure computation" part of the chassis motion backend:
#   wheel-speed clamping, wheel-speed slew, first-order command acceleration
#   limiting, and joint translation/spin saturation allocation. Performs no IO
#   at all; owned and invoked by Car.
# === POSITION IN SYSTEM === Car's (chassis.py) conversion/limiting engine.
#   Velocity chain: strategy m/s, deg/s → Car converts to RPM (wheel radius /
#   robot radius) → this module clamps/applies slew → integer RPM →
#   SetWheelSpeed serial output.
# === KEY CONSTANTS === MaxWheelRPM=500 (wheel speed cap); NormalizeWheelOutput=
#   True (peak-based proportional scaling to preserve direction);
#   TractionWheelSlewRate=1800 RPM/s (wheel speed slew); TractionDtMax=0.08s
#   (dt fallback 0.02s); TractionPlanarAccelLimit=3.0 m/s²,
#   TractionAngularAccelLimit=450 deg/s² (command acceleration limits);
#   TurnTranslationScaleWz=120 deg/s / TurnTranslationMinScale=0.6 (shrink
#   translation during fast spins); EnableCoupledWheelAllocator=True.
# ============================================================================
import math
import time


# Wheel allocation/filtering/limiting engine: entirely side-effect-free
# computation; the only state is "previous frame" caches, making it easy to
# reuse in Car and tests
class MotionBackend:
    """Wheel allocation, filtering, and output limiting for chassis commands."""

    def __init__(self, cfg):
        self.cfg = cfg
        # Two independent states: command-level filter caches (m/s + deg/s) and
        # wheel-speed-level slew caches (RPM), each with a timestamp for
        # inter-frame dt; a monotonic clock avoids system time-sync interference
        self._last_cmd_t = time.monotonic()
        self._filtered_vx = 0.0
        self._filtered_vy = 0.0
        self._filtered_wz = 0.0
        self._last_motor_t = time.monotonic()
        self._last_motor_output = [0.0, 0.0, 0.0, 0.0]

    # ---- Config read fallbacks: fall back to defaults on missing keys/type errors, keeping the motion chain usable ----
    def _motion_bool(self, name, default):
        return bool(getattr(self.cfg.Motion, name, default))

    def _motion_float(self, name, default):
        try:
            return float(getattr(self.cfg.Motion, name, default))
        except Exception:
            return float(default)

    def _chassis_float(self, name, default):
        try:
            return float(getattr(self.cfg.Chassis, name, default))
        except Exception:
            return float(default)

    def _motion_str(self, name, default):
        try:
            return str(getattr(self.cfg.Motion, name, default))
        except Exception:
            return str(default)

    # ---- Static utilities ----
    @staticmethod
    def clamp(value, lower, upper):
        return max(lower, min(upper, value))

    # Shortest angular difference: result lands in (−180, 180], never the long way across the ±180 deg boundary
    @staticmethod
    def angle_error_deg(current, target):
        return (float(target) - float(current) + 180.0) % 360.0 - 180.0

    @staticmethod
    def max_abs(values):
        return max((abs(v) for v in values), default=0.0)

    # Slew primitive: move at most max_delta per step (generic rate/acceleration limiter)
    @staticmethod
    def slew_value(current, target, max_delta):
        if target > current + max_delta:
            return current + max_delta
        if target < current - max_delta:
            return current - max_delta
        return target

    # Clear the command filter on stop/permission denial: start from zero next time, avoiding a velocity jump the instant motion resumes
    def reset_command_filter(self):
        self._filtered_vx = 0.0
        self._filtered_vy = 0.0
        self._filtered_wz = 0.0
        self._last_cmd_t = time.monotonic()

    # Clear the wheel-speed slew baseline: next start ramps up from 0 RPM
    def reset_motor_output(self):
        self._last_motor_output = [0.0, 0.0, 0.0, 0.0]
        self._last_motor_t = time.monotonic()

    # ---- Wheel-speed clamping: cap MaxWheelRPM=500 ----
    # NormalizeWheelOutput=True (default): scale proportionally by the
    # four-wheel peak — preserves velocity direction and attitude ratios, just
    # slower overall; False: clamp each wheel independently — direction
    # distorts (the robot drifts diagonally).
    def clamp_motor_vector(self, values):
        max_speed = abs(self._chassis_float("MaxWheelRPM", 500))
        if max_speed <= 0:
            return [0.0, 0.0, 0.0, 0.0]

        out = [float(v) for v in values]
        if self._motion_bool("NormalizeWheelOutput", True):
            # Peak proportional scaling: scale = cap/peak, applied to all four wheels; the direction vector is unchanged
            peak = max(abs(v) for v in out) if out else 0.0
            if peak > max_speed:
                scale = max_speed / peak
                out = [v * scale for v in out]
        else:
            out = [max(-max_speed, min(max_speed, v)) for v in out]
        return out

    # ---- Wheel-speed slew: wheel RPM change between consecutive sends ≤ SlewRate×dt ----
    # Limits wheel acceleration, preventing slip/overcurrent from instant
    # full-speed starts; immediate=True skips it
    # (emergency stop/zero speed must take effect instantly, not be dragged 0.08s by the slew)
    def apply_wheel_slew_limit(self, values, immediate=False):
        if immediate or not self._motion_bool("EnableWheelSlewLimit", True):
            self._last_motor_output = [float(v) for v in values]
            self._last_motor_t = time.monotonic()
            return values

        now = time.monotonic()
        # dt cap 0.08s: after a long sending gap, prevents one huge slew jump
        # from being applied at once;
        # dt too small (≤1e-4, repeated calls within one frame) falls back to
        # 0.02s so the slew remains effective
        dt = max(0.0, min(self._motion_float("TractionDtMax", 0.08), now - self._last_motor_t))
        if dt <= 1e-4:
            dt = 0.02
        # Max wheel-speed change per frame: 1800 RPM/s × dt (30ms frame ≈ 54 RPM/frame)
        max_delta = max(0.0, self._motion_float("TractionWheelSlewRate", 1800.0)) * dt
        limited = [
            self.slew_value(cur, target, max_delta)
            for cur, target in zip(self._last_motor_output, values)
        ]
        self._last_motor_output = [float(v) for v in limited]
        self._last_motor_t = now
        return limited

    # ---- Command-level first-order acceleration limiting (traction control):
    # rate-limits vx/vy/wz changes ----
    # The planar part is limited by the vector magnitude as a whole (keeps
    # direction); the angular rate slews independently; keeps whole-body
    # acceleration smooth and controllable
    def filter_chassis_command(self, speed_x, speed_y, speed_z):
        if not self._motion_bool("EnableTractionControl", True):
            self._filtered_vx = float(speed_x)
            self._filtered_vy = float(speed_y)
            self._filtered_wz = float(speed_z)
            self._last_cmd_t = time.monotonic()
            return float(speed_x), float(speed_y), float(speed_z)

        now = time.monotonic()
        dt = max(0.0, min(self._motion_float("TractionDtMax", 0.08), now - self._last_cmd_t))
        if dt <= 1e-4:
            dt = 0.02
        self._last_cmd_t = now

        target_x = float(speed_x)
        target_y = float(speed_y)
        dx = target_x - self._filtered_vx
        dy = target_y - self._filtered_vy
        delta_norm = math.hypot(dx, dy)
        # Planar acceleration limit 3.0 m/s²: scale by the displacement vector
        # magnitude as a whole (not per axis),
        # so a diagonal command's direction is not deflected by the limiting
        max_planar_delta = max(0.0, self._motion_float("TractionPlanarAccelLimit", 3.0)) * dt
        if delta_norm > max_planar_delta > 0.0:
            scale = max_planar_delta / delta_norm
            dx *= scale
            dy *= scale
        self._filtered_vx += dx
        self._filtered_vy += dy

        # Angular acceleration limit 450 deg/s²: independent of translation, reuses the generic slew primitive
        max_w_delta = max(0.0, self._motion_float("TractionAngularAccelLimit", 450.0)) * dt
        self._filtered_wz = self.slew_value(self._filtered_wz, float(speed_z), max_w_delta)
        return self._filtered_vx, self._filtered_vy, self._filtered_wz

    # ---- Fast-spin trims translation: the closer |wz| gets to the 120 deg/s
    # threshold, the more the translation component is squeezed ----
    # Linear transition from 1.0 to 0.6: at high spin rates the rotation eats
    # the wheel-speed budget, so translation is trimmed first to avoid
    # attitude distortion in the joint allocation
    def turn_translation_scale(self, speed_z):
        if not self._motion_bool("EnableTurnTranslationDerate", True):
            return 1.0

        threshold = abs(self._motion_float("TurnTranslationScaleWz", 120.0))
        if threshold <= 1e-6:
            return 1.0

        min_scale = self.clamp(self._motion_float("TurnTranslationMinScale", 0.6), 0.0, 1.0)
        # load∈[0,1]: linear interpolation of |wz|/threshold; at wz>=120 translation keeps at least 0.6x
        load = self.clamp(abs(float(speed_z)) / threshold, 0.0, 1.0)
        return 1.0 - load * (1.0 - min_scale)

    # Find "with base kept, the largest extra factor (0..1) scaled may grow by
    # without exceeding the speed cap":
    # solve |base + α·scaled| ≤ max_speed per wheel and take the tightest
    # upper bound; wheels with scaled near 0 only get an out-of-range check
    # (out of range means base alone no longer fits → return 0)
    def max_scale_to_fit(self, base, scaled, max_speed):
        """Return the largest 0..1 scale for scaled so base + scaled*alpha fits."""
        upper = 1.0
        for base_v, scaled_v in zip(base, scaled):
            base_v = float(base_v)
            scaled_v = float(scaled_v)
            if abs(scaled_v) <= 1e-9:
                if abs(base_v) > max_speed:
                    return 0.0
                continue
            if scaled_v > 0:
                upper = min(upper, (max_speed - base_v) / scaled_v)
            else:
                upper = min(upper, (-max_speed - base_v) / scaled_v)
        return self.clamp(upper, 0.0, 1.0)

    # ---- Joint saturation allocation: trade-off strategy when
    # translation+spin together exceed MaxWheelRPM ----
    # With the coupled allocator off, wheels are summed directly (may exceed
    # the cap; the later clamp backstops but distorts direction)
    def allocate_wheel_mix(self, planar, turn, speed_z):
        if not self._motion_bool("EnableCoupledWheelAllocator", True):
            return [p + t for p, t in zip(planar, turn)]

        max_speed = abs(self._chassis_float("MaxWheelRPM", 500))
        if max_speed <= 0:
            return [0.0, 0.0, 0.0, 0.0]

        planar_scale = self.turn_translation_scale(speed_z)
        planar = [float(v) * planar_scale for v in planar]
        turn = [float(v) for v in turn]
        combined = [p + t for p, t in zip(planar, turn)]
        peak = self.max_abs(combined)
        if peak <= max_speed:
            # Within the cap: send directly
            return combined

        # Once over the cap, trim using one of three modes
        mode = self._motion_str("WheelAllocatorSaturationMode", "preserve_twist").strip().lower()
        if mode in {"turn_first", "rotation_first"}:
            # Keep spin, trim translation: first squeeze spin within the cap, then fit translation into the remaining budget
            turn_peak = self.max_abs(turn)
            if turn_peak > max_speed:
                scale = max_speed / turn_peak
                turn = [v * scale for v in turn]
            planar_fit = self.max_scale_to_fit(turn, planar, max_speed)
            return [turn_v + planar_v * planar_fit for turn_v, planar_v in zip(turn, planar)]

        if mode in {"translation_first", "planar_first"}:
            # Keep translation, trim spin: symmetric to the above, suits "arrive first, then turn" tactics
            planar_peak = self.max_abs(planar)
            if planar_peak > max_speed:
                scale = max_speed / planar_peak
                planar = [v * scale for v in planar]
            turn_fit = self.max_scale_to_fit(planar, turn, max_speed)
            return [planar_v + turn_v * turn_fit for planar_v, turn_v in zip(planar, turn)]

        # preserve_twist (default): scale everything proportionally; the direction vector is unchanged, just slower
        scale = max_speed / peak
        return [v * scale for v in combined]
