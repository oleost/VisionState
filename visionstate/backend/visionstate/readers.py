"""Number reader registry and inference (ONNX Runtime) for reading sensors.

Available readers are declared in ``readers.json``; adding a model is a new entry there.
Entries are never changed or removed once released, so a stored choice keeps working.
Bundled readers are downloaded together with the backbones (``python -m visionstate.backbones``).

A reader is a text recognition model with CTC output (PP-OCR). Decoding is limited to the
characters in ``settings.READING["chars"]``, so a reading can never contain a letter.

Mechanical counters are read by default with a wheel reader (``wheel_readers`` in the same
file): a small model trained for VisionState (``tools/wheelreader``) that gives each wheel's
position, so a wheel half way between two digits is read as such.
"""

from __future__ import annotations

import functools
import json
import math
import re
import threading
from collections import deque
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path

import numpy as np
from PIL import Image, ImageFilter, ImageOps

from . import dials
from .backbones import Footprint, cpu_session
from .settings import READING, extra_digits, value_decimals

REGISTRY_FILE = Path(__file__).with_name("readers.json")
MAX_WIDTH = 1600  # widest input (pixels at height 48); longer numbers are squeezed


@dataclass(frozen=True)
class ReaderSpec:
    id: str
    name: str
    description: str
    url: str
    sha256: str
    size: int
    input_height: int
    classes: int
    chars: dict[str, int]  # character -> output class (0 is the CTC blank)
    license: str
    source: str
    bundled: bool
    footprint: Footprint = field(default_factory=lambda: Footprint())

    @property
    def filename(self) -> str:
        return f"{self.id}.onnx"


def load_registry() -> tuple[str, dict[str, ReaderSpec]]:
    """The default reader's id and every reader in ``readers.json``."""
    raw = json.loads(REGISTRY_FILE.read_text(encoding="utf-8"))
    specs = {
        key: ReaderSpec(
            id=key,
            name=v["name"],
            description=v.get("description", ""),
            url=v["url"],
            sha256=v["sha256"],
            size=int(v.get("size", 0)),
            input_height=int(v["input_height"]),
            classes=int(v["classes"]),
            chars={c: int(i) for c, i in v["chars"].items()},
            license=v.get("license", ""),
            source=v.get("source", ""),
            bundled=bool(v.get("bundled", False)),
            footprint=Footprint.of(v),
        )
        for key, v in raw["readers"].items()
    }
    return raw["default"], specs


DEFAULT_READER, READERS = load_registry()


# --- preprocessing ----------------------------------------------------------------------------


def _otsu(values: np.ndarray) -> float | None:
    """Threshold that best splits ``values`` (0-255) into two groups; None when there is only one level."""
    hist, _ = np.histogram(values, bins=256, range=(0, 256))
    p = hist / max(1, hist.sum())  # float: pixel counts squared overflow integers on large images
    omega = np.cumsum(p)
    mu = np.cumsum(p * np.arange(256))
    with np.errstate(divide="ignore", invalid="ignore"):
        between = ((mu[-1] * omega - mu) ** 2 / (omega * (1.0 - omega)))[:-1]
    if not np.isfinite(between).any():
        return None
    return float(np.nanargmax(np.where(np.isfinite(between), between, np.nan)))


