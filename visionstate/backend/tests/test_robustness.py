"""Hardening: source addresses, size limits, log redaction and loops that survive unexpected errors."""

import asyncio
import io
import json
import logging
import zipfile
from pathlib import Path

import httpx
import numpy as np
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from visionstate import imaging
from visionstate import settings as vs_settings
from visionstate.engine import Runtime
from visionstate.main import create_app
from visionstate.mqtt import MqttBridge
from visionstate.redact import RedactingFormatter
from visionstate.settings import Settings
from visionstate.sources import FrameGrabber, HomeAssistant, SourceError, check_source


def make_settings(tmp_path, model_dir=None) -> Settings:
    return Settings(
        data_dir=tmp_path / "data",
        media_dir=tmp_path / "media",
        frontend_dir=tmp_path / "frontend",
        bundled_models_dir=model_dir or tmp_path / "models",
    )


def jpeg(size=(8, 8)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, (90, 90, 90)).save(buf, format="JPEG")
    return buf.getvalue()


@pytest.mark.parametrize(
    ("source_type", "source"),
    [
        ("rtsp", "rtsp://user:pw@10.0.0.5:554/s1"),
        ("rtsp", "rtsps://cam/stream"),
        ("rtsp", "http://cam/video.mjpg"),
        ("http", "http://cam/snapshot.jpg"),
        ("http", "HTTPS://cam/snapshot.jpg"),
        ("ha_camera", "camera.garage_door"),
    ],
)
def test_valid_sources(source_type, source):
    check_source(source_type, source)


@pytest.mark.parametrize(
    ("source_type", "source"),
    [
        ("rtsp", "/data/options.json"),  # FFmpeg would open a local file
        ("rtsp", "file:///data/options.json"),
        ("rtsp", "concat:/a.mp4|/b.mp4"),
        ("http", "ftp://cam/snapshot.jpg"),
        ("http", "file:///etc/passwd"),
        ("ha_camera", "camera.x/../../states"),
        ("ha_camera", "Camera.Garage"),
        ("file", "x"),
    ],
)
def test_invalid_sources(source_type, source):
    with pytest.raises(SourceError):
        check_source(source_type, source)


def grabber_with(tmp_path, handler) -> FrameGrabber:
    grabber = FrameGrabber(HomeAssistant(make_settings(tmp_path)))
    grabber._http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return grabber


def test_snapshot_size_limit(tmp_path, monkeypatch):
    monkeypatch.setitem(vs_settings.RUNTIME, "max_frame_mb", 0.001)  # 1 kB
    small = grabber_with(tmp_path, lambda request: httpx.Response(200, content=b"x" * 500))
    assert asyncio.run(small.grab("http", "http://cam/snap.jpg")) == b"x" * 500
    big = grabber_with(tmp_path, lambda request: httpx.Response(200, content=b"x" * 5000))
    with pytest.raises(SourceError, match="larger than"):
        asyncio.run(big.grab("http", "http://cam/snap.jpg"))

    def timeout(request):
        raise httpx.ConnectTimeout("")

    silent = grabber_with(tmp_path, timeout)
    with pytest.raises(SourceError, match="no answer within"):  # httpx gives no message of its own
        asyncio.run(silent.grab("http", "http://cam/snap.jpg"))
    missing = grabber_with(tmp_path, lambda request: httpx.Response(404))
    with pytest.raises(SourceError, match="HTTP 404"):
        asyncio.run(missing.grab("http", "http://cam/snap.jpg"))


def test_image_pixel_limit(monkeypatch):
    data = jpeg((200, 100))
    assert imaging.decode(data).size == (200, 100)
    monkeypatch.setitem(vs_settings.RUNTIME, "max_image_megapixels", 0.01)  # 10,000 pixels
    with pytest.raises(imaging.ImageTooLarge):
        imaging.decode(data)
    with pytest.raises(OSError):  # handled wherever an unreadable image is
        imaging.decode(data)


