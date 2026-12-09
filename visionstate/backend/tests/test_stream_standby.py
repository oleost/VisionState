"""A sensor with faces or plates keeps its stream open between the checks (sources.RtspStream on
standby, FrameGrabber; a Home Assistant camera over WebRTC), and reads plates on it between the
checks (engine: stream_focus, stream_scan, PlatesMixin._plates_between, logic.steer_plate_burst)."""

from __future__ import annotations

import asyncio
import io
import threading
import time
from fractions import Fraction
from types import SimpleNamespace

import av
import numpy as np
import pytest
from PIL import Image

from visionstate import faces, plates, sources
from visionstate.engine.checks import ChecksMixin
from visionstate.engine.logic import burst_pace, follow_plate_burst, in_burst, steer_plate_burst
from visionstate.engine.plates import PlatesMixin
from visionstate.engine.state import LiveState
from visionstate.settings import FACES, PLATES, RUNTIME
from visionstate.sources import FrameGrabber, Look, RtspStream

GOP = 10


def video(path, frames: int = 40) -> None:
    """A small H.264 video, a key frame every GOP frames, 25 frames a second, frame n at pts n."""
    with av.open(str(path), "w") as out:
        stream = out.add_stream(
            "libx264", rate=25, options={"g": str(GOP), "keyint_min": str(GOP), "sc_threshold": "0", "bf": "0"}
        )
        stream.width, stream.height, stream.pix_fmt = 64, 64, "yuv420p"
        stream.codec_context.time_base = Fraction(1, 25)
        for n in range(frames):
            frame = av.VideoFrame.from_ndarray(np.full((64, 64, 3), (n * 6) % 256, np.uint8), format="rgb24")
            frame.pts = n
            for packet in stream.encode(frame):
                out.mux(packet)
        for packet in stream.encode():
            out.mux(packet)


# --- standby: key frames only, every frame when asked ----------------------------------------------


def test_a_stream_on_standby_decodes_only_key_frames_until_every_frame_is_asked_for(tmp_path, monkeypatch):
    """On standby only the key frames are decoded; asked for every frame, the frames since the last
    key frame are decoded at once and every one after them (the moment that started a burst)."""
    path = tmp_path / "door.mkv"
    video(path)
    decoded: list[int] = []
    asked = threading.Event()
    every = [False]
    original = RtspStream._add

    def add(self, frame):
        decoded.append(round(float(frame.pts * frame.time_base) * 25))  # its number
        return original(self, frame)

    calls = [0]

    def every_frame(self) -> bool:  # the 16th packet asks for every frame (a burst starts)
        calls[0] += 1
        if calls[0] == 16:
            every[0] = True
            asked.set()
        return every[0]

    monkeypatch.setattr(RtspStream, "_add", add)
    monkeypatch.setattr(RtspStream, "_every", every_frame)
    stream = RtspStream(str(path), keep_open=30, standby=True)
    try:
        for _ in range(200):
            if not stream.alive:
                break
            time.sleep(0.01)
        assert asked.is_set()
        assert decoded == [0, GOP, *range(GOP + 1, 40)]
    finally:
        stream.close()


def test_a_stream_on_standby_gives_its_newest_key_frame_at_once(monkeypatch):
    """A check on standby (key frames only, one every second or two) takes the newest key frame it
    was not given yet, without waiting for the next; when it was given, it waits."""
    stop = threading.Event()
    monkeypatch.setattr(RtspStream, "_run", lambda self: stop.wait())
    stream = RtspStream("rtsp://camera/stream", keep_open=30, standby=True)

    def level(jpeg: bytes) -> float:
        return float(np.asarray(Image.open(io.BytesIO(jpeg)).convert("L")).mean())

    def plain(value: int) -> av.VideoFrame:
        return av.VideoFrame.from_ndarray(np.full((16, 16, 3), value, np.uint8), format="rgb24")

    try:
        stream._add(plain(200))
        assert abs(level(stream.grab()) - 200) < 4  # at once
        later = threading.Timer(0.05, lambda: stream._add(plain(40)))
        later.start()
        assert abs(level(stream.grab()) - 40) < 4  # given already: the next one
        stream.every_frame(30)
        later = threading.Timer(0.05, lambda: stream._add(plain(120)))
        later.start()
        assert abs(level(stream.grab()) - 120) < 4  # every frame: one decoded after the grab
    finally:
        stop.set()
        stream.close()


