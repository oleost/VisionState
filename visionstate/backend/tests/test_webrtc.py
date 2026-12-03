"""A Home Assistant camera's video over WebRTC (webrtc.WebRtcFeed): key frames told apart, the
frames taken from aiortc undecoded, decoded by the stream as an RTSP stream's packets, and a whole
session against a stand-in for Home Assistant's WebSocket API with a real WebRTC sender."""

from __future__ import annotations

import asyncio
import io
import json
import threading
import time
from fractions import Fraction

import av
import numpy as np
import pytest
from PIL import Image

from visionstate import webrtc
from visionstate.settings import RUNTIME
from visionstate.sources import RtspStream
from visionstate.webrtc import FeedError, WebRtcFeed, is_key

GOP = 10


def h264_frames(count: int = 30, size: int = 64) -> list[tuple[bytes, bool]]:
    """H.264 frames as WebRTC carries them (Annex B), a key frame every GOP, each a level of grey."""
    codec = av.CodecContext.create("libx264", "w")
    codec.width = codec.height = size
    codec.pix_fmt = "yuv420p"
    codec.time_base = Fraction(1, 25)
    codec.options = {"g": str(GOP), "keyint_min": str(GOP), "sc_threshold": "0", "bf": "0", "tune": "zerolatency"}
    out: list[tuple[bytes, bool]] = []
    for n in range(count):
        frame = av.VideoFrame.from_ndarray(np.full((size, size, 3), 20 + n * 5, np.uint8), format="rgb24")
        frame = frame.reformat(format="yuv420p")
        frame.pts = n
        out += [(bytes(p), p.is_keyframe) for p in codec.encode(frame)]
    out += [(bytes(p), p.is_keyframe) for p in codec.encode(None)]
    return out


def quiet_feed(monkeypatch) -> WebRtcFeed:
    """A feed whose session never starts: the test puts the frames in itself."""
    monkeypatch.setattr(WebRtcFeed, "_run", lambda self: None)
    return WebRtcFeed("ws://nowhere", "token", "camera.door")


def test_a_key_frame_is_told_apart_from_the_frames_after_it():
    frames = h264_frames(GOP + 2)
    assert [is_key(data) for data, _ in frames] == [key for _, key in frames]
    assert sum(is_key(data) for data, _ in frames) == 2
    assert not is_key(b"") and not is_key(b"\x00\x00\x01")


def test_aiortc_does_not_fill_the_debug_log():
    """aiortc logs every RTP packet at debug level: hundreds of lines a second in the app's log."""
    import logging

    assert not logging.getLogger("aiortc.rtcrtpreceiver").isEnabledFor(logging.INFO)
    assert not logging.getLogger("aioice.ice").isEnabledFor(logging.INFO)
    assert logging.getLogger("aioice.ice").isEnabledFor(logging.WARNING)


def test_the_sockets_get_room_for_a_whole_key_frame():
    """aioice sets 256 kB on every UDP socket it opens (Linux makes it 512 kB): a key frame at
    2560 x 1920 is about 400 kB at once, and inside an app's container 6-8 % of the packets were
    dropped, so no key frame came whole. Its size is raised where aioice reads it when it opens one."""
    import inspect

    import aioice.ice
    import aioice.turn

    webrtc._large_receive_buffers()
    assert aioice.turn.UDP_SOCKET_BUFFER_SIZE >= RUNTIME["webrtc_receive_buffer"] >= 4 * 1024 * 1024
    # aioice still reads it at that moment (another version may not: then this must change).
    assert "turn.UDP_SOCKET_BUFFER_SIZE" in inspect.getsource(aioice.ice.Connection.get_component_candidates)


def test_a_tap_takes_aiortcs_frames_and_passes_its_end_on():
    taken: list = []
    tap = webrtc._Tap(lambda codec, frame: taken.append((codec, frame)))
    tap.put(("h264", "frame 1"))
    assert taken == [("h264", "frame 1")] and tap.empty()  # never queued for aiortc's decoder
    tap.put(None)
    assert tap.get_nowait() is None  # aiortc's decoder thread ends


def test_a_feed_gives_packets_from_the_first_key_frame(monkeypatch):
    feed = quiet_feed(monkeypatch)
    frames = h264_frames(GOP + 5)
    feed._put((frames[1][0], 2))  # before any key frame: cannot be decoded, left out
    for n, (data, _) in enumerate(frames):
        feed._put((data, 3000 * n))
    feed._put(webrtc._END)
    feed.close()
    packets = list(feed.packets())
    assert len(packets) == len(frames) and packets[0].is_keyframe and packets[0].pts == 0
    assert [p.is_keyframe for p in packets] == [key for _, key in frames]
    assert float(packets[3].pts * packets[3].time_base) == pytest.approx(0.1)


