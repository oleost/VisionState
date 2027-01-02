"""Pure decisions of the engine (no I/O): object tracks, review and its reminder, triggers, when
to check next, and when a sound is heard."""

from __future__ import annotations

import math
import zlib

from .. import detectors, imaging, plates, readers, teach
from ..settings import DETECTION, FACES, PLATES, RUNTIME, SOUND, TEACH, VEHICLE_CLASSES
from .state import FaceBurst, LiveState, ObjectTrack, SensorConfig, SoundTrack


def review_reason(
    rules: dict,
    confidence: float,
    threshold: float,
    recent_changes: int,
    seconds_since_flag: float,
    roll: float,
) -> str | None:
    """Decide whether a frame should go to the review queue, and why (rules: see merge_review)."""
    if not rules["enabled"] or seconds_since_flag < rules["cooldown_s"]:
        return None
    # Frames below the reporting threshold (reported as unknown) always qualify.
    if confidence < max(rules["below"], threshold):
        return "low_confidence"
    if recent_changes >= rules["flip_limit"]:
        return "flip"
    if roll < rules["spot_rate"]:
        return "spot_check"
    return None


DAY_S = 86_400


def reminder_action(
    rules: dict, waiting: int, oldest_age_s: float | None, sent_at: float | None, now: float
) -> str | None:
    """What the review reminder does now (rules: see merge_reminder): "send", "clear" or nothing.

    It is due while at least ``min_items`` frames wait and the oldest has waited ``after_days``.
    One reminder per round (``sent_at``: when this round's last one went out); again after
    ``repeat_days`` only when ``repeat`` is on. The round ends — and the notification is cleared —
    as soon as it is no longer due (the queue was handled, or reminders were turned off).
    """
    due = (
        rules["enabled"]
        and waiting >= rules["min_items"]
        and oldest_age_s is not None
        and oldest_age_s >= rules["after_days"] * DAY_S
    )
    if not due:
        return "clear" if sent_at is not None else None
    if sent_at is None or (rules["repeat"] and now - sent_at >= rules["repeat_days"] * DAY_S):
        return "send"
    return None