def test_home_assistant_snapshot_size_limit(tmp_path, monkeypatch):
    """A camera through Home Assistant has the same limit as a snapshot URL."""
    monkeypatch.setitem(vs_settings.RUNTIME, "max_frame_mb", 0.001)  # 1 kB
    settings = make_settings(tmp_path)
    settings.ha_url, settings.ha_token = "http://ha:8123", "token"

    def ha_with(content: bytes) -> FrameGrabber:
        grabber = FrameGrabber(HomeAssistant(settings))
        grabber.ha._client = httpx.AsyncClient(
            transport=httpx.MockTransport(lambda r: httpx.Response(200, content=content))
        )
        return grabber

    assert asyncio.run(ha_with(b"x" * 500).grab("ha_camera", "camera.door")) == b"x" * 500
    with pytest.raises(SourceError, match="larger than"):
        asyncio.run(ha_with(b"x" * 5000).grab("ha_camera", "camera.door"))


def test_a_stream_that_sends_sound_but_no_picture_is_opened_again(tmp_path, monkeypatch):
    """FFmpeg's timeout only notices a stream that sends nothing: one that goes on sending sound
    (or video that does not decode) once held a doorbell's stream open for 14 hours without a frame.
    It ends after RUNTIME["rtsp_stall_s"], and the next check opens it again."""
    import time
    from types import SimpleNamespace

    import av

    monkeypatch.setitem(vs_settings.RUNTIME, "rtsp_stall_s", 0.2)
    opened: list[str] = []

    class SoundOnly:
        streams = SimpleNamespace(video=[SimpleNamespace(index=0)])

        def __enter__(self):
            return self

        def __exit__(self, *exc) -> None:
            return None

        def demux(self):
            while True:
                time.sleep(0.01)
                yield SimpleNamespace(stream=SimpleNamespace(index=1), dts=1, is_keyframe=False)

    def fake_open(url, **kwargs):
        opened.append(url)
        return SoundOnly()

    monkeypatch.setattr(av, "open", fake_open)
    grabber = FrameGrabber(HomeAssistant(make_settings(tmp_path)))
    started = time.monotonic()
    with pytest.raises(SourceError, match="no picture for"):
        grabber._grab_stream("rtsp://door/main", standby=True)
    assert time.monotonic() - started < 3  # not the grab's own timeout
    with pytest.raises(SourceError, match="no picture for"):
        grabber._grab_stream("rtsp://door/main", standby=True)
    assert opened == ["rtsp://door/main"] * 2


def test_a_slow_decoder_never_holds_up_reading_an_rtsp_stream(caplog, monkeypatch):
    """On a slow host, decoding and scanning every 5 MP frame of a burst read a doorbell's stream
    behind the camera, and the stream broke off dozens of times an hour. The packets are read in
    a thread of their own: reading never waits for decoding, and when too many wait they are
    dropped at the next key frame, where decoding goes on. The debug log says how far behind the
    camera the stream was read and what waited, with the camera's password masked."""
    import logging
    import time
    from fractions import Fraction
    from types import SimpleNamespace

    import av

    from visionstate.sources import RtspStream

    monkeypatch.setitem(vs_settings.RUNTIME, "rtsp_queue_packets", 5)
    caplog.set_level(logging.DEBUG, logger="visionstate.sources")
    taken: list[float] = []
    decoded: list[int] = []

    def packet(n: int) -> SimpleNamespace:
        def decode() -> list:
            decoded.append(n)
            time.sleep(0.25)  # a slow host: five times slower than the camera sends
            return []

        return SimpleNamespace(
            stream=SimpleNamespace(index=0), pts=n * 4500, dts=n * 4500, time_base=Fraction(1, 90000),
            is_keyframe=n % 10 == 0, decode=decode,
        )  # fmt: skip

    class Camera:
        streams = SimpleNamespace(video=[SimpleNamespace(index=0)])

        def __enter__(self):
            return self

        def __exit__(self, *exc) -> None:
            return None

        def demux(self):
            for n in range(60):  # 3 s at 20 frames a second
                time.sleep(0.05)
                yield packet(n)
                taken.append(time.monotonic())

    monkeypatch.setattr(av, "open", lambda url, **kwargs: Camera())
    stream = RtspStream("rtsp://admin:hunter2@door/main", keep_open=30)
    stream._thread.join(timeout=20)
    assert not stream.alive
    assert taken[-1] - taken[0] < 4.5  # the camera's 3 s of packets were taken as they came (15 s to decode)
    assert 0 < len(decoded) < 60
    jumps = [b for a, b in zip(decoded, decoded[1:], strict=False) if b != a + 1]
    assert jumps and all(n % 10 == 0 for n in jumps)  # dropped up to a key frame
    line = [r.getMessage() for r in caplog.records if "RTSP " in r.getMessage()][-1]
    assert "hunter2" not in line and "door/main ended (the stream ended)" in line
    assert f"60 packets (6 key, {len(decoded)} decoded in full)" in line
    assert f"{60 - len(decoded)} dropped" in line
    behind = float(line.split(" s behind")[0].rsplit(", ", 1)[1])
    assert behind < 0.5


