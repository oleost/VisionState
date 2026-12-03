"""A Home Assistant camera's video over WebRTC: what Home Assistant's own camera card plays.

Home Assistant gives no camera's stream address (it holds the camera's password), and its HLS
stream comes in chunks of seconds, 6 to 18 seconds late (measured on a doorbell). Over WebRTC
(``camera/webrtc/offer`` on its WebSocket API, answered by the go2rtc Home Assistant runs) the
frames come as they are filmed: on a doorbell the first frame came 1-2 s after the offer, with no
packet lost. Why and what was measured: docs/SCOPE.md §6.

The connection is aiortc's, with no ICE servers: Home Assistant and the app are on one network,
and aiortc would otherwise ask a public STUN server (nothing phones home). Its video is H.264 only
(``setCodecPreferences``). aiortc's receiver would decode every frame on a thread of its own,
which a stream kept open all day cannot afford (a fifth of a CPU core at 2560 × 1920); its
encoded frames are taken from it instead (``_Tap``), and the stream (sources.RtspStream) decodes
what it needs as it does an RTSP stream's packets: only key frames until a burst asks for every frame.
"""

from __future__ import annotations

import asyncio
import json
import logging
import queue
import threading
import time
from collections.abc import Iterator
from fractions import Fraction

from .redact import redact
from .settings import RUNTIME

log = logging.getLogger(__name__)
# aiortc and aioice log every RTP packet at debug level (hundreds a second) and each network
# interface they cannot use at info: the app's debug log is for its own checks.
for _name in ("aiortc", "aioice"):
    logging.getLogger(_name).setLevel(logging.WARNING)

TIME_BASE = Fraction(1, 90000)  # RTP's clock for video
_END = object()  # the session ended
# aiortc's RTCRtpReceiver: the queue its decoder thread reads, and the flag that makes it ask for a
# key frame (private names of aiortc 1.17, pinned in requirements.txt; tests/test_webrtc.py).
_DECODER_QUEUE = "_RTCRtpReceiver__decoder_queue"
_DECODER_ERROR = "_RTCRtpReceiver__decoder_error"


class FeedError(Exception):
    """The WebRTC session could not start or stopped (its message says why). ``lasting``: it will
    not work if asked again soon (the camera cannot stream over WebRTC)."""

    def __init__(self, message: str, lasting: bool = False) -> None:
        super().__init__(message)
        self.lasting = lasting


def is_key(data: bytes) -> bool:
    """Whether an H.264 frame (Annex B: NAL units after 00 00 01 start codes) can be decoded alone:
    it holds an IDR slice (NAL type 5)."""
    at = data.find(b"\x00\x00\x01")
    while at >= 0 and at + 3 < len(data):
        if data[at + 3] & 0x1F == 5:
            return True
        at = data.find(b"\x00\x00\x01", at + 3)
    return False


class _Tap(queue.Queue):
    """Put in place of an aiortc receiver's decoder queue: each encoded frame goes to ``sink``
    instead of aiortc's decoder, whose thread then only waits for the end (None, passed on)."""

    def __init__(self, sink) -> None:  # noqa: ANN001 - a callable (codec, JitterFrame)
        super().__init__()
        self._sink = sink

    def put(self, item, block: bool = True, timeout: float | None = None) -> None:  # noqa: ANN001
        if item is None:
            super().put(item, block, timeout)
        else:
            self._sink(*item)