def reminder_text(waiting: int, oldest_age_s: float) -> str:
    """The reminder's message: how many frames wait and for how long the oldest has."""
    if waiting == 0:  # only a test sends it then
        return "No frames are waiting for review in VisionState right now."
    days = int(oldest_age_s // DAY_S)
    since = f"{days} day{'' if days == 1 else 's'}"
    if waiting == 1:
        return f"There is 1 frame waiting for review in VisionState, for {since}."
    return f"There are {waiting} frames waiting for review in VisionState, the oldest for {since}."


def update_tracks(
    tracks: dict[str, ObjectTrack],
    detections: list[dict],
    classes: list[str],
    required: int,
    clear_after_s: float,
    now: float,
) -> list[str]:
    """Advance each class after one check; returns the classes that switched on or off.

    An object switches on after ``required`` checks in a row with it present, and off once it
    has been missing for ``DETECTION["clear_misses"]`` checks in a row and ``clear_after_s``
    seconds, so a person turning around or one missed check does not make it flicker. A box that
    may be an own label (``ask``, see teach.apply) counts neither way for that label: unsure, it
    keeps what was published. ``classes`` may hold own labels too; filtered boxes count for nothing.
    """
    changed = []
    for key in classes:
        track = tracks.setdefault(key, ObjectTrack())
        found = [d for d in detections if teach.counts_for(d, key)]
        track.score = max((d["score"] for d in found), default=0.0)
        if found:
            track.streak += 1
            track.misses = 0
            track.last_seen = now
            if track.on or track.streak >= required:
                if not track.on:
                    changed.append(key)
                track.on, track.count = True, len(found)
        elif any(teach.unsure_for(d, key) for d in detections):
            track.streak = 0  # neither here nor gone: keep what was published
        else:
            track.streak = 0
            track.misses += 1
            gone = now - track.last_seen >= clear_after_s and track.misses >= DETECTION["clear_misses"]
            if track.on and gone:
                track.on, track.count = False, 0
                changed.append(key)
    for key in [k for k in tracks if k not in classes]:
        del tracks[key]
    return changed


def filter_detections(
    found: list[detectors.Detection],
    analysed: imaging.Box,
    roi: dict | None,
    objects: dict,
    all_classes: bool = False,
) -> list[dict]:
    """Map detections from the analysed box to the whole frame and keep the ones that count.

    An object counts when its bottom centre (where a person or car stands) lies inside the
    region, it is big enough (share of the region's area) and its class is selected.
    """
    x1, y1, x2, y2 = analysed
    aw, ah = x2 - x1, y2 - y1
    rx1, ry1, rx2, ry2 = imaging.region_box(roi)
    region_area = (rx2 - rx1) * (ry2 - ry1)
    classes = set(objects["classes"])
    result = []
    for det in found:
        if not all_classes and det.key not in classes:
            continue
        bx1, by1, bx2, by2 = det.box
        box = (x1 + bx1 * aw, y1 + by1 * ah, x1 + bx2 * aw, y1 + by2 * ah)
        if (box[2] - box[0]) * (box[3] - box[1]) < objects["min_size"] * region_area:
            continue
        if not imaging.in_region((box[0] + box[2]) / 2, box[3], roi):
            continue
        result.append({"key": det.key, "score": round(det.score, 4), "box": [round(v, 4) for v in box]})
    return result


def entity_triggers(triggers: dict, entity_id: str, new: str | None) -> bool:
    """Whether this state change of a trigger entity starts a check (see TRIGGER_DEFAULTS["only_states"])."""
    wanted = triggers["only_states"].get(entity_id)
    return not wanted or (new or "").strip().lower() == wanted.strip().lower()


def aligned(after: float, every: float, source: str) -> float:
    """``after + every`` moved back to the moment sensors on the camera ``source`` have in common at
    this pace: multiples of it from a point of its own, so that 30 s and 60 s meet and cameras do not
    all fall together. Never later than the pace asks for (plus the slack of a late wake-up), never
    at or before ``after``: a sensor checked in between just comes round a little sooner."""
    offset = zlib.crc32(source.encode()) % 3600
    slack = min(RUNTIME["shared_frame_slack_s"], every / 4)
    moment = offset + math.floor((after + every + slack - offset) / every) * every
    return moment if moment > after else moment + every


def next_check_at(cfg: SensorConfig, live: LiveState, now: float) -> tuple[float, str]:
    """When the sensor loop should wake up next, and whether that is a full check or a cheap probe."""
    if live.last_run is None:
        return now, "full"
    pace = burst_pace(cfg.triggers["burst_interval_s"], live, now, cfg.face_burst_on, cfg.plate_burst_on)
    if pace is not None:
        full_at = live.last_run + pace
    elif cfg.triggers["regular"]:
        # Counted from the last check, whatever caused it: frequent triggers postpone it.
        full_at = live.last_run + cfg.interval_s
        if live.shares_camera:
            full_at = aligned(live.last_run, cfg.interval_s, cfg.source)
    else:
        full_at = math.inf  # only triggers
    if live.recheck_at and live.recheck_at < full_at:
        # An object went missing (DETECTION["recheck_s"]) or a reading was rejected (retry_at): look again soon.
        full_at = live.recheck_at
    if cfg.triggers["change_detection"]:
        every, since = cfg.triggers["change_interval_s"], max(live.last_run, live.last_probe)
        probe_at = aligned(since, every, cfg.source) if live.shares_camera else since + every
        if probe_at < full_at:
            return probe_at, "probe"
    return full_at, "full"


def retry_at(triggers: dict, reason: str | None, retried: bool, now: float, burst_end: float = 0.0) -> float:
    """When to take another picture after a reading (0: at the next regular check): once after a
    rejected one (``reason``), when the sensor is set to (triggers.retry_rejected). ``retried``: this
    reading was that other picture, so a meter nobody can read is not asked twice as often for ever.
    ``burst_end``: until when quick checks run (burst_until): the other picture waits for their end."""
    if reason is None or retried or not triggers["retry_rejected"]:
        return 0.0
    return max(now + float(triggers["retry_after_s"]), burst_end)


def burst_pace(
    trigger_interval: float, live: LiveState, now: float, faces: bool = True, plates: bool = True
) -> float | None:
    """Seconds between checks while a burst runs (a trigger's, every ``trigger_interval``; looking
    for a face; reading a plate), or None. ``faces`` / ``plates``: whether the sensor checks more
    often for them (SensorConfig.face_burst_on, plate_burst_on): a face burst of a sensor that does
    not still follows the visit (what to ask about when it ends), without the extra checks."""
    paces = [trigger_interval] if now < live.burst_until else []
    if faces and now < live.face_burst.until:
        paces.append(FACES["burst_interval_s"])
    if plates and now < live.plate_burst_until:
        paces.append(PLATES["burst_interval_s"])
    return min(paces) if paces else None


def burst_until(live: LiveState, faces: bool = True, plates: bool = True) -> float:
    """Until when a burst of checks runs (a trigger's, looking for a face, reading a plate; see burst_pace)."""
    return max(live.burst_until, live.face_burst.until if faces else 0.0, live.plate_burst_until if plates else 0.0)


def in_burst(live: LiveState, now: float, faces: bool = True, plates: bool = True) -> bool:
    """Whether any burst of checks runs (see burst_until)."""
    return now < burst_until(live, faces, plates)


def steer_plate_burst(
    until: float, found: list[dict], seen: list[tuple[list[float], float]], now: float, frame: tuple[int, int]
) -> float:
    """After a check of a sensor that reads plates: until when to check every
    PLATES["burst_interval_s"]. A vehicle not named surely by its plate where no vehicle was in
    the last PLATES["burst_seen_s"] (``seen``: the vehicle boxes of the checks and when, kept up to
    date here; the same place: teach.box_iou) came or moved, and holds it PLATES["burst_hold_s"]
    longer: a car turning in shows its plate for a few seconds only, maybe between two regular
    checks, and a small change far away does not trigger a burst of its own. A parked car does
    not, nor one the detector finds only now and then (half hidden behind another), nor one too
    far for its plate to be read (plates.readable in a frame of ``frame`` pixels: cars passing on
    a road); a burst ends when every vehicle is named surely."""
    vehicles = [
        d for d in found if d["key"] in VEHICLE_CLASSES and not d.get("filtered") and plates.readable(d["box"], frame)
    ]

    def known(box: list[float]) -> bool:
        return any(teach.box_iou(b, box) >= TEACH["keep_iou"] for b, _ in seen)

    seen[:] = [(b, at) for b, at in seen if now - at <= PLATES["burst_seen_s"]]
    moving = [d for d in vehicles if not _named_by_plate(d) and not known(d["box"])]
    seen[:] = [(b, at) for b, at in seen if not any(teach.box_iou(b, d["box"]) >= TEACH["keep_iou"] for d in vehicles)]
    seen.extend((list(d["box"]), now) for d in vehicles)
    if all(_named_by_plate(d) for d in vehicles):
        return 0.0
    return max(until, now + PLATES["burst_hold_s"]) if moving else until


def follow_plate_burst(live: LiveState, found: list[dict], now: float, frame: tuple[int, int]) -> bool:
    """After a check of a sensor that reads plates: start, hold or end its burst
    (steer_plate_burst). A burst lasts PLATES["burst_max_s"] at most, and then none comes for
    PLATES["burst_seen_s"]: vehicles moving about all the time (a busy road in view) must not keep
    the sensor checking every second. True: a burst started."""
    running = live.plate_burst_until > now
    until = steer_plate_burst(live.plate_burst_until, found, live.vehicles_seen, now, frame)
    started = False
    if not running and until > now:
        if now < live.plate_burst_rest_until:
            until = 0.0
        else:
            live.plate_burst_started, started = now, True
    elif until > now and now - live.plate_burst_started > PLATES["burst_max_s"]:
        until, live.plate_burst_rest_until = 0.0, now + PLATES["burst_seen_s"]
    live.plate_burst_until = until
    return started


def _named_by_plate(det: dict) -> bool:
    plate = det.get("plate") or {}
    return plate.get("state") == "match" and bool(plate.get("sure"))


def steer_face_burst(burst: FaceBurst, found: list[dict], now: float) -> str | None:
    """After a check of a sensor that recognises faces: start or end looking for a face more
    often while a person is there (FACES["burst_*"]). Returns "start" or "stop" when that changes."""
    people = [d for d in found if d["key"] == "person" and not d.get("filtered")]
    if not people:
        burst.absent += 1
        if burst.absent >= FACES["burst_absent_checks"]:
            burst.spent, burst.low_height = False, 0.0  # gone: the next visit gets a burst of its own
            return _end_face_burst(burst, spent=False)
        return None
    burst.absent = 0
    unnamed = [d for d in people if (d.get("face") or {}).get("state") != "match"]
    height = max(d["box"][3] - d["box"][1] for d in people)
    width = max(float((d.get("face") or {}).get("face_px") or 0) for d in people)
    if burst.until == 0.0:
        if burst.spent:
            # Spent on this visit, unless they come clearly closer than they have been since:
            # someone who walked out with their back to the camera and turns to come back.
            again = burst.low_height > 0 and height >= burst.low_height * FACES["burst_again_closer"]
            burst.low_height = min(burst.low_height, height) if burst.low_height else height
            if not (again and unnamed):
                return None
        if not unnamed:
            return None
        burst.until, burst.idle, burst.best_height, burst.best_face = now + FACES["burst_max_s"], 0, height, width
        burst.started, burst.low_height, burst.last_height = now, 0.0, height
        return "start"
    if not unnamed or now >= burst.until:
        burst.low_height = height
        return _end_face_burst(burst, spent=True)  # everyone named, or the time is up
    usable = any((d.get("face") or {}).get("box") and not (d.get("face") or {}).get("problem") for d in unnamed)
    closer = height > burst.best_height * FACES["burst_progress"] or width > burst.best_face * FACES["burst_progress"]
    # Walking away (the box shrinking) is no reason to stop: they may turn and come back.
    away = height * FACES["burst_progress"] < burst.last_height
    burst.idle = 0 if usable or closer or away else burst.idle + 1
    burst.last_height = height
    burst.best_height, burst.best_face = max(burst.best_height, height), max(burst.best_face, width)
    if burst.idle >= FACES["burst_idle_checks"]:
        burst.low_height = height
        return _end_face_burst(burst, spent=True)  # standing turned away, or no face to be had
    return None


def _end_face_burst(burst: FaceBurst, spent: bool) -> str | None:
    running = burst.until > 0.0
    burst.until, burst.idle = 0.0, 0
    burst.spent = burst.spent or spent
    return "stop" if running else None


def reading_verdict(
    text: readers.Text,
    value: float | None,
    last: float | None,
    threshold: float,
    settings: dict,
    limit: float | None = None,
) -> tuple[str | None, bool]:
    """Whether a reading is rejected, and why (None: accepted), and whether it is "settling".

    Rejected: nothing read, another number of digits than the counter has wheels, too unsure,
    or implausible next to the ``last`` published value (see readers.implausible; ``limit``: how
    much a counter may go up, change_limit.limit). Settling: one
    step below the last value, the last wheel of a counter turning; the value stays, but that is
    no rejection.
    """
    if (text.details or {}).get("off_scale"):
        return "off scale", False  # a gauge's needle in the gap between the ends of its scale
    if value is None:
        return "nothing read", False
    if readers.wrong_digit_count(text.text, settings):
        return "wrong digit count", False
    if text.score < threshold:
        return "unsure", False
    reason = readers.implausible(value, last, settings, limit)
    if reason == "went down" and readers.settling(value, last, settings):
        return None, True
    return reason, False


def trigger_for_ha(trigger: dict | None) -> dict | None:
    """What started the last check (LiveState.last_trigger) as Home Assistant gets it: without its
    time, and a change without how much of the region changed. Home Assistant stores every change of
    an entity's attributes as a new row; these would change at every trigger (docs/SCOPE.md §8)."""
    if trigger is None:
        return None
    detail = "the region changed" if trigger["source"] == "change" else trigger["detail"]
    return {"source": trigger["source"], "detail": detail}


def percent(share: float) -> str:
    """A confidence for Home Assistant, in whole percent: a value that changes at every check
    makes Home Assistant store the entity's state again each time."""
    return f"{share * 100:.0f}"


def hear(track: SoundTrack, score: float, threshold: float, now: float, clear_after_s: float) -> bool:
    """One window of a sound: is it heard now? Returns whether that changed (``track.on``).

    Heard once its score passed ``threshold`` in SOUND["on_windows"] of the last SOUND["of_windows"]
    windows (one loud window of something else is no alarm). While heard, a window above the lower
    threshold (SOUND["off_share"] of it) keeps it heard; it goes off when none was for ``clear_after_s``
    (a smoke alarm pauses between its beeps, a dog between barks)."""
    track.score = score
    track.recent.append(score >= threshold)
    if track.on:
        if score >= threshold * SOUND["off_share"]:
            track.last_heard = now
            track.best = max(track.best, score)
        if now - track.last_heard >= clear_after_s:
            track.on = False
            track.recent.clear()
            return True
        return False
    if sum(track.recent) >= SOUND["on_windows"]:
        track.on, track.last_heard, track.best = True, now, score
        return True
    return False