def is_light_on_dark(image: Image.Image) -> bool:
    """LED-style display: the border (background) is darker than the image on average."""
    grey = np.asarray(image.convert("L"), dtype=np.float32)
    edge = max(1, min(grey.shape) // 10)
    border = np.concatenate(
        [grey[:edge].ravel(), grey[-edge:].ravel(), grey[:, :edge].ravel(), grey[:, -edge:].ravel()]
    )
    return float(np.median(border)) < float(grey.mean())


def segments(image: Image.Image, light_digits: bool) -> Image.Image:
    """Keep only the digits' own segments, as dark text on white.

    ``light_digits``: lit segments on a dark panel (LED); otherwise dark segments on a light one
    (LCD). Two thresholds: the first separates the background, the second separates the real
    segments from unlit ones that still show faintly (otherwise a "3" reads as "8").
    """
    rgb = np.asarray(image.convert("RGB"), dtype=np.float32)
    strength = rgb.max(axis=2) if light_digits else 255.0 - rgb.min(axis=2)
    threshold = _otsu(strength)
    if threshold is None:
        return plain(image)
    strong = strength[strength > threshold]
    if strong.size > 20:
        second = _otsu(strong)
        threshold = threshold if second is None else second
    mask = Image.fromarray((strength > threshold).astype(np.uint8) * 255)
    # A little blur joins the dots of dot-matrix digits into strokes.
    blurred = mask.filter(ImageFilter.GaussianBlur(max(1.0, image.height / 200)))
    return ImageOps.invert(blurred).convert("RGB")


def plain(image: Image.Image) -> Image.Image:
    return ImageOps.autocontrast(image.convert("L"), cutoff=1).convert("RGB")


def darkest(image: Image.Image) -> Image.Image:
    """Grey from each pixel's darkest colour channel: coloured digits turn as dark as black ones.

    The red decimal wheels of a water meter are only mid-grey in a plain grey image, and the
    reader then takes a "9" for a "5". Black digits on white wheels look as before.
    """
    grey = Image.fromarray(np.asarray(image.convert("RGB")).min(axis=2))
    return ImageOps.autocontrast(grey, cutoff=1).convert("RGB")


def counter_line(image: Image.Image, digits: int) -> Image.Image:
    """The wheels of a mechanical counter side by side, without the dividers between them.

    The region is split into ``digits`` equal cells and the middle of each cell is kept: a divider
    (often with a dot or a gear showing) otherwise reads as a "1".
    """
    digits = max(1, digits)
    cell = image.width / digits
    keep = max(1, round(cell * READING["counter_cell_share"]))
    line = Image.new("RGB", (keep * digits, image.height))
    for i in range(digits):
        left = round(cell * i + (cell - keep) / 2)
        line.paste(image.crop((left, 0, left + keep, image.height)), (i * keep, 0))
    return line


# --- reading ------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Text:
    text: str
    score: float  # mean probability of the read characters (0 when nothing was read)
    # What the reader can tell about the read beyond the text (kept with the reading, exported):
    # its id, and for the wheel reader each wheel's position (WheelReader.read_counter).
    details: dict | None = None


class Reader:
    """Reads a line of digits with one ONNX text recognition model."""

    def __init__(self, spec: ReaderSpec, model_path: Path):
        self.spec = spec
        self.session = cpu_session(model_path)
        self.input_name = self.session.get_inputs()[0].name
        allowed = [c for c in READING["chars"] if c in spec.chars]
        self._chars = ["", *allowed]  # index 0 = CTC blank
        self._classes = np.array([0, *(spec.chars[c] for c in allowed)])
        self._lock = threading.Lock()

    def preprocess(self, image: Image.Image) -> np.ndarray:
        height = self.spec.input_height
        width = max(height // 3, min(MAX_WIDTH, math.ceil(height * image.width / max(1, image.height))))
        rgb = np.asarray(image.convert("RGB").resize((width, height), Image.Resampling.BILINEAR), dtype=np.float32)
        bgr = rgb[:, :, ::-1]  # PP-OCR models are trained on BGR images
        return ((bgr / 255.0 - 0.5) / 0.5).transpose(2, 0, 1)[None].astype(np.float32)

    def read(self, image: Image.Image) -> Text:
        batch = self.preprocess(image)
        with self._lock:
            probs = np.asarray(self.session.run(None, {self.input_name: batch})[0])[0]  # time steps × classes
        return decode(probs[:, self._classes], self._chars)

    def read_counter(self, image: Image.Image, digits: int) -> tuple[Text, Image.Image]:
        """Read a mechanical counter with ``digits`` wheels; returns the read and the image used.

        The wheels are pasted into one line without their dividers (``counter_line``) and turned
        grey by their darkest colour channel, so coloured wheels read like black ones. Several row
        bands are read and the most confident read with ``digits`` digits wins; when none has
        that many, the read of the whole height is returned so the caller can say what was seen.
        """
        line = darkest(counter_line(image, digits))
        best: tuple[Text, Image.Image] | None = None
        whole: tuple[Text, Image.Image] | None = None
        for top in READING["counter_band_tops"]:
            for bottom in READING["counter_band_bottoms"]:
                if bottom - top < READING["counter_band_min_height"]:
                    continue
                band = line.crop((0, round(top * line.height), line.width, max(1, round(bottom * line.height))))
                text = self.read(band)
                if whole is None:
                    whole = (text, band)
                if digit_count(text.text) == digits and (best is None or text.score > best[0].score):
                    best = (text, band)
        assert whole is not None, "READING has at least one counter band"
        return best or whole

    def read_display(self, image: Image.Image, display: str, digits: int = 0) -> tuple[Text, Image.Image]:
        """Read a region for a display type (settings.READING_DISPLAYS); returns the read and the image used.

        "auto" reads the image as it is (best for most displays and signs when the region is
        tight) and only when that is unsure also tries the digits' own segments, keeping the
        more confident read: removing faint unlit segments rescues some displays but can drop
        thin digits on others, so it is a fallback. "led" / "lcd" always remove unlit segments
        (light digits on dark / dark digits on light). "counter" reads ``digits`` rolling wheels.
        """
        if display == "counter":
            return self.read_counter(image, digits)
        if display in ("led", "lcd"):
            cleaned = segments(image, light_digits=display == "led")
            return self.read(cleaned), cleaned
        first = plain(image)
        result = self.read(first)
        if result.text and result.score >= READING["segments_fallback_below"]:
            return result, first
        cleaned = segments(image, light_digits=is_light_on_dark(image))
        second = self.read(cleaned)
        return (second, cleaned) if second.score > result.score else (result, first)


def decode(probs: np.ndarray, chars: list[str]) -> Text:
    """Greedy CTC decoding: best class per time step, repeats merged, blanks (0) dropped."""
    best = probs.argmax(axis=1)
    conf = probs.max(axis=1)
    text, scores, previous = [], [], -1
    for index, p in zip(best, conf, strict=True):
        if index != previous and index != 0:
            text.append(chars[index])
            scores.append(float(p))
        previous = index
    return Text("".join(text), float(np.mean(scores)) if scores else 0.0)


# --- wheel reader (mechanical counters) -------------------------------------------------------------


WHEEL_CONFIDENCES = ("mean", "weakest")  # see WheelReader.confidence
WHEEL_BINS = 100  # positions around a wheel: 0.1 of a digit each (the decode and lead_sample count so)


@dataclass(frozen=True)
class WheelReaderSpec:
    id: str
    name: str
    description: str
    url: str
    sha256: str
    size: int
    cell_width: int
    cell_height: int
    bins: int  # positions around a wheel: bin b is position b / (bins / 10)
    license: str
    source: str
    bundled: bool
    footprint: Footprint = field(default_factory=lambda: Footprint())
    # A model with a second input: every cell again with this share of a cell on each side (the
    # neighbouring wheels, cut from the whole frame: ``wheel_context_cells``), scaled to
    # context_width x cell_height. 0 = the cells alone, cut from the region.
    context: float = 0.0
    context_width: int = 0
    # The confidence of a read: "mean" (geometric mean of the wheels' decoded probabilities) or
    # "weakest" (the weakest wheel's probability near where the value puts it).
    confidence: str = "mean"

    @property
    def filename(self) -> str:
        return f"{self.id}.onnx"

    def __post_init__(self) -> None:
        # A registry mistake fails at start-up (and in the tests), not at a counter's first read.
        if self.confidence not in WHEEL_CONFIDENCES:
            raise ValueError(f"Wheel reader {self.id}: unknown confidence {self.confidence!r}")
        if self.context < 0 or (self.context > 0) != (self.context_width > 0):
            raise ValueError(f"Wheel reader {self.id}: context and context_width go together")
        if self.bins != WHEEL_BINS:  # the decode and the dials take a bin as 0.1 of a digit
            raise ValueError(f"Wheel reader {self.id}: {self.bins} bins, the decoding needs {WHEEL_BINS}")


def load_wheel_registry() -> tuple[str, dict[str, WheelReaderSpec]]:
    """The default wheel reader's id and every wheel reader in ``readers.json``."""
    raw = json.loads(REGISTRY_FILE.read_text(encoding="utf-8"))["wheel_readers"]
    specs = {
        key: WheelReaderSpec(
            id=key,
            name=v["name"],
            description=v.get("description", ""),
            url=v["url"],
            sha256=v["sha256"],
            size=int(v.get("size", 0)),
            cell_width=int(v["cell_width"]),
            cell_height=int(v["cell_height"]),
            bins=int(v["bins"]),
            license=v.get("license", ""),
            source=v.get("source", ""),
            bundled=bool(v.get("bundled", False)),
            footprint=Footprint.of(v),
            context=float(v.get("context", 0.0)),
            context_width=int(v.get("context_width", 0)),
            confidence=v.get("confidence", "mean"),
        )
        for key, v in raw["readers"].items()
    }
    return raw["default"], specs


# A region in a frame in pixels: left, top, right, bottom.
Pixels = tuple[int, int, int, int]
WheelBox = tuple[float, float, float, float]

DEFAULT_WHEEL_READER, WHEEL_READERS = load_wheel_registry()


def uses_wheels(reading: dict) -> bool:
    """Whether a reading sensor's settings read a mechanical counter with a wheel reader."""
    return reading.get("display") == "counter" and reading.get("counter_reader") == "wheels"


def wheel_reader_of(reading: dict) -> str:
    """The wheel reader a counter reads with: its own (``wheel_reader``), else the default."""
    chosen = reading.get("wheel_reader")
    return chosen if chosen in WHEEL_READERS else DEFAULT_WHEEL_READER


def wheel_box_pixels(region: Pixels, coords: WheelBox) -> Pixels:
    """A wheel's own crop (``coords``: left, top, right, bottom as parts of the region) in pixels
    of ``region``, at least one pixel wide and high."""
    x0, y0, x1, y1 = region
    left, top, right, bottom = coords
    width, height = x1 - x0, y1 - y0
    a = min(x1 - 1, x0 + round(left * width))
    b = min(y1 - 1, y0 + round(top * height))
    return a, b, max(a + 1, x0 + round(right * width)), max(b + 1, y0 + round(bottom * height))


def wheel_cells(
    image: Image.Image, digits: int, width: int, height: int, wheel_boxes: Mapping[str, WheelBox] | None = None
) -> np.ndarray:
    """The region split into ``digits`` equal cells, each as the wheel model sees it; a wheel
    in ``wheel_boxes`` (its index as text) is cut with its own crop instead (wheel_box_pixels).

    Grey from the darkest colour channel (coloured wheels look like black ones), scaled to
    ``width`` x ``height`` and stretched to full contrast; float32 in 0..1, cells x height x width.
    """
    grey = Image.fromarray(np.asarray(image.convert("RGB")).min(axis=2))
    cell = grey.width / max(1, digits)
    out = []
    for i in range(max(1, digits)):
        custom = wheel_boxes.get(str(i)) if wheel_boxes else None
        bounds = (
            wheel_box_pixels((0, 0, *grey.size), custom)
            if custom is not None
            else (round(i * cell), 0, max(round(i * cell) + 1, round((i + 1) * cell)), grey.height)
        )
        part = grey.crop(bounds)
        part = ImageOps.autocontrast(part.resize((width, height), Image.Resampling.BILINEAR), cutoff=1)
        out.append(np.asarray(part, dtype=np.float32) / 255.0)
    return np.stack(out)


def wheel_context_cells(
    image: Image.Image,
    box: Pixels,
    digits: int,
    width: int,
    height: int,
    context: float,
    wheel_boxes: Mapping[str, WheelBox] | None = None,
) -> np.ndarray:
    """The region ``box`` (pixels in ``image``) split into ``digits`` equal cells, each with
    ``context`` of a cell on both sides, as the wheel model sees them. A wheel with its own crop
    (``wheel_boxes``) is cut with it, with ``context`` of its own width on both sides.

    The context comes from the picture around the region (beyond the picture's edge, the edge
    is repeated), so a wheel the region cuts is still seen whole. Grey, scale and contrast as
    ``wheel_cells``.
    """
    x0, y0, x1, y1 = box
    count = max(1, digits)
    cell = (x1 - x0) / count
    custom_pixels = {i: wheel_box_pixels(box, coords) for i, coords in (wheel_boxes or {}).items()}
    default_pad = math.ceil(cell * context) + 2
    widest = max((right - left for left, _, right, _ in custom_pixels.values()), default=cell)
    pad = max(default_pad, math.ceil(widest * context) + 2)
    grey = np.pad(np.asarray(image.convert("RGB")).min(axis=2), ((0, 0), (pad, pad)), mode="edge")
    wide = Image.fromarray(grey)
    out = []
    for i in range(count):
        if (custom := custom_pixels.get(str(i))) is not None:
            left, top, right, bottom = custom
            margin = (right - left) * context
            own_pad = math.ceil(margin) + 2
            a = round(left - margin + own_pad) + (pad - own_pad)
            b = round(right + margin + own_pad) + (pad - own_pad)
        else:
            a = round(x0 + (i - context) * cell + default_pad) + (pad - default_pad)
            b = round(x0 + (i + 1 + context) * cell + default_pad) + (pad - default_pad)
            top, bottom = y0, y1
        part = wide.crop((a, top, max(a + 1, b), max(top + 1, bottom)))
        part = ImageOps.autocontrast(part.resize((width, height), Image.Resampling.BILINEAR), cutoff=1)
        out.append(np.asarray(part, dtype=np.float32) / 255.0)
    return np.stack(out)


def wheel_value(logp: np.ndarray, links: list[str] | None = None) -> tuple[float, float]:
    """The most likely counter value for per-wheel position log probabilities (wheels x 100 bins).

    A mechanical counter's wheels are not independent: the last wheel turns freely and every
    other wheel stands on its digit, turning only while the wheel to its right goes from 9 to 0
    (by as much as that wheel is past 9). A dynamic programme from right to left finds the
    value whose wheel positions are most likely together. Returns the value in steps of the
    last wheel, with its fraction (0089949.8 = last wheel at 9.8), and its log probability.

    ``links`` (one per pair of neighbours, left to right; all "step" by default) says how a wheel
    follows its right neighbour: "step", a counter wheel, as above; "smooth", a wheel or pointer
    dial that turns on all the time with it — its tenth is the neighbour's digit (a meter's last
    wheel and its pointer dials, docs/POINTER_DIAL_PLAN.md). Pointer dials are given as more rows,
    to the right of the wheels.
    """
    value, score, _ = wheel_decode(logp, links)
    return value, score


def wheel_decode(logp: np.ndarray, links: list[str] | None = None) -> tuple[float, float, list[int]]:
    """``wheel_value`` plus the bin every wheel stands at in that value (left to right)."""
    wheels, bins = logp.shape
    tenth = bins // 10
    best = logp[-1].copy()  # best score of the wheels to the right, by this wheel's bin
    back = []
    for k in range(wheels - 2, -1, -1):
        if links is not None and links[k] == "smooth":
            # This wheel's tenth f is its right neighbour's digit: the best neighbour bin per digit.
            groups = best.reshape(10, tenth)
            lead = groups.max(axis=1)
            lead_bin = groups.argmax(axis=1) + np.arange(10) * tenth
            best = (logp[k].reshape(10, tenth) + lead[None, :]).reshape(bins)
            back.append(np.tile(lead_bin, 10))
            continue
        # The right neighbour at bin b moves this wheel by f = max(0, b - 9 * tenth) bins.
        rest = int(best[: 9 * tenth + 1].argmax())
        lead = np.concatenate([[best[rest]], best[9 * tenth + 1 :]])  # best score per offset f
        lead_bin = np.concatenate([[rest], np.arange(9 * tenth + 1, bins)])
        best = (logp[k].reshape(10, tenth) + lead[None, :]).reshape(bins)
        back.append(np.tile(lead_bin, 10))
    b = int(best.argmax())
    score = float(best[b])
    at = [b]
    for arg in reversed(back):
        b = int(arg[b])
        at.append(b)
    value = 0.0
    for a in at[:-1]:
        value = value * 10 + a // tenth
    return value * 10 + at[-1] / tenth, score, at


def wheel_details(
    probs: np.ndarray,
    p: list[float],
    rule: str,
    value: float,
    score: float,
    at: list[int],
    shift: int,
    wheels: int | None = None,
) -> dict:
    """How a wheel reading was found, in positions (0.0-9.9): per wheel where the value puts it
    as seen in the image (``at``, with the common ``shift``), its probability as the confidence
    counts it (``p``, by the spec's ``confidence_rule``: ``WheelReader.wheel_p``) and the model's
    most likely positions (``top``); the value in steps of the last wheel with its fraction, and
    its log probability. Rows after the first ``wheels`` are pointer dials (not shifted)."""
    bins = probs.shape[1]
    tenth = bins // 10
    top = READING["export_wheel_top"]
    count = len(at) if wheels is None else wheels
    rows = []
    for k, b in enumerate(at):
        order = np.argsort(probs[k])[::-1][:top]
        rows.append(
            {
                "at": round((b + (shift if k < count else 0)) % bins / tenth, 1),
                "p": round(p[k], 4),
                "top": [[round(int(i) / tenth, 1), round(float(probs[k, i]), 4)] for i in order],
            }
        )
    return {
        "value": round(value, 1),
        "shift": round(shift / tenth, 1),
        **({"dials": len(at) - count} if len(at) > count else {}),
        "log_p": round(score, 3),
        "confidence_rule": rule,
        "per_wheel": rows,
    }


@functools.cache
def dial_wheel_weights(bins: int, ahead: tuple[int, int] | None = None) -> np.ndarray:
    """How much a wheel seen at a position (columns) counts for a place in the value (rows) on a
    counter with pointer dials, whose needles say the fraction better than the wheel does. A wheel
    follows its fraction, up to ``READING["dial_wheel_slack_bins"]`` behind it and ``ahead`` bins
    ahead (before and from ``dial_wheel_exact_from`` tenths of a digit on: ``wheel_lead``); or it
    stands on its digit until the dial is nearly round, which counts ``dial_wheel_stand_weight``,
    so a wheel that could be either follows."""
    early, late = ahead or default_lead()
    tenth = bins // 10
    behind = READING["dial_wheel_slack_bins"]
    weights = np.zeros((bins, bins))
    for place in range(bins):
        digit = place - place % tenth
        front = late if place % tenth >= READING["dial_wheel_exact_from"] else early
        low = digit - READING["wheel_slack_bins"]
        weights[place, np.arange(low, place + front + 1) % bins] = READING["dial_wheel_stand_weight"]
        weights[place, np.arange(place - behind, place + front + 1) % bins] = 1.0
    return weights


def default_lead() -> tuple[int, int]:
    """How far (bins) a last wheel may be ahead of where the ×0.1 dial puts it, before and from
    ``READING["dial_wheel_exact_from"]`` tenths of a digit on, until its meter learned it (``wheel_lead``)."""
    return READING["dial_wheel_ahead_bins"], 0


def lead_sample(text: str, wheels: dict, digits: int) -> int | None:
    """What one accepted reading of a counter with pointer dials says about its last wheel: how many
    bins it was seen further ahead of where the value puts it than ``default_lead`` allows there
    (before or from ``READING["dial_wheel_exact_from"]`` tenths of a digit; within it: 0 or less). None
    when the ×0.1 dial's needle was not clear (``dial_wheel_lead_certainty``) or the reading says too
    little."""
    rows = wheels.get("per_wheel") or []
    if not text.isdigit() or len(text) <= digits or len(rows) <= digits:
        return None
    needle = rows[digits]
    if needle.get("needle") is None or (needle.get("certainty") or 0.0) < READING["dial_wheel_lead_certainty"]:
        return None
    tenth = int(text[digits])
    seen = last_wheel_seen(wheels, digits)
    ahead = (seen - int(text[digits - 1]) * 10 - tenth + 50) % 100 - 50
    early, late = default_lead()
    return ahead - (late if tenth >= READING["dial_wheel_exact_from"] else early)


def wheel_lead(samples: Sequence[int]) -> tuple[int, int]:
    """How far a meter's last wheel may be ahead of its ×0.1 dial (bins, before and from
    ``dial_wheel_exact_from``), learned from its accepted readings (``lead_sample``: how much further
    ahead than the default each was seen). Meters differ: on some the wheel lags the dial, on others it
    gets to the next digit early (docs/POINTER_DIAL_PLAN.md). Once there are ``dial_wheel_lead_min``
    of them, the default grows by the fewest bins that leave at most ``dial_wheel_lead_outside`` of
    them further ahead (at most ``dial_wheel_lead_max`` ahead); never less than ``default_lead``. A
    meter whose wheel is seen ahead is no meter whose wheel stands on its digit until the dial is
    round, which the default guards against near the end of a digit."""
    early, late = default_lead()
    if len(samples) < READING["dial_wheel_lead_min"]:
        return early, late
    offs = sorted(samples)
    more = max(0, offs[len(offs) - 1 - int(READING["dial_wheel_lead_outside"] * len(offs))])
    top = READING["dial_wheel_lead_max"]
    return min(early + more, max(early, top)), min(late + more, max(late, top - (early - late)))


def last_wheel_seen(wheels: dict, digits: int) -> int:
    """Where a reading's last wheel was seen most likely (bins), without the common shift of all wheels
    and the place it rests at (``wheel_rest``)."""
    return round(
        (wheels["per_wheel"][digits - 1]["top"][0][0] - wheels.get("shift", 0.0) - wheels.get("rest", 0.0)) * 10
    )


def rest_sample(wheels: dict, digits: int) -> tuple[int, float] | None:
    """What one reading of a counter with pointer dials says about where its last wheel rests, whether
    the reading was accepted or not: the ×0.1 needle's place (bins) and how far beside a whole digit
    the wheel was seen (-0.5 to 0.5 of a digit, the common shift taken off). None when either was not
    clear, or the needle is near its 0, where a wheel that stands on its digit turns too."""
    rows = wheels.get("per_wheel") or []
    if len(rows) <= digits:
        return None
    needle, top = rows[digits], rows[digits - 1]["top"]
    at = needle.get("needle")
    if at is None or (needle.get("certainty") or 0.0) < READING["dial_wheel_lead_certainty"]:
        return None
    if not 0.5 <= at < READING["dial_wheel_exact_from"]:
        return None
    offs = [((place - top[0][0] + 5) % 10 - 5, share) for place, share in top]
    near = [(off, share) for off, share in offs if abs(off) < 0.35]
    total = sum(share for _, share in near)
    if total < READING["dial_wheel_rest_seen"]:
        return None
    seen = top[0][0] + sum(off * share for off, share in near) / total - wheels.get("shift", 0.0)
    return round(at * 10), (seen + 0.5) % 1 - 0.5


def wheel_rest(samples: Mapping[int, float]) -> int:
    """Where a last wheel that stands on its digit rests (bins beside it, below 0: before it), learned
    from ``rest_sample``: the newest place it was seen at per place of its ×0.1 needle. 0 when it
    follows its needle, or while too little was seen to tell (docs/POINTER_DIAL_PLAN.md)."""
    if len(samples) < READING["dial_wheel_rest_min"]:
        return 0
    needle = np.array(sorted(samples)) / 10
    if needle[-1] - needle[0] < READING["dial_wheel_rest_span"]:
        return 0
    seen = np.array([samples[place] for place in sorted(samples)])
    middle = float(np.angle(np.exp(2j * np.pi * seen).mean()) / (2 * np.pi))  # -0.5 and 0.5 are one place
    beside = (seen - middle + 0.5) % 1 - 0.5
    if abs(np.polyfit(needle, beside, 1)[0]) > READING["dial_wheel_rest_slope"]:
        return 0
    if np.percentile(np.abs(beside - np.median(beside)), 90) > READING["dial_wheel_rest_spread"]:
        return 0
    rest = round((middle + float(np.median(beside))) * 10)
    return rest if abs(rest) <= READING["dial_wheel_rest_max"] else 0


class WheelReader:
    """Reads a mechanical counter wheel by wheel: one small ONNX model gives each wheel's position.

    ``image`` and ``box`` below: the frame and the region in it in pixels (no ``box``: the image
    is the region). Only a model with context (``WheelReaderSpec.context``) looks beyond the region.
    """

    def __init__(self, spec: WheelReaderSpec, model_path: Path):
        self.spec = spec
        self.session = cpu_session(model_path)
        # The cells, then (with context) the cells with their neighbours.
        self.input_names = [i.name for i in self.session.get_inputs()]
        # The first output is the positions; a later one (such as each cell's embedding) is not used yet.
        self.output_name = self.session.get_outputs()[0].name
        if len(self.input_names) != (2 if spec.context else 1):
            raise ValueError(f"Wheel reader {spec.id}: the model takes {len(self.input_names)} inputs")
        self._lock = threading.Lock()

    def inputs(
        self,
        image: Image.Image,
        digits: int,
        box: Pixels | None = None,
        wheel_boxes: Mapping[str, WheelBox] | None = None,
    ) -> list[np.ndarray]:
        """What the model is given: the cells, and with context the cells with their neighbours
        (each cells x height x width, 0..1)."""
        h = self.spec.cell_height
        out = [wheel_cells(image.crop(box) if box else image, digits, self.spec.cell_width, h, wheel_boxes)]
        if self.spec.context:
            whole = box or (0, 0, *image.size)
            out.append(
                wheel_context_cells(image, whole, digits, self.spec.context_width, h, self.spec.context, wheel_boxes)
            )
        return out

    def probabilities(
        self,
        image: Image.Image,
        digits: int,
        box: Pixels | None = None,
        wheel_boxes: Mapping[str, WheelBox] | None = None,
    ) -> np.ndarray:
        """The model's probability of every wheel's position (wheels x bins)."""
        inputs = self.inputs(image, digits, box, wheel_boxes)
        feed = {name: x[:, None] for name, x in zip(self.input_names, inputs, strict=True)}
        with self._lock:
            out = self.session.run([self.output_name], feed)
        logits = np.asarray(out[0], dtype=np.float64)
        logits -= logits.max(axis=1, keepdims=True)
        probs = np.exp(logits)
        return probs / probs.sum(axis=1, keepdims=True)

    @staticmethod
    def with_slack(probs: np.ndarray, slack: int | None = None) -> np.ndarray:
        """Log probabilities for decoding: a wheel at rest may sit a little off its digit."""
        slack = READING["wheel_slack_bins"] if slack is None else slack
        near = sum(np.roll(probs, s, axis=1) for s in range(-slack, slack + 1))
        return np.log(np.maximum(near, 1e-12))

    def positions(self, image: Image.Image, digits: int, box: Pixels | None = None) -> np.ndarray:
        """Log probabilities of every wheel's position (wheels x bins), as decoded."""
        return self.with_slack(self.probabilities(image, digits, box))

    def read_counter(
        self,
        image: Image.Image,
        digits: int,
        box: Pixels | None = None,
        needles: Sequence[dials.Needle] = (),
        wheel_boxes: Mapping[str, WheelBox] | None = None,
        ahead: tuple[int, int] | None = None,
        rest: int = 0,
    ) -> tuple[Text, Image.Image]:
        """Read ``digits`` wheels; returns the read and the cells used.

        The read is all the digits, the last wheel rounded to the nearest; with pointer dials
        (``needles``, as read by dials.read_needle, ×0.1 first) one more digit per dial, decoded
        together with the wheels (``wheel_decode``: the last wheel and the dials turn on with the
        dial to their right). A region drawn a little above or below the digits shifts every wheel
        alike, so a few common shifts are tried (each costs a little) and the most likely reading
        wins. The confidence is the spec's (``WheelReaderSpec.confidence``). ``details`` keeps how
        the value was found (``wheel_details``), so it can be checked without the model.

        A wheel says which digit it is on, but its tenth less exactly than a needle does (on real
        meters it lags the needle by a steady part of a digit, or stands on its digit until the
        dial is nearly round), so with dials the wheels count as ``dial_wheel_weights`` says and a
        needle is not pulled off its number. ``ahead``: how far the meter's last wheel may be ahead of
        its dial (``wheel_lead``; ``default_lead`` when None). ``rest``: how far beside its digit a
        last wheel that stands on it rests (``wheel_rest``), taken off before anything is decoded.
        """
        ahead = ahead or default_lead()
        rest = rest if needles else 0
        seen_probs = self.probabilities(image, digits, box, wheel_boxes)
        probs = seen_probs.copy()
        probs[digits - 1] = np.roll(probs[digits - 1], -rest)
        logp = self.with_slack(probs)
        extra = len(needles)
        bins = probs.shape[1]
        dial_probs = np.array([n.probs for n in needles]).reshape(extra, probs.shape[1])
        dial_logp = self.with_slack(dial_probs)
        links = ["step"] * (digits - 1) + ["smooth"] * extra
        best: tuple[float, float, list[int], int] | None = None
        shifts = range(-READING["wheel_max_shift_bins"], READING["wheel_max_shift_bins"] + 1)
        if extra:
            # The wheels at rest say how far the region is off, not the last one, which may be
            # turning: shifted to fit the needle, a wheel standing on 9 would pass for one on 8.8.
            # Nor a wheel whose right neighbour may be past 9: it may be turning with it (at 1291.998 the
            # 1 and the 9 before the last wheel are seen at 1.7 and 9.7, and once fitted to whole digits
            # pulled the shift that made the last wheel's 9.9 a 0.0: 1292.008). If every wheel may be, all count.
            tenth = bins // 10
            cost = READING["dial_wheel_fit_penalty"]
            turning = 9 * tenth - READING["wheel_max_shift_bins"]
            still = [k for k in range(digits - 1) if int(probs[k + 1].argmax()) < turning] or list(range(digits - 1))
            fit = {s: logp[still, s % tenth :: tenth].max(axis=1).sum() - cost * abs(s) for s in shifts}
            shifts = [max(shifts, key=lambda s: fit[s])]
        for shift in shifts:
            if extra:  # shifted before the weights: which place a position fits depends on its digit
                seen = np.log(np.maximum(np.roll(probs, -shift, axis=1) @ dial_wheel_weights(bins, ahead).T, 1e-12))
            else:
                seen = np.roll(logp, -shift, axis=1)
            rows = np.concatenate([seen, dial_logp])  # the dials are not shifted
            value, score, at = wheel_decode(rows, links)
            score -= READING["wheel_shift_penalty"] * abs(shift)
            if best is None or score > best[1]:
                best = (value, score, at, shift)
        assert best is not None
        value, score, at, shift = best
        if extra:
            shown, number = digits + extra, math.floor(value) % 10 ** (digits + extra)
        else:
            shown, number = digits, math.floor(value + 0.5) % 10**digits
        if extra:  # a wheel's share: all of it that fits where the value puts it, however it moves
            fits = dial_wheel_weights(bins, ahead) > 0
            fits = fits | np.roll(fits, READING["dial_wheel_ahead_bins"], axis=1)
            p = [float(probs[k, np.roll(fits[b], shift)].sum()) for k, b in enumerate(at[:digits])]
        else:
            p = self.wheel_p(probs, logp, at[:digits], shift)
        # A dial's share: its needle's probability near where the value puts it (a needle is never
        # as sharp as a wheel the model knows, so not its probability at one position; of a wide
        # pointer's two ends, the share of the end the value puts it at). The wheels' confidence
        # leaves the dials out of the score, the weakest dial is taken with it.
        near = np.arange(-READING["wheel_weakest_bins"], READING["wheel_weakest_bins"] + 1)
        dial_p = [
            min(1.0, float(dial_probs[k, (b + near) % bins].sum()) * needles[k].ends) for k, b in enumerate(at[digits:])
        ]
        # With dials, a wheel counts with all of it that fits where the value puts it (``p``): one
        # still on its digit while the dial is nearly round is where it may be, not unsure.
        if extra:
            wheel_score = sum(math.log(max(share, 1e-12)) for share in p)
        else:
            wheel_score = sum(float(logp[k, (b + shift) % bins]) for k, b in enumerate(at[:digits]))
        wheel_score -= READING["wheel_shift_penalty"] * abs(shift)
        confidence = self.confidence(wheel_score, p) * min(dial_p, default=1.0)
        if extra:
            # A needle says the last wheel's tenth, not its digit: one wheel torn between two digits
            # (a 0 that looks like a 6) is never hidden by the clear ones, whatever the reader's rule.
            confidence = min(confidence, *p)
        p += dial_p
        all_probs = np.concatenate([seen_probs, dial_probs])  # as seen in the image
        at = [*at[: digits - 1], at[digits - 1] + rest, *at[digits:]]
        details = wheel_details(all_probs, p, self.spec.confidence, value, score, at, shift, digits)
        if extra:
            details["ahead"] = list(ahead)
            details["rest"] = round(rest / 10, 1)
        for row, needle, b in zip(details["per_wheel"][digits:], needles, at[digits:], strict=True):
            row["needle"] = needle.position  # where the needle was found (None: no needle seen)
            if needle.ends == 2 and needle.position is not None:
                # A wide pointer: the end the value puts it at.
                other = (needle.position + 5) % 10
                row["needle"] = min(needle.position, other, key=lambda x: abs((x - b / 10 + 5) % 10 - 5))
            row["certainty"] = needle.certainty
        text = Text(f"{number:0{shown}d}", confidence, {"wheels": details})
        return text, self.cells_image(image, digits, box, [n.image for n in needles], wheel_boxes)

    def wheel_p(self, probs: np.ndarray, logp: np.ndarray, at: list[int], shift: int) -> list[float]:
        """Every wheel's probability at where the value puts it, as the confidence counts it:
        "mean" the decoder's (a little slack included), "weakest" the mass within
        ``wheel_weakest_bins``."""
        bins = probs.shape[1]
        if self.spec.confidence != "weakest":
            return [float(np.exp(logp[k, (b + shift) % bins])) for k, b in enumerate(at)]
        near = np.arange(-READING["wheel_weakest_bins"], READING["wheel_weakest_bins"] + 1)
        return [float(probs[k, (b + shift + near) % bins].sum()) for k, b in enumerate(at)]

    def confidence(self, score: float, p: list[float]) -> float:
        """How sure the read is, from the decoder's ``score`` and the wheels' ``wheel_p``: "mean"
        is the geometric mean of the wheels' decoded probabilities (the score, shift penalty
        included); "weakest" the smallest (one unclear wheel is not hidden by the clear ones)."""
        if self.spec.confidence != "weakest":
            return math.exp(score / max(1, len(p)))
        return min(p)

    def cells_image(
        self,
        image: Image.Image,
        digits: int,
        box: Pixels | None = None,
        dials: Sequence[Image.Image] = (),
        wheel_boxes: Mapping[str, WheelBox] | None = None,
    ) -> Image.Image:
        """The cells side by side as the model sees them (for the "what the reader saw" image):
        one wheel per field, so a region that cuts the wheels wrong shows. A model with context
        also sees the neighbours around each cell; they are left out here, as they would look
        like every wheel twice. Pointer dials follow, each with the needle that was found drawn on it."""
        crop = image.crop(box) if box else image
        cells = (wheel_cells(crop, digits, self.spec.cell_width, self.spec.cell_height, wheel_boxes) * 255).astype(
            np.uint8
        )
        gap = 2
        h, w = cells.shape[1:]
        line = Image.new("L", (len(cells) * (w + gap) - gap, h), 255)
        for i, cell in enumerate(cells):
            line.paste(Image.fromarray(cell), (i * (w + gap), 0))
        picture = line.resize((line.width * 2, h * 2), Image.Resampling.NEAREST).convert("RGB")
        if not dials:
            return picture
        side = picture.height
        out = Image.new("RGB", (picture.width + len(dials) * (side + 6), side), (255, 255, 255))
        out.paste(picture, (0, 0))
        for i, dial in enumerate(dials):
            out.paste(dial.convert("RGB").resize((side, side)), (picture.width + 6 + i * (side + 6), 0))
        return out


# --- interpretation -------------------------------------------------------------------------------


def same_precision(published: str | None, settings: dict) -> bool:
    """Whether a published value has the decimals the sensor reads now (not: dials were added since)."""
    return published is None or len(published.partition(".")[2]) == value_decimals(settings)


def settle_turning_wheel(text: Text, last: float | None, settings: dict) -> Text:
    """A counter with pointer dials whose last wheel stands on a whole digit while the ×0.1 dial is
    nearly round: the value closest to the ``last`` one.

    One picture can not tell these apart: a clean 8 with the dial at 9.9 is 7.99 on a meter whose
    wheel gets there early, and 8.99 on one whose wheel stands on its digit until the dial is round.
    Without a last value the reading stays, as unsure (READING["dial_wheel_undecided_score"]).
    """
    extra = extra_digits(settings)
    found = text.details or {}
    wheels = found.get("wheels")
    if not extra or not wheels or not text.text.isdigit():
        return text
    digits = int(settings["digits"])
    number = int(text.text)
    unit = 10**extra
    tenth = (number // (unit // 10)) % 10
    seen = last_wheel_seen(wheels, digits)
    digit = round(seen / 10)
    if tenth < READING["dial_wheel_exact_from"] or abs(seen - digit * 10) > READING["wheel_slack_bins"]:
        return text
    shown = (number // unit) % 10
    if shown == digit % 10:
        other = number - unit
    elif shown == (digit - 1) % 10:
        other = number + unit
    else:
        return text
    if last is None:
        return replace(text, score=min(text.score, READING["dial_wheel_undecided_score"]))
    if other < 0 or other >= 10 ** (digits + extra):
        return text
    steps = round(last * 10 ** value_decimals(settings))  # the last value in steps of the last digit
    if abs(other - steps) >= abs(number - steps):
        return text
    # A counter does not go down: never lower it to below the last value (a tenth of a wheel's
    # digit under it: the needles jitter). A last value held back by the limit is not pulled further.
    if other < number and other < steps - unit // 10:
        return text
    details = {**wheels, "value": round(wheels["value"] + other - number, 1), "by_last_value": True}
    return replace(text, text=f"{other:0{digits + extra}d}", details={**found, "wheels": details})


def gauge_text(needle: dials.Needle, reading: dict) -> Text:
    """A gauge's needle as a reading (``"gauge"`` display): the value it points at on its scale
    (``reading["gauge"]``) as the text, how sure as the score. Its details say where the needle points
    (``needle``: degrees clockwise from the top) and whether that is off the scale (``off_scale``);
    no text without a needle, off the scale or without marks."""
    gauge = reading.get("gauge") or {}
    details: dict = {"reader": "gauge", "needle": None, "certainty": needle.certainty}
    if needle.position is None:
        return Text("", 0.0, details)
    angle = round(needle.position * 36, 1)
    value, off_scale = dials.gauge_value(angle, gauge)
    details.update(needle=angle, off_scale=off_scale)
    if value is None:
        return Text("", needle.certainty if off_scale else 0.0, details)
    return Text(f"{value:.{value_decimals(reading)}f}", needle.certainty, details)


def parse(text: str, settings: dict) -> float | None:
    """The number a reading stands for, or None when there is none.

    Only digits count: dots and commas read on the display are ignored and the configured
    number of decimals decides where the decimal point is (a stray dot is a common misread).
    ``time_left`` reads "h:mm" (or plain minutes) and returns minutes.
    """
    if settings["mode"] == "time_left":
        if ":" in text:
            hours, _, minutes = text.rpartition(":")
            h, m = re.sub(r"\D", "", hours), re.sub(r"\D", "", minutes)
            if not m or len(m) > 2 or int(m) > 59:
                return None
            return float(int(h or 0) * 60 + int(m))
        digits = re.sub(r"\D", "", text)
        return float(int(digits)) if digits else None
    digits = re.sub(r"\D", "", text)
    if not digits:
        return None
    number = int(digits) / 10 ** value_decimals(settings)
    # A gauge's value below zero (a vacuum gauge, a frost thermometer) is written with its minus sign. A
    # display's "-" before the digits is not taken as one: a lit border or a stray segment reads as it.
    return -number if settings.get("display") == "gauge" and text.lstrip().startswith("-") else number


def right_value(text: str, settings: dict) -> float | None:
    """The value someone typed as the right one, or None when it is not a number.

    With a decimal point or comma it is taken as written ("629.558", "629,558"); digits only are
    taken the way the meter shows them, with the sensor's decimals placed like the reader does
    ("0629558" → 629.558). Time left: minutes or "h:mm".
    """
    text = text.strip()
    if settings["mode"] == "time_left":
        return parse(text, settings) if re.fullmatch(r"\d+(:\d{1,2})?", text) else None
    if re.fullmatch(r"\d+", text):
        return parse(text, settings)
    try:
        return float(text.replace(",", "."))
    except ValueError:
        return None


def digit_count(text: str) -> int:
    return len(re.sub(r"\D", "", text))


def wrong_digit_count(text: str, settings: dict) -> bool:
    """A mechanical counter always shows all its wheels (and reads its extra digits): any other
    number of digits is a misread."""
    return settings["display"] == "counter" and digit_count(text) != int(settings["digits"]) + extra_digits(settings)


def implausible(value: float, last: float | None, settings: dict, limit: float | None = None) -> str | None:
    """Why a new value can not be right compared with the last accepted one, or None.

    A counter may go up by ``limit`` at most (change_limit.limit; None: no limit), any other
    value change by ``max_step`` either way (0: no limit)."""
    if last is None:
        return None
    if settings["mode"] == "counter":
        if value < last:
            return "went down"
        step = limit or 0.0
    else:
        step = float(settings["max_step"])
    if step and abs(value - last) > step:
        return "changed too much"
    return None


def settling(value: float | None, last: float | None, settings: dict) -> bool:
    """Whether a counter read just below its value: the last wheel turning.

    A wheel between two digits is read as the one or the other; once the higher one was published,
    every right reading until the counter gets there is one step lower. Such a reading keeps the
    value without counting as rejected, so it neither floods the review queue nor the statistics.
    One step of its last digit; with extra digits (pointer dials), whose
    last digit jitters, up to ``READING["settle_steps_fine"]`` steps.
    """
    if settings["mode"] != "counter" or value is None or last is None:
        return False
    step = 10 ** -value_decimals(settings)
    steps = (last - value) / step
    most = READING["settle_steps_fine"] if extra_digits(settings) else 1
    return 1 - 1e-3 < steps < most + 1e-3


def problem_key(reason: str | None) -> str:
    """The "problem" entity's state: "ok", or why the reading was rejected as a key ("went_down")."""
    return "ok" if reason is None else reason.replace(" ", "_")


def accepted_share(reads: deque[tuple[float, bool]], now: float, window_s: float) -> float | None:
    """Share of accepted readings (in %) among ``reads`` ((time, accepted) pairs) of the last window.

    Drops the older pairs from ``reads`` (a deque).
    """
    while reads and reads[0][0] < now - window_s:
        reads.popleft()
    if not reads:
        return None
    return round(100 * sum(1 for _, ok in reads if ok) / len(reads), 1)


def counter_rate(samples: deque[tuple[float, float]], now: float, window_s: float, min_span_s: float) -> float | None:
    """How fast a counter goes up, per hour, over about the last window.

    ``samples`` (a deque of (time, accepted value)) is trimmed to the samples inside the window
    plus the last one before it, which anchors the start: with readings far apart (a sensor that
    only checks when triggered) that gives the average since the previous reading.
    """
    while len(samples) > 1 and samples[1][0] <= now - window_s:
        samples.popleft()
    if len(samples) < 2:
        return None
    (t0, v0), (t1, v1) = samples[0], samples[-1]
    if t1 - t0 < min_span_s:
        return None
    return max(0.0, (v1 - v0) * 3600 / (t1 - t0))


def format_flow(per: float) -> str:
    """A turning dial's flow as published: three significant digits, never in exponent form, and
    "0" when it stands still (sent once, not at every check)."""
    if per <= 0:
        return "0"
    decimals = max(0, 2 - math.floor(math.log10(per)))
    return f"{per:.{decimals}f}"


def running(flow: str | None) -> bool:
    """Whether a turning dial's published flow says it turns."""
    try:
        return flow is not None and float(flow) > 0
    except ValueError:
        return False


def format_value(value: float | None, settings: dict) -> str | None:
    """Value as published: fixed decimals for numbers, whole minutes for time left."""
    if value is None:
        return None
    if settings["mode"] == "time_left":
        return str(int(value))
    return f"{value:.{value_decimals(settings)}f}"
