"""After a rejected reading a sensor can take one more picture soon (triggers.retry_rejected,
engine/logic.py retry_at), instead of waiting for the next regular check."""

import asyncio
import io
import time
from unittest.mock import AsyncMock, patch

import pytest
from PIL import Image
from pydantic import ValidationError

from visionstate import readers
from visionstate.api.common import Triggers
from visionstate.engine.logic import next_check_at, retry_at
from visionstate.settings import TRIGGER_DEFAULTS, merge_reading, merge_triggers
from visionstate.sources import SourceError

from .test_engine_loops import add_sensor, runtime  # noqa: F401 - the fixture

ON = merge_triggers({"retry_rejected": True, "retry_after_s": 60})
GOOD, BAD = ("12345", 0.95), ("12345", 0.3)
COUNTER = {"mode": "counter", "display": "lcd", "decimals": 0, "change_limit": "none"}


def jpeg() -> bytes:
    data = io.BytesIO()
    Image.new("RGB", (64, 32)).save(data, "JPEG")
    return data.getvalue()


def checks(
    rt, reads: list, triggers: dict | None, reading: dict | None = None, trigger_before: tuple[int, ...] = ()
) -> list[float]:
    """Run one check per entry of ``reads`` (what is read, or the camera's error), each at the moment it
    is due, and say after each in how many seconds the next one is (the sensor's interval is 600 s).
    A trigger starts its quick checks right before the checks in ``trigger_before`` (the first is 0)."""
    sensor_id = add_sensor(rt, "reading", merge_reading(reading or COUNTER))
    cfg = rt.load_sensor(sensor_id)
    cfg.interval_s, cfg.triggers = 600.0, merge_triggers(triggers)
    rt._send, rt.publish_review_count = AsyncMock(), AsyncMock()
    clock = [time.time()]
    due = []

    async def run():
        live = rt.live_state(sensor_id)
        for number, read in enumerate(reads):
            if number in trigger_before:
                rt.start_burst(cfg, "entity", "a door")
            if isinstance(read, Exception):
                rt._grab_for_check = AsyncMock(side_effect=read)
            else:
                rt._grab_for_check = AsyncMock(return_value=("f", jpeg(), None))
                rt.read_number = AsyncMock(return_value=(readers.Text(*read, {}), Image.new("RGB", (8, 8))))
            await rt.run_once(cfg)
            ran = clock[0]
            while (at := next_check_at(cfg, live, clock[0])[0]) > clock[0]:
                clock[0] = at  # as the sensor's loop: it looks again when it wakes up (quick checks may be over)
                if at == float("inf"):
                    break
            due.append(round(clock[0] - ran, 1))

    with patch("time.time", lambda: clock[0]):
        asyncio.run(run())
    return due


def test_a_rejected_reading_gets_one_other_picture():
    assert retry_at(ON, "unsure", False, 100) == 160
    assert retry_at(ON, "went down", False, 100) == 160
    assert retry_at(ON, None, False, 100) == 0  # accepted
    assert retry_at(ON, "unsure", True, 100) == 0  # that was the other picture
    assert retry_at(merge_triggers(None), "unsure", False, 100) == 0  # off unless chosen


def test_the_other_picture_waits_for_the_quick_checks():
    assert retry_at(ON, "unsure", False, 100, burst_end=130) == 160  # over by then
    assert retry_at(ON, "unsure", False, 100, burst_end=190) == 190
    assert retry_at(ON, None, False, 100, burst_end=190) == 0


def test_the_other_picture_comes_once_per_rejected_reading(runtime):  # noqa: F811
    due = checks(runtime, [GOOD, BAD, BAD, BAD, GOOD, BAD, GOOD], {"retry_rejected": True, "retry_after_s": 60})
    #             accepted, rejected, its retry too, the regular check again, its retry is right, ...
    assert due == [600, 60, 600, 60, 600, 60, 600]


def test_it_is_off_unless_chosen(runtime):  # noqa: F811
    assert checks(runtime, [GOOD, BAD, BAD], None) == [600, 600, 600]