def test_a_feed_without_a_key_frame_in_time_or_one_that_stops_fails(monkeypatch):
    monkeypatch.setitem(RUNTIME, "webrtc_first_frame_s", 0.2)
    monkeypatch.setitem(RUNTIME, "webrtc_stall_s", 0.2)
    feed = quiet_feed(monkeypatch)
    with pytest.raises(FeedError, match="no key frame"):
        list(feed.packets())
    feed = quiet_feed(monkeypatch)
    feed._put((h264_frames(1)[0][0], 0))
    with pytest.raises(FeedError, match="stopped sending"):
        list(feed.packets())
    feed = quiet_feed(monkeypatch)
    feed._put(FeedError("the camera cannot stream over WebRTC"))
    with pytest.raises(FeedError, match="cannot stream"):
        list(feed.packets())


def test_a_feed_asks_for_a_key_frame_until_one_came(monkeypatch):
    """A key frame is hundreds of packets, and one lost drops it whole: while none came, the camera
    is asked for one every second (aiortc sends it a picture loss indication)."""
    monkeypatch.setitem(RUNTIME, "webrtc_first_frame_s", 2.5)
    feed = quiet_feed(monkeypatch)
    asked: list[float] = []
    monkeypatch.setattr(feed, "ask_key_frame", lambda: asked.append(time.monotonic()))
    with pytest.raises(FeedError, match="no key frame"):
        list(feed.packets())
    assert 2 <= len(asked) <= 4
    assert all(b - a >= 0.9 for a, b in zip(asked, asked[1:], strict=False))
    # Once a key frame came, no more asking (only a frame that cannot be decoded asks again).
    feed = quiet_feed(monkeypatch)
    asked.clear()
    monkeypatch.setattr(feed, "ask_key_frame", lambda: asked.append(time.monotonic()))
    key = next(data for data, is_key_frame in h264_frames(3) if is_key_frame)
    feed._put((key, 0))
    feed._put(webrtc._END)
    feed.close()
    assert len(list(feed.packets())) == 1 and len(asked) == 1


def test_a_feed_too_far_behind_drops_its_oldest_frame_and_asks_for_a_key_frame(monkeypatch):
    monkeypatch.setitem(RUNTIME, "webrtc_queue_frames", 3)
    feed = quiet_feed(monkeypatch)
    feed._error_flag = threading.Event()
    for n in range(4):
        feed._put((b"frame", n))
    assert feed._error_flag.is_set()
    assert [feed._frames.get_nowait()[1] for _ in range(3)] == [1, 2, 3]


class FakeFeed:
    """Frames of a WebRTC feed, as webrtc.WebRtcFeed.packets gives them."""

    def __init__(self, frames: list[tuple[bytes, bool]]):
        self.frames, self.closed, self.asked = frames, False, 0

    def packets(self):
        for n, (data, key) in enumerate(self.frames):
            packet = av.Packet(data)
            packet.pts = packet.dts = 3600 * n
            packet.time_base = webrtc.TIME_BASE
            packet.is_keyframe = key
            yield packet
        while not self.closed:
            time.sleep(0.01)

    def ask_key_frame(self) -> None:
        self.asked += 1

    def close(self) -> None:
        self.closed = True


def test_a_stream_over_webrtc_decodes_only_key_frames_on_standby(monkeypatch):
    """The stream decodes a WebRTC feed's frames as an RTSP stream's packets: on standby only key
    frames, and from the last key frame on once every frame is asked for."""
    frames = h264_frames(40)
    decoded: list[int] = []
    original = RtspStream._add
    calls = [0]

    def add(self, frame):
        decoded.append(round(float(np.asarray(frame.to_ndarray(format="gray")).mean())))
        return original(self, frame)

    def every_frame(self) -> bool:  # the 16th frame asks for every frame (a burst starts)
        calls[0] += 1
        return calls[0] >= 16

    monkeypatch.setattr(RtspStream, "_add", add)
    monkeypatch.setattr(RtspStream, "_every", every_frame)
    feed = FakeFeed(frames)
    stream = RtspStream("camera.door", keep_open=30, feed=lambda: feed, standby=True)
    try:
        for _ in range(300):
            if len(decoded) >= 2 + 40 - GOP - 1:
                break
            time.sleep(0.01)
        # Frames 0 and GOP alone, then GOP+1… (the 16th frame asked for every frame).
        assert len(decoded) == 2 + (40 - GOP - 1)
        levels = [20 + n * 5 for n in (0, *range(GOP, 40))]
        assert all(abs(a - b) <= 3 for a, b in zip(decoded, levels, strict=True))
    finally:
        stream.close()
        feed.close()
    # A frame that cannot be decoded (a packet lost on the way) is skipped, and a key frame asked for.
    broken = FakeFeed([frames[0], (b"\x00\x00\x01\x41" + b"\xff" * 40, False), frames[1]])
    stream = RtspStream("camera.door", keep_open=30, feed=lambda: broken)
    try:
        for _ in range(300):
            if broken.asked:
                break
            time.sleep(0.01)
        assert broken.asked
        assert stream.alive
    finally:
        stream.close()
        broken.close()


