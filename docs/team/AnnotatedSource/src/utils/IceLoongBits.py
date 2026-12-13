# ============================================================================
# === FILE ROLE ===
#   IceLoongBits: serial protocol wrapper between the Raspberry Pi 5 (RPi5)
#   host and the IceLoong motion controller — downstream command framing,
#   upstream response parsing, a 50Hz background polling thread and serial
#   fault self-healing. The only low-level hardware entry point on the host
#   side: wheel speed / dribbling / kicking / pose / team-link RX/TX all go
#   through here.
#
# === POSITION IN SYSTEM ===
#   Upper-level modules such as runtime / Peripherals
#        -> IceLoongBits (this file) -> pyserial -> /dev/iceloong (udev alias)
#   Serial parameters 115200 8N1; field-localization solving is done inside
#   the firmware; the Python side only consumes the GET_POSE result
#   (x/y/z millimetres + yaw/pitch/roll).
#
# === KEY CONSTANTS ===
#   Commands(L17)                 Command table 0x01-0x0C, byte layout in the block comment below
#   MAX_LINK_PAYLOAD = 224        Per-frame payload limit for the link (LINK) channel (bytes)
#   LINK_GET_HEADER_LENGTH = 3    LINK_GET response header [id|0x80, len_lo, len_hi]
#   LINK_PAYLOAD_FLAG_POSE = 0x01 Flag bit marking a link message that "carries a 24-byte pose"
#   MM_PER_CM = 10.0              Firmware coordinate unit is millimetres; the public API converts to centimetres
#   MAX_LINK_SEND_PAYLOAD = 221   Pure-data link send limit (224 - 3 header bytes)
#   MAX_LINK_POSE_PAYLOAD = 199   Data limit when pose is attached (224 - 1 - 24)
# ============================================================================
import logging
import math
from typing import Optional, List
from enum import IntEnum
import struct
import time
import threading

try:
    import serial
    from serial.serialutil import SerialException
except Exception:  # pragma: no cover - import error handled at runtime
    serial = None
    SerialException = Exception


# ============================================================================
# === COMMAND TABLE (IntEnum) === Downstream command ids with each command's
# argument/response byte layout (little-endian <):
# ----------------------------------------------------------------------------
#  id    Name                    Downstream args                Response
#  0x01  HAND_SHAKE              none (heartbeat)               1-byte ACK
#  0x02  SET_ROOM_SIZE           <ff horizontal mm, vertical mm (fixed order)   1-byte ACK
#  0x03  GET_POSE                none                           1+24 bytes <ffffff:
#        -> yaw, pitch, roll, x_mm, y_mm, z_mm (localization solved in firmware)
#  0x04  SET_WHEELS_SPEED        <ffff four-wheel RPM           1-byte ACK
#  0x05  KICK                    1-byte power 1..4 (default 4)  1-byte ACK
#  0x06  SET_DRIBBLE_SPEED       <f 0.0..1.0 normalized dribble speed   1-byte ACK
#  0x07  GET_REFEREE_UNLOCK_PIN  none                           1+1 bytes (unlock pin)
#  0x08  MORSE_PLAY              1-byte length + <=23 ASCII bytes (NUL padded)
#  0x09  LINK_SEND               flag + <H length + payload     1-byte ACK
#  0x0A  LINK_GET                none (variable-length response, must be received alone)    3-byte header + payload
#  0x0B  GET_DRIBBLE_CURRENT     none                           1+4 bytes <f current A
#  0x0C  GET_BATTERY_VOLTAGE     none                           1+4 bytes <f voltage V
# ----------------------------------------------------------------------------
class Commands(IntEnum):
    HAND_SHAKE             = 0x01
    SET_ROOM_SIZE          = 0x02
    GET_POSE               = 0x03
    SET_WHEELS_SPEED       = 0x04
    KICK                   = 0x05
    SET_DRIBBLE_SPEED      = 0x06
    GET_REFEREE_UNLOCK_PIN = 0x07
    MORSE_PLAY             = 0x08
    LINK_SEND              = 0x09
    LINK_GET               = 0x0A
    GET_DRIBBLE_CURRENT    = 0x0B
    GET_BATTERY_VOLTAGE    = 0x0C


# Total response length of each command (1-byte response id + argument area),
# used to read back a fixed length in one call; LINK_GET has a variable-length
# response (marked None) and is handled separately by _SendVariableHex.
COMMAND_RESPONSE_LENGTHS = {
    Commands.HAND_SHAKE:             1,
    Commands.SET_ROOM_SIZE:          1,
    Commands.GET_POSE:               1 + 6 * 4,
    Commands.SET_WHEELS_SPEED:       1,
    Commands.KICK:                   1,
    Commands.SET_DRIBBLE_SPEED:      1,
    Commands.GET_REFEREE_UNLOCK_PIN: 1 + 1,
    Commands.MORSE_PLAY:             1,
    Commands.LINK_SEND:              1,
    Commands.LINK_GET:               None,
    Commands.GET_DRIBBLE_CURRENT:    1 + 4,
    Commands.GET_BATTERY_VOLTAGE:    1 + 4,
}

# ----------------------------------------------------------------------------
# === PROTOCOL CONSTANTS ===
#   Kick power levels 1..4 (default 4); room size must be positive finite
#   millimetres, in horizontal, vertical order.
#   MM_PER_CM: the firmware reports millimetres; upper-level APIs (x_cm/y_cm)
#   uniformly divide by 10.
#   Link (LINK) parameters: payload limit 224 bytes;
#     LINK_GET response header 3 bytes [id|0x80, len_lo, len_hi] (parsed by _SendVariableHex);
#     LINK_SEND frame header 3 bytes [command id, flag, u16 length] -> pure-data limit 221;
#     when flag bit 0x01 is set, a 24-byte pose is appended to the header -> data limit 199.
# ----------------------------------------------------------------------------
MAX_DRIBBLE_INPUT = 1.0
MIN_KICK_POWER_LEVEL = 1
MAX_KICK_POWER_LEVEL = 4
DEFAULT_KICK_POWER_LEVEL = 4
KICK_POWER_LEVEL_ERROR = "kick power level must be an integer from 1 to 4"
ROOM_SIZE_ERROR = (
    "room size must be positive finite millimetres in horizontal, vertical order"
)
MM_PER_CM = 10.0
MAX_LINK_PAYLOAD = 224
LINK_GET_HEADER_LENGTH = 3
LINK_PAYLOAD_HEADER_LENGTH = 1
LINK_SEND_HEADER_LENGTH = 3
LINK_PAYLOAD_FLAG_POSE = 0x01
LINK_POSE_LENGTH = 6 * 4
MAX_LINK_SEND_PAYLOAD = MAX_LINK_PAYLOAD - LINK_SEND_HEADER_LENGTH
MAX_LINK_POSE_PAYLOAD = MAX_LINK_PAYLOAD - LINK_PAYLOAD_HEADER_LENGTH - LINK_POSE_LENGTH
LINK_SEND_ARGUMENT_ERROR = (
    "LINK_SEND requires one bytes-like payload and an optional include_pose flag"
)