class _Camera:
    """A fake RTSP camera for RtspStream: ``count`` video packets ``every`` seconds apart, a key frame
    every ``key`` packets (0: none), each decoded by ``decode(n, packet)``."""

    def __init__(self, count: int, every: float, key: int, decode) -> None:  # noqa: ANN001
        from types import SimpleNamespace

        self.streams = SimpleNamespace(video=[SimpleNamespace(index=0)])
        self.count, self.every, self.key, self.decode = count, every, key, decode
        self.read: list[float] = []  # when each packet was read

    def __enter__(self):
        return self

    def __exit__(self, *exc) -> None:
        return None

    def demux(self):
        import time
        from fractions import Fraction
        from types import SimpleNamespace

        for n in range(self.count):
            time.sleep(self.every)
            packet = SimpleNamespace(
                stream=SimpleNamespace(index=0), pts=n * 4500, dts=n * 4500, time_base=Fraction(1, 90000),
                is_keyframe=bool(self.key) and n % self.key == 0,
            )  # fmt: skip
            packet.decode = lambda n=n, packet=packet: self.decode(n, packet)
            self.read.append(time.monotonic())
            yield packet


def test_an_rtsp_stream_without_key_frames_never_queues_without_end(caplog, monkeypatch):
    """Waiting packets were only dropped at a key frame: with a camera that sends none (or a key
    frame a minute), a decoder slower than the camera let the queue grow as long as the stream was
    open. Beyond RUNTIME["rtsp_queue_max_packets"] they are dropped at once."""
    import time

    import av

    from visionstate.sources import RtspStream

    monkeypatch.setitem(vs_settings.RUNTIME, "rtsp_queue_packets", 5)
    monkeypatch.setitem(vs_settings.RUNTIME, "rtsp_queue_max_packets", 10)
    caplog.set_level(logging.DEBUG, logger="visionstate.sources")
    decoded: list[int] = []

    def decode(n: int, packet) -> list:  # noqa: ANN001
        decoded.append(n)
        time.sleep(0.05)  # five times slower than the camera
        return []

    camera = _Camera(100, 0.01, 0, decode)
    monkeypatch.setattr(av, "open", lambda url, **kwargs: camera)
    stream = RtspStream("rtsp://door/main", keep_open=30)
    stream._thread.join(timeout=20)
    assert not stream.alive
    line = [r.getMessage() for r in caplog.records if "RTSP " in r.getMessage()][-1]
    assert "ended (the stream ended)" in line
    most = int(line.split("at most ")[2].split(" waiting")[0])
    assert most <= 10
    assert f"{100 - len(decoded)} dropped" in line
    assert 0 < len(decoded) < 40


def test_an_rtsp_stream_with_key_frames_goes_on_at_one_after_dropping(monkeypatch):
    """Emptied at RUNTIME["rtsp_queue_max_packets"], decoding went on after as many packets again,
    in the middle of a group of pictures whose first frames were dropped: smeared pictures went to
    checks and scans. A stream that sends key frames now goes on at the next one."""
    import time

    import av

    from visionstate.sources import RtspStream

    monkeypatch.setitem(vs_settings.RUNTIME, "rtsp_queue_packets", 500)  # only the drop at once
    monkeypatch.setitem(vs_settings.RUNTIME, "rtsp_queue_max_packets", 10)
    decoded: list[int] = []

    def decode(n: int, packet) -> list:  # noqa: ANN001
        decoded.append(n)
        time.sleep(0.05)  # five times slower than the camera
        return []

    monkeypatch.setattr(av, "open", lambda url, **kwargs: _Camera(200, 0.01, 30, decode))
    stream = RtspStream("rtsp://door/main", keep_open=30)
    stream._thread.join(timeout=30)
    gaps = [after for before, after in zip(decoded, decoded[1:], strict=False) if after != before + 1]
    assert gaps and all(after % 30 == 0 for after in gaps), decoded