def test_a_sensor_with_faces_or_plates_reads_a_home_assistant_camera_over_webrtc(monkeypatch):
    """On standby a Home Assistant camera is read over WebRTC at every check once it is open
    (snapshots while it opens); a burst makes it decode every frame."""
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), (10, 10, 10)).save(buf, format="JPEG")
    snap = buf.getvalue()
    made: list[RtspStream] = []

    class FakeHA:
        enabled = True

        async def snapshot(self, entity_id):
            return snap

        def webrtc_feed(self, entity_id):
            raise AssertionError("not opened in this test")

    def run(self):
        made.append(self)
        bright = av.VideoFrame.from_ndarray(np.full((64, 64, 3), 220, np.uint8), format="rgb24")
        while self._add(bright):
            time.sleep(0.01)

    monkeypatch.setattr(RtspStream, "_run", run)

    async def scenario() -> None:
        grabber = FrameGrabber(FakeHA())  # type: ignore[arg-type]
        try:
            assert await grabber.grab("ha_camera", "camera.door", standby=True) == snap  # opening
            for _ in range(200):
                if grabber._streams["camera.door"].ready:
                    break
                await asyncio.sleep(0.01)
            assert await grabber.grab("ha_camera", "camera.door", standby=True) != snap
            stream = made[0]
            assert stream.standby and stream._feed is not None and stream.keep_open == RUNTIME["stream_standby_s"]
            assert not stream._every()
            await grabber.grab("ha_camera", "camera.door", standby=True, burst=True)
            assert stream._every()
            # A grab without standby (the live view) does not take the stream off standby.
            await grabber.grab("ha_camera", "camera.door", focus=[[0.0, 0.0, 1.0, 1.0]])
            assert stream.standby and stream.keep_open == RUNTIME["stream_standby_s"]
        finally:
            await grabber.close()

    asyncio.run(scenario())


# --- where a stream looks, and for what ------------------------------------------------------------


def runtime(live: LiveState, face_model=None, plate_model=None) -> SimpleNamespace:
    return SimpleNamespace(
        live_state=lambda sid: live,
        wanted_faces=lambda: face_model,
        wanted_plates=lambda: plate_model,
        face_limits=lambda cfg: {"min_face_px": 30.0},
        _sem=asyncio.Semaphore(RUNTIME["max_concurrent_inferences"]),
    )


def config(
    faces_on: bool = True, plates_on: bool = True, source_type: str = "ha_camera", burst: bool = True
) -> SimpleNamespace:
    return SimpleNamespace(
        id=1,
        source_type=source_type,
        faces_on=faces_on,
        plates_on=plates_on,
        face_burst_on=faces_on and burst,
        plate_burst_on=plates_on and burst,
    )


