"""Fake HTTP camera for local development and UI tests.

    python scripts/fake_camera.py 8765

GET /snapshot.jpg                returns a synthetic garage door frame (random lighting noise)
GET /set?state=open|closed|partial   changes what the camera shows
GET /set?night=1                 switches to a greyscale "IR" image
GET /photo/<name>.jpg            a real photo from visionstate/backend/tests/assets (for object sensors)
GET /display.jpg?text=12.5&style=lcd|led   a drawn seven-segment display (for reading sensors)
GET /plate.jpg?text=VS 12345     a real car (CC0 photo) with that licence plate drawn on it (plate reading)
GET /counter.jpg?value=89939.5&digits=7&decimals=3   a drawn mechanical counter with rolling digits
                                 (value = the number on the wheels; .5 = last wheel half way);
                                 &turn=125 turns the picture (a camera hanging askew above the meter),
                                 &tilt=0.4 also sees it at an angle (the far end 40 % narrower)
GET /counter-region.json?digits=7&turn=125&tilt=0.4   the region of its wheels in that picture: four corners, top edge first
GET /meter.jpg?value=187.3456&digits=5&dials=4   a drawn water meter: a counter of whole m³ and pointer
                                 dials below it (×0.1 first; &ccw=0,1 turns the second anticlockwise);
                                 &turn and &tilt as for counter.jpg
GET /meter-region.json?digits=5&dials=4&ccw=0,1&turn=125&tilt=0.4   its region (as counter-region.json) and
                                 its dials as a reading sensor stores them (placed in the straightened region)
GET /dial.jpg?rpm=2&ccw=0       a drawn gas meter test dial (a black needle with a counterweight, "2 FEET")
                                 turning rpm times a minute, in real time (&position=4.7 holds it still there)
GET /panel.jpg?left=0&right=90&text=1234.5   an engine panel: an LCD hour meter showing text between two gauges
                                 (a white one with its needle at left degrees clockwise from the top, an engine
                                 one at right); without left its needle sweeps the scale once a minute
GET /gauge.jpg?angle=0&style=white   one round gauge (0-10 bar over 270°), its needle at angle degrees; style engine:
                                 a red needle under a hub cap on a black face
GET /panel-region.json           the hour meter's region and each gauge's circle as a reading sensor stores them
GET /set?wider=400&camera=a      counter.jpg?…&camera=a comes back 400 px wider (a camera that changed
                                 its picture size after a restart); wider=0 sets it back
GET /sound.wav                   endless sound (a quiet room), as an ESP32 microphone sends it (for sound sensors)
GET /camera.ts                   a camera with sound: H.264 video and the same sound as AAC (MPEG-TS)
GET /play?sound=siren            plays a sound once in both: siren, dog_bark, smoke_alarm, speech (the CC0
                                 recordings of backend/tests/assets/sounds) or chime (a drawn doorbell);
                                 &gain=0.1 plays it quieter (a siren then scores about 0.6, not 0.9)
GET /esp32/snapshot.jpg?size=800x600&quality=10&clock=20&exposure=auto&gain=4&ae=0
                                 an ESP32 camera of ours (esphome/, firmware 1.5.0 on): the drawn garage door,
                                 set up with a sensor's settings (they stay until a snapshot asks otherwise) and
                                 saying so (X-VisionState-Camera: settings, X-VisionState-Camera-Settings);
                                 /esp32/state tells it as JSON
"""

import io
import json
import math
import random
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from PIL import Image, ImageDraw

TESTS = Path(__file__).resolve().parent.parent / "visionstate" / "backend" / "tests"
PHOTOS = TESTS / "assets"
sys.path.insert(0, str(TESTS))
sys.path.insert(0, str(TESTS.parent))  # the backend package, for the sound stream
from displays import (  # noqa: E402  (shared with the backend tests)
    STYLES,
    car_with_plate,
    counter_box,
    render_counter,
    render_gauge,
    render_panel,
    render_test_dial,
    turned,
    turned_meter,
)
from displays import render as render_display  # noqa: E402

SOUND = None  # tests/sound_stream.SoundSource, made on first use (it needs the backend's packages)
SOUND_LOCK = threading.Lock()  # streams asked for at once must share one source


def sound_source():  # noqa: ANN201
    global SOUND
    with SOUND_LOCK:
        if SOUND is None:
            from sound_stream import SoundSource

            SOUND = SoundSource()
        return SOUND


STATE = {"state": "closed", "night": False}
WIDER: dict[str, int] = {}  # counter.jpg's "camera" -> pixels added on the right
DOOR_HEIGHT = {"open": 0.08, "closed": 1.0, "partial": 0.5}