def test_without_a_regular_check_it_still_looks_again(runtime):  # noqa: F811
    due = checks(runtime, [BAD, GOOD], {"regular": False, "retry_rejected": True, "retry_after_s": 30})
    assert due[0] == 30 and due[1] == float("inf")


QUICK = {"retry_rejected": True, "retry_after_s": 60, "burst_interval_s": 10, "burst_duration_s": 30}


@pytest.mark.parametrize("quick", [2, 3])
def test_the_last_quick_check_rejected_still_gets_its_other_picture(runtime, quick):  # noqa: F811
    """A quick check counted as the other picture of the one before, so after the last one there could be none."""
    triggers = {**QUICK, "burst_duration_s": 10 * quick}
    due = checks(runtime, [BAD] * quick + [BAD, GOOD], triggers, trigger_before=(0,))
    # the quick checks, the other picture 60 s after the last, then the regular check again
    assert due == [10] * (quick - 1) + [60, 600, 600]


def test_no_other_picture_when_the_last_quick_check_was_read(runtime):  # noqa: F811
    assert checks(runtime, [BAD, BAD, GOOD], QUICK, trigger_before=(0,)) == [10, 10, 600]


def test_a_quick_check_without_a_frame_leaves_the_other_picture_standing(runtime):  # noqa: F811
    away = SourceError("no answer")
    due = checks(runtime, [BAD, BAD, away, GOOD], QUICK, trigger_before=(0,))
    assert due == [10, 10, 50, 600]  # 60 s after the last rejected reading


def test_a_short_wait_does_not_add_checks_to_the_quick_ones(runtime):  # noqa: F811
    due = checks(runtime, [BAD, BAD, BAD, BAD], {**QUICK, "retry_after_s": 5}, trigger_before=(0,))
    assert due == [10, 10, 10, 600]  # at 30 s, when they are over


def test_a_trigger_when_the_other_picture_is_due(runtime):  # noqa: F811
    """The check is the trigger's first quick one then, so the other picture still comes after them."""
    away = SourceError("no answer")
    due = checks(runtime, [BAD, BAD, away, away, GOOD], QUICK, trigger_before=(1,))
    assert due == [60, 10, 10, 40, 600]


def test_a_camera_that_is_away_is_not_asked_without_a_pause(runtime):  # noqa: F811
    """The moment of the other picture passed while the camera gave none: it stayed the next one due,
    so the sensor asked again at once, over and over, until the camera was back."""
    due = checks(runtime, [BAD, SourceError("no answer"), GOOD], {"retry_rejected": True, "retry_after_s": 60})
    assert due == [60, 600, 600]


def test_a_missing_object_and_a_camera_that_goes_away(runtime):  # noqa: F811
    """The same for an object that went missing just before the camera did (DETECTION["recheck_s"])."""
    sensor_id = add_sensor(runtime, "objects")
    cfg = runtime.load_sensor(sensor_id)
    cfg.interval_s = 600.0
    runtime._send = AsyncMock()
    runtime._grab_for_check = AsyncMock(side_effect=SourceError("no answer"))

    async def run() -> float:
        live = runtime.live_state(sensor_id)
        live.recheck_at = time.time() - 0.01
        await runtime.run_once(cfg)
        return next_check_at(cfg, live, time.time())[0] - time.time()

    assert asyncio.run(run()) > 590


def test_a_turning_dial_is_read_often_while_it_moves_instead(runtime):  # noqa: F811
    dial = {"mode": "flow", "display": "dial", "unit": "ft³", "per_turn": 2.0}
    due = checks(runtime, [("", 0.0)], {"retry_rejected": True, "retry_after_s": 60}, dial)
    assert due == [600]


def test_the_wait_has_limits():
    assert Triggers().retry_rejected is TRIGGER_DEFAULTS["retry_rejected"] is False
    assert Triggers(retry_rejected=True, retry_after_s=30).retry_after_s == 30
    for wrong in (0, 4, 601):
        with pytest.raises(ValidationError):
            Triggers(retry_after_s=wrong)
