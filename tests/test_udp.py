import base64
from concurrent.futures import ThreadPoolExecutor
import io
from pathlib import Path
import socket
from threading import Event

import pytest
from PIL import Image

from pymybot.errors import BudgetExceeded, DriverError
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


def _stream_robot(port, *, rig=None, daemon=True, second=None):
    sql = (DEMO / "stream.sql").read_text(encoding="utf-8").replace("9000", str(port))
    if not daemon:
        sql = sql.split("CREATE TABLE Daemon")[0]
    if second is not None:
        sql += ("INSERT INTO VideoStream(name,peer_host,peer_port,quality) "
                f"VALUES('second','127.0.0.1',{second},75);")
    return Robot(sql, base_dir=DEMO, sim=rig,
                 module_paths=[DEMO / "modules", ROOT / "demos" / "sim_spider" / "modules"])


def test_shared_frame_scope_expiry_and_capture_permissions(hal):
    first = DriverRuntime([], hal, Event())
    other = DriverRuntime([], hal, Event())
    camera = first._hal_values("camera_open", "sim://camera", 160, 120)
    physical = first._hal_values("camera_open", 0)
    with pytest.raises(DriverError, match="allow-hardware"):
        first._hal_values("camera_frame", physical)
    assert other._hal_values("camera_frame", camera)["result"] == "ERR"
    shot = first._hal_values("camera_frame", camera)
    assert "b64" not in shot and "base64" not in shot
    frame = hal.resolve_frame(shot["frame_ref"])
    assert frame.size == (160, 120) and frame.format == "png"
    other_hal = HALManager()
    try:
        with pytest.raises(LookupError):
            other_hal.resolve_frame(shot["frame_ref"])
    finally:
        other_hal.close()
    legacy = first._hal_values("camera_capture", camera)
    assert legacy["b64"] == legacy["base64"] and "frame_ref" not in legacy
    assert hal.resolve_frame(shot["frame_ref"]) is frame
    new = first._hal_values("camera_frame", camera)
    with pytest.raises(LookupError):
        hal.resolve_frame(shot["frame_ref"])
    assert len(hal._frames) == 1
    hal.release_owner(first._owner)
    with pytest.raises(LookupError):
        hal.resolve_frame(new["frame_ref"])


def test_one_capture_two_udp_destinations_no_base64(hal, monkeypatch):
    a, port_a = open_endpoint(hal)
    b, port_b = open_endpoint(hal)
    readers = [JpegReceiver(hal, handle, "127.0.0.1") for handle in (a, b)]
    robot = _stream_robot(port_a, daemon=False, second=port_b)
    captures = []
    original = robot.hal._capture_encoded

    def capture(*args):
        captures.append(original(*args))
        return captures[-1]

    monkeypatch.setattr(robot.hal, "_capture_encoded", capture)
    monkeypatch.setattr(robot.hal, "_image_result", lambda *a, **kw: pytest.fail("unexpected base64"))
    with robot:
        assert robot.registry["preview"].read()["status"] == "idle"
        assert not captures
        receipts = robot.run("@Action\nspider_cam.frame spider_cam.capture;\n1 $shot=frame_ref;\n@\n"
                             "@Action\npreview.frame_ref second.frame_ref;\n$(shot) $(shot);\n@",
                             backend="interpreter")
        assert len(captures) == 1 and len(receipts) == 3
        assert all(r["status"] == "sent" for r in receipts[1:])
        frames = [reader.receive(2000) for reader in readers]
        assert frames[0].jpeg == frames[1].jpeg
        assert frames[0].session != frames[1].session
        assert robot.registry["preview"].play({"frame_ref": receipts[0]["frame_ref"]})["status"] == "duplicate"
        assert readers[0].receive(20) is None
    assert not robot.hal._frames and not robot.hal._handles


