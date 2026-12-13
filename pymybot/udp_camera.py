"""Version 1 JPEG-over-UDP camera transport for explicitly trusted LANs.

One datagram is at most 1200 bytes. Header (network byte order): magic
``MYVC``, u8 version, u64 session ID, u64 frame sequence, u32 JPEG byte
length, u16 fragment index and u16 fragment count. Indices start at zero.
All fragments except the last use the full payload budget. A fresh sender
chooses a new random session ID. There is no authentication or retransmit.
"""
from __future__ import annotations

import argparse
import base64
from dataclasses import dataclass, field
import io
import math
from pathlib import Path
import secrets
import struct
import sys
import time

from PIL import Image

from .hal import HALManager


DATAGRAM_BYTES = 1200
MAX_FRAME_BYTES = 512 * 1024
MAX_PIXELS = 1920 * 1080
_HEADER = struct.Struct("!4sBQQIHH")
_MAGIC = b"MYVC"
_VERSION = 1
_PAYLOAD_BYTES = DATAGRAM_BYTES - _HEADER.size


def _looks_like_jpeg(data):
    return 4 <= len(data) <= MAX_FRAME_BYTES and data.startswith(b"\xff\xd8") and data.endswith(b"\xff\xd9")


def _jpeg_size(data):
    if not _looks_like_jpeg(data):
        raise ValueError("Expected a bounded, complete JPEG frame")
    with Image.open(io.BytesIO(data), formats=["JPEG"]) as image:
        if image.width * image.height > MAX_PIXELS:
            raise ValueError("JPEG dimensions exceed the UDP camera pixel ceiling")
        image.load()
        return image.size


def fragment_jpeg(jpeg: bytes, session: int, sequence: int):
    """Yield v1 packets from encoded JPEG bytes, without decoding or re-encoding."""
    if not _looks_like_jpeg(jpeg):
        raise ValueError("Expected a bounded, complete JPEG frame")
    size = len(jpeg)
    count = (size + _PAYLOAD_BYTES - 1) // _PAYLOAD_BYTES
    for index in range(count):
        start = index * _PAYLOAD_BYTES
        yield _HEADER.pack(_MAGIC, _VERSION, session, sequence, size, index, count) + jpeg[start:start + _PAYLOAD_BYTES]


@dataclass(frozen=True)
class JpegFrame:
    session: int
    sequence: int
    jpeg: bytes
    width: int
    height: int


@dataclass
class _Partial:
    expires: float
    size: int
    parts: dict[int, bytes] = field(default_factory=dict)


