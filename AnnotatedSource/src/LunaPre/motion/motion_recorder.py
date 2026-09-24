# ============================================================================
# === FILE ROLE === Motion recorder (singleton): writes wheel-speed outputs /
#   poses / ball info into SQLite
#   (ReasonData's Positions/Outputs/MatchSession tables), for match replay and
#   debugging.
# === POSITION IN SYSTEM === Pure side channel: invoked by RecordingCar's
#   output hook and the Positions wrapper;
#   any failure degrades to "not recording" and never affects the control path.
# === KEY CONSTANTS === Debug.RecordInterval=N (one row every N frames, down-sampling);
#   the session id defaults to a startup timestamp.
# ============================================================================
import threading
import time

from ReasonData.config import Settings
from ReasonData import logger


# Thread-safe singleton (double-checked locking): guarantees one recorder/session state per process
class MotionRecorder:
    """Motion recording side channel for match replay data."""

    _instance = None
    _lock = threading.Lock()

    def __new__(cls):
        # Double-checked locking: fast unlocked check first, then re-check inside the lock to avoid duplicate instantiation
        if cls._instance is None:
            with cls._lock:
                if cls._instance is None:
                    cls._instance = super().__new__(cls)
                    cls._instance._initialized = False
        return cls._instance

    def __init__(self):
        # A singleton's __init__ fires multiple times: _initialized prevents re-initializing state
        if self._initialized:
            return
        self._initialized = True

        self.cfg = Settings
        self.logger = logger
        self._is_recording = False
        self._session_id = None
        self._record_counter = 0
        self._last_position = [0, 0]
        self._last_yaw = 0
        self._last_ball_pos = [0, 0]
        self._last_has_ball = False
        self._last_vx = 0
        self._last_vy = 0
        self._last_wz = 0

        self._db_initialized = False
        self._Positions = None
        self._Outputs = None

    # Lazy DB init: import/create tables only at the first real record; on
    # failure set the flag and refuse to start recording
    # (an unavailable database only affects replay data, never the match)
    def _init_db(self):
        """Initialize the database lazily"""
        if self._db_initialized:
            return
        try:
            from ReasonData.data import SetupDatabase, Positions, Outputs

            SetupDatabase()
            self._Positions = Positions
            self._Outputs = Outputs
            self._db_initialized = True
        except Exception as e:
            self.logger.warning(f"[MotionRecorder] Database init failed: {e}")

    @property
    def is_recording(self) -> bool:
        """Return whether recording is active"""
        return self._is_recording

    def start_recording(self, session_id: str = None):
        """Start recording"""
        self._init_db()
        if not self._db_initialized:
            self.logger.warning("[MotionRecorder] Database not available")
            return False

        if self._is_recording:
            self.logger.warning("[MotionRecorder] Already recording")
            return False

        # Session id defaults to a startup timestamp, so multiple recordings never overwrite each other
        self._session_id = session_id or time.strftime("%Y%m%d_%H%M%S", time.localtime())
        self._record_counter = 0
        self._is_recording = True

        try:
            from ReasonData.data import MatchSession

            MatchSession.create_session(self._session_id, description="Auto-recorded from chassis")
        except Exception as e:
            self.logger.warning(f"[MotionRecorder] Session create failed: {e}")

        self.logger.info(f"[MotionRecorder] Started recording session: {self._session_id}")
        return True

    def stop_recording(self):
        """Stop recording"""
        if not self._is_recording:
            return

        self._is_recording = False

        try:
            from ReasonData.data import MatchSession

            session = MatchSession.get_or_none(MatchSession.SessionId == self._session_id)
            if session:
                session.end_session()
        except Exception:
            pass

        self.logger.info(f"[MotionRecorder] Stopped recording. Total frames: {self._record_counter}")
        self._session_id = None

    def record_position(
        self,
        x: float,
        y: float,
        yaw: float,
        vx: float = 0,
        vy: float = 0,
        wz: float = 0,
        ball_x: float = 0,
        ball_y: float = 0,
        has_ball: bool = False,
        robot_id: int = 1,
    ):
        """Record position data"""
        if not self._is_recording:
            return

        # Frame down-sampling: RecordInterval=1 records everything; =N writes one row every N frames, controlling database size
        interval = getattr(self.cfg.Debug, "RecordInterval", 1)
        self._record_counter += 1
        if self._record_counter % interval != 0:
            return

        self._last_position = [x, y]
        self._last_yaw = yaw
        self._last_ball_pos = [ball_x, ball_y]
        self._last_has_ball = has_ball
        self._last_vx = vx
        self._last_vy = vy
        self._last_wz = wz

        try:
            if self._Positions:
                self._Positions.setPos(
                    Position=[x, y],
                    Ball=[ball_x, ball_y],
                    yaw=yaw,
                    vx=vx,
                    vy=vy,
                    wz=wz,
                    has_ball=has_ball,
                    robot_id=robot_id,
                    session_id=self._session_id,
                )
        except Exception as e:
            if self.cfg.Debug.FullLog:
                self.logger.debug(f"[MotionRecorder] Position record error: {e}")

    def record_output(
        self,
        motor1: float,
        motor2: float,
        motor3: float,
        motor4: float,
        vx: float = 0,
        vy: float = 0,
        wz: float = 0,
        kick: float = 0,
        dribble: float = 0,
        flags: int = 0,
        robot_id: int = 1,
    ):
        """Record motor output data"""
        if not self._is_recording:
            return

        # Motor outputs are not down-sampled: wheel speeds are the core replay-analysis signal, needed every frame
        try:
            if self._Outputs:
                self._Outputs.SetOutput(
                    motor1,
                    motor2,
                    motor3,
                    motor4,
                    vx=vx,
                    vy=vy,
                    wz=wz,
                    kick=kick,
                    dribble=dribble,
                    flags=flags,
                    robot_id=robot_id,
                    session_id=self._session_id,
                )
        except Exception as e:
            if self.cfg.Debug.FullLog:
                self.logger.debug(f"[MotionRecorder] Output record error: {e}")

    def update_ball_info(self, ball_x: float, ball_y: float, has_ball: bool):
        """Update ball info (for external callers)"""
        self._last_ball_pos = [ball_x, ball_y]
        self._last_has_ball = has_ball


_motion_recorder = None


# Global access point: lazily creates the singleton (callers all live in the single-threaded control loop)
def get_motion_recorder() -> MotionRecorder:
    """Return the global motion recorder"""
    global _motion_recorder
    if _motion_recorder is None:
        _motion_recorder = MotionRecorder()
    return _motion_recorder