def test_an_rtsp_decoder_busy_with_one_frame_is_not_a_stream_without_picture(monkeypatch):
    """Reading no longer waits for decoding, so a scan that takes longer than RUNTIME["rtsp_stall_s"]
    (a model loaded the first time, a host swapping) let the reader take a working stream for one
    that sends no picture, close it and blame the camera."""
    import time
    from types import SimpleNamespace

    import av

    from visionstate.sources import RtspStream

    monkeypatch.setitem(vs_settings.RUNTIME, "rtsp_stall_s", 0.3)

    def decode(n: int, packet) -> list:  # noqa: ANN001
        if n == 5:
            time.sleep(1.0)  # one long scan
        return [SimpleNamespace(opaque=packet.opaque)]

    monkeypatch.setattr(av, "open", lambda url, **kwargs: _Camera(80, 0.02, 10, decode))
    stream = RtspStream("rtsp://door/main", keep_open=30)
    stream._thread.join(timeout=20)
    assert not stream.alive
    assert stream.error == ""


def test_an_rtsp_decoder_that_hangs_is_left_behind(caplog, monkeypatch, tmp_path):
    """A decoder that never comes back did hold the stream's thread for good: the stream never
    ended, so it was never opened again. After RUNTIME["rtsp_decode_hang_s"] on one packet the
    stream counts as without picture, and the hung decoder is left behind."""
    import threading
    import time

    import av

    from visionstate.sources import RtspStream

    monkeypatch.setitem(vs_settings.RUNTIME, "rtsp_stall_s", 0.2)
    monkeypatch.setitem(vs_settings.RUNTIME, "rtsp_decode_hang_s", 0.5)
    release = threading.Event()

    def decode(n: int, packet) -> list:  # noqa: ANN001
        release.wait(10)
        return []

    monkeypatch.setattr(av, "open", lambda url, **kwargs: _Camera(1000, 0.01, 10, decode))
    started = time.monotonic()
    stream = RtspStream("rtsp://door/main", keep_open=30)
    stream._thread.join(timeout=5)
    try:
        assert not stream.alive
        assert time.monotonic() - started < 3
        assert "no picture" in stream.error
        assert any("left behind" in r.getMessage() for r in caplog.records)
        assert stream.hung is not None and stream.hung.is_alive()
        # Not opened again while it hangs: one more thread left behind every few minutes otherwise.
        from visionstate import sources

        grabber = FrameGrabber(HomeAssistant(make_settings(tmp_path)))
        grabber._streams["rtsp://door/main"] = stream
        monkeypatch.setattr(sources, "grab_rtsp", lambda url: b"single")
        assert grabber._grab_stream("rtsp://door/main", standby=True) == b"single"
        assert "rtsp://door/main" not in grabber._streams
    finally:
        release.set()
    stream.hung.join(timeout=5)
    monkeypatch.setattr(sources, "RtspStream", lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("opened")))
    with pytest.raises(RuntimeError, match="opened"):  # it came back: opened again
        grabber._grab_stream("rtsp://door/main", standby=True)


def test_the_debug_log_says_when_decoding_ended_an_rtsp_stream(caplog, monkeypatch):
    """A decoder that failed was logged as a stream "closed"."""
    import av

    from visionstate.sources import RtspStream

    caplog.set_level(logging.DEBUG, logger="visionstate.sources")

    def decode(n: int, packet) -> list:  # noqa: ANN001
        if n == 3:
            raise av.error.InvalidDataError(1094995529, "Invalid data found when processing input")
        return []

    monkeypatch.setattr(av, "open", lambda url, **kwargs: _Camera(50, 0.01, 10, decode))
    stream = RtspStream("rtsp://door/main", keep_open=30)
    stream._thread.join(timeout=10)
    assert "Invalid data" in stream.error
    line = [r.getMessage() for r in caplog.records if "RTSP " in r.getMessage()][-1]
    assert "ended (decoding failed: " in line