class JpegAssembler:
    """Reassemble a single configured source within a two-sequence window."""

    def __init__(self, *, frame_timeout=0.25, session_timeout=1.0, clock=time.monotonic):
        if not math.isfinite(frame_timeout) or not math.isfinite(session_timeout) or not 0 < frame_timeout <= session_timeout:
            raise ValueError("Expected 0 < frame_timeout <= session_timeout")
        self.frame_timeout = frame_timeout
        self.session_timeout = session_timeout
        self.clock = clock
        self.session = None
        self.last_packet = 0.0
        self.latest = None
        self._last_sequence = -1
        self._highest_sequence = -1
        self._retired: set[int] = set()
        self._pending: dict[int, _Partial] = {}

    @property
    def _floor(self):
        return max(self._last_sequence, self._highest_sequence - 2)

    def _prune(self, now):
        floor = self._floor
        for seq, frame in tuple(self._pending.items()):
            if seq <= floor or frame.expires <= now:
                del self._pending[seq]
                if seq > floor:
                    self._retired.add(seq)
        self._retired = {seq for seq in self._retired if seq > floor}

    def accept(self, packet: bytes) -> JpegFrame | None:
        now = self.clock()
        self._prune(now)
        if not _HEADER.size < len(packet) <= DATAGRAM_BYTES:
            return None
        magic, version, session, sequence, size, index, count = _HEADER.unpack_from(packet)
        if (magic != _MAGIC or version != _VERSION or not 4 <= size <= MAX_FRAME_BYTES
                or count != (size + _PAYLOAD_BYTES - 1) // _PAYLOAD_BYTES or index >= count):
            return None
        payload = packet[_HEADER.size:]
        if len(payload) != min(_PAYLOAD_BYTES, size - index * _PAYLOAD_BYTES):
            return None
        if session != self.session:
            if self.session is not None and now - self.last_packet < self.session_timeout:
                return None
            self.session = session
            self._last_sequence = self._highest_sequence = -1
            self._pending.clear()
            self._retired.clear()
        if sequence <= self._floor or sequence in self._retired:
            return None
        if sequence > self._highest_sequence:
            self._highest_sequence = sequence
            self._prune(now)
        frame = self._pending.get(sequence)
        if frame is None:
            frame = self._pending[sequence] = _Partial(now + self.frame_timeout, size)
        if frame.size != size:
            return None
        if index in frame.parts:
            return None
        self.last_packet = now
        frame.parts[index] = payload
        if len(frame.parts) != count:
            return None
        del self._pending[sequence]
        jpeg = b"".join(frame.parts[i] for i in range(count))
        try:
            width, height = _jpeg_size(jpeg)
        except (OSError, SyntaxError, ValueError, Image.DecompressionBombError):
            self._retired.add(sequence)
            return None
        self._last_sequence = sequence
        self._prune(now)
        self.latest = JpegFrame(session, sequence, jpeg, width, height)
        return self.latest


class JpegPublisher:
    def __init__(self, hal: HALManager, handle: int, host: str, port: int, *, loopback_only=True):
        address, self.port = HALManager._udp_address(host, port, loopback_only=loopback_only)
        self.host = str(address)
        self.hal = hal
        self.handle = handle
        self.loopback_only = loopback_only
        self.session = secrets.randbits(64)
        self.sequence = 0

    def send(self, jpeg: bytes) -> bool:
        """Send a frame once. False means a local timeout, not remote delivery status."""
        sequence = self.sequence
        self.sequence += 1

        def send_packet(packet, remaining):
            return self.hal.call("udp_sendto", self.handle, self.host, self.port,
                                 packet, remaining, udp_loopback_only=self.loopback_only)

        return send_jpeg(jpeg, self.session, sequence, send_packet)


def send_jpeg(jpeg, session, sequence, send_packet):
    """Use the caller's datagram transport and its existing permission/owner context."""
    deadline = time.monotonic() + 0.1
    for packet in fragment_jpeg(jpeg, session, sequence):
        remaining = math.ceil((deadline - time.monotonic()) * 1000)
        if remaining <= 0:
            return False
        receipt = send_packet(packet, remaining)
        if receipt["result"] != "OK":
            raise OSError(receipt["message"])
        if receipt["status"] != "sent":
            return False
    return True


class JpegReceiver:
    def __init__(self, hal: HALManager, handle: int, peer_host: str, peer_port: int | None = None, *, loopback_only=True):
        port = 1 if peer_port is None else peer_port
        peer, port = HALManager._udp_address(peer_host, port, loopback_only=loopback_only)
        self.peer_host = str(peer)
        self.peer_port = None if peer_port is None else port
        self.hal = hal
        self.handle = handle
        self.loopback_only = loopback_only
        self.assembler = JpegAssembler()
        self.latest_peer: tuple[str, int] | None = None

    @property
    def latest(self) -> JpegFrame | None:
        return self.assembler.latest

    def receive(self, timeout_ms=1000) -> JpegFrame | None:
        timeout_ms = HALManager._integer(timeout_ms, 1, HALManager.UDP_MAX_MS)
        deadline = time.monotonic() + timeout_ms / 1000
        while (remaining := math.ceil((deadline - time.monotonic()) * 1000)) > 0:
            receipt = self.hal.call("udp_recvfrom", self.handle, DATAGRAM_BYTES,
                                    remaining, udp_loopback_only=self.loopback_only)
            if receipt.get("status") == "too_large":
                continue
            if receipt["result"] != "OK":
                raise OSError(receipt["message"])
            if receipt["status"] == "timeout":
                break
            if receipt["host"] != self.peer_host or self.peer_port not in (None, receipt["port"]):
                continue
            frame = self.assembler.accept(bytes(receipt["data"]))
            if frame is not None:
                self.latest_peer = receipt["host"], receipt["port"]
                return frame
        return None


def camera_jpeg(capture: dict, *, quality=75) -> bytes:
    """Adapt a HAL camera receipt. Existing JPEG frames pass through as bytes."""
    if capture.get("result") != "OK":
        raise OSError(capture.get("message", "Camera capture failed"))
    return encoded_jpeg(base64.b64decode(capture["b64"], validate=True), capture.get("format"), quality=quality)


def encoded_jpeg(data: bytes, fmt: str, *, quality=75) -> bytes:
    """Convert an encoded image without passing its bytes through script values."""
    if fmt == "jpeg":
        if not _looks_like_jpeg(data):
            raise ValueError("Camera JPEG exceeds the UDP frame budget or is incomplete")
        return data
    if fmt != "png":
        raise ValueError("Expected PNG or JPEG from the camera HAL")
    quality = HALManager._integer(quality, 1, 100)
    with Image.open(io.BytesIO(data), formats=["PNG"]) as image:
        if image.width * image.height > MAX_PIXELS:
            raise ValueError("PNG dimensions exceed the UDP camera pixel ceiling")
        buffer = io.BytesIO()
        image.convert("RGB").save(buffer, "JPEG", quality=quality)
        jpeg = buffer.getvalue()
    if len(jpeg) > MAX_FRAME_BYTES:
        raise ValueError("Encoded JPEG exceeds the UDP frame budget; reduce quality or resolution")
    return jpeg


def _open(hal, operation, *args, **kwargs):
    handle = hal.call(operation, *args, **kwargs)
    if handle == -1:
        raise OSError(hal.call("last_error"))
    return handle


def _send(args, hal, handle):
    if not args.allow_hardware and not args.device.startswith("sim://"):
        raise PermissionError("Physical camera capture requires --allow-hardware")
    if args.width <= 0 or args.height <= 0 or args.width * args.height > MAX_PIXELS:
        raise ValueError("Invalid UDP stream dimensions (maximum 2073600 pixels)")
    quality = HALManager._integer(args.quality, 1, 100)
    if not 0 < args.fps <= 60:
        raise ValueError("FPS must be in (0, 60]")
    publisher = JpegPublisher(hal, handle, args.peer_host, args.peer_port, loopback_only=not args.allow_hardware)
    camera = _open(hal, "camera_open", args.device, args.width, args.height)
    count = 0
    while args.frames is None or count < args.frames:
        started = time.monotonic()
        capture = hal.call("camera_capture", camera, {"quality": quality})
        if not publisher.send(camera_jpeg(capture, quality=quality)):
            print("Dropped a frame after a local send timeout", file=sys.stderr)
        count += 1
        if args.frames is None or count < args.frames:
            time.sleep(max(0.0, started + 1 / args.fps - time.monotonic()))


def _receive(args, hal, handle):
    receiver = JpegReceiver(hal, handle, args.peer_host, args.peer_port, loopback_only=not args.allow_hardware)
    count = 0
    while args.frames is None or count < args.frames:
        frame = receiver.receive(args.timeout)
        if frame is None:
            message = "No complete JPEG arrived before the receive timeout"
            if args.frames is not None:
                raise TimeoutError(message)
            print(message, file=sys.stderr)
            continue
        args.output.write_bytes(frame.jpeg)
        print(f"frame {frame.sequence}: {frame.width}x{frame.height}, {len(frame.jpeg)} bytes", flush=True)
        count += 1


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    modes = parser.add_subparsers(dest="mode", required=True)
    send = modes.add_parser("send", help="capture and push JPEG frames")
    recv = modes.add_parser("receive", help="write the latest received JPEG to a file")
    for command, default_port in ((send, 0), (recv, 9000)):
        command.add_argument("--bind-host", default="127.0.0.1")
        command.add_argument("--bind-port", default=default_port, type=int)
        command.add_argument("--peer-host", default="127.0.0.1")
        command.add_argument("--peer-port", default=9000 if command is send else None, type=int)
        command.add_argument("--allow-hardware", action="store_true", help="permit physical capture and non-loopback UDP")
        command.add_argument("--frames", type=int, help="stop after this many frames (default: continuous)")
    send.add_argument("--device", default="sim://camera", help="sim:// camera, physical index, or Linux /dev/videoN")
    send.add_argument("--world", type=Path, help="explicit simulator World TOML")
    send.add_argument("--structure", type=Path, help="optional structure SQL for the selected simulator world")
    send.add_argument("--width", type=int, default=640)
    send.add_argument("--height", type=int, default=480)
    send.add_argument("--quality", type=int, default=75)
    send.add_argument("--fps", type=float, default=10)
    recv.add_argument("--timeout", type=int, default=5000, help="per-frame timeout in ms")
    recv.add_argument("--output", type=Path, required=True, help="JPEG path; overwritten for each received frame")
    args = parser.parse_args(argv)
    if args.frames is not None and args.frames < 1:
        parser.error("--frames must be positive")
    if args.mode == "send" and (args.world or args.structure):
        if not args.world or not args.device.startswith("sim://"):
            parser.error("--world is required with --structure, and both are for sim:// devices only")

        def sim_factory():
            from .robot import MAX_SCRIPT_BYTES
            from .sim import build_rig_from_spec
            from .world_spec import load_world_spec

            structure = None
            if args.structure:
                with args.structure.open("rb") as stream:
                    content = stream.read(MAX_SCRIPT_BYTES + 1)
                if len(content) > MAX_SCRIPT_BYTES:
                    raise ValueError("Structure script exceeds 8 MiB")
                structure = content.decode("utf-8")
            return build_rig_from_spec(load_world_spec(args.world, model_root=Path(args.world).parent),
                                       structure=structure)
    else:
        sim_factory = None
    hal = HALManager(realtime_sim=True, sim_factory=sim_factory)
    try:
        handle = _open(hal, "udp_open", args.bind_host, args.bind_port, udp_loopback_only=not args.allow_hardware)
        if args.mode == "send":
            _send(args, hal, handle)
        else:
            _receive(args, hal, handle)
        return 0
    except KeyboardInterrupt:
        return 130
    except (OSError, ValueError) as exc:
        print(f"UDP camera: {exc}", file=sys.stderr)
        return 1
    finally:
        hal.close()


if __name__ == "__main__":
    raise SystemExit(main())