def test_a_stream_looks_at_heads_and_at_vehicles_not_yet_known_by_their_plate():
    now = time.time()
    live = LiveState()
    live.detections = [
        {"key": "person", "box": [0.1, 0.1, 0.3, 0.9]},
        {"key": "car", "box": [0.5, 0.5, 0.9, 0.9]},
        {"key": "car", "box": [0.0, 0.6, 0.2, 0.8], "plate": {"state": "match", "sure": True}},  # known
        {"key": "truck", "box": [0.6, 0.1, 0.7, 0.2], "filtered": True},
    ]
    rt = runtime(live)
    assert ChecksMixin.stream_focus(rt, config()) == ([], [])  # no burst: nothing looked at closely
    live.plate_burst_until = now + 5
    boxes, kinds = ChecksMixin.stream_focus(rt, config())
    assert kinds == ["plate"] and boxes == [[0.5, 0.5, 0.9, 0.9]]
    live.face_burst.until = now + 5
    boxes, kinds = ChecksMixin.stream_focus(rt, config())
    assert kinds == ["face", "plate"]
    assert ChecksMixin.stream_focus(rt, config(source_type="http")) == ([], [])
    assert ChecksMixin.keeps_stream(config(faces_on=False)) and not ChecksMixin.keeps_stream(config(False, False))
    assert not ChecksMixin.keeps_stream(config(source_type="http"))


def test_a_sensor_that_checks_no_more_often_looks_only_in_its_regular_checks():
    """Faces' and plates' "Check more often" off (FACE_DEFAULTS / PLATE_DEFAULTS "burst"): no
    check every second, nothing looked at on the stream between the checks, no stream kept open.
    A face burst still follows the visit (what to ask about when it ends), without the pace; a
    trigger's burst keeps its own pace."""
    now = time.time()
    live = LiveState()
    live.detections = [{"key": "person", "box": [0.1, 0.1, 0.3, 0.9]}, {"key": "car", "box": [0.5, 0.5, 0.9, 0.9]}]
    live.face_burst.until = live.plate_burst_until = now + 5
    rt = runtime(live)
    off = config(burst=False)
    assert ChecksMixin.stream_focus(rt, off) == ([], [])
    assert not ChecksMixin.keeps_stream(off)
    assert burst_pace(2.0, live, now, False, False) is None and not in_burst(live, now, False, False)
    assert burst_pace(2.0, live, now) == min(FACES["burst_interval_s"], PLATES["burst_interval_s"])
    live.burst_until = now + 5  # a trigger's burst
    assert burst_pace(2.0, live, now, False, False) == 2.0
    # Only plates checked more often: a face burst neither paces nor focuses the stream on heads.
    plates_only = SimpleNamespace(**{**vars(config()), "face_burst_on": False})
    assert ChecksMixin.stream_focus(rt, plates_only)[1] == ["plate"] and ChecksMixin.keeps_stream(plates_only)
    from visionstate.settings import face_burst_on, merge_objects, plate_burst_on

    on = merge_objects({"classes": ["person", "car"], "faces": {"enabled": True}, "plates": {"enabled": True}})
    assert face_burst_on(on) and plate_burst_on(on)  # on by default
    stored = {"classes": ["person", "car"], "faces": {"enabled": True, "burst": False}, "plates": {"enabled": True}}
    assert not face_burst_on(merge_objects(stored)) and plate_burst_on(merge_objects(stored))
    stored["plates"] = {"enabled": True, "burst": False}
    assert not plate_burst_on(merge_objects(stored))


def test_a_stream_scan_runs_the_face_detector_on_heads_and_the_plate_finder_on_vehicles():
    class FaceDetector:
        def detect(self, crops):
            points = ((10.0, 20.0), (30.0, 20.0), (20.0, 30.0), (12.0, 40.0), (28.0, 40.0))
            return [faces.Face((2.0, 2.0, 42.0, 52.0), points, 0.9) for _ in crops]

    class Finder:
        def find(self, image):
            return [plates.Found((5.0, 5.0, 25.0, 12.0), 0.6), plates.Found((10.0, 30.0, 70.0, 45.0), 0.8)]

    rt = runtime(LiveState(), SimpleNamespace(detector=FaceDetector()), SimpleNamespace(finder=Finder()))
    scan = ChecksMixin.stream_scan(rt, config(), ["face", "plate", "plate"])  # type: ignore[arg-type]
    assert scan is not None
    crop = Image.new("RGB", (80, 80))
    # The second vehicle region was too small to cut: the crops are of regions 0 and 2.
    result = scan([crop, crop], [(100, 200), (300, 400)], (1000, 1000), [0, 2], [1, 1])
    face_rank, face = result[0]
    assert isinstance(face, faces.Face) and face.box[0] == 102.0 and face_rank[0] in (0, 1)
    plate_rank, plate = result[1]
    assert isinstance(plate, plates.Found) and plate.box == (310.0, 430.0, 370.0, 445.0)
    assert plate_rank == plates.look_rank(plates.Found((10.0, 30.0, 70.0, 45.0), 0.8))
    assert ChecksMixin.stream_scan(runtime(LiveState()), config(), ["face", "plate"]) is None
    # Every model slot taken by the checks: this frame is not looked at (no third model's memory).
    for _ in range(RUNTIME["max_concurrent_inferences"]):
        asyncio.run(rt._sem.acquire())
    assert scan([crop, crop], [(100, 200), (300, 400)], (1000, 1000), [0, 2], [1, 1]) == [None, None]