# --- a whole session -----------------------------------------------------------------------------------


def test_a_home_assistant_camera_is_seen_over_webrtc(monkeypatch):
    """A whole session: the feed asks a stand-in for Home Assistant's WebSocket API what the camera
    can stream, offers WebRTC, takes the answer and its ICE candidates, and the frames of a real
    WebRTC sender (aiortc, H.264) come through aiortc undecoded to the stream, which decodes them.
    A camera that cannot stream over WebRTC is refused at once. Nothing but the two ends is asked
    (no ICE server: webrtc.WebRtcFeed)."""
    pytest.importorskip("aiortc")
    from aiortc import RTCConfiguration, RTCPeerConnection, RTCSessionDescription, VideoStreamTrack
    from websockets.asyncio.server import serve

    class Grey(VideoStreamTrack):
        async def recv(self):
            pts, time_base = await self.next_timestamp()
            frame = av.VideoFrame.from_ndarray(np.full((96, 128, 3), 140, np.uint8), format="rgb24")
            frame.pts, frame.time_base = pts, time_base
            return frame

    offers: list[str] = []
    senders: list = []

    async def home_assistant(ws):
        await ws.send(json.dumps({"type": "auth_required"}))
        auth = json.loads(await ws.recv())
        await ws.send(json.dumps({"type": "auth_ok" if auth.get("access_token") == "token" else "auth_invalid"}))
        async for raw in ws:
            message = json.loads(raw)
            if message["type"] == "camera/capabilities":
                types = ["hls", "web_rtc"] if message["entity_id"] == "camera.door" else ["hls"]
                await ws.send(
                    json.dumps(
                        {
                            "id": message["id"],
                            "type": "result",
                            "success": True,
                            "result": {"frontend_stream_types": types},
                        }
                    )
                )
            elif message["type"] == "camera/webrtc/offer":
                offers.append(message["offer"])
                await ws.send(json.dumps({"id": message["id"], "type": "result", "success": True, "result": None}))
                event = {"id": message["id"], "type": "event"}
                await ws.send(json.dumps({**event, "event": {"type": "session", "session_id": "s1"}}))
                sender = RTCPeerConnection(RTCConfiguration(iceServers=[]))
                senders.append(sender)
                sender.addTrack(Grey())
                await sender.setRemoteDescription(RTCSessionDescription(message["offer"], "offer"))
                await sender.setLocalDescription(await sender.createAnswer())
                await ws.send(json.dumps({**event, "event": {"type": "answer", "answer": sender.localDescription.sdp}}))

    ready = threading.Event()
    stop: list = []

    def server() -> None:
        async def main() -> None:
            done = asyncio.Event()
            stop.append((asyncio.get_running_loop(), done))
            async with serve(home_assistant, "127.0.0.1", 0) as running:
                stop.append(running.sockets[0].getsockname()[1])
                ready.set()
                await done.wait()
            for sender in senders:
                await sender.close()

        asyncio.run(main())

    thread = threading.Thread(target=server, daemon=True)
    thread.start()
    assert ready.wait(10)
    url = f"ws://127.0.0.1:{stop[1]}"
    stream = RtspStream("camera.door", keep_open=30, feed=lambda: WebRtcFeed(url, "token", "camera.door"))
    try:
        jpeg = stream.grab()
        picture = Image.open(io.BytesIO(jpeg))
        assert picture.size == (128, 96) and abs(np.asarray(picture.convert("L")).mean() - 140) < 12
        assert "H264" in offers[0] and "VP8" not in offers[0]  # H.264 only
        # A camera Home Assistant cannot stream over WebRTC: the feed fails at once.
        refused = WebRtcFeed(url, "token", "camera.gate")
        with pytest.raises(FeedError, match="cannot stream over WebRTC"):
            list(refused.packets())
        refused.close()
    finally:
        stream.close()
        loop, done = stop[0]
        loop.call_soon_threadsafe(done.set)
        thread.join(10)
