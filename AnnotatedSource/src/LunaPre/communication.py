# ============================================================================
# === FILE ROLE ===
#   Team communication wrapper (Communication): builds/parses fixed-length
#   10-byte frames per the "Bluetooth data protocol", adapting three underlying
#   channels — the SIM's Bits messages / WiFi's MisakaNetwork /
#   the BLE serial port (Settings.Ports.BLEPort, default /dev/ble, 115200).
#
# === FRAME FORMAT (fixed 10 bytes) ===
#   ┌──────┬──────────┬──────┬────────┬────┬────┬────┬────┬─────────┬──────┐
#   │ 0x23 │ identity │ role │ status │ x+ │ y+ │ x- │ y- │ reserve │ 0x42 │
#   └──────┴──────────┴──────┴────────┴────┴────┴────┴────┴─────────┴──────┘
#   Frame head 0x23 / frame tail 0x42; coordinates use "positive/negative
#   splitting": signed = positive - negative, each component limited to
#   0..0xFF (expressing -255..255); see _split_signed_xy/_merge_signed_xy.
# ============================================================================
"""Team communication protocol wrapper for LunaPre."""

from __future__ import annotations

from ReasonData import logger, Settings

from . import runtime
from .strategy_tools import BALL_NOT_FOUND

cfg = runtime.cfg