def test_a_look_keeps_only_what_was_found_and_a_little_around_it(monkeypatch):
    """A vehicle's region is megabytes; a look keeps the plate and RUNTIME["look_margin"] around it."""
    monkeypatch.setitem(sources.FACES, "scan_interval_s", 0.0)
    stop = threading.Event()
    monkeypatch.setattr(RtspStream, "_run", lambda self: stop.wait())
    stream = RtspStream("rtsp://camera/stream", keep_open=30)
    frame = av.VideoFrame.from_ndarray(np.full((400, 600, 3), 90, np.uint8), format="rgb24").reformat(format="yuv420p")

    def scan(crops, offsets, size, regions, steps):
        ox, oy = offsets[0]
        return [((1, 1.0), plates.Found((ox + 100.0, oy + 50.0, ox + 160.0, oy + 70.0), 0.9))]

    try:
        looks = stream._look(frame, [[0.1, 0.1, 0.9, 0.9]], scan)
        (look,) = looks
        margin = RUNTIME["look_margin"]
        assert look.crop.width < 60 * (1 + 2 * margin) + 2 and look.crop.height < 20 * (1 + 2 * margin) + 2
        x1, y1, _, _ = look.found.box
        assert look.offset[0] <= x1 and look.offset[1] <= y1  # the plate is in the crop, at found - offset
        assert x1 - look.offset[0] == pytest.approx(60 * margin, abs=2)
    finally:
        stop.set()
        stream.close()


# --- plates read between the checks -----------------------------------------------------------------

CARS = [{"key": "our_car", "name": "Our car", "plate": "VS 12345"}]


def look(box: tuple[float, float, float, float], picked: bool = False) -> Look:
    crop_at = (int(box[0]) - 20, int(box[1]) - 20)
    return Look(
        rank=(1, 50.0),
        at=0.0,
        crop=Image.new("RGB", (200, 100)),
        offset=crop_at,
        size=(1000, 1000),
        found=plates.Found(box, 0.9),
        region=0,
        picked=picked,
    )


def test_plates_seen_between_the_checks_are_read_and_go_to_the_nearest_vehicle(monkeypatch):
    texts = iter(["VS12345", "VS1234S", "XX"])

    def read_look(model, image, found):
        assert found.box[0] == 20 and found.box[1] == 20  # in the crop's pixels
        return plates.PlateRead(found.box, next(texts), 0.9, found.score, between=True)

    monkeypatch.setattr(plates, "read_look", read_look)
    rt = SimpleNamespace(_sem=asyncio.Semaphore(1))
    looks = [
        look((520.0, 620.0, 580.0, 640.0)),  # in the first vehicle
        look((100.0, 100.0, 160.0, 120.0), picked=True),  # this check's own frame: read by the check
        look((880.0, 620.0, 940.0, 640.0)),  # just beside the first vehicle (it moved)
        look((10.0, 900.0, 70.0, 920.0)),  # near no vehicle
    ]
    boxes = {3: (400, 500, 800, 700)}
    seen = asyncio.run(PlatesMixin._plates_between(rt, None, looks, boxes, (1000, 1000)))  # type: ignore[arg-type]
    assert [r.text for r in seen[3]] == ["VS12345", "VS1234S"]
    assert seen[3][0].box == (120.0, 120.0, 180.0, 140.0) and seen[3][0].between  # in the vehicle box