def render() -> bytes:
    night = STATE["night"]
    shade = random.randint(80, 140)
    img = Image.new("RGB", (1280, 720), (shade, shade, shade) if night else (shade - 20, shade - 10, shade + 10))
    d = ImageDraw.Draw(img)
    d.rectangle((0, 70, 1280, 610), fill=(70, 70, 70) if night else (84, 93, 105))
    d.rectangle((300, 200, 980, 610), fill=(12, 14, 16))
    d.rectangle((360, 470, 520, 610), fill=(40, 42, 46))
    bottom = 200 + int(410 * DOOR_HEIGHT[STATE["state"]])
    d.rectangle((300, 200, 980, bottom), fill=(190, 190, 190) if night else (199, 204, 211))
    for y in range(230, bottom, 60):
        d.line((300, y, 980, y), fill=(150, 150, 150) if night else (160, 168, 178), width=6)
    d.rectangle((0, 610, 1280, 720), fill=(40, 40, 40) if night else (44, 50, 56))
    x = random.randint(20, 200)
    d.rectangle((x, 520, x + 60, 700), fill=(60, 60, 60) if night else (60, 80, 60))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=85)
    return buf.getvalue()


# An ESP32 camera of ours (/esp32/...): how it is set up, as its firmware keeps it ("unknown" until
# a snapshot asks for something).
ESP32_SETTINGS = ("size", "quality", "clock", "exposure", "gain", "ae")
ESP32 = dict.fromkeys(ESP32_SETTINGS, "unknown")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):  # keep test output quiet
        pass

    def _send(self, body: bytes, content_type: str) -> None:
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802
        url = urlparse(self.path)
        if url.path in ("/esp32/snapshot.jpg", "/esp32/state"):
            asked = parse_qs(url.query)
            for key in ESP32_SETTINGS:
                if key in asked:
                    ESP32[key] = asked[key][0]
            if url.path == "/esp32/state":
                self._send(json.dumps(ESP32).encode(), "application/json")
                return
            body = render()
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-VisionState-Camera", "settings")
            self.send_header("X-VisionState-Camera-Settings", "&".join(f"{k}={v}" for k, v in ESP32.items()))
            self.send_header("X-VisionState-Camera-Chip", "OV2640")
            self.end_headers()
            self.wfile.write(body)
            return
        if url.path in ("/sound.wav", "/camera.ts"):
            self.send_response(200)
            self.send_header("Content-Type", "audio/wav" if url.path == "/sound.wav" else "video/mp2t")
            self.end_headers()
            source = sound_source()
            try:
                source.send_wav(self.wfile) if url.path == "/sound.wav" else source.send_camera(self.wfile)
            except BrokenPipeError, ConnectionResetError:
                pass
            return
        if url.path == "/play":
            from sound_stream import chime, recording

            query = parse_qs(url.query)
            name = query.get("sound", ["siren"])[0]
            try:
                gain = min(1.0, max(0.0, float(query.get("gain", ["1"])[0])))
            except ValueError:
                gain = 1.0
            if name == "chime":
                sound_source().play(chime() * gain)
            elif name in ("siren", "dog_bark", "smoke_alarm", "speech"):
                sound_source().play(recording(name) * gain)
            else:
                self.send_error(404)
                return
            self._send(b"playing", "text/plain")
            return
        if url.path == "/set":
            query = parse_qs(url.query)
            if query.get("state", [""])[0] in DOOR_HEIGHT:
                STATE["state"] = query["state"][0]
            if "night" in query:
                STATE["night"] = query["night"][0] == "1"
            if "wider" in query:
                WIDER[query.get("camera", [""])[0]] = int(query["wider"][0])
            self._send(str(STATE).encode(), "text/plain")
        elif url.path == "/display.jpg":
            query = parse_qs(url.query)
            text = "".join(c for c in query.get("text", ["0"])[0] if c in "0123456789-:.")[:16] or "0"
            style = query.get("style", ["lcd"])[0]
            buf = io.BytesIO()
            render_display(text, style if style in STYLES else "lcd").save(buf, format="JPEG", quality=90)
            self._send(buf.getvalue(), "image/jpeg")
        elif url.path == "/counter.jpg":
            query = parse_qs(url.query)

            def number(name: str, default: float, low: float, high: float) -> float:
                try:
                    return min(high, max(low, float(query.get(name, [default])[0])))
                except ValueError:
                    return default

            digits = int(number("digits", 7, 1, 8))
            image = render_counter(number("value", 0, 0, 10**digits), digits, int(number("decimals", 3, 0, digits)))
            turn, tilt = number("turn", 0, -360, 360), number("tilt", 0, 0, 0.9)
            if turn or tilt:
                image = turned(image, turn, counter_box(digits), tilt)[0]
            if wider := WIDER.get(query.get("camera", [""])[0], 0):
                wide = Image.new("RGB", (image.width + wider, image.height), (40, 40, 40))
                wide.paste(image, (0, 0))
                image = wide
            buf = io.BytesIO()
            image.save(buf, format="JPEG", quality=90)
            self._send(buf.getvalue(), "image/jpeg")
        elif url.path == "/counter-region.json":
            query = parse_qs(url.query)
            try:
                digits = min(8, max(1, int(query.get("digits", ["7"])[0])))
                turn = float(query.get("turn", ["0"])[0])
                tilt = min(0.9, max(0.0, float(query.get("tilt", ["0"])[0])))
            except ValueError:
                self.send_error(400)
                return
            region = turned(render_counter(0, digits), turn, counter_box(digits), tilt)[1]
            self._send(json.dumps(region).encode(), "application/json")
        elif url.path in ("/meter.jpg", "/meter-region.json"):
            query = parse_qs(url.query)
            try:
                value = min(10**8, max(0.0, float(query.get("value", ["0"])[0])))
                digits = min(8, max(1, int(query.get("digits", ["5"])[0])))
                count = min(4, max(0, int(query.get("dials", ["4"])[0])))
                ccw = tuple(c.strip() == "1" for c in query.get("ccw", [""])[0].split(",") if c.strip())
                turn = float(query.get("turn", ["0"])[0])
                tilt = min(0.9, max(0.0, float(query.get("tilt", ["0"])[0])))
            except ValueError:
                self.send_error(400)
                return
            image, region, placed = turned_meter(value, turn, tilt, digits, count, ccw)
            if url.path == "/meter-region.json":
                self._send(json.dumps({"region": region, "dials": placed}).encode(), "application/json")
                return
            buf = io.BytesIO()
            image.save(buf, format="JPEG", quality=90)
            self._send(buf.getvalue(), "image/jpeg")
        elif url.path == "/dial.jpg":
            query = parse_qs(url.query)
            try:
                rpm = min(60.0, max(0.0, float(query.get("rpm", ["2"])[0])))
                held = query.get("position", [""])[0]
                position = float(held) % 10 if held else (time.time() * rpm / 60 * 10) % 10
            except ValueError:
                self.send_error(400)
                return
            buf = io.BytesIO()
            render_test_dial(position, query.get("ccw", ["0"])[0] == "1").save(buf, format="JPEG", quality=90)
            self._send(buf.getvalue(), "image/jpeg")
        elif url.path == "/gauge.jpg":
            query = parse_qs(url.query)
            try:
                angle = float(query.get("angle", ["0"])[0]) % 360
            except ValueError:
                self.send_error(400)
                return
            style = "engine" if query.get("style", ["white"])[0] == "engine" else "white"
            buf = io.BytesIO()
            render_gauge(angle, style).save(buf, format="JPEG", quality=90)
            self._send(buf.getvalue(), "image/jpeg")
        elif url.path in ("/panel.jpg", "/panel-region.json"):
            query = parse_qs(url.query)
            try:
                held = query.get("left", [""])[0]
                # Without left: the needle sweeps the scale (225° round to 135°) and back once a minute.
                left = float(held) if held else 225 + 135 * (1 - math.cos(time.time() / 60 * 2 * math.pi))
                right = float(query.get("right", ["90"])[0])
            except ValueError:
                self.send_error(400)
                return
            image, region, circles = render_panel(left % 360, right % 360, query.get("text", ["1234.5"])[0][:8])
            if url.path == "/panel-region.json":
                self._send(json.dumps({"region": region, "gauges": circles}).encode(), "application/json")
                return
            buf = io.BytesIO()
            image.save(buf, format="JPEG", quality=90)
            self._send(buf.getvalue(), "image/jpeg")
        elif url.path == "/plate.jpg":
            text = (parse_qs(url.query).get("text") or ["VS 12345"])[0][:12]
            image = car_with_plate(text, Image.open(PHOTOS / "plate_car.jpg"))
            buf = io.BytesIO()
            image.save(buf, format="JPEG", quality=90)
            self._send(buf.getvalue(), "image/jpeg")
        elif url.path.startswith("/photo/"):
            photo = PHOTOS / Path(url.path).name  # name only: no paths outside the folder
            if photo.suffix != ".jpg" or not photo.is_file():
                self.send_error(404)
                return
            self._send(photo.read_bytes(), "image/jpeg")
        else:
            self._send(render(), "image/jpeg")


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8765
    ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()