class Communication:
    """Bluetooth/Wi-Fi team communication wrapper.

    Protocol reference `Bluetooth data protocol.csv`:
    - Frame head: 0x23
    - Frame tail: 0x42
    - Field order:
        [frame head, identity ID, role, status, x+, y+, x-, y-, reserve, frame tail]

    Notes:
    - A generic implementation is kept here, usable both for serial BLE and
      for the secondary wrapper in the Wi-Fi scheme.
    - For the coordinate fields, the default is the "positive/negative split"
      approach:
        signed = positive - negative
      where each component is clamped to 0~0xFF.
    """

    FRAME_HEAD = 0x23
    FRAME_TAIL = 0x42
    FRAME_LENGTH = 10

    # Role codes (aligned with Bluetooth data protocol.csv)
    #   0x01 offence-yellow  0x00 defence-yellow  0x02 defence-blue  0x03 offence-blue  0x04 banned
    ROLE_OFFENCE_YELLOW = 0x01
    ROLE_DEFENCE_YELLOW = 0x00
    ROLE_DEFENCE_BLUE = 0x02
    ROLE_OFFENCE_BLUE = 0x03
    ROLE_BAN = 0x04

    # Status codes
    #   0x00 holding ball  0x01 chasing  0xEE avoiding  0xFF no ball
    STATUS_CATCH_BALL = 0x00
    STATUS_CHASING = 0x01
    STATUS_AVOIDING = 0xEE
    STATUS_NO_BALL = 0xFF

    # === Channel selection (one of three, mutually exclusive) ===
    #   bits + peer_id -> SIM: frames are sent/received via Unity's Bits messages
    #   Method==WIFI   -> utils.ReasonBeacon.MisakaNetwork (TCP)
    #   Method==BLE    -> serial Settings.Ports.BLEPort (default /dev/ble) 115200
    def __init__(self, *, bits=None, peer_id: int | None = None):
        """Pass simulator Bits and peer_id to carry LunaPre frames through Unity."""
        if (bits is None) != (peer_id is None):
            raise ValueError("bits and peer_id must be provided together")
        if peer_id is not None and (not isinstance(peer_id, int) or not 1 <= peer_id <= 255):
            raise ValueError("peer_id must be from 1 to 255")
        self._bits = bits
        self._peer_id = peer_id
        if bits is not None:
            self.transimission = None
        elif cfg.Transimission.Method == "WIFI":
            from utils.ReasonBeacon import MisakaNetwork
            self.transimission = MisakaNetwork()
        elif cfg.Transimission.Method == "BLE":
            # BLE serial: 115200, read timeout 0.1s (device name in Settings.Ports.BLEPort)
            import serial
            self.transimission = serial.Serial(getattr(Settings.Ports, "BLEPort", "/dev/ble"), 115200, timeout=0.1)
        else:
            raise RuntimeError("None Transmission Method Selected!")

        self.BallFlag = [0, 0]
        self.PeerPosition = list(BALL_NOT_FOUND)
        self.FullLog = cfg.Debug.FullLog
        self.RobotID = int(getattr(cfg.RoboInfo, "number", 1))
        self.Role = self._default_role_from_config()
        self.Status = self.STATUS_NO_BALL
        self.LastFrame = None
        self.LastPeerFrame = None

    # === Default role derivation === Maps RoboInfo.type (DP=defence/OP=offence)
    # and color (Y/B) to a role code; defaults to offence-yellow when not
    # configured per the rules.
    def _default_role_from_config(self) -> int:
        robo_type = str(getattr(cfg.RoboInfo, "type", "OP")).upper()
        color = str(getattr(cfg.RoboInfo, "Color", getattr(cfg.RoboInfo, "color", "Y"))).upper()

        if robo_type in {"DP", "DEFENCE", "DEFENSE"}:
            return self.ROLE_DEFENCE_BLUE if color.startswith("B") else self.ROLE_DEFENCE_YELLOW
        return self.ROLE_OFFENCE_BLUE if color.startswith("B") else self.ROLE_OFFENCE_YELLOW

    # Collapse any numeric value into an integer 0..0xFF (rounded; exceptions count as 0).
    @staticmethod
    def _clamp_byte(value) -> int:
        try:
            value = int(round(float(value)))
        except Exception:
            value = 0
        return max(0, min(0xFF, value))

    # === Coordinate split === Positive parts go into x+/y+, negative parts go
    # absolute-valued into x-/y-, each clamped to 0..0xFF;
    # e.g. -3 -> x+=0, x-=3. The peer restores the signed value via positive - negative.
    @staticmethod
    def _split_signed_xy(x, y) -> tuple[int, int, int, int]:
        """Splits a signed coordinate into positive and negative byte lanes."""
        try:
            x = float(x)
        except Exception:
            x = 0.0
        try:
            y = float(y)
        except Exception:
            y = 0.0

        x_pos = Communication._clamp_byte(max(x, 0.0))
        y_pos = Communication._clamp_byte(max(y, 0.0))
        x_neg = Communication._clamp_byte(max(-x, 0.0))
        y_neg = Communication._clamp_byte(max(-y, 0.0))
        return x_pos, y_pos, x_neg, y_neg

    # Restore the signed coordinate: signed = positive - negative (inverse of _split_signed_xy).
    @staticmethod
    def _merge_signed_xy(x_pos, y_pos, x_neg, y_neg) -> list[int]:
        return [int(x_pos) - int(x_neg), int(y_pos) - int(y_neg)]

    # === Frame building === Fixed 10 bytes: [0x23, ID, role, status, x+, y+, x-, y-, reserve, 0x42];
    # fields passed as None take the local machine's current values; everything
    # goes through _clamp_byte; LastFrame is cached as well.
    def BuildFrame(self, identity_id: int | None = None, role: int | None = None, status: int | None = None,
                   x_pos: int = 0, y_pos: int = 0, x_neg: int = 0, y_neg: int = 0, reserve: int = 0) -> bytes:
        """Builds one communication frame."""
        frame = bytes([
            self.FRAME_HEAD,
            self._clamp_byte(self.RobotID if identity_id is None else identity_id),
            self._clamp_byte(self.Role if role is None else role),
            self._clamp_byte(self.Status if status is None else status),
            self._clamp_byte(x_pos),
            self._clamp_byte(y_pos),
            self._clamp_byte(x_neg),
            self._clamp_byte(y_neg),
            self._clamp_byte(reserve),
            self.FRAME_TAIL,
        ])
        self.LastFrame = frame
        return frame

    # === Frame parsing === Validation: length == 10 and frame head 0x23 / frame
    # tail 0x42; returns None on mismatch;
    # on success updates the locally cached peer state (PeerPosition/BallFlag/LastPeerFrame).
    def ParseFrame(self, payload: bytes | bytearray | list[int]):
        """Parses a protocol frame and returns a dict; returns None for an invalid frame."""
        if payload is None:
            return None
        if isinstance(payload, list):
            payload = bytes(payload)
        if not isinstance(payload, (bytes, bytearray)):
            return None
        if len(payload) != self.FRAME_LENGTH:
            return None
        if payload[0] != self.FRAME_HEAD or payload[-1] != self.FRAME_TAIL:
            return None

        identity_id = int(payload[1])
        role = int(payload[2])
        status = int(payload[3])
        x_pos, y_pos, x_neg, y_neg, reserve = map(int, payload[4:9])
        signed_xy = self._merge_signed_xy(x_pos, y_pos, x_neg, y_neg)
        data = {
            "id": identity_id,
            "role": role,
            "status": status,
            "x_pos": x_pos,
            "y_pos": y_pos,
            "x_neg": x_neg,
            "y_neg": y_neg,
            "reserve": reserve,
            "signed_xy": signed_xy,
        }
        self.LastPeerFrame = data
        self.PeerPosition = signed_xy
        self.BallFlag = [status, reserve]
        return data

    # Partially updates the local outgoing state (only overwrites the given
    # fields, the rest are kept).
    def UpdateState(self, *, role: int | None = None, status: int | None = None,
                    ball_flag: list[int] | None = None, peer_position: list[int] | None = None):
        """Updates the local outgoing state."""
        if role is not None:
            self.Role = self._clamp_byte(role)
        if status is not None:
            self.Status = self._clamp_byte(status)
        if ball_flag is not None and len(ball_flag) >= 2:
            self.BallFlag = [self._clamp_byte(ball_flag[0]), self._clamp_byte(ball_flag[1])]
        if peer_position is not None and len(peer_position) >= 2:
            self.PeerPosition = [int(peer_position[0]), int(peer_position[1])]

    # === Pack local state === position is a signed (x, y); internally split
    # into positive/negative bytes; by default reuses the current PeerPosition
    # (updated with the peer's coordinates when parsing frames).
    def PackSelfStatus(self, *, identity_id: int | None = None, role: int | None = None,
                       status: int | None = None, position: list[int] | tuple[int, int] | None = None,
                       reserve: int = 0) -> bytes:
        """Packs one frame from the current state and position."""
        if position is None:
            position = self.PeerPosition
        if isinstance(position, (list, tuple)) and len(position) >= 2:
            x_pos, y_pos, x_neg, y_neg = self._split_signed_xy(position[0], position[1])
        else:
            x_pos, y_pos, x_neg, y_neg = 0, 0, 0, 0
        return self.BuildFrame(
            identity_id=identity_id,
            role=role,
            status=status,
            x_pos=x_pos,
            y_pos=y_pos,
            x_neg=x_neg,
            y_neg=y_neg,
            reserve=reserve,
        )

    # === Send (channel-agnostic) === Bits goes through SendMessage(peer_id, frame);
    # the rest probe for an available interface in send/sendall/write order
    # (compatible with serial/socket/TCP wrappers).
    # Any exception is swallowed and False returned — a communication failure
    # must not interrupt the main control flow.
    def Send(self, payload: bytes | bytearray | list[int] | None = None) -> bool:
        """Sends a raw frame or the current status frame."""
        if payload is None:
            payload = self.PackSelfStatus()

        try:
            if self._bits is not None:
                self._bits.SendMessage(self._peer_id, bytes(payload))
            elif hasattr(self.transimission, "send") and callable(getattr(self.transimission, "send")):
                self.transimission.send(payload)
            elif hasattr(self.transimission, "sendall") and callable(getattr(self.transimission, "sendall")):
                self.transimission.sendall(payload)
            elif hasattr(self.transimission, "write") and callable(getattr(self.transimission, "write")):
                self.transimission.write(payload)
            else:
                raise AttributeError("transimission object has no send/write interface")
            return True
        except Exception as e:
            if self.FullLog:
                logger.warning(f"Communication send failed: {e}")
            return False

    # === Receive (channel-agnostic) === Bits goes through ReceiveMessage
    # (validates the target ID before taking the data);
    # the rest probe in recv/read/receive order; any exception/empty data returns None.
    def Receive(self):
        """Tries to receive one frame and parse it."""
        try:
            raw = None
            if self._bits is not None:
                message = self._bits.ReceiveMessage()
                if message is None or message[0] != self._peer_id:
                    return None
                raw = message[1]
            elif hasattr(self.transimission, "recv") and callable(getattr(self.transimission, "recv")):
                raw = self.transimission.recv(self.FRAME_LENGTH)
            elif hasattr(self.transimission, "read") and callable(getattr(self.transimission, "read")):
                raw = self.transimission.read(self.FRAME_LENGTH)
            elif hasattr(self.transimission, "receive") and callable(getattr(self.transimission, "receive")):
                raw = self.transimission.receive()
            else:
                raise AttributeError("transimission object has no recv/read/receive interface")

            if not raw:
                return None

            if isinstance(raw, tuple):
                # Some implementations return (addr, data)
                raw = raw[-1]

            if isinstance(raw, list):
                raw = bytes(raw)

            if isinstance(raw, str):
                raw = raw.encode("latin1", errors="ignore")

            # Handle implementations that read multiple frames at once: try to
            # carve the first valid frame out of the data.
            if isinstance(raw, (bytes, bytearray)) and len(raw) >= self.FRAME_LENGTH:
                for idx in range(0, len(raw) - self.FRAME_LENGTH + 1):
                    chunk = raw[idx: idx + self.FRAME_LENGTH]
                    parsed = self.ParseFrame(chunk)
                    if parsed is not None:
                        return parsed
            return self.ParseFrame(raw)
        except Exception as e:
            if self.FullLog:
                logger.warning(f"Communication receive failed: {e}")
            return None

    # Convenience entry point: pack the current status frame and send it immediately.
    def SendStatus(self, *, status: int | None = None, role: int | None = None,
                   position: list[int] | tuple[int, int] | None = None, reserve: int = 0) -> bool:
        """Sends the current robot state."""
        payload = self.PackSelfStatus(role=role, status=status, position=position, reserve=reserve)
        return self.Send(payload)

    def SendBallFlag(self, ball_flag: list[int] | None = None, *, reserve: int = 0) -> bool:
        """Convenience interface: sends the ball state (legacy variable naming)."""
        if ball_flag is not None and len(ball_flag) >= 2:
            self.BallFlag = [self._clamp_byte(ball_flag[0]), self._clamp_byte(ball_flag[1])]
        return self.SendStatus(status=self.Status, position=self.PeerPosition, reserve=reserve)

    # Close the underlying channel (only called if the object has a close
    # interface; exceptions are swallowed).
    def Close(self):
        """Closes the communication handle."""
        try:
            if hasattr(self.transimission, "close") and callable(getattr(self.transimission, "close")):
                self.transimission.close()
        except Exception as e:
            if self.FullLog:
                logger.warning(f"Communication close failed: {e}")

    # Backward-compatible aliases
    # Legacy interface aliases: SendMessage == Send, RecvMessage == Receive.
    def SendMessage(self, *args, **kwargs):
        return self.Send(*args, **kwargs)

    def RecvMessage(self):
        return self.Receive()

    def SetBallFlag(self, ball_flag):
        self.BallFlag = [self._clamp_byte(ball_flag[0]), self._clamp_byte(ball_flag[1])]
        return self.BallFlag

    def SetPeerPosition(self, peer_position):
        self.PeerPosition = [int(peer_position[0]), int(peer_position[1])]
        return self.PeerPosition