def name_car(texts: list[tuple], before: dict | None = None) -> dict:
    """``texts``: (text, between) or (text, between, score)."""
    det = {"key": "car", "box": [0, 0, 1, 1]}
    reads = [plates.PlateRead((10, 10, 60, 25), t[0], t[2] if len(t) > 2 else 0.9, 0.9, between=t[1]) for t in texts]
    object.__new__(PlatesMixin)._name_car(det, reads, before or {}, CARS, (0, 0, 100, 100), (100, 100))
    return det


def test_reads_between_the_checks_count_like_checks_of_their_own():
    # A close read alone waits for one more; a close read between the checks that agrees confirms it.
    assert name_car([("VS1234S", False)])["plate"]["state"] == "pending"
    named = name_car([("VS1234S", False), ("VS12345X", True)])
    assert named["plate"]["state"] == "match" and named["label"] == "our_car"
    # An unknown plate read again between the checks is unknown in the same check.
    assert name_car([("ZX98765", False)])["plate"]["state"] == "reading"
    assert name_car([("ZX98765", False), ("ZX98765", True)])["plate"]["state"] == "unknown"
    # The best read was one between the checks: said so.
    assert name_car([("VS12345", True)])["plate"].get("between") is True
    # The chosen read is one between the checks (scored higher): the check's own frame is another
    # frame and agrees too (a car arriving, each read one character off).
    named = name_car([("VS1234X", False, 0.98), ("VX12345", True, 0.99), ("XX98", True, 0.8)])
    assert named["plate"]["between"] and named["plate"]["state"] == "match" and named["label"] == "our_car"
    # Two reads of the check's own frame (the plate and a sticker) are one frame: no agreement.
    assert name_car([("VS1234S", False), ("VS1Z345", False)])["plate"]["state"] == "pending"


# --- a burst while a car comes -----------------------------------------------------------------------


FRAME = (2560, 1920)  # a doorbell's main stream


def test_a_vehicle_not_known_by_its_plate_that_moves_makes_the_sensor_check_often():
    now = 1000.0
    seen: list = []
    coming = {"key": "car", "box": [0.1, 0.4, 0.3, 0.6]}
    turned = {"key": "car", "box": [0.3, 0.45, 0.6, 0.75]}
    until = steer_plate_burst(0.0, [coming], seen, now, FRAME)
    assert until == now + PLATES["burst_hold_s"]
    until = steer_plate_burst(until, [turned], seen, now + 1, FRAME)
    assert until == now + 1 + PLATES["burst_hold_s"]
    # Parked (where it was): the burst is not held longer, and ends in time.
    assert steer_plate_burst(until, [turned], seen, now + 2, FRAME) == until
    # A car half hidden behind it, found only now and then (main HA, 2026-11-25: two parked cars
    # held a burst for an hour): back where it was a minute ago, it did not come.
    behind = {"key": "car", "box": [0.42, 0.51, 0.57, 0.6]}
    until = steer_plate_burst(until, [turned, behind], seen, now + 3, FRAME)
    assert until == now + 3 + PLATES["burst_hold_s"]  # the first time it is new
    for k in range(4, 40):
        found = [turned, behind] if k % 3 else [turned]
        assert steer_plate_burst(until, found, seen, now + k, FRAME) == until
    # Gone long enough, the same place is new again.
    assert steer_plate_burst(0.0, [behind], seen, now + 40 + PLATES["burst_seen_s"] + 1, FRAME) > 0
    # Named surely by its plate: no reason to look at it.
    known = {**turned, "plate": {"state": "match", "sure": True}}
    assert steer_plate_burst(until, [known], [], now + 3, FRAME) == 0.0
    live = LiveState()
    live.plate_burst_until = now + 5
    assert burst_pace(2.0, live, now) == PLATES["burst_interval_s"] and in_burst(live, now)
    assert burst_pace(2.0, live, now + 6) is None and not in_burst(live, now + 6)
    assert FACES["burst_interval_s"] > 0