def test_a_grab_never_gets_a_frame_read_before_it_asked(monkeypatch):
    """Decoding runs behind reading: a grab took the first frame decoded after it asked, which on a
    slow host was read a second or more before (a burst saw an empty porch). Each packet carries
    the time it was read, and a grab waits for a frame read after it asked."""
    import io
    import time

    import av

    from visionstate.sources import RtspStream

    monkeypatch.setitem(vs_settings.RUNTIME, "rtsp_queue_packets", 1000)

    def decode(n: int, packet) -> list:  # noqa: ANN001
        time.sleep(0.03)  # three times slower than the camera
        frame = av.VideoFrame.from_ndarray(np.full((16, 16, 3), n, np.uint8), format="rgb24")
        frame.opaque = packet.opaque
        return [frame]

    camera = _Camera(200, 0.01, 0, decode)
    monkeypatch.setattr(av, "open", lambda url, **kwargs: camera)
    stream = RtspStream("rtsp://door/main", keep_open=30)
    try:
        time.sleep(0.6)  # the decoder falls behind
        asked = time.monotonic()
        data = stream.grab()
        n = round(float(np.asarray(Image.open(io.BytesIO(data)).convert("L")).mean()))
        assert camera.read[n] >= asked - 0.02  # JPEG rounds a grey a little
    finally:
        stream.close()
        stream._thread.join(timeout=10)


def test_two_grabs_of_one_rtsp_address_at_once_open_one_stream(tmp_path, monkeypatch):
    """Grabs run on several threads: two at once of one address each opened a stream, and the
    first was never closed (it held a camera connection, decoding, for minutes)."""
    import threading
    import time

    from visionstate import sources

    made: list[str] = []

    class SlowStream:
        alive = True

        def __init__(self, url: str, keep_open: float, standby: bool = False) -> None:
            made.append(url)
            time.sleep(0.2)  # opening takes time
            self.standby_until = 0.0
            self.standby, self.keep_open = standby, keep_open

        def every_frame(self, seconds: float) -> None:
            pass

        def grab(self, focus=None, scan=None) -> bytes:  # noqa: ANN001
            return b"jpeg"

        def close(self) -> None:
            pass

    monkeypatch.setattr(sources, "RtspStream", SlowStream)
    grabber = FrameGrabber(HomeAssistant(make_settings(tmp_path)))
    threads = [threading.Thread(target=grabber._grab_stream, args=("rtsp://door/main",), kwargs={"standby": True})]
    threads.append(threading.Thread(target=grabber._grab_stream, args=("rtsp://door/main",), kwargs={"standby": True}))
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=5)
    assert made == ["rtsp://door/main"]
    asyncio.run(grabber.close())


def test_rtsp_grabs_run_on_their_own_threads(tmp_path, monkeypatch):
    """A camera that hangs holds an RTSP thread, never one of the default executor's (database,
    models); FFmpeg's socket timeout has its current name."""
    import threading

    from visionstate import sources

    seen: dict = {}

    def fake_grab(url: str) -> bytes:
        seen["thread"] = threading.current_thread().name
        return b"jpeg"

    monkeypatch.setattr(sources, "grab_rtsp", fake_grab)
    grabber = FrameGrabber(HomeAssistant(make_settings(tmp_path)))
    assert asyncio.run(grabber.grab("rtsp", "rtsp://cam/s1")) == b"jpeg"
    assert seen["thread"].startswith("rtsp")
    asyncio.run(grabber.close())

    opened: dict = {}

    class Refused(Exception):
        pass

    def fake_open(url, options=None, timeout=None):  # noqa: ANN001
        opened.update(options)
        raise Refused

    monkeypatch.undo()  # the real grab_rtsp again
    monkeypatch.setattr("av.open", fake_open)
    with pytest.raises(Refused):
        sources.grab_rtsp("rtsp://cam/s1")
    assert opened["timeout"] == "10000000" and "stimeout" not in opened


