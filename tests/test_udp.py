import base64
from concurrent.futures import ThreadPoolExecutor
import io
from pathlib import Path
import socket
from threading import Event

import pytest
from PIL import Image

from pymybot.errors import BudgetExceeded
from pymybot.hal import HALManager
from pymybot.robot import Robot
from pymybot.runtime import DriverRuntime
from pymybot.udp_camera import (DATAGRAM_BYTES, JpegAssembler, JpegPublisher, JpegReceiver,
                                camera_jpeg, fragment_jpeg, main)


ROOT = Path(__file__).resolve().parents[1]
DEMO = ROOT / "demos" / "udp"


@pytest.fixture
def hal():
    manager = HALManager()
    try:
        yield manager
    finally:
        manager.close()


def open_endpoint(hal, host="127.0.0.1"):
    handle = hal.call("udp_open", host, 0)
    assert handle > 0, hal.call("last_error")
    endpoint = hal.call("udp_endpoint", handle)
    return handle, endpoint["port"]


@pytest.mark.parametrize("host", ["127.0.0.1", "::1"])
def test_udp_datagram_boundaries_empty_and_oversize(hal, host):
    if host == "::1":
        if not socket.has_ipv6:
            pytest.skip("IPv6 unavailable")
        with socket.socket(socket.AF_INET6, socket.SOCK_DGRAM) as probe:
            try:
                probe.bind((host, 0))
            except OSError:
                pytest.skip("IPv6 loopback unavailable")
    receiver, port = open_endpoint(hal, host)
    sender, sender_port = open_endpoint(hal, host)
    for data in ([0, 255], [], [1, 2, 3, 4], [255]):
        assert hal.call("udp_sendto", sender, host, port, data) == {
            "result": "OK", "status": "sent", "sent": len(data),
        }
    one, empty, too_large, last = [hal.call("udp_recvfrom", receiver, 2) for _ in range(4)]
    assert one == {"result": "OK", "status": "data", "data": [0, 255],
                   "host": host, "port": sender_port, "received": 2}
    assert empty["status"] == "data" and empty["received"] == 0 and empty["data"] == []
    assert too_large["result"] == "ERR" and too_large["status"] == "too_large"
    assert too_large["received"] == 4 and "data" not in too_large
    assert last["data"] == [255]
    assert hal.call("udp_recvfrom", receiver, 2, 10)["status"] == "timeout"
    assert hal.call("close_handle", receiver) == 0
    assert hal.call("udp_recvfrom", receiver)["result"] == "ERR"


def test_udp_receive_is_cancellable_without_closing_socket(hal):
    handle, _ = open_endpoint(hal)
    started = Event()
    cancelled = Event()

    def check():
        started.set()
        if cancelled.is_set():
            raise BudgetExceeded("cancelled")

    with ThreadPoolExecutor(1) as pool:
        result = pool.submit(hal.call, "udp_recvfrom", handle, 1200, 2000, cancel_check=check)
        assert started.wait(1)
        cancelled.set()
        with pytest.raises(BudgetExceeded, match="cancelled"):
            result.result(timeout=1)
    assert hal.call("udp_recvfrom", handle, 1, 10)["status"] == "timeout"


def test_close_does_not_wait_for_the_udp_receive_deadline(hal):
    handle, _ = open_endpoint(hal)
    started = Event()
    with ThreadPoolExecutor(2) as pool:
        receive = pool.submit(hal.call, "udp_recvfrom", handle, 1200, 2000, cancel_check=started.set)
        assert started.wait(1)
        assert pool.submit(hal.call, "close_handle", handle).result(timeout=1) == 0
        assert receive.result(timeout=1)["result"] == "ERR"


def test_udp_permission_and_handle_ownership(hal):
    restricted = DriverRuntime([], hal, Event())
    unrestricted = DriverRuntime([], hal, Event(), allow_hardware=True)
    assert restricted._hal_values("udp_open", "0.0.0.0", 0) == -1
    assert "--allow-hardware" in hal.call("last_error")
    handle = restricted._hal_values("udp_open")
    assert restricted._hal_values("udp_sendto", handle, "192.0.2.1", 9000, [1])["result"] == "ERR"
    assert "--allow-hardware" in hal.call("last_error")
    any_handle = unrestricted._hal_values("udp_open", "0.0.0.0", 0)
    assert any_handle > 0
    assert restricted._hal_values("udp_endpoint", any_handle)["result"] == "ERR"
    assert restricted._hal_values("close_handle", any_handle) == -1
    assert unrestricted._hal_values("udp_endpoint", any_handle)["result"] == "OK"
    hal.release_owner(unrestricted._owner)
    assert hal.call("udp_endpoint", any_handle)["result"] == "ERR"


def test_udp_runtime_releases_a_bind_cancelled_before_return(hal):
    runtime = DriverRuntime([], hal, Event())
    checks = 0

    def check():
        nonlocal checks
        checks += 1
        if checks == 4:
            raise BudgetExceeded("cancelled after bind")

    runtime._check = check
    with pytest.raises(BudgetExceeded, match="cancelled after bind"):
        runtime._hal_values("udp_open")
    assert not hal._handles


def test_sql_driver_mt_roundtrip():
    template = (DEMO / "loopback.sql").read_text(encoding="utf-8")
    actions = (DEMO / "loopback.mt").read_text(encoding="utf-8")
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    sql = template.replace("19000", str(port))
    with Robot(sql, module_paths=DEMO / "modules") as robot:
        assert not robot.hal._handles
        receipts = robot.run(actions)
        result = next(item for item in receipts if item.get("status") == "data")
        assert result["recv_hex"] == "00 FF 80"
        assert result["port"] == receipts[1]["local_port"]
        assert not robot.hal._handles