# ============================================================================
# === IceLoongBits CLASS ===
#   __init__ only stores parameters and does not open the serial port
#   automatically (deferred to first TX/RX or an explicit OpenPort).
#   Core model: the CommandLine dict is a "pending command snapshot" —
#     control threads only write to the snapshot (SetWheelSpeed/Kick/MorsePlay/SendLinkData ...),
#     the background 50Hz command thread takes the snapshot each cycle and
#     sends it in batch, fully decoupling control frequency from serial
#     frequency; MORSE_PLAY/LINK_SEND are one-shot commands, cleared once taken.
#   Reliability: serial I/O errors trigger automatic reconnection (0.3s
#     interval) with a cap of 5 consecutive errors;
#     IsThreadAlive/RestartThreadIfNeeded back up the runtime watchdog (1s period).
# ============================================================================
class IceLoongBits:
    """Serial communication wrapper class for interacting with the motion controller.
    Method names use PascalCase.
    
    Supports automatic recovery from serial exceptions:
    - On a serial I/O error, the port is closed and reopened automatically
    - The background command thread keeps running after an exception
    - Provides thread monitoring and restart mechanisms
    """

    def __init__(self, port: str = "/dev/ttyUSB0", baudrate: int = 115200, timeout: float = 0.05, testing = False):
        """Initializes serial parameters (does not open the port automatically).

        Args:
            port: Serial device path, e.g. "/dev/ttyUSB0" or "COM3".
            baudrate: Baud rate, e.g. 115200.
            timeout: Read timeout (seconds).
            testing: Testing mode; does not start the background thread.
        """
        self.port = port
        self.baudrate = baudrate
        self.timeout = timeout

        # Pending command snapshot: control threads write here; the 50Hz
        # thread reads it every cycle.
        #   True         -> that query command is polled once per cycle
        #                   (heartbeat/pose/referee pin/current/voltage)
        #   number/tuple -> continuously refreshed downstream values
        #                   (four-wheel RPM / dribble speed)
        #   None         -> one-shot command (MORSE_PLAY/LINK_SEND), cleared after sending
        self.CommandLine = {
            'HAND_SHAKE': True,
            'GET_POSE': True,
            'SET_WHEELS_SPEED': (0,0,0,0),
            'SET_DRIBBLE_SPEED': 0.0,
            'GET_REFEREE_UNLOCK_PIN': True,
            'GET_DRIBBLE_CURRENT': True,
            'GET_BATTERY_VOLTAGE': True,
            'MORSE_PLAY': None,
            'LINK_SEND': None,
        }

        self.yaw = 0.0
        self.pitch = 0.0
        self.roll = 0.0
        self.position_mm = None
        self.pose = None
        self.referee_key = False
        self.dribble_current = None
        self.battery_voltage = None
        self.link_data = None
        self.peer_pose = None
        self.peer_position_mm = None
        self.kick_power_level = DEFAULT_KICK_POWER_LEVEL
        # Wheel speed gain: sent RPM = upper-level setpoint × motor_speed_k (calibration value)
        self.motor_speed_k = 1.3
        # Serial handle (a serial.Serial instance at runtime)
        self.ser = None
        # Three locks: _io_lock serializes serial reads/writes; _command_lock
        # protects the CommandLine snapshot and kick_power_level; _reconnect_lock
        # ensures only one reconnect flow runs at a time.
        self._io_lock = threading.RLock()
        self._command_lock = threading.Lock()
        self._reconnect_lock = threading.Lock()
        self._consecutive_errors = 0
        # Consecutive serial error cap: self-healing attempts continue past this;
        # the runtime watchdog is responsible for rebuilding the thread
        self._max_consecutive_errors = 5
        self._reconnect_delay = 0.3  # Reconnect interval in seconds
        self._thread_restart_count = 0
        
        self.logger = logging.getLogger(self.__class__.__name__)
        if not self.logger.handlers:
            self.logger.addHandler(logging.NullHandler())

        # Background thread stop flag: daemon=True so the thread ends
        # automatically when the main process exits; testing=True does not
        # start the thread (unit tests call the methods manually).
        self._stop_thread = threading.Event()
        if not testing:
            self.SendUnitedCommandThread = threading.Thread(
                target=self._SendUnitedCommandLoop, 
                daemon=True,
                name="IceLoongBits-CommandThread"
            )
            self.SendUnitedCommandThread.start()

    # =========================================================================
    # === Background command thread (~50Hz, sleep 0.02) === Each cycle follows
    # the fixed flow in _SendUnitedCommandOnce:
    #   1) Always send SET_WHEELS_SPEED + SET_DRIBBLE_SPEED — continuous
    #      refresh: even if the upper control logic does not call SetWheelSpeed
    #      every cycle, the firmware keeps driving with the latest values;
    #      this fully decouples the "control algorithm call rate" from the
    #      "serial send rate".
    #   2) One-shot commands (MORSE/LINK_SEND), if present, are taken and sent.
    #   3) Polled query commands (heartbeat/pose/referee pin/current/voltage).
    #   4) LINK_GET received separately (variable-length response).
    #   Serial exceptions are handed to _HandleSerialError for self-healing;
    #   other exceptions are only logged and the thread does not exit.
    # =========================================================================
    def _SendUnitedCommandLoop(self):
        """Background thread main loop with exception recovery."""
        while not self._stop_thread.is_set():
            try:
                self._SendUnitedCommandOnce()
                # Reset the error counter after a successful cycle
                self._consecutive_errors = 0
            except SerialException as e:
                self._consecutive_errors += 1
                self.logger.warning(
                    f"Serial I/O error in command loop (attempt {self._consecutive_errors}/"
                    f"{self._max_consecutive_errors}): {e}"
                )
                # Attempt serial reconnection
                self._HandleSerialError(e)
            except Exception as e:
                self.logger.exception(f"IceLoongBits command loop failed: {e}")
            # ~50Hz master rate: the serial load is set here, independent of
            # the upper control logic's call frequency
            time.sleep(0.02)

    # === Serial self-healing === Close the port -> wait 0.3s -> reopen; returns
    # whether reconnection succeeded. The error counter is maintained by the
    # outer loop; if self-healing fails the thread keeps looping, and the
    # runtime watchdog (RestartThreadIfNeeded) can rebuild the thread on its
    # 1s cycle as a backstop.
    def _HandleSerialError(self, error: Exception) -> bool:
        """Handles a serial error and attempts reconnection.
        
        Args:
            error: The caught exception
            
        Returns:
            bool: Whether reconnection succeeded
        """
        with self._reconnect_lock:
            self.logger.info(f"Attempting serial reconnection due to error: {error}")
            
            # Close the existing connection first
            self._ForceClosePort()
            
            # Wait a while, then reconnect
            time.sleep(self._reconnect_delay)
            
            try:
                self.OpenPort()
                self.logger.info(f"Serial port reconnected successfully: {self.port}")
                return True
            except Exception as e:
                self.logger.error(f"Failed to reconnect serial port: {e}")
                return False

    # === Force-close port === First step of self-healing: ignore every close
    # exception and set the handle to None.
    def _ForceClosePort(self) -> None:
        """Force-closes the serial port, ignoring all errors."""
        if self.ser:
            try:
                self.ser.close()
            except Exception:
                pass
            finally:
                self.ser = None

    # === Watchdog probe === Called by runtime every 1s to check whether the
    # background command thread is alive.
    def IsThreadAlive(self) -> bool:
        """Checks whether the background command thread is alive."""
        thread = getattr(self, "SendUnitedCommandThread", None)
        return thread is not None and thread.is_alive()

    # === Watchdog backstop === Rebuild the thread when it dies: first set the
    # old Event so the lingering thread exits, then swap in a new Event and
    # Thread and restart; the restart count accumulates for log tracking.
    def RestartThreadIfNeeded(self) -> bool:
        """Restarts the thread if it has died.
        
        Returns:
            bool: Whether the thread is alive (restart succeeded or it was alive all along)
        """
        if self.IsThreadAlive():
            return True
            
        self.logger.warning("Background command thread is dead, attempting restart...")
        
        # Clean up old thread state
        if hasattr(self, "_stop_thread"):
            self._stop_thread.set()
        
        # Create a new thread
        self._stop_thread = threading.Event()
        self.SendUnitedCommandThread = threading.Thread(
            target=self._SendUnitedCommandLoop,
            daemon=True,
            name=f"IceLoongBits-CommandThread-Restart-{self._thread_restart_count}"
        )
        self._thread_restart_count += 1
        self.SendUnitedCommandThread.start()
        
        # Give the thread a moment to start
        time.sleep(0.1)
        
        if self.IsThreadAlive():
            self.logger.info("Background command thread restarted successfully")
            return True
        else:
            self.logger.error("Failed to restart background command thread")
            return False

    # === Command snapshot copy === Under _command_lock, copy CommandLine into
    # a local dict so the background thread sends for its whole cycle based on
    # a snapshot taken at a single moment; MORSE/LINK_SEND are one-shot
    # commands and are cleared right after copying, guaranteeing "sent once".
    def _CommandSnapshot(self):
        with self._command_lock:
            snapshot = {
                "HAND_SHAKE": self.CommandLine["HAND_SHAKE"],
                "GET_POSE": self.CommandLine["GET_POSE"],
                "GET_REFEREE_UNLOCK_PIN": self.CommandLine["GET_REFEREE_UNLOCK_PIN"],
                "GET_DRIBBLE_CURRENT": self.CommandLine["GET_DRIBBLE_CURRENT"],
                "GET_BATTERY_VOLTAGE": self.CommandLine["GET_BATTERY_VOLTAGE"],
                "SET_WHEELS_SPEED": tuple(self.CommandLine["SET_WHEELS_SPEED"]),
                "SET_DRIBBLE_SPEED": self.CommandLine["SET_DRIBBLE_SPEED"],
                "MORSE_PLAY": self.CommandLine["MORSE_PLAY"],
                "LINK_SEND": self.CommandLine["LINK_SEND"],
            }
            self.CommandLine["MORSE_PLAY"] = None
            self.CommandLine["LINK_SEND"] = None
        return snapshot

    # === Per-cycle send flow ===
    #   Control (always sent): SET_WHEELS_SPEED + SET_DRIBBLE_SPEED; the
    #     firmware keeps driving with the latest values — this is where
    #     "control frequency decoupled from serial frequency" lands;
    #   One-shot: MORSE_PLAY / LINK_SEND (sent only if the snapshot is not
    #     None; already cleared after sending);
    #   Queries: merge the commands marked True in the snapshot into a single
    #     batch frame (0x00 frame head/tail), collect all responses in one
    #     round trip, and _ApplyResponses writes them back to member variables;
    #   LINK_GET: variable-length response, must be received as its own frame.
    def _SendUnitedCommandOnce(self):
        snapshot = self._CommandSnapshot()

        # 1) Wheel speed: sent every cycle (even if the upper layer has not
        #    updated); values come from the snapshot
        Speed1, Speed2, Speed3, Speed4 = snapshot["SET_WHEELS_SPEED"]
        self.ExecuteCommands([(Commands.SET_WHEELS_SPEED, Speed1, Speed2, Speed3, Speed4)])

        # 2) Dribble: also sent every cycle, continuously refreshed
        Dribble = snapshot["SET_DRIBBLE_SPEED"]
        self.ExecuteCommands([(Commands.SET_DRIBBLE_SPEED, Dribble)])

        # 3) Morse code: one-shot command, sent only if the snapshot is not None
        if snapshot["MORSE_PLAY"] is not None:
            self.ExecuteCommands([(Commands.MORSE_PLAY, str(snapshot["MORSE_PLAY"]))])

        # 4) Team-link send: one-shot command
        if snapshot["LINK_SEND"] is not None:
            payload, include_pose = self._ParseLinkSend(snapshot["LINK_SEND"])
            self.ExecuteCommands([(Commands.LINK_SEND, payload, include_pose)])

        # 5) Queries: merged into one batch frame (0x00 frame head/tail),
        #    collected in a single round trip
        _CommandList = []
        if snapshot["HAND_SHAKE"]:
            _CommandList.append((Commands.HAND_SHAKE,))
        if snapshot["GET_POSE"]:
            _CommandList.append((Commands.GET_POSE,))
        if snapshot["GET_REFEREE_UNLOCK_PIN"]:
            _CommandList.append((Commands.GET_REFEREE_UNLOCK_PIN,))
        if snapshot["GET_DRIBBLE_CURRENT"]:
            _CommandList.append((Commands.GET_DRIBBLE_CURRENT,))
        if snapshot["GET_BATTERY_VOLTAGE"]:
            _CommandList.append((Commands.GET_BATTERY_VOLTAGE,))

        response = self.ExecuteCommands(_CommandList)
        self._ApplyResponses(response)

        # 6) Link receive: variable-length response, its own frame
        response = self.ExecuteCommands([(Commands.LINK_GET,)])
        self._ApplyResponses(response)

    # === Response parsing === The first response byte = command id | 0x80; here
    # it is uniformly XORed with 0x80 to recover the command number, dispatched
    # via match to write back member variables; 0x00 is a batch frame separator,
    # skipped directly. GET_POSE 24 bytes <ffffff order:
    # yaw,pitch,roll,x_mm,y_mm,z_mm; coordinates mm -> cm (÷MM_PER_CM), yaw
    # normalized to [0,360); non-finite values count as invalid (None).
    def _ApplyResponses(self, response):
        for i in response:
            match i[0] ^ 0x80:
                case 0x00:
                    continue
                case Commands.HAND_SHAKE:
                    pass
                case Commands.SET_ROOM_SIZE:
                    pass
                case Commands.GET_POSE:
                    # Response body: 1-byte id + 24-byte pose (<ffffff, order
                    # see the command table comment)
                    _, yaw, pitch, roll, x_mm, y_mm, z_mm = i
                    self.yaw = yaw % 360
                    self.pitch = pitch
                    self.roll = roll
                    if all(math.isfinite(value) for value in (x_mm, y_mm, z_mm)):
                        self.position_mm = (x_mm, y_mm, z_mm)
                    else:
                        self.position_mm = None
                    if self.position_mm is not None and math.isfinite(yaw):
                        self.pose = (x_mm / MM_PER_CM, y_mm / MM_PER_CM, self.yaw)
                    else:
                        self.pose = None
                case Commands.SET_WHEELS_SPEED:
                    pass
                case Commands.KICK:
                    pass
                case Commands.SET_DRIBBLE_SPEED:
                    pass
                case Commands.MORSE_PLAY:
                    pass
                case Commands.GET_REFEREE_UNLOCK_PIN:
                    _, referee_key = i
                    self.referee_key = bool(referee_key)
                case Commands.GET_DRIBBLE_CURRENT:
                    _, dribble_current = i
                    self.dribble_current = dribble_current
                case Commands.GET_BATTERY_VOLTAGE:
                    _, battery_voltage = i
                    self.battery_voltage = battery_voltage
                case Commands.LINK_GET:
                    self._ApplyLinkPayload(i[1])

    # === Open port === 115200 8N1 (pyserial defaults: 8 data bits / no parity /
    # 1 stop bit); idempotent if already open; raises an actionable error when
    # pyserial is missing.
    def OpenPort(self) -> None:
        """Opens the serial port (if not already open)."""
        if serial is None:
            raise RuntimeError("pyserial 未安装，请运行: pip install pyserial")
        if self.ser and getattr(self.ser, "is_open", False):
            return
        self.ser = serial.Serial(self.port, self.baudrate, timeout=self.timeout)

    # === Close port === Close failures are usually because the device is held
    # by another process; as a fallback, force-kill the holder (fuser -k, needs
    # sudo); the handle is set to None regardless of outcome, easing a later reopen.
    def ClosePort(self) -> None:
        """Closes the serial port and releases the handle."""
        if self.ser:
            try:
                self.ser.close()
            except Exception as e:
                import subprocess
                a = subprocess.run(['sudo fuser -k /dev/iceloong'], shell=True, capture_output=True, text=True)
                self.logger.exception(f"关闭串口失败: {a.returncode}")
            finally:
                self.ser = None

    # Read byte by byte until timeout; returns the accumulated bytes (used when
    # the response length is unknown).
    def _ReadUntilTimeout(self) -> bytes:
        """Helper: read until timeout (byte by byte)."""
        buf = bytearray()
        while True:
            b = self.ser.read(1)
            if not b:
                break
            buf.extend(b)
        return bytes(buf)

    # === Low-level write + optional read === The final outlet of all frames
    # (the only serial write entry point, protected by _io_lock).
    # reset_input_buffer() before sending discards stale data in the serial
    # input buffer, preventing leftovers from the previous round from being
    # taken as this round's response; reading the response supports both
    # fixed-length and read-until-timeout modes, restoring the original timeout
    # after the read; SerialException is re-raised so the caller triggers self-healing.
    def SendHex(self, data: bytes, read_response: bool = False, response_length: int = 0, response_timeout: Optional[float] = None) -> bytes:
        """Sends a raw byte command to the motion controller.

        Args:
            data: Raw byte data to send.
            read_response: Whether to read the response immediately after sending.
            response_length: If greater than 0, read exactly this many bytes; otherwise read until timeout.
            response_timeout: Temporary timeout for a single read (seconds); if None, the initialized timeout is used.

        Returns:
            bytes: The response read (b'' if read_response=False).
            
        Raises:
            SerialException: Raised on a serial I/O error; callers should handle reconnection logic.
        """
        with self._io_lock:
            if serial is None:
                raise RuntimeError("pyserial 未安装，请运行: pip install pyserial")
            if not self.ser or not getattr(self.ser, "is_open", False):
                self.OpenPort()

            # Clear the input buffer to avoid reading stale data
            try:
                self.ser.reset_input_buffer()
            except Exception:
                # Some serial implementations may lack this method
                pass

            try:
                self.ser.write(data)
                self.ser.flush()
            except SerialException:
                # Serial write error; re-raise for upper layers to handle
                raise
            except OSError as e:
                # Convert OSError to SerialException for uniform handling
                raise SerialException(f"Serial write failed: {e}") from e

            if not read_response:
                return b""

            # Temporarily adjust the timeout (if provided); read right after sending
            old_timeout = getattr(self.ser, "timeout", None)
            if response_timeout is not None:
                self.ser.timeout = response_timeout

            try:
                if response_length > 0:
                    resp = self.ser.read(response_length)
                else:
                    # Read until timeout
                    resp = self._ReadUntilTimeout()
                return resp
            except SerialException:
                raise
            except OSError as e:
                raise SerialException(f"Serial read failed: {e}") from e
            finally:
                if response_timeout is not None:
                    self.ser.timeout = old_timeout

    # === Variable-length response read (LINK_GET only) === Response byte layout:
    #   ┌─────────┬────────┬────────┬───────────────────┐
    #   │ id|0x80 │ len_lo │ len_hi │ payload (len bytes)│
    #   └─────────┴────────┴────────┴───────────────────┘
    # First read the 3-byte header (LINK_GET_HEADER_LENGTH), validate the
    # response id and the length cap (MAX_LINK_PAYLOAD), then read the payload
    # exactly; if any step does not match, return b"".
    def _SendVariableHex(self, data: bytes, response_timeout: float = 0.05) -> bytes:
        """Sends a command and reads a ``response-id + u16 length + payload`` response."""
        with self._io_lock:
            if serial is None:
                raise RuntimeError("pyserial 未安装，请运行: pip install pyserial")
            if not self.ser or not getattr(self.ser, "is_open", False):
                self.OpenPort()

            try:
                self.ser.reset_input_buffer()
            except Exception:
                pass

            try:
                self.ser.write(data)
                self.ser.flush()
            except SerialException:
                raise
            except OSError as e:
                raise SerialException(f"Serial write failed: {e}") from e

            old_timeout = getattr(self.ser, "timeout", None)
            self.ser.timeout = response_timeout
            try:
                header = self.ser.read(LINK_GET_HEADER_LENGTH)
                if len(header) != LINK_GET_HEADER_LENGTH:
                    return b""
                payload_len = struct.unpack("<H", header[1:3])[0]
                if header[0] != (Commands.LINK_GET | 0x80) or payload_len > MAX_LINK_PAYLOAD:
                    return b""
                payload = self.ser.read(payload_len)
                if len(payload) != payload_len:
                    return b""
                return header + payload
            except SerialException:
                raise
            except OSError as e:
                raise SerialException(f"Serial read failed: {e}") from e
            finally:
                self.ser.timeout = old_timeout

    # === LINK_GET executor === After sending, receives the packet in the
    # variable-length format and validates integrity (response id / total
    # length must match); on success returns [(id|0x80, payload)]; serial
    # exceptions also trigger self-healing, other exceptions are only logged
    # and return an empty list.
    def _ExecuteLinkGet(self) -> list[tuple]:
        try:
            response = self._SendVariableHex(bytes([Commands.LINK_GET]), 0.05)
        except SerialException as e:
            self.logger.warning(f"LINK_GET failed due to serial error: {e}")
            self._HandleSerialError(e)
            return []
        except Exception as e:
            self.logger.exception(f"LINK_GET failed with unexpected error: {e}")
            return []

        if len(response) < LINK_GET_HEADER_LENGTH or response[0] != (Commands.LINK_GET | 0x80):
            return []
        payload_len = struct.unpack("<H", response[1:3])[0]
        if len(response) != LINK_GET_HEADER_LENGTH + payload_len:
            return []
        return [(response[0], bytes(response[3:]))]

    # with-statement support: opens the port on enter, closes it on exit.
    def __enter__(self):
        self.OpenPort()
        return self

    def __exit__(self, exc_type, exc, tb):
        self.ClosePort()

    # =========================================================================
    # === Command framing and batch execution (protocol core) ===
    # Multi-command batch frame byte layout (no 0x00 head/tail for a single command):
    #   ┌──────┬───────────────────────────────────┬──────┐
    #   │ 0x00 │ cmd1[args] cmd2[args] ... cmdN[args]  │ 0x00 │
    #   └──────┴───────────────────────────────────┴──────┘
    # Each command's argument area (little-endian <) is in the Commands table
    # comment; unknown commands are skipped.
    # resp_len accumulates each command's COMMAND_RESPONSE_LENGTHS and is read
    # back in one fixed-length read.
    # LINK_GET must be sent alone (variable-length response; goes to _ExecuteLinkGet).
    # Serial exceptions: logged and self-healed, not re-raised (callers treat
    # [] as failure).
    # =========================================================================
    def ExecuteCommands(self, commands: List[tuple]) -> list[tuple]:
        """Executes one or more commands
        
        Args:
            commands: List of commands
            
        Returns:
            list[tuple]: List of response data; an empty list on failure
            
        Note:
            This method catches serial exceptions and attempts reconnection;
            it does not raise exceptions to the caller.
        """
        if any(cmd[0] == Commands.LINK_GET for cmd in commands):
            if len(commands) != 1:
                raise ValueError("LINK_GET must be sent as a standalone command")
            return self._ExecuteLinkGet()

        if len(commands) > 1:
            tx_bytes, resp_len = bytes([0x00]), 1
        else:
            tx_bytes, resp_len = bytes(), 0

        for cmd in commands:
            match cmd[0]:
                case Commands.HAND_SHAKE:
                    tx_bytes += bytes([cmd[0]])
                case Commands.SET_ROOM_SIZE:
                    if len(cmd) != 3:
                        raise ValueError(ROOM_SIZE_ERROR)
                    horizontal_mm = self._ValidateRoomDimensionMm(cmd[1])
                    vertical_mm = self._ValidateRoomDimensionMm(cmd[2])
                    # Wire order is fixed: horizontal first, vertical second.
                    tx_bytes += bytes([cmd[0]]) + struct.pack(
                        '<ff', horizontal_mm, vertical_mm
                    )
                case Commands.GET_POSE:
                    tx_bytes += bytes([cmd[0]])
                case Commands.SET_WHEELS_SPEED:
                    tx_bytes += bytes([cmd[0]]) + struct.pack('<ffff', cmd[1], cmd[2], cmd[3], cmd[4])
                case Commands.KICK:
                    if len(cmd) != 2:
                        raise ValueError(KICK_POWER_LEVEL_ERROR)
                    tx_bytes += bytes([cmd[0], self._ValidateKickPowerLevel(cmd[1])])
                case Commands.SET_DRIBBLE_SPEED:
                    tx_bytes += bytes([cmd[0]]) + struct.pack(
                        '<f', self._NormalizeDribbleInput(cmd[1])
                    )
                case Commands.GET_REFEREE_UNLOCK_PIN:
                    tx_bytes += bytes([cmd[0]])
                case Commands.GET_DRIBBLE_CURRENT:
                    tx_bytes += bytes([cmd[0]])
                case Commands.GET_BATTERY_VOLTAGE:
                    tx_bytes += bytes([cmd[0]])
                case Commands.MORSE_PLAY:
                    # Length byte + <=23 ASCII bytes, NUL-padded (\x00) if short
                    msg = str(cmd[1]) if len(cmd) > 1 else ""
                    raw = msg.encode('ascii', errors='replace')[:23]
                    if len(raw) < 23:
                        raw += b'\x00'
                    length = len(raw)
                    tx_bytes += bytes([cmd[0], length]) + raw
                case Commands.LINK_SEND:
                    # In-frame layout: [command id, flag, len_lo, len_hi] + payload;
                    # flag=0x01 means the local 24-byte pose is attached
                    if len(cmd) not in (2, 3):
                        raise ValueError(LINK_SEND_ARGUMENT_ERROR)
                    include_pose = bool(cmd[2]) if len(cmd) == 3 else False
                    payload = self._NormalizeLinkPayload(cmd[1], include_pose)
                    tx_bytes += bytes([
                        cmd[0], LINK_PAYLOAD_FLAG_POSE if include_pose else 0
                    ]) + struct.pack("<H", len(payload)) + payload
                case _:
                    continue
            response_length = COMMAND_RESPONSE_LENGTHS.get(cmd[0], 0)
            if response_length is not None:
                resp_len += response_length

        # Batch frame tail 0x00 (paired with the head); the response side also
        # counts 1 extra byte
        if len(commands) > 1:
            tx_bytes += bytes([0])
            resp_len += 1

        # Send the frame and return the received frame (with exception handling)
        try:
            resp = self.SendHex(tx_bytes, True, resp_len, 0.05)
        except SerialException as e:
            self.logger.warning(f"ExecuteCommands failed due to serial error: {e}")
            self._HandleSerialError(e)
            return []
        except Exception as e:
            self.logger.exception(f"ExecuteCommands failed with unexpected error: {e}")
            return []

        # Response parsing: recover each command id via ^0x80 (0x00 separator
        # skipped); if the accumulated length does not match the expected
        # resp_len, the whole frame is discarded (returns empty).
        rx_data = []
        if resp and len(resp) == resp_len:
            i = 0
            while i < resp_len:
                match resp[i] ^ 0x80:
                    case 0x00:
                        i += 1
                        continue
                    case Commands.HAND_SHAKE:
                        rx_data.append((resp[i],))
                    case Commands.SET_ROOM_SIZE:
                        rx_data.append((resp[i],))
                    case Commands.GET_POSE:
                        rx_data.append((resp[i], *struct.unpack('<ffffff', resp[i+1:i+25])))
                    case Commands.SET_WHEELS_SPEED:
                        rx_data.append((resp[i],))
                    case Commands.KICK:
                        rx_data.append((resp[i],))
                    case Commands.SET_DRIBBLE_SPEED:
                        rx_data.append((resp[i],))
                    case Commands.GET_REFEREE_UNLOCK_PIN:
                        rx_data.append((resp[i], resp[i+1]))
                    case Commands.GET_DRIBBLE_CURRENT:
                        rx_data.append((resp[i], *struct.unpack('<f', resp[i+1:i+5])))
                    case Commands.GET_BATTERY_VOLTAGE:
                        rx_data.append((resp[i], *struct.unpack('<f', resp[i+1:i+5])))
                    case Commands.MORSE_PLAY:
                        rx_data.append((resp[i],))
                    case Commands.LINK_SEND:
                        rx_data.append((resp[i],))
                    case _:
                        break
                response_length = COMMAND_RESPONSE_LENGTHS.get(resp[i] ^ 0x80, 1)
                i += response_length if response_length is not None else 1
        return rx_data

    # === Yaw === Normally refreshed continuously by the background thread; when
    # the thread is absent (testing/dead), sends one GET_POSE on the spot before reading.
    def GetYaw(self) -> float:
        """Gets the current yaw angle (degrees)."""
        thread = getattr(self, "SendUnitedCommandThread", None)
        if thread is None or not thread.is_alive():
            try:
                self._RefreshPose()
            except Exception as e:
                self.logger.debug(f"Refresh yaw failed: {e}")
        return self.yaw

    # === Field pose === Returns (x_cm, y_cm, yaw_deg), or None if invalid;
    # localization solving is done in the firmware; the host only consumes the
    # result (millimetres already converted to centimetres).
    def GetPose(self):
        """Returns the fused field pose ``(x_cm, y_cm, yaw_deg)``, or ``None`` if invalid."""
        thread = getattr(self, "SendUnitedCommandThread", None)
        if thread is None or not thread.is_alive():
            try:
                self._RefreshPose()
            except Exception as e:
                self.logger.debug(f"Refresh pose failed: {e}")
        return self.pose

    # Synchronously send one GET_POSE frame and apply the response immediately
    # (testing mode / thread-dead fallback).
    def _RefreshPose(self):
        response = self.ExecuteCommands([(Commands.GET_POSE,)])
        self._ApplyResponses(response)
        return self.pose
    
    # === The real landing point of Peripherals.SetIO === Translates the
    # upper-level "virtual port" into hardware actions:
    #   port 3 -> solenoid kick (Ports.ElecMagnet=3); a falsy status triggers Kick();
    #   port 4 -> dribble motor speed (Ports.Dribble=4), sends 0.0..1.0.
    # Serial exceptions are self-healed, not raised to the caller.
    def VirtualPorts(self, port, status):
        """Sets a virtual port state (with exception protection).
        
        This method catches all serial exceptions, ensuring the caller is never blocked.
        """
        try:
            port = int(port)
        except Exception:
            pass

        try:
            match port:
                case 3:
                    if not status:
                        self.Kick()
                case 4:
                    self._SetDribbleSpeedNow(status)
        except SerialException as e:
            self.logger.warning(f"VirtualPorts operation failed due to serial error: {e}")
            self._HandleSerialError(e)
        except Exception as e:
            self.logger.exception(f"VirtualPorts operation failed: {e}")

    # Dribble input normalization: invalid/negative -> 0.0, capped at 1.0
    # (protocol range 0.0..1.0).
    @staticmethod
    def _NormalizeDribbleInput(value):
        try:
            speed = float(value)
        except Exception:
            return 0.0
        if speed < 0.0:
            return 0.0
        if speed > MAX_DRIBBLE_INPUT:
            return MAX_DRIBBLE_INPUT
        return speed

    # Kick power validation: must be an integer in 1..4 (bool excluded), else ValueError.
    @staticmethod
    def _ValidateKickPowerLevel(value):
        if isinstance(value, bool):
            raise ValueError(KICK_POWER_LEVEL_ERROR)
        try:
            numeric_level = float(value)
        except (TypeError, ValueError) as exc:
            raise ValueError(KICK_POWER_LEVEL_ERROR) from exc
        if not math.isfinite(numeric_level) or not numeric_level.is_integer():
            raise ValueError(KICK_POWER_LEVEL_ERROR)
        level = int(numeric_level)
        if not MIN_KICK_POWER_LEVEL <= level <= MAX_KICK_POWER_LEVEL:
            raise ValueError(KICK_POWER_LEVEL_ERROR)
        return level

    # Room size validation: must be positive finite millimetres, else ValueError.
    @staticmethod
    def _ValidateRoomDimensionMm(value):
        if isinstance(value, bool):
            raise ValueError(ROOM_SIZE_ERROR)
        try:
            dimension_mm = float(value)
        except (TypeError, ValueError) as exc:
            raise ValueError(ROOM_SIZE_ERROR) from exc
        if not math.isfinite(dimension_mm) or dimension_mm <= 0:
            raise ValueError(ROOM_SIZE_ERROR)
        return dimension_mm

    # === Set field size === The protocol order is fixed <ff: horizontal first,
    # vertical second (millimetres); swapping them breaks the firmware's
    # localization solving; sends a single frame after validation.
    def SetRoomSize(self, horizontal_mm, vertical_mm):
        """Sets the field size.

        Important: the protocol order is fixed as ``horizontal_mm, vertical_mm``,
        i.e. horizontal first, vertical second. Swapping the two prevents the
        lower computer's localization algorithm from working correctly.
        """
        horizontal_mm = self._ValidateRoomDimensionMm(horizontal_mm)
        vertical_mm = self._ValidateRoomDimensionMm(vertical_mm)
        response = self.ExecuteCommands([
            (Commands.SET_ROOM_SIZE, horizontal_mm, vertical_mm),
        ])
        self._ApplyResponses(response)
        return response

    # Sets the default kick power (1..4), used when Kick() omits the argument;
    # writes are protected by _command_lock.
    def SetKickPowerLevel(self, power_level):
        """Sets the default power level used by subsequent ``Kick()`` calls and virtual-port launches."""
        level = self._ValidateKickPowerLevel(power_level)
        with self._command_lock:
            self.kick_power_level = level
        return level

    # === Kick (user API) === Uses the default level when the argument is
    # omitted; see _KickNow for the actual send.
    def Kick(self, power_level=None):
        """Launches immediately with power level 1 to 4; uses the configured default level when the argument is omitted."""
        if power_level is None:
            with self._command_lock:
                power_level = self.kick_power_level
        return self._KickNow(power_level)

    # === Kick execution === Key detail: right after KICK, re-send the current
    # dribble speed — the kick action may interrupt the dribble output;
    # re-sending SET_DRIBBLE_SPEED keeps the kick from interrupting dribbling.
    def _KickNow(self, power_level):
        level = self._ValidateKickPowerLevel(power_level)
        with self._command_lock:
            Dribble = self.CommandLine["SET_DRIBBLE_SPEED"]
        response = self.ExecuteCommands([
            (Commands.KICK, level),
            (Commands.SET_DRIBBLE_SPEED, Dribble),
        ])
        self._ApplyResponses(response)
        return response

    # Write the dribble speed immediately: update the snapshot first (refreshed
    # again next cycle), then send one frame for immediate effect.
    def _SetDribbleSpeedNow(self, value):
        speed = self._NormalizeDribbleInput(value)
        with self._command_lock:
            self.CommandLine["SET_DRIBBLE_SPEED"] = speed

        response = self.ExecuteCommands([(Commands.SET_DRIBBLE_SPEED, speed)])
        self._ApplyResponses(response)
        return response

    # === Link payload normalization === Accepts bytes/bytearray/memoryview;
    # length caps: 199 with pose attached (=224-1-24), 221 for pure data
    # (=224-3) with at least 1 byte.
    @staticmethod
    def _NormalizeLinkPayload(value, include_pose: bool = False) -> bytes:
        if isinstance(value, memoryview):
            value = value.tobytes()
        elif isinstance(value, bytearray):
            value = bytes(value)
        elif isinstance(value, bytes):
            pass
        else:
            raise ValueError("LINK payload must be bytes-like")
        limit = MAX_LINK_POSE_PAYLOAD if include_pose else MAX_LINK_SEND_PAYLOAD
        minimum = 0 if include_pose else 1
        if len(value) < minimum or len(value) > limit:
            raise ValueError(
                f"LINK payload length must be from {minimum} to {limit} bytes"
            )
        return value

    # The LINK_SEND in the snapshot may be a payload or (payload, include_pose);
    # uniformly split into a 2-tuple, with include_pose defaulting to False.
    @staticmethod
    def _ParseLinkSend(pending):
        if isinstance(pending, tuple):
            payload, include_pose = pending
            return payload, bool(include_pose)
        return pending, False

    # === Team-link send (user API) === Only writes the payload into the
    # snapshot; the background thread takes it next cycle (≤221 bytes;
    # include_pose=True attaches the local pose, ≤199).
    def SendLinkData(self, payload, include_pose: bool = False) -> bool:
        """Stores the latest link payload to be sent; when include_pose is true, attaches the local pose and allows an empty payload."""
        payload = self._NormalizeLinkPayload(payload, include_pose)
        with self._command_lock:
            self.CommandLine["LINK_SEND"] = (payload, bool(include_pose))
        return True

    # === Team-link receive === Normally refreshed by the background thread's
    # per-cycle LINK_GET; when the thread is absent (testing/dead), receives
    # once on the spot as a fallback.
    def GetLinkData(self):
        """Returns the latest payload received from the other machine, or ``None`` if the peer sent only a pose or nothing has arrived yet."""
        thread = getattr(self, "SendUnitedCommandThread", None)
        if thread is None or not thread.is_alive():
            response = self.ExecuteCommands([(Commands.LINK_GET,)])
            self._ApplyResponses(response)
        return self.link_data

    # Peer robot pose (x_cm, y_cm, yaw_deg); None if the latest message carried no pose.
    def GetPeerPose(self):
        """Returns the peer robot pose ``(x_cm, y_cm, yaw_deg)``, or ``None`` if the latest message carried no pose."""
        thread = getattr(self, "SendUnitedCommandThread", None)
        if thread is None or not thread.is_alive():
            response = self.ExecuteCommands([(Commands.LINK_GET,)])
            self._ApplyResponses(response)
        return self.peer_pose

    # Yaw component of the peer pose; None if there is no pose.
    def GetPeerYaw(self):
        """Returns the peer robot's yaw angle (degrees), or ``None`` if the latest message carried no pose."""
        pose = self.GetPeerPose()
        return None if pose is None else pose[2]

    # === Link payload parsing === Byte layout:
    #   ┌───────────────┬──────────────────────────────┬────────────┐
    #   │ flag (1 byte) │ pose 24 bytes (flag&0x01 set)│ data (opt.)│
    #   └───────────────┴──────────────────────────────┴────────────┘
    # The 24 pose bytes = <ffffff (yaw,pitch,roll,x_mm,y_mm,z_mm), mm -> cm;
    # the rest is pure data; old values are cleared before parsing to avoid
    # stale data lingering.
    def _ApplyLinkPayload(self, raw) -> None:
        raw = bytes(raw)
        self.link_data = None
        self.peer_pose = None
        self.peer_position_mm = None
        if not raw:
            return
        offset = LINK_PAYLOAD_HEADER_LENGTH
        if raw[0] & LINK_PAYLOAD_FLAG_POSE:
            if len(raw) < offset + LINK_POSE_LENGTH:
                return
            yaw, pitch, roll, x_mm, y_mm, z_mm = struct.unpack_from(
                '<ffffff', raw, offset
            )
            offset += LINK_POSE_LENGTH
            if all(math.isfinite(v) for v in (yaw, pitch, roll, x_mm, y_mm, z_mm)):
                self.peer_pose = (x_mm / MM_PER_CM, y_mm / MM_PER_CM, yaw % 360)
                self.peer_position_mm = (x_mm, y_mm, z_mm)
        self.link_data = raw[offset:] or None

    # === Wheel speed setting (user API) === Only writes the snapshot; the 50Hz
    # thread sends it. Sign mapping: sends (-S1, -S2, S3, S4) — wheels 1/2 are
    # reversed relative to the protocol convention; then multiplied by the
    # motor_speed_k=1.3 gain (calibration value, compensating real speed drift).
    def SetWheelSpeed(self, Speed1, Speed2, Speed3, Speed4):
        """Sets the wheel speeds"""
        with self._command_lock:
            self.CommandLine['SET_WHEELS_SPEED'] = (-Speed1*self.motor_speed_k,-Speed2*self.motor_speed_k,Speed3*self.motor_speed_k,Speed4*self.motor_speed_k)

    # Morse code playback: only writes the snapshot; taken and sent once next
    # cycle (text <=23 ASCII bytes).
    def MorsePlay(self, Msg):
        """Plays Morse code"""
        with self._command_lock:
            self.CommandLine['MORSE_PLAY'] = Msg

    # Referee unlock state: refreshed by the background thread polling
    # GET_REFEREE_UNLOCK_PIN; this is the source of motion permission (CanMove)
    # — if the robot will not move, check the referee line first; by design.
    def GetRefereeUnlockPin(self):
        """Gets the referee unlock state"""
        with self._command_lock:
            return self.referee_key

    # Synchronously refresh the dribble current once (testing mode / thread-dead fallback).
    def _RefreshDribbleCurrent(self):
        response = self.ExecuteCommands([(Commands.GET_DRIBBLE_CURRENT,)])
        self._ApplyResponses(response)
        return self.dribble_current

    # === Dribble current === Unit: amperes; refreshed by the background thread
    # polling; None means no valid value yet.
    def GetDribbleCurrent(self):
        """Gets the dribble current (amperes); returns ``None`` when no valid value has been read yet."""
        thread = getattr(self, "SendUnitedCommandThread", None)
        if thread is None or not thread.is_alive():
            try:
                self._RefreshDribbleCurrent()
            except Exception as e:
                self.logger.debug(f"Refresh dribble current failed: {e}")
        return self.dribble_current

    # Synchronously refresh the battery voltage once (testing mode / thread-dead fallback).
    def _RefreshBatteryVoltage(self):
        response = self.ExecuteCommands([(Commands.GET_BATTERY_VOLTAGE,)])
        self._ApplyResponses(response)
        return self.battery_voltage

    # === Battery voltage === Unit: volts; refreshed by the background thread
    # polling; None means no valid value yet.
    def GetBatteryVoltage(self):
        """Gets the battery voltage (volts); returns ``None`` when no valid value has been read yet."""
        thread = getattr(self, "SendUnitedCommandThread", None)
        if thread is None or not thread.is_alive():
            try:
                self._RefreshBatteryVoltage()
            except Exception as e:
                self.logger.debug(f"Refresh battery voltage failed: {e}")
        return self.battery_voltage

    # === Safe shutdown === First set the stop Event so the background thread
    # exits, then close the serial port.
    def Shutdown(self):
        """Safely closes the serial port and the background thread."""
        self._stop_thread.set()
        self.ClosePort()