def test_ha_client_without_api_raises_a_clear_error(tmp_path):
    ha = HomeAssistant(make_settings(tmp_path))
    assert not ha.enabled
    for call in (ha.state("light.x"), ha.switch("light.x", True)):
        with pytest.raises(SourceError, match="not configured"):
            asyncio.run(call)


def test_log_lines_are_redacted(caplog):
    formatter = RedactingFormatter("%(message)s")
    try:
        raise RuntimeError("cannot open rtsp://admin:secret@10.0.0.5/s1")
    except RuntimeError:
        record = logging.LogRecord("t", logging.ERROR, __file__, 1, "Grab of %s failed", ("rtsp://u:pw@cam",), True)
        import sys

        record.exc_info = sys.exc_info()
    text = formatter.format(record)
    assert "secret" not in text and "pw@" not in text
    assert "rtsp://***@cam" in text and "Traceback" in text


def test_mqtt_dispatch_survives_a_bad_payload(tmp_path):
    seen = []

    async def on_command(slug, command, payload):
        seen.append(payload)

    async def on_connect():
        pass

    bridge = MqttBridge(make_settings(tmp_path), on_command, on_connect)
    asyncio.run(bridge._dispatch("visionstate/door/classify/set", b"\xff\xfe"))
    assert seen == ["��"]


def test_sensor_loop_survives_an_unexpected_error(monkeypatch, caplog):
    """A failing pass (e.g. the database is busy) is logged once and tried again, not the end of the sensor."""
    monkeypatch.setitem(vs_settings.RUNTIME, "loop_retry_s", 0.01)
    rt = Runtime.__new__(Runtime)
    rt._steps_running, rt._stopping = 0, set()
    passes = []

    async def step(sensor_id):
        passes.append(sensor_id)
        if len(passes) < 4:
            raise RuntimeError("database is locked")
        return False  # the sensor was deleted: the loop ends

    async def run():
        rt._wake = {1: asyncio.Event()}
        rt._sensor_step = step
        await asyncio.wait_for(rt._sensor_loop(1), timeout=5)

    with caplog.at_level(logging.ERROR):
        asyncio.run(run())
    assert len(passes) == 4
    assert sum("check loop failed" in r.message for r in caplog.records) == 1


@pytest.fixture
def client(tmp_path, model_dir):
    with TestClient(create_app(make_settings(tmp_path, model_dir))) as c:
        yield c


SENSOR = {
    "name": "Door",
    "source_type": "http",
    "source": "http://cam/snap.jpg",
    "states": [{"key": "open", "name": "Open"}, {"key": "closed", "name": "Closed"}],
    "enabled": False,
}


def bundle(manifest, files: dict[str, bytes] | None = None) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("manifest.json", manifest if isinstance(manifest, str) else json.dumps(manifest))
        for name, data in (files or {}).items():
            z.writestr(name, data)
    return buf.getvalue()


def test_import_skips_broken_samples(client):
    samples = [
        {"file": "good.jpg", "labels": ["open"]},
        {"file": "broken.jpg", "labels": ["closed"]},  # not an image
        {"file": "missing.jpg", "labels": ["open"]},  # not in the archive
        "not a sample",
    ]
    data = bundle(
        {"schema": 1, "sensor": SENSOR, "samples": samples},
        {"samples/good.jpg": jpeg(), "samples/broken.jpg": b"no image"},
    )
    resp = client.post("/api/v1/import", files={"file": ("b.zip", data)})
    assert resp.status_code == 201, resp.text
    assert resp.json()["skipped"] == 3
    sid = resp.json()["id"]
    assert client.get(f"/api/v1/sensors/{sid}").status_code == 200
    rt = client.app.state.runtime
    assert sid in rt._tasks  # started like any new sensor