def example_jpeg():
    raw = bytes((n * 13 + n // 128) % 256 for n in range(128 * 96 * 3))
    image = Image.frombytes("RGB", (128, 96), raw)
    with io.BytesIO() as buf:
        image.save(buf, "JPEG", quality=85)
        return buf.getvalue()


def test_existing_jpeg_passes_through_without_reencoding():
    jpeg = example_jpeg()
    capture = {"result": "OK", "format": "jpeg", "b64": base64.b64encode(jpeg).decode("ascii")}
    assert camera_jpeg(capture, quality=10) == jpeg


def test_camera_reorders_deduplicates_and_drops_stale_frames():
    jpeg = example_jpeg()
    parts = list(fragment_jpeg(jpeg, 7, 3))
    assert len(parts) >= 3 and max(map(len, parts)) == DATAGRAM_BYTES
    asm = JpegAssembler()
    assert asm.accept(parts[-1]) is None and asm.accept(parts[-1]) is None
    assert asm.accept(b"bad packet") is None
    assert asm.accept(parts[0][:-1]) is None
    for part in reversed(parts[1:-1]):
        assert asm.accept(part) is None
    frame = asm.accept(parts[0])
    assert (frame.session, frame.sequence, frame.jpeg, frame.width, frame.height) == (7, 3, jpeg, 128, 96)
    assert asm.latest is frame
    assert all(asm.accept(packet) is None for packet in fragment_jpeg(jpeg, 7, 2))


def test_camera_expiry_loss_and_sender_restart():
    jpeg = example_jpeg()
    now = [0.0]
    asm = JpegAssembler(clock=lambda: now[0])
    old = list(fragment_jpeg(jpeg, 3, 1))
    assert asm.accept(old[0]) is None
    now[0] = 0.3
    assert all(asm.accept(part) is None for part in old)
    # Expiring the higher of two frames must not expire its younger neighbor.
    higher = list(fragment_jpeg(jpeg, 3, 3))
    lower = list(fragment_jpeg(jpeg, 3, 2))
    assert asm.accept(higher[0]) is None
    now[0] = 0.4
    assert asm.accept(lower[0]) is None
    now[0] = 0.56
    assert asm.accept(higher[1]) is None
    assert [asm.accept(packet) for packet in lower[1:]][-1].sequence == 2
    restarted = list(fragment_jpeg(jpeg, 4, 0))
    assert all(asm.accept(packet) is None for packet in restarted)
    now[0] = 1.6
    assert [asm.accept(packet) for packet in restarted][-1].session == 4


def test_camera_rejects_corrupt_and_large_images():
    asm = JpegAssembler()
    broken = b"\xff\xd8no jpeg\xff\xd9"
    assert asm.accept(next(fragment_jpeg(broken, 3, 0))) is None
    with io.BytesIO() as buf:
        Image.new("RGB", (2000, 1100)).save(buf, "JPEG")
        assert all(asm.accept(packet) is None for packet in fragment_jpeg(buf.getvalue(), 3, 1))
    assert asm.latest is None


def test_simulated_jpeg_loopback_ignores_unconfigured_sender(hal):
    receiver, port = open_endpoint(hal)
    sender, sender_port = open_endpoint(hal)
    other, _ = open_endpoint(hal)
    jpeg_reader = JpegReceiver(hal, receiver, "127.0.0.1", sender_port)
    jpeg_writer = JpegPublisher(hal, sender, "127.0.0.1", port)
    assert JpegPublisher(hal, other, "127.0.0.1", port).send(example_jpeg())
    assert jpeg_reader.receive(20) is None
    camera = hal.call("camera_open", "sim://camera", 160, 120)
    capture = hal.call("camera_capture", camera)
    assert capture["format"] == "png"
    jpeg = camera_jpeg(capture)
    with ThreadPoolExecutor(1) as pool:
        incoming = pool.submit(jpeg_reader.receive, 2000)
        assert jpeg_writer.send(jpeg)
        frame = incoming.result()
    assert (frame.width, frame.height, frame.jpeg) == (160, 120, jpeg)


def test_cli_sim_world_to_jpeg(tmp_path):
    output = tmp_path / "received.jpg"
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.bind(("127.0.0.1", 0))
        receiver_port = probe.getsockname()[1]
    # Wait for the real receiver bind before starting the sender.
    sender_open = Event()
    with ThreadPoolExecutor(1) as pool:
        def receive():
            return main(["receive", "--bind-port", str(receiver_port), "--output", str(output),
                         "--frames", "3", "--timeout", "4000"])

        def send():
            return main(["send", "--peer-port", str(receiver_port), "--frames", "3",
                         "--world", str(ROOT / "demos" / "multi_model_world.toml"),
                         "--structure", str(ROOT / "demos" / "sim_spider" / "spider_sim.sql")])

        # The sender can be started by the test once the port is occupied.
        with pytest.MonkeyPatch.context() as patch:
            open_udp = HALManager._udp_open

            def observed_open(self, host="127.0.0.1", port=0, **kwargs):
                handle = open_udp(self, host, port, **kwargs)
                if port == receiver_port:
                    sender_open.set()
                return handle

            patch.setattr(HALManager, "_udp_open", observed_open)
            received = pool.submit(receive)
            assert sender_open.wait(1)
            assert send() == 0
            assert received.result() == 0
    with Image.open(output) as frame:
        assert frame.format == "JPEG" and frame.size == (640, 480)