def test_vehicles_moving_about_all_the_time_do_not_keep_the_sensor_checking_every_second():
    live = LiveState()
    now = 1000.0
    wide = (20000, 15000)  # a 0.01-wide box is then 200 px: near enough to read
    k = 0
    assert follow_plate_burst(live, [{"key": "car", "box": [0.0, 0.4, 0.1, 0.5]}], now, wide)  # started
    while live.plate_burst_until > now + k:  # a new car somewhere every second
        k += 1
        x = k * 0.0102  # a place no vehicle was before
        assert not follow_plate_burst(live, [{"key": "car", "box": [x, 0.4, x + 0.01, 0.41]}], now + k, wide)
    assert PLATES["burst_max_s"] <= k <= PLATES["burst_max_s"] + 2
    # Resting: a car that comes now starts none until burst_seen_s has passed.
    assert not follow_plate_burst(live, [{"key": "car", "box": [0.5, 0.0, 0.6, 0.1]}], now + k + 1, wide)
    assert live.plate_burst_until == 0.0
    later = now + k + PLATES["burst_seen_s"] + 1
    assert follow_plate_burst(live, [{"key": "car", "box": [0.7, 0.0, 0.8, 0.1]}], later, wide)


def test_a_vehicle_too_far_for_its_plate_starts_no_burst_and_is_not_scanned():
    """Cars passing on a road far away (a doorbell's 2560-px main stream, 2026-11-27: 35-140 px
    wide, found now and then all day) start no burst, which would also have left the sensor
    resting when a car came home, and the stream's scan does not look at them."""
    now = time.time()
    w = PLATES["min_vehicle_px"] / FRAME[0]
    assert plates.readable([0.2, 0.0, 0.2 + w, 0.1], FRAME)
    assert not plates.readable([0.2, 0.0, 0.2 + w * 0.99, 0.1], FRAME)
    far = {"key": "car", "box": [0.40, 0.45, 0.43, 0.47]}  # 77 px
    near = {"key": "car", "box": [0.40, 0.55, 0.50, 0.70]}  # 256 px
    seen: list = []
    assert steer_plate_burst(0.0, [far], seen, now, FRAME) == 0.0
    assert steer_plate_burst(0.0, [far, near], seen, now + 1, FRAME) == now + 1 + PLATES["burst_hold_s"]
    # The same for every vehicle class, in pixels whatever the camera: a motorcycle from behind
    # near enough to read starts a burst, a far one does not; on a 640-px sub-stream a car must
    # fill a quarter of the picture.
    bike_far = {"key": "motorcycle", "box": [0.70, 0.40, 0.72, 0.50]}  # 51 px
    bike_near = {"key": "motorcycle", "box": [0.70, 0.40, 0.78, 0.70]}  # 205 px
    assert steer_plate_burst(0.0, [bike_far], [], now, FRAME) == 0.0
    assert steer_plate_burst(0.0, [bike_near], [], now, FRAME) == now + PLATES["burst_hold_s"]
    assert not plates.readable(near["box"], (640, 480))
    assert plates.readable([0.3, 0.3, 0.3 + w * FRAME[0] / 640, 0.6], (640, 480))
    live = LiveState()
    live.detections, live.plate_frame, live.plate_burst_until = [far, near], FRAME, now + 5
    assert ChecksMixin.stream_focus(runtime(live), config()) == ([near["box"]], ["plate"])