@pytest.mark.parametrize(
    "manifest",
    [
        "not json",
        "[1, 2]",
        {"schema": 1},  # no sensor
        {"schema": "1", "sensor": SENSOR},
        {"schema": 99, "sensor": SENSOR},
    ],
)
def test_import_rejects_bad_manifests(client, manifest):
    resp = client.post("/api/v1/import", files={"file": ("b.zip", bundle(manifest))})
    assert resp.status_code == 400, resp.text
    assert client.get("/api/v1/sensors").json() == []


def test_import_rejects_a_huge_manifest(client, monkeypatch):
    monkeypatch.setitem(vs_settings.UPLOAD_LIMITS, "max_manifest_mb", 0.001)  # 1 kB
    manifest = {"schema": 1, "sensor": SENSOR, "samples": [{"file": f"{i}.jpg"} for i in range(200)]}
    resp = client.post("/api/v1/import", files={"file": ("b.zip", bundle(manifest))})
    assert resp.status_code == 400
    assert "too large" in resp.json()["detail"]


def test_import_rejects_a_file_that_is_no_zip(client):
    resp = client.post("/api/v1/import", files={"file": ("b.zip", b"not a zip")})
    assert resp.status_code == 400


def test_mqtt_bridge_reconnects_after_an_unexpected_error(tmp_path, monkeypatch, caplog):
    """Before, only MQTT errors were caught: a bug in on_connect ended the bridge until a restart."""
    import aiomqtt

    from visionstate import mqtt

    class FakeClient:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def subscribe(self, topic):
            pass

        async def publish(self, *args, **kwargs):
            pass

        @property
        def messages(self):
            async def forever():
                await asyncio.Event().wait()
                yield

            return forever()

    async def config(settings):
        return mqtt.MqttConfig("broker", 1883, "", "", "options")

    monkeypatch.setattr(aiomqtt, "Client", FakeClient)
    monkeypatch.setattr(mqtt, "resolve_config", config)
    monkeypatch.setitem(vs_settings.RUNTIME, "mqtt_reconnect_s", 0.01)
    connects = []

    async def on_connect():
        connects.append(1)
        if len(connects) == 1:
            raise RuntimeError("bug while publishing discovery")

    async def noop(*args):
        pass

    async def run():
        bridge = MqttBridge(make_settings(tmp_path), noop, on_connect)
        bridge.start()
        for _ in range(500):
            if len(connects) >= 2 and bridge.connected:
                break
            await asyncio.sleep(0.01)
        connected = bridge.connected
        await bridge.stop()
        return connected

    assert asyncio.run(run()) is True
    assert len(connects) == 2
    assert any("MQTT bridge failed" in r.message for r in caplog.records)


def noisy(seed: int) -> bytes:
    """A camera-like picture: noise, so its scan data is long and full of 0xFF bytes."""
    pixels = np.random.default_rng(seed).integers(0, 256, (240, 320, 3), dtype=np.uint8)
    buf = io.BytesIO()
    Image.fromarray(pixels).save(buf, format="JPEG", quality=85)
    return buf.getvalue()