def test_agent_stream_starts_without_photo_and_reuses_session(hal, tmp_path):
    import asyncio
    from pymybot.agent_executor import RobotExecutor

    handle, port = open_endpoint(hal)
    reader = JpegReceiver(hal, handle, "127.0.0.1")
    sql = (DEMO / "stream.sql").read_text(encoding="utf-8").replace("9000", str(port))
    path = tmp_path / "stream.sql"
    path.write_text(sql, encoding="utf-8")
    (tmp_path / "_stream.mt").write_bytes((DEMO / "_stream.mt").read_bytes())

    async def run():
        modules = [DEMO / "modules", ROOT / "demos/sim_spider/modules"]
        preview = RobotExecutor(path, scripts_dir=tmp_path, module_paths=modules)
        try:
            await preview.start()
            assert not preview.status()["active"]
        finally:
            await preview.close()
        executor = RobotExecutor(path, scripts_dir=tmp_path, module_paths=modules, start_streams=True)
        try:
            context = await executor.start()
            assert "hardware" in context and executor.status()["active"]
            first = await asyncio.to_thread(reader.receive, 3000)
            assert first is not None
            await executor.start()
            second = await asyncio.to_thread(reader.receive, 3000)
            assert second is not None and first.session == second.session
            assert second.sequence > first.sequence and not executor.records
        finally:
            await executor.close()
        assert not executor._robot.hal._handles

    asyncio.run(run())


@pytest.mark.parametrize("case", ["ordinary", "unrelated", "denied"])
def test_agent_stream_start_is_scoped_and_respects_permissions(tmp_path, case):
    import asyncio
    from pymybot.agent_executor import RobotExecutor

    sql = (DEMO / "stream.sql").read_text(encoding="utf-8")
    if case == "ordinary":
        sql = sql.replace("480, 1)", "480, 0)")
    elif case == "unrelated":
        sql = sql.replace("'Stream', 100", "'spider_cam', 100")
    else:
        sql = sql.replace("sim://spider", "0")
    path = tmp_path / "stream.sql"
    path.write_text(sql, encoding="utf-8")
    (tmp_path / "_stream.mt").write_bytes((DEMO / "_stream.mt").read_bytes())

    async def run():
        executor = RobotExecutor(path, scripts_dir=tmp_path, start_streams=True,
                                 module_paths=[DEMO / "modules", ROOT / "demos/sim_spider/modules"])
        try:
            result = await executor.start()
            assert not executor.status()["active"] and not executor._robot.hal._handles
            if case == "denied":
                assert result["ok"] is False and executor.faulted
            else:
                assert "hardware" in result and not executor.faulted
        finally:
            await executor.close()

    asyncio.run(run())


def test_daemon_stream_follows_active_multi_model_world(hal, monkeypatch):
    from pymybot import sim
    from pymybot.world_spec import load_world_spec

    spec = load_world_spec(ROOT / "demos" / "multi_model_world.toml")
    structure = (ROOT / "demos" / "sim_spider" / "spider_sim.sql").read_text(encoding="utf-8")
    rig = sim.build_rig_from_spec(spec, structure=structure)
    seen = []
    original = sim.render_camera

    def render(world, *args, **kwargs):
        seen.append(world)
        return original(world, *args, **kwargs)

    monkeypatch.setattr(sim, "render_camera", render)
    handle, port = open_endpoint(hal)
    reader = JpegReceiver(hal, handle, "127.0.0.1")
    with _stream_robot(port, rig=rig) as robot:
        first = reader.receive(3000)
        assert first is not None and (first.width, first.height) == (640, 480)
        worker = robot.registry["video_task"]
        assert worker.wait_for_sample(timeout=2)["last"]["status"] == "sent"
        with rig.world._lock:
            rig.world.yaw += 0.75
        for _ in range(6):
            next_frame = reader.receive(2000)
            if next_frame is not None and next_frame.jpeg != first.jpeg:
                break
        else:
            pytest.fail("UDP camera did not follow a change to the active world")
        assert next_frame.session == first.session and next_frame.sequence > first.sequence
        assert len(seen) >= 2 and all(world is rig.world for world in seen)
    assert worker._done.is_set() and not robot.hal._handles and not robot.hal._frames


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