class WebRtcFeed:
    """A Home Assistant camera's H.264 frames over WebRTC, undecoded (``packets``).

    A thread of its own runs the session (an event loop with the WebSocket to Home Assistant and
    aiortc's connection) until ``close`` or until it fails; ``packets`` (on the stream's thread)
    gives the frames as av.Packet in RTP time from the first key frame on, and raises FeedError
    when none came within RUNTIME["webrtc_first_frame_s"] or the session ended."""

    def __init__(self, ws_url: str, token: str, entity_id: str) -> None:
        self.entity_id = entity_id
        self._ws_url, self._token = ws_url, token
        self._frames: queue.Queue = queue.Queue(maxsize=RUNTIME["webrtc_queue_frames"])
        self._loop: asyncio.AbstractEventLoop | None = None
        self._stop: asyncio.Event | None = None
        self._closed = False
        self._error_flag: threading.Event | None = None  # aiortc's: a decode failed, ask for a key frame
        self.counts = {"frames": 0, "key": 0, "dropped": 0}  # for the debug log when the session ends
        self._thread = threading.Thread(target=self._run, name="webrtc", daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._closed = True
        loop, stop = self._loop, self._stop
        if loop is not None and stop is not None and not loop.is_closed():
            loop.call_soon_threadsafe(stop.set)

    def ask_key_frame(self) -> None:
        """A frame could not be decoded (a packet was lost): ask the camera for a key frame."""
        if self._error_flag is not None:
            self._error_flag.set()

    def packets(self) -> Iterator:
        """The frames as av.Packet (pts in TIME_BASE, ``is_keyframe`` set), from the first key frame."""
        import av

        deadline = time.monotonic() + RUNTIME["webrtc_first_frame_s"]
        started = False
        asked = 0.0
        while True:
            if not started and time.monotonic() - asked >= 1.0:
                # A key frame is hundreds of packets (400 kB at 2560 x 1920): one lost, and it is
                # dropped whole. The camera is asked for another every second until one came.
                asked = time.monotonic()
                self.ask_key_frame()
            wait = min(deadline - time.monotonic(), 1.0) if not started else RUNTIME["webrtc_stall_s"]
            if wait <= 0:
                raise FeedError("no key frame over WebRTC")
            try:
                item = self._frames.get(timeout=wait)
            except queue.Empty:
                if not started:
                    continue
                raise FeedError("the WebRTC stream stopped sending frames") from None
            if item is _END or isinstance(item, BaseException):
                if self._closed:
                    return
                raise item if isinstance(item, FeedError) else FeedError(str(item) or "the WebRTC session ended")
            data, timestamp = item
            key = is_key(data)
            if not started and not key:
                continue  # nothing before the first key frame can be decoded
            started = True
            packet = av.Packet(data)
            packet.pts = packet.dts = timestamp
            packet.time_base = TIME_BASE
            packet.is_keyframe = key
            yield packet

    def _frame(self, data: bytes, timestamp: int) -> None:
        """A whole encoded frame from aiortc (its jitter buffer leaves out frames with a packet lost)."""
        self.counts["frames"] += 1
        self.counts["key"] += is_key(data)
        self._put((data, timestamp))

    def _put(self, item) -> None:  # noqa: ANN001
        try:
            self._frames.put_nowait(item)
        except queue.Full:
            # The stream's thread is behind (a model run held it): the oldest goes, and the camera
            # is asked for a key frame, as frames after a gap cannot be decoded until one comes.
            try:
                self._frames.get_nowait()
            except queue.Empty:
                pass
            self.counts["dropped"] += 1
            self.ask_key_frame()
            self._frames.put_nowait(item)

    def _run(self) -> None:
        loop = asyncio.new_event_loop()
        self._loop = loop
        try:
            loop.run_until_complete(self._session())
        except Exception as err:  # noqa: BLE001 - the reason ends the stream (packets raises it)
            self._put(FeedError(redact(str(err)) or type(err).__name__))
        finally:
            self._put(_END)
            loop.close()

    async def _session(self) -> None:
        from aiortc import RTCConfiguration, RTCPeerConnection, RTCRtpReceiver
        from websockets.asyncio.client import connect

        self._stop = asyncio.Event()
        if self._closed:
            return
        _large_receive_buffers()
        pc = RTCPeerConnection(RTCConfiguration(iceServers=[]))  # no STUN: nothing outside the network
        started, cpu = time.monotonic(), time.thread_time()
        try:
            transceiver = pc.addTransceiver("video", direction="recvonly")
            capabilities = RTCRtpReceiver.getCapabilities("video")
            codecs = capabilities.codecs if capabilities else []
            transceiver.setCodecPreferences([c for c in codecs if c.mimeType.lower() == "video/h264"])
            receiver = transceiver.receiver
            # aiortc's decoder thread would decode every frame: its queue is tapped (module doc).
            # Its private names, checked: another aiortc than the pinned one may have changed them.
            if not hasattr(receiver, _DECODER_QUEUE) or not hasattr(receiver, _DECODER_ERROR):
                raise FeedError("this aiortc cannot give its frames undecoded")
            setattr(receiver, _DECODER_QUEUE, _Tap(lambda codec, frame: self._frame(frame.data, frame.timestamp)))
            self._error_flag = getattr(receiver, _DECODER_ERROR)
            ended = asyncio.Event()

            @pc.on("connectionstatechange")
            def _state() -> None:
                if pc.connectionState in ("failed", "closed"):
                    ended.set()

            await pc.setLocalDescription(await pc.createOffer())
            async with connect(self._ws_url, max_size=None) as ws:
                await _auth(ws, self._token)
                await ws.send(json.dumps({"id": 1, "type": "camera/capabilities", "entity_id": self.entity_id}))
                caps = await _result(ws, 1)
                if "web_rtc" not in (caps.get("frontend_stream_types") or []):
                    raise FeedError("the camera cannot stream over WebRTC", lasting=True)
                offer = {"id": 2, "type": "camera/webrtc/offer", "entity_id": self.entity_id}
                await ws.send(json.dumps({**offer, "offer": pc.localDescription.sdp}))
                listen = asyncio.ensure_future(self._signals(ws, pc, ended))
                stop = asyncio.ensure_future(self._stop.wait())
                gone = asyncio.ensure_future(ended.wait())
                try:
                    done, _ = await asyncio.wait({listen, stop, gone}, return_when=asyncio.FIRST_COMPLETED)
                    if listen in done and listen.exception() is not None:
                        raise listen.exception()  # type: ignore[misc]
                    if gone in done and not self._closed:
                        raise FeedError(f"the WebRTC connection {pc.connectionState}")
                finally:
                    for task in (listen, stop, gone):
                        task.cancel()
        finally:
            if log.isEnabledFor(logging.DEBUG):
                try:
                    rtp = [s for s in (await pc.getStats()).values() if s.type == "inbound-rtp"]
                except Exception:  # noqa: BLE001 - only for the log
                    rtp = []
                log.debug(
                    "%s: WebRTC session ended after %.0f s (%.0f %% of a core): %d frames (%d key, %d dropped), "
                    "%s RTP packets, %s lost" + _udp_errors(),
                    self.entity_id,
                    time.monotonic() - started,
                    100 * (time.thread_time() - cpu) / max(time.monotonic() - started, 1e-6),
                    self.counts["frames"],
                    self.counts["key"],
                    self.counts["dropped"],
                    rtp[0].packetsReceived if rtp else "-",
                    rtp[0].packetsLost if rtp else "-",
                )
            await pc.close()

    @staticmethod
    async def _signals(ws, pc, ended: asyncio.Event) -> None:  # noqa: ANN001 - a websocket and an RTCPeerConnection
        """Home Assistant's answers to the offer: the session, the answer and its ICE candidates."""
        from aiortc import RTCSessionDescription
        from aiortc.sdp import candidate_from_sdp

        async for raw in ws:
            message = json.loads(raw)
            if message.get("id") != 2:
                continue
            if message.get("type") == "result":
                if not message.get("success"):
                    raise FeedError((message.get("error") or {}).get("message") or "WebRTC offer refused")
                continue
            event = message.get("event") or {}
            kind = event.get("type")
            if kind == "answer":
                await pc.setRemoteDescription(RTCSessionDescription(event["answer"], "answer"))
            elif kind == "candidate":
                found = event.get("candidate") or {}
                line = found.get("candidate") or ""
                if line:
                    candidate = candidate_from_sdp(line.split(":", 1)[1] if line.startswith("candidate:") else line)
                    candidate.sdpMid, candidate.sdpMLineIndex = found.get("sdpMid"), found.get("sdpMLineIndex")
                    await pc.addIceCandidate(candidate)
            elif kind == "error":
                raise FeedError(event.get("message") or event.get("code") or "WebRTC error")
        ended.set()  # Home Assistant closed the connection


def _udp_errors() -> str:
    """The system's UDP receive errors so far (Linux), for the debug log: whether packets were lost
    in this machine (a full socket buffer) or before they reached it."""
    try:
        lines = [line.split() for line in open("/proc/net/snmp").read().splitlines() if line.startswith("Udp:")]  # noqa: SIM115
        values = dict(zip(lines[0][1:], lines[1][1:], strict=False))
        return f"; UDP in errors {values.get('InErrors')}, buffer full {values.get('RcvbufErrors')}"
    except OSError, IndexError:
        return ""


def _large_receive_buffers() -> None:
    """aioice's UDP sockets get a receive buffer of RUNTIME["webrtc_receive_buffer"] bytes (Linux
    gives at most net.core.rmem_max, doubled). aioice sets 256 kB on every socket it opens
    (``aioice.turn.UDP_SOCKET_BUFFER_SIZE``, read when it opens one), which Linux makes 512 kB: a
    key frame at 2560 x 1920 is about 400 kB that comes at once, and inside an app's container on a
    test machine 6-8 % of the packets were dropped as the buffer was full, so no key frame ever came
    whole (docs/SCOPE.md §6)."""
    import aioice.turn

    aioice.turn.UDP_SOCKET_BUFFER_SIZE = max(aioice.turn.UDP_SOCKET_BUFFER_SIZE, RUNTIME["webrtc_receive_buffer"])


async def _auth(ws, token: str) -> None:  # noqa: ANN001 - a websocket
    first = json.loads(await ws.recv())
    if first.get("type") == "auth_required":
        await ws.send(json.dumps({"type": "auth", "access_token": token}))
        answer = json.loads(await ws.recv())
        if answer.get("type") != "auth_ok":
            raise FeedError("Home Assistant refused the token")


async def _result(ws, message_id: int) -> dict:  # noqa: ANN001 - a websocket
    while True:
        message = json.loads(await ws.recv())
        if message.get("id") == message_id and message.get("type") == "result":
            if not message.get("success"):
                raise FeedError((message.get("error") or {}).get("message") or "refused")
            return message.get("result") or {}