def broken_jpeg() -> bytes:
    """An ESP32-CAM's broken picture, drawn: the camera stopped part way (an end marker after a
    third of the scan data), and the buffer went on with the rest of an older picture, end and all."""
    whole = noisy(1)
    older = noisy(2)
    end = imaging.jpeg_end(whole)
    assert end is not None
    scan = whole.index(b"\xff\xda")
    cut = scan + (end - scan) // 3
    while whole[cut - 1] == 0xFF:  # not inside a stuffed byte
        cut += 1
    return whole[:cut] + b"\xff\xd9" + older[len(older) // 2 :]


def with_exif_thumbnail(data: bytes) -> bytes:
    """A JPEG with an EXIF segment holding a thumbnail (a JPEG of its own, end marker and all),
    before its scan data — as many IP cameras and phones write them."""
    thumbnail = jpeg((32, 24))
    body = b"Exif\x00\x00" + b"\x00" * 16 + thumbnail
    return data[:2] + b"\xff\xe1" + (len(body) + 2).to_bytes(2, "big") + body + data[2:]


def test_a_broken_picture_is_known_and_a_valid_one_is_not():
    good = noisy(1)
    assert not imaging.jpeg_broken(good)
    assert not imaging.jpeg_broken(with_exif_thumbnail(good))  # the thumbnail's end comes before the scan
    assert imaging.jpeg_end(with_exif_thumbnail(good)) == len(with_exif_thumbnail(good))
    assert not imaging.jpeg_broken(good + jpeg((64, 48)))  # several pictures in one file (MPO)
    assert not imaging.jpeg_broken(good + b"\x00" * 300)  # padding after the end
    assert not imaging.jpeg_broken(good + b"\xff" * 30)
    assert not imaging.jpeg_broken(good[: len(good) // 2])  # cut off: the decoder refuses it itself
    assert not imaging.jpeg_broken(b"\x89PNG\r\n\x1a\n" + b"\xff\xd9" * 3)  # not a JPEG
    assert not imaging.jpeg_broken(b"")
    broken = broken_jpeg()
    assert imaging.jpeg_broken(broken)
    assert imaging.jpeg_broken(with_exif_thumbnail(broken))
    # Every JPEG in the tests' assets is whole.
    for path in (Path(__file__).parent / "assets").rglob("*.jp*g"):
        assert not imaging.jpeg_broken(path.read_bytes()), path


def test_a_broken_picture_is_asked_for_again_and_never_read(tmp_path, caplog):
    good, broken = noisy(1), broken_jpeg()
    answers = [broken, good]
    grabber = grabber_with(tmp_path, lambda request: httpx.Response(200, content=answers.pop(0)))
    assert asyncio.run(grabber.grab("http", "http://user:pw@cam/snap.jpg")) == good
    assert "sent a broken picture (it ends early), asked again" in caplog.text and "pw" not in caplog.text
    always = grabber_with(tmp_path, lambda request: httpx.Response(200, content=broken))
    with pytest.raises(SourceError, match="broken picture"):
        asyncio.run(always.grab("http", "http://cam/snap.jpg"))


def test_a_burst_on_a_standby_stream_gets_its_first_frame_at_once(monkeypatch):
    """A grab gave only a frame read from the camera after it asked: at the start of a burst on a
    standby stream it waited until every frame since the last key frame was decoded (and scanned),
    which on a slow host with a long gap between key frames took longer than the grab waits."""
    import time
    from types import SimpleNamespace

    import av

    from visionstate import sources
    from visionstate.sources import RtspStream

    monkeypatch.setitem(vs_settings.RUNTIME, "rtsp_queue_packets", 1000)
    monkeypatch.setitem(vs_settings.RUNTIME, "rtsp_queue_max_packets", 2000)
    monkeypatch.setattr(sources, "_jpeg", lambda frame: b"jpeg")

    def decode(n: int, packet) -> list:  # noqa: ANN001
        time.sleep(0.03)  # three times slower than the camera
        return [SimpleNamespace(opaque=packet.opaque)]

    monkeypatch.setattr(av, "open", lambda url, **kwargs: _Camera(400, 0.01, 200, decode))
    stream = RtspStream("rtsp://door/main", keep_open=30, standby=True)
    try:
        assert stream.grab() == b"jpeg"  # the key frame
        time.sleep(0.6)  # about 60 packets since it, not decoded on standby
        stream.every_frame(10)  # a burst
        started = time.monotonic()
        assert stream.grab() == b"jpeg"
        assert time.monotonic() - started < 0.5
        started = time.monotonic()
        stream.grab()  # and in the burst, a frame read after it asked
        assert stream._given_at >= started
    finally:
        stream.close()


def test_no_stream_is_opened_after_the_grabber_closed(tmp_path, monkeypatch):
    """close() closed the streams it found, while a grab on an RTSP worker could still open one after
    it: that stream kept reading from the camera until it was not asked for any more."""
    from visionstate import sources

    grabber = FrameGrabber(HomeAssistant(make_settings(tmp_path)))
    asyncio.run(grabber.close())
    monkeypatch.setattr(sources, "RtspStream", lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("opened")))
    with pytest.raises(SourceError, match="stopping"):
        grabber._grab_stream("rtsp://door/main", standby=True)
    assert asyncio.run(grabber._grab_ha_stream("camera.door", None, None, standby=True)) is None
