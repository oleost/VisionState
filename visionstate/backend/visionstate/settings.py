"""Runtime configuration.

Every tunable default of the backend lives in this module. Other modules import
these values instead of repeating literals, so behaviour can be changed in one place.
"""

from __future__ import annotations

import ipaddress
import json
import os
from dataclasses import dataclass
from pathlib import Path

VERSION = os.environ.get("VISIONSTATE_VERSION", "dev")
APP_SLUG = "visionstate"

# --- Sensor behaviour -------------------------------------------------------

SENSOR_DEFAULTS = {
    "interval_s": 10.0,  # seconds between classifications
    "threshold": 0.70,  # below this confidence the sensor reports UNKNOWN_STATE
    "debounce": 2,  # consecutive matching results required before the state changes
}
SENSOR_LIMITS = {
    "interval_s": (1.0, 3600.0),
    "threshold": (0.0, 1.0),
    "debounce": (1, 20),
}
UNKNOWN_STATE = "unknown"

# --- Sensor kinds ---------------------------------------------------------------------
#
# "single_state": learns the user's own states from labelled examples (one state at a time).
# "objects": finds common objects (people, cars, animals …) with a pretrained detector, no training.
# "sound": hears sounds in a stream (sirens, alarms, a dog; own sounds taught from clips).
# The kind is chosen when the sensor is created and never changes.

KIND_STATES = "single_state"
KIND_OBJECTS = "objects"
KIND_READING = "reading"  # a number read from a display or counter (OCR), no training
KIND_SOUND = "sound"  # sounds heard in a stream's audio (docs/SOUND_PLAN.md)
SENSOR_KINDS = (KIND_STATES, KIND_OBJECTS, KIND_READING, KIND_SOUND)

# Object sensors reuse threshold ("minimum confidence") and debounce ("detections in a row
# before on"), with their own defaults. Limits are the same as in SENSOR_LIMITS.
OBJECT_SENSOR_DEFAULTS = {
    "interval_s": 10.0,
    "threshold": 0.60,  # weak false detections cluster around 0.5-0.55
    "debounce": 1,
}
OBJECT_DEFAULTS = {
    "classes": ["person"],
    "min_size": 0.0,  # smallest box, as a share of the region's area (0 = any size)
    "clear_after_s": 30.0,  # an object stays "detected" this long after it was last seen
    "use_taught": True,  # compare boxes with what the user taught (see TEACH); off = the detector alone
    # The user's own labels, each a kind of one of the classes: [{"key", "name", "parent"}], e.g.
    # "Our car" under "car". Each gets the same two entities as a class. Made by teaching a box.
    "custom": [],
    "teach": {},  # this sensor's own values of the tunable teaching limits (TEACH_TUNABLE); missing = global
    "faces": {},  # recognising people by their face: see FACE_DEFAULTS (missing = default)
    "plates": {},  # reading licence plates: see PLATE_DEFAULTS (missing = default)
    "snapshot_aspect": "free",  # the shape of an object's snapshot: "free", or width:height such as "16:9"
    # A new snapshot while the count stays, once the boxes differ this much from those of the last one
    # (imaging.box_change; 0 = only when the count changes). Above a parked car's jitter between checks.
    "snapshot_move": 0.25,
}
OBJECT_LIMITS = {
    "min_size": (0.0, 0.5),
    "clear_after_s": (0.0, 3600.0),
    "snapshot_move": (0.0, 1.0),
}
OBJECT_MAX_CLASSES = 20  # two Home Assistant entities per class

# Reading sensors reuse threshold (minimum OCR confidence) and debounce (equal readings in a row
# before a new value is published).
READING_SENSOR_DEFAULTS = {
    "interval_s": 30.0,
    "threshold": 0.70,  # clean LCDs read at ~0.99, LED displays at ~0.8
    "debounce": 1,  # a counter in use changes every reading: 2 held it back until the water stopped
}
# counter: only goes up (energy/water/gas meters); value: any number (prices);
# time_left: "h:mm" or minutes on an appliance display, reported in minutes; flow: how fast a turning
# dial goes round, as a flow (only with the "dial" display: docs/TURNING_DIAL_PLAN.md).
READING_MODES = ("counter", "value", "time_left", "flow")
# How the reader treats the region: "auto" reads it as it is and falls back to removing faint
# unlit segments when unsure; "led" (light digits on dark) and "lcd" (dark digits on light)
# always remove unlit segments, for displays where they show clearly; "counter" is a mechanical
# counter with rolling digit wheels: the region is split into ``digits`` equal cells and only the
# middle of each cell is read, so the dividers between the wheels are never read as digits.
# "dial" is a turning dial: the region is the dial, its needle is read (dials.read_needle) and its
# turns counted (turns.py); it goes with the "flow" mode. "gauge" is a needle on a scale (a manometer,
# a thermometer): its needle is read (dials.read_long_needle) and its value is where it points between
# the marks of its scale (READING_DEFAULTS["gauge"]); it goes with the "value" mode.
READING_DISPLAYS = ("auto", "led", "lcd", "counter", "dial", "gauge")
# What reads a "counter" display: "wheels" gives each wheel's position (readers.WheelReader, a wheel
# half way between two digits is read as such); "ocr" reads the wheels as text with the number reader.
COUNTER_READERS = ("wheels", "ocr")
# Home Assistant device classes offered for readings ("" = none).
READING_DEVICE_CLASSES = (
    "",
    "energy",
    "water",
    "gas",
    "volume",
    "monetary",
    "duration",
    "power",
    "temperature",
    "pressure",
    "humidity",
    "voltage",
)
# Counters: what limits how fast the value may go up (see READING_DEFAULTS["change_limit"]).
READING_CHANGE_LIMITS = ("auto", "fixed", "step", "off")
READING_DEFAULTS = {
    "mode": "counter",
    "decimals": 0,  # digits after the decimal point; the reader's own dots and commas are ignored
    "unit": "",
    "device_class": "",
    "display": "auto",
    "digits": 6,  # "counter" display only: wheels inside the region; other digit counts are rejected
    "counter_reader": "wheels",  # "counter" display only: see COUNTER_READERS
    # The wheel reader (an id in readers.json) a counter read by "wheels" uses. A new sensor
    # stores the registry's default, so a later default never changes it; "" = that default.
    "wheel_reader": "",
    # Optional crop overrides by zero-based wheel index, relative to the upright reading region.
    "wheel_boxes": {},
    # Read the region straightened (imaging.region_image): a four-cornered region, its top edge
    # marked, is turned upright and its perspective undone — a meter the camera sees at an angle or
    # turned. Off for sensors saved before it was offered (they read as they did); a new sensor
    # starts with READING_NEW_SENSOR.
    "straighten": False,
    # Mechanical counters read by a wheel reader (settings.extra_digits): the meter's pointer dials,
    # each one more decimal (the first ×0.1 of the last wheel, then ×0.01 …;
    # docs/POINTER_DIAL_PLAN.md): circles in the plane the counter is read in
    # (imaging.reading_plane), in units of the region's height from its top-left corner — {"x", "y",
    # "r", "ccw"} (ccw: the dial turns anticlockwise).
    "dials": [],
    # A turning dial ("dial" display, "flow" mode): what one turn is in ``unit`` (2 for a gas meter's
    # 2 ft³ dial; 1/150 for an electricity meter's 150 turns a kWh), whether it turns anticlockwise,
    # and the flow is the turns over about this many seconds.
    "per_turn": 1.0,
    "ccw": False,
    "flow_window_s": 60.0,
    # A gauge ("gauge" display, "value" mode; docs/GAUGE_PLAN.md): where its needle's pivot is and how
    # long the needle is ({"x", "y", "r"} in the plane the region is read in, units of the region's
    # height, as pointer dials; without them: the circle inside the region), the marks of its scale
    # ([{"angle": degrees clockwise from the top, "value"}, ...], the first where the scale starts; at
    # least two), whether the scale runs anticlockwise ("ccw"), the needle's colour ([r, g, b], tapped
    # on it; None: GAUGE's auto) and the change that is sent ("min_change", in its unit; None: a share
    # of the scale, GAUGE["min_change_share"]).
    "gauge": {},
    # Values and times left: the largest plausible change between two readings (0 = no limit).
    # Counters use change_limit instead (see COUNTER_LIMIT).
    "max_step": 0.0,
    # Counters: how fast the counter may go up. "auto" learns it from the counter's own readings
    # (max_rate until then; 0: COUNTER_LIMIT["standard_steps_per_min"]), "fixed" takes max_rate
    # (per hour, in the counter's unit; 0: no limit), "step" takes max_step for every reading,
    # however long since the last one (0: no limit), "off" sets no limit.
    "change_limit": "auto",
    "max_rate": 0.0,
    # Share of accepted readings that is also sent to the review queue, to find misreads that
    # passed every check. Rejected readings always go there.
    "spot_rate": 0.0,
    # Counters: the rate entity (off by default in Home Assistant) is the change over about this
    # many minutes — long enough not to jump with every step of the counter, short enough to see a leak.
    "rate_window_min": 15.0,
}
READING_LIMITS = {
    "decimals": (0, 4),
    "digits": (1, 12),
    "max_step": (0.0, 1e9),
    "max_rate": (0.0, 1e9),
    "spot_rate": (0.0, 1.0),
    "rate_window_min": (1.0, 1440.0),
    "per_turn": (1e-6, 1e6),
    "flow_window_s": (10.0, 3600.0),
    "min_change": (0.0, 1e9),
}
# The long-needle path of the needle reader (dials.read_long_needle, docs/GAUGE_PLAN.md §2): a gauge's
# needle is the longest run of ink from its pivot. The dial is cut at ``size`` pixels, its circle (the
# pivot in the middle, the needle's length as radius) 1 / READING["dial_margin"] of it. Along each of
# ``angles`` rays, ``samples`` points from ``inner`` to ``outer`` of the radius are looked at; a run may
# start up to ``start_max`` out (behind a hub cap) and bridge ``gap`` points without ink. A point is
# ink at ``ink`` and more: darker or lighter than the face by more than ``spread`` times the face's
# spread (at least ``spread_min`` grey levels), redder than it by ``red_contrast`` (full at
# ``red_contrast`` + ``red_scale``), or, with a needle colour, nearer to that colour than to the face
# (by a share of how far apart the two are, at least ``colour_floor``).
# The pivot is looked for within ``hub_reach`` of the radius of the middle, first every ``hub_step``
# at ``coarse_angles`` angles, then round the best one. *auto* takes a red needle when its run reaches
# ``red_length`` of the samples. No needle under ``min_length``; how sure: how much the best run
# exceeds the best one at least ``apart_deg`` away. The angle is then the main axis of the ink within
# ``axis_band`` of the radius of that ray, when it is within ``axis_max_deg`` of it.
GAUGE = {
    "size": 192,
    "angles": 720,
    "coarse_angles": 360,
    "samples": 60,
    "inner": 0.1,
    "start_max": 0.45,
    "outer": 0.85,
    "gap": 3,
    "ink": 0.4,
    "spread": 3.0,
    "spread_min": 8.0,
    "red_contrast": 20.0,
    "red_scale": 30.0,
    "colour_floor": 20.0,
    "hub_reach": 0.15,
    "hub_step": 0.05,
    "red_length": 0.6,
    "min_length": 0.3,
    "apart_deg": 15.0,
    "axis_band": 0.06,
    "axis_max_deg": 6.0,
    # Reading a gauge's value (dials.gauge_value): a needle up to ``stop_deg`` beyond either end of its
    # scale reads as that end (resting on a stop pin); further out, in the gap between the ends, it is
    # rejected as "off scale". A new value is sent when it differs from the last one sent by at least
    # min_change_share of the scale (or the gauge's own min_change; 0 sends every change): a still
    # needle jitters by a degree or two. Its certainty is lower than a display's confidence for a
    # reading as good (docs/GAUGE_PLAN.md §2): a gauge starts with ``threshold``.
    "stop_deg": 10.0,
    "min_change_share": 0.01,
    "threshold": 0.3,
    "max_marks": 24,
}
# Counting a turning dial's turns (turns.py). Between two readings it may turn at most max_turn of a
# turn: as a new position counts only once the next reading agrees with it, two moves in a row must
# stay under one turn. A move smaller than deadband is none; a reading up to jitter behind the
# counted position (or short of a waiting one) is the same position read a little off. Both stand
# above how much a still needle's reading varies on a blurred camera picture (a real ½ ft³ dial,
# issue #88: ±0.03 of a turn, now and then 0.07 back), so a still dial never runs. After
# max_gap_s without a reading, or longer than the last speed allows, the count starts again. No flow
# until its readings span min_span_s. Any move (one too far to count too) and the first reading start
# a burst of checks (the sensor's trigger settings: burst_interval_s for burst_duration_s), so the
# dial is read often while it turns.
TURNING = {
    "max_turn": 0.45,
    "deadband": 0.05,
    "jitter": 0.1,
    "max_gap_s": 300.0,
    "min_span_s": 10.0,
}
# The limit on how fast a counter may go up (change_limit.py). The time since the last accepted
# reading allows more change, but only time the counter was not seen: down, or read unsure.
# Readings that were read with confidence but went over the limit hold that time still, so a
# misread that repeats can never wait its way through.
# The speed test (engine/benchmark.py). Rounds of one model, the first ones not counted (its first
# run is slower); a slow model stops after max_model_s, with min_rounds at least.
BENCHMARK = {
    "rounds": 10,
    "warmup_rounds": 1,
    "min_rounds": 3,
    "max_model_s": 120.0,
    "wait_quiet_s": 60.0,  # how long checks and training that were running get to end
    "sound_wait_s": 30.0,  # how long a stream gets to deliver a window of sound (at least SOUND["ha_open_s"])
    "memory_sample_s": 0.02,
    "memory_room": 1.3,  # a model is not loaded without this many times its footprint free
}
COUNTER_LIMIT = {
    # "auto": the largest rise over this window per day, and the day's total rise, of the last
    # learn_days days; the second largest of them (one misread that slipped through does not
    # count). Learned after min_days days with readings: a whole week, wash day and weekend.
    "window_s": 600,
    "learn_days": 14,
    "min_days": 7,
    "safety": 2.0,  # "auto": the learned rate and day times this
    # "auto" until it learned, and what the UI fills in for "fixed" and "step": this many steps of
    # the counter's last digit a minute (0.04 m³ a minute for a water meter with three decimals).
    "standard_steps_per_min": 40,
    # The same with pointer dials: a last dial's steps are small (0.04 m³ a minute with four dials
    # on whole m³). 40 of them stopped ordinary water use on the meters of issue #59.
    "standard_steps_per_min_dials": 400,
    "margin_steps": 2,  # always allowed: this many steps of the last digit (a wheel half way)
    # A gap between two readings longer than gap_checks intervals (at least gap_min_s) is time the
    # counter was not seen (the app was down, the camera away).
    "gap_checks": 3,
    "gap_min_s": 300.0,
    "relearn_s": 3600.0,  # how often the learned limit is worked out again
}
# Diagnostic entities of a reading sensor (off by default in Home Assistant). "problem" is "ok" or
# why the last reading was rejected, as a lower-case key.
READING_PROBLEMS = (
    "ok",
    "nothing_read",
    "unsure",
    "wrong_digit_count",
    "went_down",
    "changed_too_much",
    "camera_changed",
    "jumped",
    "too_fast",
    "off_scale",
)
# Unit of a counter -> (unit of its rate, Home Assistant device class, factor from "per hour").
# Other units get "<unit>/h" without a device class.
# A turning dial's flow is the same rate of its unit. Home Assistant's volume_flow_rate takes no
# ft³/h: cubic feet go per minute; CCF and MCF (100 and 1,000 ft³) too.
READING_RATE_UNITS = {
    "kWh": ("kW", "power", 1.0),
    "Wh": ("W", "power", 1.0),
    "m³": ("m³/h", "volume_flow_rate", 1.0),
    "L": ("L/min", "volume_flow_rate", 1 / 60),
    "ft³": ("ft³/min", "volume_flow_rate", 1 / 60),
    "CCF": ("ft³/min", "volume_flow_rate", 100 / 60),
    "MCF": ("ft³/min", "volume_flow_rate", 1000 / 60),
    "gal": ("gal/min", "volume_flow_rate", 1 / 60),
}
# The units Home Assistant accepts per device class of READING_DEVICE_CLASSES (its sensor
# DEVICE_CLASS_UNITS; classes not listed take any unit). MQTT discovery refuses an entity whose
# unit is not in its class's list, exactly as written: "m3" or "kwh" make the entity disappear.
HA_DEVICE_CLASS_UNITS = {
    "energy": ("Wh", "kWh", "MWh", "GWh", "TWh", "mWh", "J", "kJ", "MJ", "GJ", "cal", "kcal", "Mcal", "Gcal", "thm"),
    "water": ("m³", "L", "gal", "ft³", "CCF", "MCF"),
    "gas": ("m³", "L", "ft³", "CCF", "MCF"),
    "volume": ("m³", "L", "mL", "gal", "fl. oz.", "ft³", "CCF", "MCF"),
    "duration": ("d", "h", "min", "s", "ms", "μs"),
    "power": ("mW", "W", "kW", "MW", "GW", "TW"),
    "temperature": ("°C", "°F", "K"),
    "pressure": ("mPa", "Pa", "hPa", "kPa", "bar", "cbar", "mbar", "mmHg", "inHg", "inH₂O", "psi", "atm"),
    "humidity": ("%",),
    "voltage": ("μV", "mV", "V", "kV", "MV"),
}
READING = {
    "chars": "0123456789.,:-",  # the reader may only output these characters
    # Quality tab: the periods it sums up (days, today included) and how many readings it lists.
    "quality_periods_days": (1, 7, 30),
    "quality_list_limit": 100,
    "segments_fallback_below": 0.6,  # "auto" display: below this confidence also try without unlit segments
    # "counter" display. Share of each cell's width that is read (the rest holds the dividers).
    "counter_cell_share": 0.7,
    # Half digits above and below the window read as extra or wrong digits, and wheels do not all
    # sit at the same height, so several row bands of the region (top, bottom as shares of its
    # height) are read and the most confident one with the right number of digits is kept.
    "counter_band_tops": (0.0, 0.08, 0.16, 0.24),
    "counter_band_bottoms": (1.0, 0.92, 0.84, 0.76, 0.68, 0.6),
    "counter_band_min_height": 0.5,
    # Wheel reader: how many position bins (0.1 of a digit each) a wheel at rest may sit off its
    # digit, how far all wheels may appear shifted together (a region drawn a little above or
    # below the digits) and what each bin of such a shift costs (log probability).
    "wheel_slack_bins": 1,
    "wheel_max_shift_bins": 2,
    "wheel_shift_penalty": 0.3,
    # With pointer dials the shift is found from the wheels at rest alone (not the last wheel, nor
    # one whose right neighbour may be past 9: readers.WheelReader.read_counter), each bin of it costing this.
    "dial_wheel_fit_penalty": 1.0,
    # Wheel readers whose confidence is the weakest wheel ("confidence": "weakest" in the
    # registry): a wheel's share is the model's probability within this many bins of where the
    # value puts it.
    "wheel_weakest_bins": 4,
    # A counter with extra digits (extra_digits: pointer dials): its last digit jitters by a step or
    # two between readings. A reading this many steps below the value keeps it ("settling"), as one
    # step does without them, instead of being rejected as going down.
    "settle_steps_fine": 2,
    # Pointer dials (dials.py): at most this many per counter, their radius within dial_radius and
    # their centre at most dial_reach beyond the region (both in units of the region's height); the
    # dial editor shows the meter face that far around the region, face_size pixels on its longest
    # side. Each dial is cut from the plane this much larger than its circle and scaled to dial_size
    # pixels. A needle found clearly becomes a peak this many bins wide (of 100: 0.1 of a digit
    # each) for the decode, an unclear one (its pixels agree less on one direction, down to
    # dial_spread_floor: none) up to dial_sigma_bins[1]; with less than dial_min_needle of the
    # dial's area as needle, the dial is not read. A needle's pixels are this much redder (red less
    # the larger of green and blue) than the dial's face: a pale needle in a picture with a colour
    # cast counts too. Its hub is what is left of it with dial_hub_erode of the dial picture's size
    # peeled off its edges (the thick part round the axis: a hub, or a drop-shaped needle's body);
    # its direction is that of the dial_tip_share of its pixels farthest from the hub. A wide pointer
    # across the dial instead reaches dial_wide_pointer[0] of the radius to both sides of the centre,
    # its shorter side at least dial_wide_pointer[2] of its longer one, and is at least
    # dial_wide_pointer[1] times as long as it is wide. With dials, a wheel's position
    # may be dial_wheel_slack_bins behind where the value puts it and dial_wheel_ahead_bins ahead (from
    # dial_wheel_exact_from tenths of a digit on, not ahead; it says the digit, the needle the rest), or
    # stand on its digit, which counts dial_wheel_stand_weight. A last wheel on a whole digit with the
    # ×0.1 dial from dial_wheel_exact_from on can be either side of that digit: the last value decides
    # (readers.settle_turning_wheel); without one the reading's confidence is at most this.
    "dial_wheel_undecided_score": 0.5,
    "dial_wide_pointer": (0.6, 1.3, 0.8),
    "dial_wheel_slack_bins": 4,
    "dial_wheel_ahead_bins": 1,
    "dial_wheel_exact_from": 8,
    "dial_wheel_stand_weight": 0.3,
    # A meter's last wheel may be further ahead of its ×0.1 dial than dial_wheel_ahead_bins (and from
    # dial_wheel_exact_from on, than none): each counter learns how far from its last
    # dial_wheel_lead_samples accepted readings whose dial's needle was found with at least
    # dial_wheel_lead_certainty, once there are dial_wheel_lead_min: the fewest bins that leave at
    # most dial_wheel_lead_outside of them further ahead, at most dial_wheel_lead_max (readers.wheel_lead).
    "dial_wheel_lead_samples": 300,
    "dial_wheel_lead_certainty": 0.8,
    "dial_wheel_lead_min": 20,
    "dial_wheel_lead_outside": 0.03,
    "dial_wheel_lead_max": 3,
    # A last wheel that does not follow its ×0.1 dial but stands on its digit may rest a little beside
    # it (issue #105: 0.25 of a digit low). Each counter learns where from where its wheel was seen (the
    # newest place per 0.1 of the needle, from the last dial_wheel_rest_samples kept readings after a
    # restart): seen clearly (dial_wheel_rest_seen of the model's probability) at dial_wheel_rest_min
    # places or more of a needle that moved over dial_wheel_rest_span numbers, it hardly moved with it
    # (dial_wheel_rest_slope of a digit per number; a wheel that follows moves 0.1) and stayed within
    # dial_wheel_rest_spread of a digit. More than dial_wheel_rest_max bins off is not believed.
    "dial_wheel_rest_samples": 300,
    "dial_wheel_rest_seen": 0.8,
    "dial_wheel_rest_min": 8,
    "dial_wheel_rest_span": 1.5,
    "dial_wheel_rest_slope": 0.03,
    "dial_wheel_rest_spread": 0.06,
    "dial_wheel_rest_max": 3,
    "max_dials": 6,
    "dial_radius": (0.1, 4.0),
    "dial_reach": 6.0,
    "face_size": 720,
    "dial_margin": 1.15,
    "dial_size": 96,
    "dial_sigma_bins": (2.5, 15.0),
    "dial_min_needle": 0.01,
    "dial_spread_floor": 0.5,
    "dial_red_contrast": 20,
    # In a dim picture often only the hub is that much redder: when what is found does not reach
    # dial_needle_reach of the radius, it grows into what is joined to it and dial_red_weak of the
    # contrast redder (docs/POINTER_DIAL_PLAN.md §10, issue #86).
    "dial_needle_reach": 0.5,
    "dial_red_weak": 0.5,
    # Red parts of at most dial_speck of the dial picture (3 x 3 pixels of 96 x 96) are specks of a
    # reflection, not the needle, unless dial_speck_near of the radius or less from a bigger part
    # (issue #105, docs/POINTER_DIAL_PLAN.md).
    "dial_speck": 0.001,
    "dial_speck_near": 0.12,
    "dial_hub_erode": 0.07,
    "dial_tip_share": 0.05,
    "dial_tip_reach": 0.9,  # and at least this share of the farthest one's distance (a thin tip: not its counterweight)
    # A needle without colour (black, or red seen grey at night: dials._dark_needle): looked for
    # inside dial_dark_face of the radius, the part joined to the middle (within dial_dark_seed of the
    # radius) kept. Where its tip does not point one way (its mean direction shorter than
    # dial_dark_sure: print or the dial's circle joined to it) it is read again with thin lines taken
    # away first by an opening dial_dark_open of the dial picture's size, and the surer counts. A wide
    # pointer is looked for in the one without thin lines.
    "dial_dark_face": 0.9,
    "dial_dark_seed": 0.35,
    "dial_dark_open": 0.04,
    "dial_dark_sure": 0.9,
    # A pale pointer without colour (a grey drop on a white face, discussion #92, issue #96) is
    # not dark enough for that: when no needle is found at all, the pointer is the direction in which a
    # drop-shaped wedge is darkest against the face beside it at the same distance from the centre
    # (dials._pale_pointer). The picture is first closed by dial_pale_close of its size (thin print
    # gone, the pointer kept); the wedge is dial_pale_width[0] of the radius wide to each side at
    # the inner end of dial_pale_bands, dial_pale_width[1] at the outer end, compared with the face
    # dial_pale_flank[0] to dial_pale_flank[1] radians beside it, in each band (the median of the
    # bands counts: print or a glare in one band does not make a pointer). At least dial_pale_contrast
    # grey levels darker, or no pointer. How sure: how much it stands out over the darkest direction
    # at least dial_pale_apart bins away (the share of its contrast left over), from not at all at
    # dial_pale_sure[0] to fully at dial_pale_sure[1] — measured on 1,892 needles the reader finds
    # by colour: from 0.5 on, 91-96 % within half a digit, and at any share 0.6 % more than a digit off.
    # Not on a face darker than dial_pale_face grey levels (its median): in a picture whose light is
    # off, noise passed for a pointer, sure of it (issue #88's gas meter: faces about 30; the pale
    # pointers of issue #96 on faces of 175 and more).
    "dial_pale_close": 0.05,
    "dial_pale_bands": (0.3, 0.5, 0.7, 0.85),
    "dial_pale_width": (0.2, 0.04),
    "dial_pale_flank": (0.1, 0.6),
    "dial_pale_contrast": 8.0,
    "dial_pale_apart": 15,
    "dial_pale_sure": (0.1, 0.5),
    "dial_pale_face": 100.0,
    "accepted_window_s": 86_400,  # the "accepted" entity: share of the readings in the last 24 h
    "rate_min_span_s": 30.0,  # no rate until two accepted readings are at least this far apart
    # "Export readings" (to share, e.g. on GitHub): the checked readings, then the rejected and the
    # accepted ones nobody checked whose frame is kept, each only the region plus this share of its
    # size around it — not the whole picture. One ZIP of at most this size (GitHub takes 25 MB per
    # file; about 1,000 readings), its rows read from the database this many at a time (a sensor
    # can keep tens of thousands of readings; a Raspberry Pi has little memory).
    "export_margin": 0.15,
    "export_max_mb": 24,
    "export_load_rows": 100,
    "export_meter_max_chars": 300,  # the optional "What meter is this?" text
    "export_wheel_top": 3,  # wheel reader: the most likely positions kept per wheel
    # The notification in Home Assistant when a camera's picture changed size (+ the sensor's slug)
    "camera_notification_id": f"{APP_SLUG}_camera_changed_",
}

# Sound sensors listen all the time (engine/sound.py): they have no interval, threshold or debounce
# of their own; the row's columns hold these. What a sound needs to be heard is in SOUND and the
# model's registry (sounds.json: a score threshold per sound).
SOUND_SENSOR_DEFAULTS = {
    "interval_s": 10.0,
    "threshold": 0.5,
    "debounce": 1,
}
SOUND_DEFAULTS = {
    "sounds": ["smoke_alarm"],  # the model's sounds it listens for (keys of the model's sounds in sounds.json)
    # Which windows are analysed at all. "auto": a window this many dB above the background the
    # sensor learns (a running low percentile of its level); "fixed": a window above fixed_db (dBFS).
    "level": "auto",
    "above_db": 10.0,
    "fixed_db": -45.0,
    "clear_after_s": 10.0,  # a sound stays "heard" this long after it was last heard
    "clips": False,  # keep the seconds around a sound that was heard (speech silenced first)
    "video": True,  # clips of a stream with video show it too (off: sound only, much smaller)
    # Own sounds learn what this room sounds like: loud windows that matched none of them are kept as
    # "other" (SOUND["room_kept"]). Off: only what a person answered "not this" for is "other".
    "learn_room": True,
    "thresholds": {},  # sound key -> this sensor's own threshold (missing = the model's)
    "custom": [],  # own sounds, taught from clips: [{"key", "name"}]
}
SOUND_LEVELS = ("auto", "fixed")
SOUND_LIMITS = {
    "above_db": (0.0, 40.0),
    "fixed_db": (-90.0, 0.0),
    "clear_after_s": (1.0, 600.0),
    "threshold": (0.01, 0.99),
}
SOUND = {
    "rate": 16_000,  # samples per second the model takes (mono)
    "window_s": 2.0,  # what one analysis hears
    "hop_s": 0.5,  # a window is analysed for every hop of this much sound (when it is loud enough)
    # A sound is "heard" when its score passed its threshold in on_windows of the last of_windows
    # windows; it stays heard while it scores above off_share of its threshold (hysteresis), and
    # for clear_after_s after that.
    "on_windows": 2,
    "of_windows": 3,
    "off_share": 0.5,
    # The background level ("auto"): this percentile of the level of the last background_s
    # seconds (in hops). Nothing quieter than floor_db (dBFS) is analysed, whatever the line says.
    "background_s": 120.0,
    "background_percentile": 20,
    "floor_db": -70.0,
    "buffer_s": 30.0,  # audio kept in memory (the window, a clip's seconds before, the Live view)
    # A camera's video kept for clips with video (undecoded packets: about 6 MB at 2 Mbit/s): a clip's
    # seconds before and after, the window, and video_lead_max_s before them.
    "video_buffer_s": 25.0,
    # A clip's video starts at the camera's last key frame before its sound (silent until the sound
    # begins), at most this long before it; without one, at the first key frame after the sound
    # began (the sound before it then left out). Cameras send a key frame every 1-10 s.
    "video_lead_max_s": 10.0,
    "video_wait_s": 10.0,  # how long a clip waits for its video (else it is sound only)
    "video_jump_s": 2.0,  # video times going back this far: the camera started its clock again
    "clip_before_s": 3.0,  # a clip: this long before the sound was heard, and this long after
    "clip_after_s": 5.0,
    "clip_bitrate": 48_000,  # AAC, bits per second
    # Before a clip is stored, each second of it with a speech score of at least this is silenced:
    # lower than the "speech" sound's threshold, so speech is rather silenced once too often.
    "speech_mute": 0.2,
    "speech_key": "speech",  # the model's sound for "someone is talking": never keeps a clip
    "open_s": 10.0,  # a stream address must open, and then send something, within this
    # A Home Assistant camera's sound comes through Home Assistant's own stream (HLS), which takes
    # longer to open: Home Assistant starts it and waits for its first segments.
    "ha_open_s": 30.0,
    "reconnect_min_s": 2.0,  # a stream that failed is opened again after this, doubling up to the max
    "reconnect_max_s": 60.0,
    "stall_s": 15.0,  # a stream that sent no audio for this long is opened again
    "offline_after_s": 20.0,  # unavailable only after this long without audio: a reconnect is not news
    "live_levels": 120,  # levels (one per hop) the Live tab shows
    # A stream of nothing but digital silence (sounds.SILENCE_DB) for this long is said to be: no
    # room is that quiet, so its microphone is not wired, broken or muted (an ESP32's switch).
    "dead_silence_s": 60.0,
    "max_sounds": 20,  # the model's sounds per sensor (one entity each)
    "max_custom": 10,  # own sounds per sensor (one entity each)
    "max_taught": 50,  # clips taught per own sound
    "own_threshold": 0.8,  # an own sound is heard at this probability of the sensor's head
    # A sound that was heard, but never scored above its threshold plus this share of the way from
    # there to 1, is asked about in the review queue ("Was this a siren?"), when its clip is kept and
    # the sensor's review rules allow (a siren at 0.3: below 0.65; an own sound at 0.8: below 0.9).
    "unsure_share": 0.5,
    # A sound almost heard — its score passed this share of its threshold in on_windows of
    # of_windows windows, and it was not heard — is asked about too, as the review rules allow and
    # with its clip (a history row "near"): a "yes" there is what can suggest a lower threshold.
    "near_share": 0.6,
    # ...but no more once the last this many answers about it almost heard were all "no" (not
    # this sound): the threshold is not too high, and below it is mostly the room's own noise. A
    # "yes" there, or forgetting a clip that taught a "no", lets it ask again.
    "near_quiet_after": 5,
    "near_quiet_rows": 200,  # the newest "almost heard" rows of a sound those answers are looked for in
    "room_kept": 200,  # windows of the room kept as "other" per sensor (the newest replace the oldest)
    "room_every_s": 30.0,  # at most one room window per this many seconds (spread over the day)
    # A taught clip is learned from its loud windows, not only its loudest: every teach_hop_s, the
    # windows within teach_within_db of the loudest, at most teach_windows (the loudest of them).
    # One window of a siren held back only that part of it; its start, half siren, came through.
    "teach_hop_s": 1.0,
    "teach_within_db": 12.0,
    "teach_windows": 8,
    # Recording an own sound from the sensor's stream (Start, Stop): stopped by itself after
    # record_max_s, and it goes on for record_after_s after Stop, as a stream comes some seconds late,
    # to trim the clip into. Both fit in buffer_s. A recording not taught is forgotten after
    # record_keep_s; a clip trimmed from it is at least record_min_s long.
    "record_max_s": 20.0,
    "record_after_s": 8.0,
    "record_keep_s": 600.0,
    "record_min_s": 0.5,
}

# A threshold suggested from review answers (advice.py): from at least this many answers.
ADVICE = {
    "min_answers": 3,
}

# ESP32 devices of our own, built with ESPHome (esphome/ in the repository, docs/ESP32_PLAN.md): what
# the guide on the ESP32 page writes (esphome.py). The boards' pins are the defaults of
# esphome/packages/board-*.yaml (tests/test_esphome.py keeps them the same).
ESPHOME = {
    "repository": "https://github.com/oleost/VisionState",
    # The firmware's line (docs/RELEASING.md): it moves to each new version of v1, so a device gets it
    # at its next Install; esphome/examples name the same.
    "ref": "esphome-v1",
    # How often ESPHome looks for a newer firmware on that line: at every Install, so Install always
    # builds the newest (a shallow git fetch; without a network ESPHome builds the copy it has).
    "refresh": "0s",
    # The firmware's version (esphome/packages/common.yaml, project version): a device of ours that
    # reports an older one is told to install again.
    "firmware_version": "1.8.3",
    # The action a device of ours (firmware 1.3.0 on, esphome/packages/stream-password.yaml) answers
    # with its stream's password and address: Home Assistant names it esphome.<device>_<action>.
    "password_action": "stream_password",
    # A device's entities VisionState shows, by their name in the firmware (the packages in
    # esphome/) and kind, set there through Home Assistant: the switches, numbers and texts (the
    # microphone's and a voice assistant's, a text being a media player picked from Home Assistant's)
    # on a sound sensor's Live tab, the selects (the camera's) in a camera sensor's settings.
    "controls": {
        "Microphone": "switch",
        "VisionState stream": "switch",
        "Microphone gain": "number",
        "VisionState microphone gain": "number",
        "Picture orientation": "select",
        "Answer on": "text",
    },
    # The device model our firmware reports (esphome/packages/common.yaml, project name).
    "model": "visionstate",
    # A camera's flash: its light's name in the firmware (esphome/packages/camera-*.yaml), the first
    # firmware that takes a picture with it itself (?flash=<ms>), and the longest the camera keeps it
    # on before the picture (FLASH_SETTLE_MAX_MS in visionstate_stream.cpp; a sensor's wait is cut
    # to it).
    "flash_name": "Flash",
    "flash_firmware": "1.4.0",
    "flash_max_s": 10.0,
    # How long a camera's host name (watermeter.local) may take to resolve, to find its device.
    "resolve_timeout_s": 2.0,
    "port": 8081,  # visionstate_stream's port
    "username": "visionstate",
    "password_chars": 20,  # a password the guide makes up
    "check_timeout_s": 6.0,
    "kinds": {
        "microphone": "Microphone",
        "camera": "Camera",
        "camera_microphone": "Camera and microphone",
    },
    "boards": {
        "esp32-devkit": {
            "name": "ESP32 DevKit",
            "description": "ESP32-WROOM-32, 30 or 38 pins",
            "wifi": "2.4 GHz",
            "kinds": ["microphone"],
            "light": "The blue LED",
            "tried": True,
            "pins": {"mic_sck": "GPIO26", "mic_ws": "GPIO25", "mic_sd": "GPIO33", "mute_pin": "GPIO32"},
        },
        "esp32-cam": {
            "name": "ESP32-CAM",
            "description": "AI-Thinker layout and its clones; the microphone on the SD card's pins",
            "wifi": "2.4 GHz",
            "kinds": ["camera", "camera_microphone"],
            "light": "The small red LED on the back",
            "tried": True,
            "pins": {"mic_sck": "GPIO14", "mic_ws": "GPIO15", "mic_sd": "GPIO13", "mute_pin": "GPIO12"},
            # Its camera driver takes the first I2S port: esp32-cam-microphone.yaml keeps it.
            "camera_i2s": True,
        },
        "xiao-esp32s3-sense": {
            "name": "XIAO ESP32-S3 Sense",
            "description": "Seeed Studio; the camera and the microphone are on its camera board, nothing to wire",
            "wifi": "2.4 GHz",
            "kinds": ["microphone", "camera", "camera_microphone"],
            "light": "The orange LED",
            "tried": False,
            "pins": {"mute_pin": "GPIO1"},
            "microphone": "built_in",  # a PDM microphone (microphone-pdm.yaml), not an INMP441
        },
        "esp32s3-devkit": {
            "name": "ESP32-S3 DevKit",
            "description": "ESP32-S3-DevKitC-1 and its clones",
            "wifi": "2.4 GHz",
            "kinds": ["microphone"],
            "light": "The RGB LED",
            "tried": False,
            "pins": {"mic_sck": "GPIO4", "mic_ws": "GPIO5", "mic_sd": "GPIO6", "mute_pin": "GPIO7"},
        },
        "waveshare-esp32s3-lcd2": {
            "name": "Waveshare ESP32-S3-Touch-LCD-2",
            "description": "The microphone on its headers",
            "wifi": "2.4 GHz",
            "kinds": ["microphone"],
            # No LED of its own: its display shows a red dot instead. No pin known to be free for a mute switch.
            "light": "Its display (a red dot)",
            "tried": False,
            "pins": {"mic_sck": "GPIO43", "mic_ws": "GPIO44", "mic_sd": "GPIO12"},
            "wiring_note": "SCK and WS on the P2 header's TX and RX, SD on its pin 10. With a camera in the "
            "socket, SD goes to GPIO18 (P1 header, pin 6) instead: change mic_sd in the file.",
        },
        "waveshare-esp32c5-kit": {
            "name": "Waveshare ESP32-C5-WIFI6-KIT",
            "description": "ESP32-C5: Wi-Fi on 2.4 and 5 GHz",
            "wifi": "2.4 or 5 GHz",
            "kinds": ["microphone"],
            "light": "The RGB LED",
            "tried": False,
            "pins": {"mic_sck": "GPIO8", "mic_ws": "GPIO9", "mic_sd": "GPIO10", "mute_pin": "GPIO4"},
        },
    },
}

DETECTION = {
    "nms_iou": 0.7,  # boxes of one class overlapping more than this are the same object
    "max_detections": 100,
    "preview_threshold": 0.5,  # used by the wizard preview before a threshold is chosen
    # The detector also sees this share of the region's size on each side, so objects at the
    # edge are seen whole (their bottom centre then decides whether they are inside).
    "context_margin": 0.25,
    # An object that was there and is missing is looked for again soon, and only switches off once
    # it was missing this many checks in a row (and for clear_after_s): one missed check, a box
    # taken for something else, a person behind a post, does not switch it off.
    "clear_misses": 2,
    "recheck_s": 5.0,
}

# Teaching an object sensor. The user marks a box as wrong ("none"), as another of the sensor's
# objects, as one of their own labels ("Our car"), or draws a box around something the detector
# missed. Later boxes of those classes are compared with the taught ones (DINOv2 embeddings of
# the box, cosine similarity) and take the label of the closest taught box when they are clearly
# that one; otherwise the detector's answer stands. Measured on real photos: the same object in
# other light or framing scores 0.87-0.97, other objects of the same kind mostly below 0.7.
TEACH = {
    "match_similarity": 0.88,
    "margin": 0.03,  # the closest label must beat the next one by this much, else the detector decides
    # An object that stays where it was (a parked car) keeps the answer it got in the last check
    # while it is still this close to that taught box: light and the detector's box move the
    # similarity by a few hundredths between checks, which would flip it at match_similarity.
    "keep_similarity": 0.8,
    "keep_iou": 0.6,  # "where it was": its box overlaps the box of the last check this much
    # Between this and match_similarity a box of an own label's class is unsure: it neither
    # switches the label on nor off, and the sensor asks in the review queue ("Is this Our car?";
    # the answer is taught). At most one question per label per review cooldown (review rules).
    "ask_similarity": 0.75,
    "rescue_similarity": 0.9,  # a box the detector was unsure about counts only when this close to a taught one
    "rescue_floor": 0.25,  # weakest boxes looked at again, once a box the detector missed was taught
    "max_checked": 6,  # boxes compared per check (most certain first), to bound the extra work
    "max_rescue": 4,  # unsure boxes compared per check
    # A box at the same place as one compared in the last check (they overlap this much: a still
    # object's box moved up to 5 %, a weak box's edge 15 %, see snapshot_move) reuses that check's
    # embedding instead of embedding its crop again; every recheck_every-th check it is embedded
    # anew. One embedding costs about a detector run (discussion #83: ~1 s on a Celeron J3455).
    "reuse_iou": 0.85,
    "recheck_every": 3,
    "rescue_overlap_iou": 0.5,  # an unsure box overlapping a counted one this much is that same object
    "crop_margin": 0.1,  # share of a box's size added on each side of what is compared
    "min_box": 0.01,  # smallest taught box side, as a share of the frame
    # A drawn box counts as "seen faintly" when one of the detector's boxes this weak overlaps it.
    "seen_floor": 0.05,
    "seen_iou": 0.3,
    "filtered_record_cooldown_s": 600,  # a class filtered away again soon is not stored in the history again
    "frames_kept": 6,  # analysed frames kept per object sensor, so a box can still be taught a while later
    "max_examples": 500,  # taught boxes per sensor
    "max_labels": 10,  # own labels per sensor (two entities each)
    "list_limit": 50,  # filtered-away boxes listed on the Quality tab
}
NONE_LABEL = "none"  # taught label of a box that is not what the detector said

# The limits of TEACH a user can change: globally (Settings → Teaching object sensors, DB setting
# "teach") and per sensor (objects["teach"]); empty = inherit. Effective: merge_teach.
TEACH_TUNABLE = ("match_similarity", "keep_similarity", "ask_similarity", "rescue_similarity", "rescue_floor")
TEACH_TUNABLE_LIMITS = {
    "match_similarity": (0.5, 0.99),
    "keep_similarity": (0.5, 0.99),
    "ask_similarity": (0.5, 0.99),
    "rescue_similarity": (0.5, 0.99),
    "rescue_floor": (0.05, 0.6),
}
# Defaults of a backbone whose similarities spread differently from DINOv2 small's (TEACH was
# measured on that). DINOv2 base, on the CC0 test photos (14 objects; the same object with other
# light, framing, blur, JPEG or night colours vs other objects of its kind): at 0.88 one pair of
# different dogs counted as the same (0.891); at 0.90 none did, and 93 % of the changed copies
# of an object were still recognised, as with DINOv2 small 8-bit at 0.88.
TEACH_BY_BACKBONE: dict[str, dict[str, float]] = {
    "dinov2-base": {"match_similarity": 0.9, "rescue_similarity": 0.92},
}

# Recognising people by their face (object sensors that look for "person"; off by default, see
# docs/FACE_RECOGNITION_PLAN.md). The faces of each person box are looked for in its upper part,
# checked (a face that fails is "no face", never someone unknown), aligned and compared with the
# faces the user taught. Similarity thresholds belong to the face model (faces.json).
FACE_DEFAULTS = {
    "enabled": False,
    # Smallest usable face: the width of the face in the camera's frame, in pixels (not the
    # distance between the eyes, which shrinks as a head turns). On a 480x640 living room camera
    # and the test photos scaled down, SFace still told the person (0.53-0.60) from a stranger
    # (<=0.31) at a face 28-31 px wide (about 13 px between the eyes); at 21 px it fell to 0.45.
    "min_face_px": 30.0,
    "ask_unknown": False,  # put faces nobody was taught for in the review queue ("Who is this?")
    # Extra checks while someone nobody is named for is there (FACES["burst_*"]), and looking for
    # their face on the camera's stream between the checks. Off: only the regular checks (and the
    # triggers' bursts) look, and the stream is not kept open between them: less CPU.
    "burst": True,
}
# What the user can tune, for all sensors (Settings) and per sensor (its Faces card): a sensor's
# unset value follows the global one, which follows the default (min_face_px above; the
# similarities: the face model's, faces.json).
FACE_TUNABLE = ("min_face_px", "match_similarity", "sure_similarity", "ask_similarity", "keep_similarity")
FACE_LIMITS = {
    "min_face_px": (16.0, 240.0),
    "match_similarity": (0.2, 0.95),
    "sure_similarity": (0.2, 0.95),
    "ask_similarity": (0.1, 0.95),
    "keep_similarity": (0.1, 0.95),
}
FACES = {
    "stats_window": 40,  # "a usable face in 9 of the last 40 person boxes looked at"
    "max_faces": 4,  # person boxes searched for a face per check (most certain first): one detector run
    # A person box that keeps a sure name is searched again only every this many checks.
    "recheck_every": 3,
    # The upper part of a person box where the face is looked for: its height, in box widths
    # (a standing person is about 3 widths tall), and a margin on every side, in box widths.
    "region_height": 1.3,
    "region_margin": 0.1,
    "detect_score": 0.6,  # a face the face detector finds at all
    "nms_iou": 0.3,
    # Quality gate. The face detector's score and how far the face is turned sideways (see faces.turn:
    # 0 straight, ~0.35 about 30 degrees, ~0.6 about 45). A profile has its eyes close together for
    # its width: 0.41-0.50 of it looking at the camera, a profile 0.08; below turned_eye_share it is
    # turned. A blurry face is left to the recogniser's min_quality (faces.json): a limit on its
    # sharpness turned away faces of a soft camera that the recogniser named right
    # (docs/FACE_RECOGNITION_PLAN.md §12).
    "min_score": 0.75,
    "max_turn": 0.55,
    "turned_eye_share": 0.3,
    # A face that matched nobody counts towards Unknown person only when it is clearly seen: this
    # many times the smallest face, turned at most this far, and found with at least this detector
    # score. A smaller or more turned face can be named (a person's own face still looks like them
    # a bit turned, 0.66-0.78 at 0.26-0.35), but not matching anyone may only mean the angle: "not
    # sure who", never a stranger. On a phone camera real faces scored 0.86-0.94 and things taken
    # for a face (a wall, a second face on a profile with the eyes in the wrong place) 0.60-0.79.
    # And sharp: the variance of the Laplacian of the aligned face (112 px, only what is inside the
    # frame) at least unknown_min_sharpness. A blurred face of someone taught can pass the
    # recogniser's min_quality and look like nobody (AuraFace: a third of strongly blurred faces).
    "unknown_size": 1.5,
    "unknown_max_turn": 0.35,
    "unknown_min_score": 0.85,
    "unknown_min_sharpness": 25.0,
    "top_k": 3,  # a person's score: the mean similarity to their this many closest taught faces
    "margin": 0.05,  # a match must beat the next person by this much
    # A match not sure enough on its own is taken when the face before it looked most like the same
    # person: the last usable face counts for this many checks without one in between.
    "candidate_keep_checks": 3,
    # Unknown person: a person box whose usable face matched nobody in this many checks in a row
    # (the same box: it overlaps the last check's by keep_iou in TEACH) and that never had a name.
    "unknown_after": 2,
    "crop_margin": 0.5,  # what is stored of a taught face: the face box plus this share of its size around it
    "max_faces_per_person": 50,
    "max_people": 10,  # people VisionState knows (shared; two entities on each sensor that recognises faces, and one of their own)
    "suggest_faces": 5,  # a person with fewer taught faces gets "teach a few more"
    "look_alike": 0.9,  # two people whose closest faces are this share of the match threshold apart look alike
    # A usable face nobody is named for keeps its frame in the history, to name them there later
    # (someone at a doorbell is gone before the Live tab can be tapped): at most one per this many
    # seconds per sensor, unless the face came this many times closer (wider) since the last one.
    "record_cooldown_s": 60,
    "record_closer": 1.5,
    # "Is this Kari?": a person moves, so each question shows another face to teach. Up to this many
    # questions about one person per review cooldown (and waiting at once), at least this many
    # seconds apart; an answer opens the next one right away. Own labels ask one at a time.
    "ask_burst": 5,
    "ask_gap_s": 3.0,
    # Looking for a face while a person is there: someone walking up to a doorbell shows a usable
    # face for a few seconds only, often between two regular checks. A check that finds a person
    # nobody is named for checks again every burst_interval_s (or the sensor's burst pace if
    # faster), until everyone in view is named, nobody was seen in burst_absent_checks checks in a
    # row, burst_idle_checks checks in a row brought neither a usable face nor a person coming
    # closer (a box or face burst_progress times larger than before) or walking away (a box that
    # shrank as much since the last check: they may turn and come back), or after burst_max_s. Then not
    # again until the person has gone, or their box grew burst_again_closer times the smallest it
    # was since: someone sitting on the steps gets one burst, not one an hour, but someone who
    # walked out with their back to the camera gets another as they turn and come back.
    "burst_interval_s": 1.0,
    "burst_max_s": 30.0,
    "burst_idle_checks": 6,
    "burst_absent_checks": 2,
    "burst_progress": 1.1,
    "burst_again_closer": 1.3,
    # Looking for a face on a stream kept open (RtspStream): between two checks, the face detector
    # looks where the faces were in the last check (its head regions, scan_grow of their size wider
    # on every side: the person moves) in a frame every scan_interval_s, and the best look of every
    # scan_slot_s (a face it can use first, then the widest, surest and most straight at the camera:
    # faces.look_rank) is kept, for at most scan_window_s. A check analyses the frame of the best,
    # and up to scan_faces of the others are recognised too: two of them that agree name the person
    # in that check. The frame sharpest where the face is was taken before; a face looking down
    # or away is as sharp, and on a recording of the maintainer walking up three times a check
    # named them in all three walks this way, against two the sharpest way (one check a second; at
    # one in two or three seconds, three against one), and named nobody wrongly
    # (docs/FACE_RECOGNITION_PLAN.md §12).
    "scan_interval_s": 0.15,
    "scan_slot_s": 0.5,
    "scan_window_s": 5.0,
    "scan_faces": 4,
    "scan_grow": 0.3,
    # Photos and short videos from a phone (People page; the same upload as a state sensor's, so
    # images, ZIP archives and videos): at most this many faces are added from one upload, and a
    # video gives a frame every this many seconds (turning the head gives several angles).
    "max_photos": 10,
    "photo_video_interval_s": 0.5,
}
# --- Licence plates (object sensors; plates.py, docs/PLATE_RECOGNITION_PLAN.md) ------------------
PLATES = {
    # A read that can be a plate: this many letters and digits, at least one a digit.
    "min_chars": 3,
    "max_chars": 10,
    "finder_score": 0.4,  # a plate finder made for plates: its least confidence
    # PP-OCR's text finder: the vehicle image's longest side (larger images are made smaller), the
    # map value that is text, the least mean value of an area of text, and how far it is widened.
    "text_side": 640,
    "text_thresh": 0.3,
    "text_box_thresh": 0.5,
    "text_unclip": 1.5,
    "max_candidates": 8,  # areas of text read per vehicle at most (the most certain first)
    "min_aspect": 1.2,  # an area of text narrower than this × its height is no plate
    "crop_pad": 0.08,  # a found plate is cut this much wider on every side before it is read
    "max_read_width": 480,  # the reader's widest input
    # A plate seen at an angle is straightened before it is read (plates.straighten): turned by at
    # most this many degrees and sheared by at most this much (x moves by shear × y), and only when
    # that makes its lines and strokes clearly sharper than as it was (by straighten_gain).
    "straighten": True,
    "straighten_max_turn": 30,
    "straighten_max_shear": 0.6,
    "straighten_gain": 1.1,
    "max_vehicles": 3,  # vehicle boxes looked at per check at most (the largest first)
    # Reading a plate on a stream between the checks: while a burst of checks runs (a trigger's, or
    # looking for a face), the stream's scan (sources.RtspStream, FACES["scan_interval_s"] and the
    # other scan_* there) runs the plate finder on the vehicles of the last check, keeps the best
    # look at a plate of every slot (plates.look_rank), the check analyses the frame of the best,
    # and up to scan_reads of the others are read too (each read counts like a check's own: two that
    # agree confirm a close read). A car turning in shows its plate for a few seconds only.
    "scan_reads": 3,
    # The plate finder looks between the checks at most this often (more often than faces': a
    # vehicle's region is larger and the finder's working memory over 100 MB).
    "scan_interval_s": 0.3,
    # A vehicle not named surely by its plate that came or moved since the last check makes the
    # sensor check every burst_interval_s for burst_hold_s more (engine.logic.steer_plate_burst).
    "burst_interval_s": 1.0,
    "burst_hold_s": 20.0,
    "burst_seen_s": 60.0,  # a vehicle where one was within this long has not come or moved
    # A burst lasts this long at most; then none for burst_seen_s (vehicles moving about all the time).
    "burst_max_s": 90.0,
    # A vehicle box narrower than this (frame pixels) is too far to read (plates.readable): it is
    # not read, starts no burst and is not scanned. Pixels, not a share of the picture: a reader
    # needs pixels on the plate, whatever the camera. Every vehicle class: a plate is a fifth to a
    # third of a car's box from the front or back, about a quarter of a motorcycle's from behind,
    # so at this width it is at most ~50 px, and nothing under ~45 px was read right (a car coming
    # home on a 2560-px doorbell: first right read at a 248-px box; cars passing on the road:
    # 35-140 px). Why: docs/PLATE_RECOGNITION_PLAN.md §11.
    "min_vehicle_px": 160,
    # A sensor reading plates whose picture's longest side is below this is warned about (the Live
    # frame's size, Settings → Objects): a car must then fill more than an eighth of the picture's
    # width to be read at all, so only very close. Most often a camera's low-resolution stream was
    # picked (a doorbell's 640x480 sub stream read no plate of a car its 2560-px main stream read).
    "small_frame_px": 1280,
    # A read is a car's plate when it is at most this far from it (plates.distance: a confusable
    # character costs 0.5, any other 1). Only an exact read names the car at once; a close one
    # must be read on two checks while the box stays.
    "match_distance": 1.0,
    "min_score": 0.5,  # a read the reader is less sure of counts for nothing
    # A plate that is not a car's becomes an unknown plate once read the same way on this many
    # checks while the vehicle stays (one read is too often a sticker or a half plate).
    "unknown_after": 2,
    "recheck_every": 3,  # a car named by an exact read is carried over this many checks without reading
    "max_cars": 50,  # cars the household can name
    # The same car or plate makes no new event on a sensor until it was gone this many seconds; an
    # unknown plate read at most same_plate_distance from one announced is that plate (a parked car
    # read a character off: BX84847, B84847, 884847, 18884847).
    "event_cooldown_s": 300,
    "same_plate_distance": 2.0,
    # Learning a car's look from its plate (objects["plates"]["learn"]): a vehicle whose plate was
    # read exactly as a car's, at least this sure, that its look does not know yet, is taught as
    # that car on this sensor; at most once per learn_every_s per car and sensor (other light,
    # another angle, not the same parked car again and again), and up to learn_max such boxes.
    "learn_score": 0.8,
    "learn_every_s": 3600,
    "learn_max": 20,
}
VEHICLE_CLASSES = ("car", "truck", "bus", "motorcycle")  # the classes a plate is looked for in
PLATE_DEFAULTS = {
    "enabled": False,
    "unknown": False,  # report plates of cars it does not know (an event in Home Assistant)
    # When a car's taught look says a vehicle is that car, a plate read at most this far from the
    # car's plate (plates.distance: about one per wrong or missing character) names it at once.
    # 0: the look does not help the plate.
    "look_distance": 1.0,
    # Learn a car's look from its plate: a sure plate on a car its look does not know is taught.
    "learn": True,
    # Extra checks while a vehicle comes (PLATES["burst_*"]), and reading its plate on the camera's
    # stream between the checks. Off: only the regular checks (and the triggers' bursts) read.
    "burst": True,
}
PLATE_LIMITS = {"look_distance": (0.0, 2.0)}
# The events of an object sensor's plate entity: a car of the household, or a plate it does not know.
PLATE_EVENTS = ("known_car", "unknown_plate")

FACE_UNKNOWN_KEY = "unknown_person"  # the key (and entity) of a face nobody was taught for
# A person's own entity (sensor.visionstate_<key>) says on which sensor they are seen: its slug,
# the one that saw them last when several do, or this when none sees them now.
PERSON_NOT_SEEN = "not_seen"

# --- Triggers: when a sensor checks its camera ---------------------------------
#
# 1. The regular interval (SENSOR_DEFAULTS["interval_s"]) is the safety net.
# 2. A change of any listed Home Assistant entity (motion sensor, door contact, cover…)
#    starts a burst: frequent checks for a while, to catch both the movement and the end state.
# 3. Optional change detection compares a small greyscale copy of the region often and only
#    runs the AI (and starts a burst) when enough pixels changed.

TRIGGER_DEFAULTS = {
    # The regular interval check. Off = the sensor only checks when triggered (an entity, a change
    # in the image, the "check now" button) and once after start-up.
    "regular": True,
    "entities": [],  # Home Assistant entity ids that trigger a check when their state changes
    # entity id -> the only new state that triggers (e.g. "Flow finished"); other entities
    # trigger on any state change. Compared without regard to case.
    "only_states": {},
    "burst_interval_s": 2.0,  # seconds between checks during a burst
    "burst_duration_s": 30.0,  # how long a burst lasts after the last trigger
    "change_detection": False,
    "change_interval_s": 2.0,  # how often the region is compared
    # The share of the region that changed that counts as a change: the signature's cells (see
    # CHANGE_SIGNATURE_SIZE) that differ by more than CHANGE_CELL_DIFFERENCE from the last check's
    # (imaging.change_score). A car turning in 10-15 m from a doorbell changes 0.3-1 % of it in its
    # first second or two; the light at dusk and a still night none (docs/SCOPE.md, change detection).
    "change_share": 0.005,
    # Reading sensors (not a turning dial, which is read often while it moves): when a reading is
    # rejected, take one more picture retry_after_s later instead of waiting for the next regular
    # check. For what spoils a single picture (glare, mist on the glass, a wheel caught turning).
    # Once per rejected reading: when that one is rejected too, the regular check comes next. While
    # quick checks run after a trigger it waits for their end, and comes only when the last of them
    # was rejected.
    "retry_rejected": False,
    "retry_after_s": 60.0,
    # A light or switch that is turned on before a check takes its frame and off afterwards (a
    # lamp or flash next to the camera). Left alone when it is already on.
    "light_entity": "",
    # Wait between switching on and taking the frame. Frames are thrown away meanwhile (see
    # Checks._grab_in_light); an ESP32 camera at 1600x1200 takes about a second per frame, so 1 s
    # threw away only the stale one and the frame read was often dark.
    "light_delay_s": 2.0,
    # When the light is switched on: one of LIGHT_WHEN. "dark": a frame is taken without it first,
    # and the light switched on only when that frame is darker than RUNTIME["light_dark_below"].
    "light_when": "always",
    # How strong an ESP32 camera's own flash is for this sensor's pictures, in percent of full (the
    # firmware's &flash_level=, 1.6.0 on; older firmware lights it fully). Full is too much close up:
    # the glass over a meter reflects it and bright parts burn out, and the LED gets hot and the board
    # draws a lot. 35: the most light before the white of a meter's face burnt out (docs/ESP32_PLAN.md §8).
    "flash_level": 35,
    # How an ESP32 camera of ours (esphome/) is set up for this sensor's pictures: the keys of
    # CAMERA_SETTING_KEYS, sent with each snapshot. None: its kind's preset (CAMERA_PRESET_BY_KIND).
    # Only for a camera that answers as ours (an X-VisionState-Camera header); ignored for any other.
    "camera": None,
}
# An ESP32 camera's settings for a sensor (firmware 1.5.0 on), and the query key each is sent with.
# exposure_ms 0 is automatic exposure; more is a fixed exposure that long (about: the firmware turns
# it into the sensor's lines).
CAMERA_SETTING_KEYS = {
    "size": "size",
    "quality": "quality",
    "clock_mhz": "clock",
    "exposure_ms": "exposure",
    "gain": "gain",
    "ae_level": "ae",
}
CAMERA_SIZES = ("640x480", "800x600", "1024x768", "1280x1024", "1600x1200")
CAMERA_CLOCKS_MHZ = (20, 10)
CAMERA_GAINS = (2, 4, 8, 16, 32, 64, 128)  # the gain ceiling
# JPEG quality: lower is better. ae_level: how bright the automatic exposure aims (-2 to 2, firmware
# 1.7.0 on; 0 is the camera's own aim).
CAMERA_LIMITS = {"quality": (6, 40), "exposure_ms": (1, 500), "ae_level": (-2, 2)}
# The exposure a sensor gets when its exposure is switched from automatic to fixed: short, so what
# moves stays sharp (the "movement" preset's until 0.15.0b23).
CAMERA_FIXED_EXPOSURE_MS = 15
# Presets fill a sensor's settings in; the name shown is the preset's whose values a sensor has, or
# Custom. The keys are what firmware before 1.5.0 is asked for (?use=).
CAMERA_PRESETS = {
    "meter": {
        "name": "Meters and displays",
        "description": "Every pixel and less compression, for the digits; the subject stands still",
        # JPEG quality 10, as in Espressif's own example (8 until 0.15.0b19: safe too, but no one else's).
        # 10 MHz: at 20 MHz an OV3660 gave thin lines across most detailed 1600x1200 pictures (none in
        # 30 at 10 MHz, 2026-11-17); a meter needs no fast pictures, and gets twice the longest exposure.
        "settings": {"size": "1600x1200", "quality": 10, "clock_mhz": 10, "exposure_ms": 0, "gain": 4, "ae_level": 0},
    },
    "movement": {
        "name": "People, cars and animals",
        "description": "Automatic exposure: short in good light, so what moves stays sharp, longer in poor light",
        # Automatic since 0.15.0b23: a fixed 15 ms was nearly black in a dim room at any gain, and the
        # automatic exposure as sharp in a lit one (an OV3660, 2026-11-17). Gain up to 32 for the dark.
        # 1600x1200 since 0.16.0b8: a face a metre or two away was about 90 px wide at 800x600 and
        # 185 at 1600x1200, so faces (and plates) stay big enough further away; at 20 MHz (10 MHz
        # blurred faces: a longer exposure), no line glitches in 60 pictures on an OV3660 (2026-11-23).
        "settings": {"size": "1600x1200", "quality": 10, "clock_mhz": 20, "exposure_ms": 0, "gain": 32, "ae_level": 0},
    },
    "states": {
        "name": "States",
        "description": "Still things: a door, a gate, a light",
        "settings": {"size": "800x600", "quality": 10, "clock_mhz": 20, "exposure_ms": 0, "gain": 4, "ae_level": 0},
    },
}
# A preset's values before they were changed: a sensor that has them follows the preset to its new ones
# (written without ae_level, which settings from before 0.16.0b3 do not have).
CAMERA_PRESETS_BEFORE = {
    "meter": [
        {"size": "1600x1200", "quality": 8, "clock_mhz": 20, "exposure_ms": 0, "gain": 4},
        {"size": "1600x1200", "quality": 10, "clock_mhz": 20, "exposure_ms": 0, "gain": 4},
    ],
    "movement": [
        {"size": "800x600", "quality": 10, "clock_mhz": 20, "exposure_ms": 15, "gain": 16},
        {"size": "800x600", "quality": 10, "clock_mhz": 20, "exposure_ms": 0, "gain": 32},
    ],
}
CAMERA_PRESET_BY_KIND = {KIND_READING: "meter", KIND_OBJECTS: "movement", KIND_STATES: "states"}
# When a sensor's light is switched on for a check (triggers.light_when), with the names shown.
LIGHT_WHEN = {"always": "For every check", "dark": "Only when it is dark"}
TRIGGER_LIMITS = {
    "burst_interval_s": (0.5, 60.0),
    "burst_duration_s": (0.0, 600.0),
    "change_interval_s": (0.5, 60.0),
    "change_share": (0.001, 0.5),
    "retry_after_s": (5.0, 600.0),
    "light_delay_s": (0.0, 30.0),
    "flash_level": (1, 100),
}
TRIGGER_MAX_ENTITIES = 20
TRIGGER_STATE_MAX_LENGTH = 255  # Home Assistant's own limit for a state
# Entity domains offered for the light (anything homeassistant.turn_on / turn_off works on).
# A new sensor sends its values to Home Assistant. Off: it runs and records everything in
# VisionState, but its entities stay unavailable in Home Assistant (no values, no statistics) —
# for tuning a sensor before Home Assistant uses it.
SENSOR_PUBLISH_DEFAULT = True

LIGHT_DOMAINS = ("light", "switch", "input_boolean")
# New entity states that are ignored (the entity going offline is not a real event).
TRIGGER_IGNORED_STATES = {"unavailable", "unknown"}
CHANGE_SIGNATURE_SIZE = 48  # edge length of the greyscale thumbnail used for change detection
# A cell of the signature has changed when its grey value (0-1) moved by more than this: well above
# sensor noise and JPEG blocks, below a car or a person (like the per-pixel thresholds of other
# motion detectors, about 30 of 255).
CHANGE_CELL_DIFFERENCE = 0.10
# A probe decodes a JPEG only this many times larger than the signature (over its region), not
# whole: the same signature (to about 0.001), four to six times faster (imaging.decode_for_signature).
CHANGE_SIGNATURE_DECODE = 4

# --- Region of interest ------------------------------------------------------------

ROI_MAX_POINTS = 32  # corners of a polygon region
# Colour for everything outside a polygon region and for letterbox padding: the ImageNet
# mean, i.e. "nothing" for the AI model.
NEUTRAL_FILL = (124, 116, 104)

# Colours handed out to new states, in order. The UI reads colours from the API.
STATE_PALETTE = [
    "#ffa24c",
    "#5aa9ff",
    "#c39bff",
    "#7ee2b8",
    "#ff7b72",
    "#f5d76e",
    "#8fb8e0",
    "#e58fd0",
    "#a0d468",
]
MAX_STATES = 9  # keys 1-9 in the UI

# --- Review queue (active learning) ----------------------------------------

# Built-in defaults. The global rules are editable in the UI (stored in the database) and
# every sensor can override single fields; an unset field falls back to the global value.
REVIEW_DEFAULTS = {
    "enabled": True,
    "below": 0.85,  # flag frames whose confidence is below this (never lower than the sensor threshold)
    "cooldown_s": 300,  # at most one flagged frame per sensor per cooldown
    "flip_limit": 3,  # this many published changes ...
    "flip_window_s": 600,  # ... within this window counts as flip-flopping
    "spot_rate": 0.0,  # share of confident frames sent for a random spot check
}
REVIEW_QUEUE = {"page_size": 50}  # items the Review page loads at once (the newest, or one sensor's)
REVIEW_LIMITS = {
    "below": (0.0, 1.0),
    "cooldown_s": (0, 86_400),
    "flip_limit": (2, 50),
    "flip_window_s": (60, 86_400),
    "spot_rate": (0.0, 0.5),
}

# A reminder of a forgotten review queue: a notification in Home Assistant (and, if chosen, a push
# to a phone) once the oldest frame has waited `after_days` and at least `min_items` frames are
# waiting — never when a frame arrives. It goes away by itself when the queue is handled. Global
# (Settings → Review reminder), stored in the database.
REMINDER_DEFAULTS = {
    "enabled": True,
    "after_days": 7,
    "min_items": 1,
    "repeat": False,  # remind again every repeat_days while the frames still wait
    "repeat_days": 7,
    "notify_service": "",  # also push with this notify service ("notify.mobile_app_…"); "" = no push
}
REMINDER_LIMITS = {
    "after_days": (1, 90),
    "min_items": (1, 1000),
    "repeat_days": (1, 90),
}
REMINDER = {
    "check_interval_s": 3600,  # how often the queue's age is looked at (and right after it changes)
    "notification_id": f"{APP_SLUG}_review",  # one notification, replaced instead of piling up
    "test_notification_id": f"{APP_SLUG}_review_test",
    "title": "VisionState",
}

# --- Uploads ----------------------------------------------------------------

UPLOAD_LIMITS = {
    "max_file_mb": 2048,  # per uploaded file (videos can be large)
    "max_zip_members": 5000,  # images read from one ZIP archive
    "max_zip_member_mb": 50,  # uncompressed size of one image inside a ZIP
    "max_manifest_mb": 20,  # manifest.json of an imported sensor (5000 samples take about 2 MB)
}

VIDEO = {
    "frame_interval_s": 5.0,
    "dedupe_distance": 4,  # max hamming distance between perceptual hashes to count as duplicate
    "max_frames": 500,
}
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".bmp"}
VIDEO_EXTENSIONS = {".mp4", ".mkv", ".mov", ".avi", ".webm", ".m4v"}
JPEG_QUALITY = 90
THUMB_SIZE = 320

# --- Classifier -------------------------------------------------------------

# Logistic regression on L2-normalised embeddings. Higher C = more confident probabilities;
# 30 keeps clear frames well above the default threshold while ambiguous frames stay near 50%.
# Training stops when no gradient component exceeds tol (or after max_iter steps).
CLASSIFIER = {"C": 30.0, "max_iter": 3000, "tol": 1e-6}

# --- Quality hints ----------------------------------------------------------

QUALITY = {
    "min_samples_per_state": 20,
    "min_night_samples": 5,
    "cv_folds": 5,
    "imbalance_ratio": 0.5,  # smallest state below this share of the largest -> warning
    "max_suspects": 50,  # most "possibly mislabelled" samples listed on the Quality tab
}

# --- Storage of history frames -------------------------------------------------------
#
# History frames (state changes, flagged frames, object and reading events) are removed when they
# are older than history_days OR when all history frames together exceed history_max_gb —
# whichever comes first; the oldest go first, frames still waiting for review last. Training
# images are never removed automatically. Both are set in the app (Settings → Storage).

STORAGE_DEFAULTS = {
    "history_days": 7,
    "history_max_gb": 2.0,  # 0 = no size limit
}
STORAGE_LIMITS = {
    "history_days": (1, 365),
    "history_max_gb": (0.0, 1000.0),
}
# The history clean-up (engine/history.py): rows removed per transaction, and how old a frame no row
# lists must be before it is removed (a frame is written just before its row).
HISTORY_CLEANUP = {
    "batch": 500,
    "orphan_age_s": 3600.0,
}

# Training images moved from the media folder to the app's own storage (engine/history.py,
# move_samples). The copies left in the media folder are removed this many days after the move: until
# then, restoring the backup Home Assistant made before the update (it holds the app's storage, not
# the media folder) gives the older version back with every image it knew.
SAMPLES_MOVE = {
    "keep_old_days": 30,
}

# --- Browsing the history (the History page and each sensor's History tab) ---------------

HISTORY = {
    "page_size": 50,
    # Rows of one sensor this close in time are the same moment (a face seen and the question about
    # it): what is taught from one of them shows on the others too, where the box is the same.
    "same_moment_s": 3.0,
    "max_page_size": 200,
    "max_filter_values": 50,  # values of one filter (sensors, keys, events) in one request
    "window_presets_h": (1, 24, 24 * 7, 24 * 30),  # time windows offered besides "any time"
    "poll_s": 10.0,  # how often an open history asks whether newer rows matching its filter arrived
}
# What a history row can be, per sensor kind (a filter takes any of them; names are unique across
# kinds). api/history.py says which rows each one matches, the UI how it is named.
HISTORY_EVENTS: dict[str, tuple[str, ...]] = {
    KIND_STATES: ("change", "flagged"),  # a published change; a frame put in the review queue
    # "asked": "Is this Our car?"; "face_seen": a face nobody is named for (FACES["record_cooldown_s"]);
    # "plate_seen": a car of the household came, or an unknown plate was read (its plate event).
    KIND_OBJECTS: ("appeared", "cleared", "filtered", "asked", "face_seen", "plate_seen"),
    KIND_READING: ("value", "rejected", "verified"),  # verified: the user said whether it read right
    KIND_SOUND: ("heard", "quiet", "near"),  # a sound began to be heard; no longer; almost heard (asked about)
}

# --- Runtime ------------------------------------------------------------------

# What is sent to Home Assistant (engine/publishing.py). A sensor's picture (its image entity) and
# an object's attributes (boxes, last seen) are sent when what they show changes, and otherwise this
# often, so a dashboard is never far behind: Home Assistant stores every picture it gets, and every
# change of attributes, as a new state.
PUBLISH = {
    "refresh_s": 300.0,
    # An object's snapshot (imaging.snapshot): the boxes plus this share of their size on each side,
    # and at least this many pixels each way when the region has that much room.
    "snapshot_margin": 0.1,
    "snapshot_min_px": 300,
    "snapshot_quality": 85,
}

# Entities that exist in Home Assistant only when chosen on the sensor's Home Assistant tab
# (mqtt.entity_options); an object's snapshot is one too. A sensor made before the tab decides once,
# from what Home Assistant has switched on (engine.PublishingMixin.settle_entity_choices).
HA_ENTITIES_NOT_BY_DEFAULT = frozenset({"raw", "problem", "accepted", "rate", "reader_image"})

RUNTIME = {
    # Outside Home Assistant: refused addresses and host names are logged once each, up to this many.
    "refused_logged": 50,
    # MQTT: the wait before connecting again (six times that while no broker is configured), how
    # long the broker may take to answer a connect (aiomqtt's own default) and to confirm a removal.
    "mqtt_reconnect_s": 10.0,
    "mqtt_connect_timeout_s": 10.0,
    "mqtt_confirm_timeout_s": 10.0,
    "max_concurrent_inferences": 2,
    # Threads per model run (backbones.inference_threads) until the user chooses (Settings → AI model);
    # 0: one per core (backbones.cpu_cores).
    "inference_threads": 0,
    # CPU features shown with the speed test's results (backbones.cpu_flags), as /proc/cpuinfo names them.
    "cpu_flags": ("avx", "avx2", "fma", "avx512f", "avx512_vnni", "avx_vnni", "asimd", "asimddp"),
    "frame_cache_size": 5,  # recent frames kept per sensor so a label hits the frame the user saw
    # Sensors on the same camera: requests this close together share one picture (shared_frames.py),
    # and their checks fall on the same moments, with room for a late wake-up (engine.logic.aligned).
    "shared_frame_window_s": 0.1,
    "shared_frame_slack_s": 0.5,
    "retrain_delay_s": 1.0,  # coalesce rapid label clicks into one retrain
    "cleanup_interval_s": 600,  # history clean-up (age and size limits)
    "http_timeout_s": 15.0,
    # A camera picture larger than this is refused (a misconfigured URL streaming without end, a
    # decompression bomb): a 12-megapixel JPEG is a few MB, an 8K frame 33 megapixels.
    "max_frame_mb": 50,
    "rtsp_workers": 4,  # RTSP grabs at once (on threads of their own, see sources.FrameGrabber)
    # An RTSP stream grabbed again within this many seconds is kept open (sources.FrameGrabber); 0: never.
    "rtsp_keep_open_s": 5.0,
    # An RTSP stream kept open that decoded no frame for this long is closed and opened again
    # (RtspStream._video_packets): a doorbell's stream once stayed open 14 hours without a frame.
    # Above a camera's longest gap between key frames (a stream on standby decodes only those).
    "rtsp_stall_s": 30.0,
    # An RTSP stream is read in one thread and decoded in another (RtspStream._read_ahead): when
    # more than rtsp_queue_packets wait to be decoded (about two seconds of a 20 fps camera), they
    # are dropped at the next key frame; beyond rtsp_queue_max_packets (no key frame comes, or the
    # decoder hangs) at once. A decoder busy with one packet (a scan on a slow host) does not count as
    # a stall (rtsp_stall_s) for up to rtsp_decode_hang_s. At debug level how far behind the camera it
    # is read, and what waited, is logged every rtsp_lag_log_s (sources._StreamLag) and when the
    # stream ends.
    "rtsp_queue_packets": 40,
    "rtsp_queue_max_packets": 200,
    "rtsp_decode_hang_s": 120.0,
    "rtsp_lag_log_s": 60.0,
    # A Home Assistant camera looked at for a face or a plate is read over WebRTC
    # (FrameGrabber._grab_ha_stream, webrtc.WebRtcFeed), with snapshots meanwhile when it cannot be:
    # one that cannot stream that way is asked again after ha_stream_retry_s; one that gave no key
    # frame within webrtc_first_frame_s after webrtc_retry_s (a doorbell's first frame came in 1-2 s,
    # now and then 15; a generic camera's went through FFmpeg in Home Assistant and lost a tenth of
    # its packets). A stream that sent no frame for webrtc_stall_s is opened again;
    # webrtc_queue_frames frames wait for the stream's thread at most. Its UDP sockets get
    # webrtc_receive_buffer bytes, as far as the system allows (a key frame at 2560 x 1920 is 400 kB
    # at once; with aioice's own 256 kB, 512 kB in Linux, an app's container dropped 6-8 % of the
    # packets and never got a key frame whole: docs/SCOPE.md §6).
    "ha_stream_retry_s": 600.0,
    "webrtc_first_frame_s": 15.0,
    "webrtc_retry_s": 60.0,
    "webrtc_stall_s": 10.0,
    "webrtc_queue_frames": 120,
    "webrtc_receive_buffer": 4 * 1024 * 1024,
    # A sensor with faces or plates on a stream (an RTSP address, or a Home Assistant camera over
    # WebRTC) keeps it open between the checks, decoding only its key frames, so that a burst of
    # checks has every frame at once: opening one when something is seen takes a second or two,
    # and a car's plate can be readable for only three as it turns in. Closed when not asked for
    # in stream_standby_s; the packets after a key frame kept for a burst are dropped beyond
    # stream_standby_max_packets (a camera with no key frames).
    "stream_standby_s": 120.0,
    # A look between the checks (sources.Look) keeps the face or plate found with this much of its
    # size around it on every side (aligning a face needs a little room), not its whole region.
    "look_margin": 0.6,
    # A region looked at between the checks is cut at every so many pixels that its longest side is
    # at most this: a vehicle's region at full size made the stream's thread convert megabytes
    # several times a second (on Linux about 200 MB more held, measured).
    "scan_side": 960,
    "stream_standby_max_packets": 600,
    "max_image_megapixels": 60,
    "loop_retry_s": 30.0,  # a sensor's loop failed unexpectedly (database busy): try again after this
    # A sensor deleted while a check of it runs: its loop is waited for this long at most
    # (Runtime.sensor_deleted), so that the check does not write history after it is gone.
    "delete_wait_s": 10.0,
    "night_colorfulness": 4.0,  # mean channel difference below this = greyscale/IR image
    "ha_reconnect_delay_s": 10.0,  # wait before reconnecting to the Home Assistant event stream
    # The entity IDs Home Assistant gave our entities (its entity registry): read again this often,
    # and this long after discovery was published (so Home Assistant has created the entities).
    "entity_registry_refresh_s": 300.0,
    "entity_registry_delay_s": 5.0,
    # A view with live frames (region editor, labelling, the wizard) holds a sensor's light on with
    # a lease it renews this often; a lease not renewed in time is let go (closed tab, phone put away).
    "light_view_renew_s": 10.0,
    "light_view_lease_s": 30.0,
    "light_sweep_s": 5.0,  # how often expired leases are looked for
    # While a check's light warms up, a frame is fetched (and thrown away) this often: a camera
    # that hands out a picture it took earlier (ESP32) gives a fresh one, and adjusts its exposure.
    "light_warmup_interval_s": 1.0,
    # A frame darker than this (its mean brightness, 0-255) is "dark" for a light switched on only
    # when it is dark. Measured on ESP32-CAMs at night: 3-10 without the light, 40-150 with it.
    "light_dark_below": 25,
    # How long it is trusted that a sensor's light is (or is not) its ESP32 camera's own flash, as
    # Home Assistant's registry said (engine/checks.py _own_flash).
    "own_flash_check_s": 600,
    # A light VisionState switched off this recently may still be reported "on" by Home Assistant;
    # the next check switches it on (and waits) anyway instead of taking it for somebody else's.
    "light_off_settle_s": 10.0,
}


def merge_review(global_rules: dict | None, sensor_overrides: dict | None) -> dict:
    """Effective review rules: built-in defaults < global rules < non-empty sensor overrides."""
    merged = {**REVIEW_DEFAULTS, **(global_rules or {})}
    merged.update({k: v for k, v in (sensor_overrides or {}).items() if v is not None and k in REVIEW_DEFAULTS})
    return merged


def merge_reminder(stored: dict | None) -> dict:
    """The review reminder: stored values on top of REMINDER_DEFAULTS."""
    return {**REMINDER_DEFAULTS, **{k: v for k, v in (stored or {}).items() if k in REMINDER_DEFAULTS}}


def teach_defaults(backbone: str) -> dict:
    """The tunable teaching limits as they are by default for ``backbone``."""
    return {key: TEACH_BY_BACKBONE.get(backbone, {}).get(key, TEACH[key]) for key in TEACH_TUNABLE}


def merge_teach(backbone: str, global_limits: dict | None, sensor_overrides: dict | None) -> dict:
    """Effective teaching limits (all of TEACH): defaults of the backbone < global < sensor overrides."""
    merged = {**TEACH, **teach_defaults(backbone)}
    for overrides in (global_limits, sensor_overrides):
        merged.update({k: v for k, v in (overrides or {}).items() if v is not None and k in TEACH_TUNABLE})
    return merged


def merge_objects(stored: dict | None) -> dict:
    """Object settings of a sensor: stored values on top of OBJECT_DEFAULTS."""
    merged = {**OBJECT_DEFAULTS, **(stored or {})}
    merged["classes"] = list(merged.get("classes") or [])
    merged["custom"] = [dict(label) for label in merged.get("custom") or []]
    merged["teach"] = {k: v for k, v in (merged.get("teach") or {}).items() if k in TEACH_TUNABLE and v is not None}
    merged["faces"] = merge_faces(merged.get("faces"))
    merged["plates"] = {k: type(v)((merged.get("plates") or {}).get(k, v)) for k, v in PLATE_DEFAULTS.items()}
    return merged


def merge_faces(stored: dict | None) -> dict:
    """Face settings of an object sensor: whether it is on and asks (stored on top of
    FACE_DEFAULTS), and its own values of FACE_TUNABLE (only the ones it set; see faces.merge_limits)."""
    stored = stored or {}
    merged = {k: stored.get(k, FACE_DEFAULTS[k]) for k in ("enabled", "ask_unknown", "burst")}
    merged.update({k: float(stored[k]) for k in FACE_TUNABLE if stored.get(k) is not None})
    return merged


def faces_on(objects: dict) -> bool:
    """Whether an object sensor recognises faces: switched on, and it looks for people."""
    return bool(objects["faces"]["enabled"]) and "person" in objects["classes"]


def plates_on(objects: dict) -> bool:
    """Whether an object sensor reads licence plates: switched on, and it looks for a vehicle."""
    return bool(objects["plates"]["enabled"]) and any(c in VEHICLE_CLASSES for c in objects["classes"])


def face_burst_on(objects: dict) -> bool:
    """Whether an object sensor checks more often while looking for a face (FACE_DEFAULTS["burst"])."""
    return faces_on(objects) and bool(objects["faces"]["burst"])


def plate_burst_on(objects: dict) -> bool:
    """Whether an object sensor checks more often while reading a plate (PLATE_DEFAULTS["burst"])."""
    return plates_on(objects) and bool(objects["plates"]["burst"])


def active_custom(objects: dict) -> list[dict]:
    """The sensor's own labels that are in use: those whose class is still selected."""
    return [label for label in objects["custom"] if label["parent"] in objects["classes"]]


def merge_sound(stored: dict | None) -> dict:
    """Sound settings of a sensor: stored values on top of SOUND_DEFAULTS."""
    merged = {**SOUND_DEFAULTS, **(stored or {})}
    merged["sounds"] = list(merged.get("sounds") or [])
    merged["thresholds"] = {k: float(v) for k, v in (merged.get("thresholds") or {}).items() if v is not None}
    merged["custom"] = [dict(label) for label in merged.get("custom") or []]
    return merged


# What a new reading sensor starts with where it differs from what a stored one without it has.
READING_NEW_SENSOR = {"straighten": True}


def extra_digits(reading: dict) -> int:
    """Digits a reading sensor reads beyond its wheels: one per pointer dial. Only a mechanical
    counter read by a wheel reader has them. ("fraction", the last wheel's tenth as one more digit,
    was offered in 0.12.0b1 only: a sensor that stored it reads as one without it.)"""
    if reading.get("display") != "counter" or reading.get("counter_reader") != "wheels":
        return 0
    return len(reading.get("dials") or [])


def value_decimals(reading: dict) -> int:
    """Decimals of the value a reading sensor publishes: its own, and one more per extra digit."""
    return int(reading.get("decimals", 0)) + extra_digits(reading)


def merge_reading(stored: dict | None) -> dict:
    """Reading settings of a sensor: stored values on top of READING_DEFAULTS."""
    return {**READING_DEFAULTS, **(stored or {})}


def merge_triggers(stored: dict | None) -> dict:
    """Trigger settings of a sensor: stored values on top of TRIGGER_DEFAULTS. A camera use from
    before the camera settings (0.15.0b18 and older: "camera_use") becomes its preset's settings, and
    a preset's old values its new ones (CAMERA_PRESETS_BEFORE)."""
    merged = {**TRIGGER_DEFAULTS, **(stored or {})}
    merged["entities"] = list(merged.get("entities") or [])
    merged["only_states"] = dict(merged.get("only_states") or {})
    # Until 0.16.0b15 a change was a mean difference over the region ("change_threshold"): a
    # threshold of that means nothing for the share, so the sensor gets the default.
    merged.pop("change_threshold", None)
    old_use = merged.pop("camera_use", "")
    camera = dict(merged.get("camera") or {})
    if not camera and old_use in CAMERA_PRESETS:
        camera = dict(CAMERA_PRESETS[old_use]["settings"])
    plain = {k: v for k, v in camera.items() if not (k == "ae_level" and v == 0)}
    for key, before in CAMERA_PRESETS_BEFORE.items():
        if plain in before:
            camera = dict(CAMERA_PRESETS[key]["settings"])
    if camera:
        camera.setdefault("ae_level", 0)  # settings from before the exposure level (0.16.0b3)
    merged["camera"] = camera or None
    return merged


def camera_settings(triggers: dict | None, kind: str) -> dict:
    """The settings an ESP32 camera of ours is set up with for a sensor: its own, or its kind's preset."""
    preset = CAMERA_PRESETS[CAMERA_PRESET_BY_KIND.get(kind, "states")]["settings"]
    return {**preset, **(merge_triggers(triggers)["camera"] or {})}


def camera_preset(settings: dict) -> str | None:
    """The preset whose values these are (CAMERA_PRESETS), or None: custom."""
    return next((key for key, preset in CAMERA_PRESETS.items() if preset["settings"] == settings), None)


# --- Privacy -----------------------------------------------------------------

# Query parameters whose values are hidden in logs, error messages and exports (e.g. Reolink ?user=&password=).
SECRET_QUERY_KEYS = ("user", "username", "password", "pass", "pwd", "token", "access_token", "key", "apikey", "auth")
# Fields whose values are hidden in log lines, as "key": "value" or key=value: a library's debug log may
# quote what it sends, such as the websockets client its login to Home Assistant with the app's token.
SECRET_FIELD_KEYS = ("access_token", "refresh_token", "token", "password", "api_key", "client_secret")
# Remove camera credentials from exported sensor bundles (the importer re-enters them).
EXPORT_STRIP_CREDENTIALS = True

# --- Backup (export and restore everything, backup.py) ------------------------

# What a backup holds, in parts the user can leave out at export (the ticks in Settings → Backup).
# Every table of db.py and every folder of Settings belongs to exactly one part, or is named in
# BACKUP_LEFT_OUT: tests/test_backup.py fails for a new table or folder that is not, so nothing
# added later is silently missing from a backup. The database goes along whole (new columns
# need nothing here); a left-out part's rows are deleted from the copy.
# "restore": "replace" — a restore empties the part's folders here, also when the backup does not
# hold the part (its rows are gone); "add" — the backup's files are added, nothing here is removed.
BACKUP_PARTS: dict[str, dict] = {
    "sensors": {
        "optional": False,
        "tables": ("sensor", "state", "model_info", "reading_watch", "setting"),
        "folders": ("heads_dir",),
        "restore": "replace",
    },
    "samples": {
        "optional": True,
        "tables": ("sample", "sample_label", "embedding"),
        "folders": ("samples_dir", "old_samples_dir"),
        "restore": "replace",
    },
    "faces": {
        "optional": True,
        "tables": ("person", "face", "face_embedding"),
        "folders": ("faces_dir",),
        "restore": "replace",
    },
    "history": {
        "optional": True,
        "tables": ("prediction", "reading_stat"),
        "folders": ("history_dir", "clips_dir"),
        "restore": "replace",
    },
    "models": {"optional": True, "tables": (), "folders": ("models_dir",), "restore": "add"},
}
# Folders never in a backup: made again when asked for. A restore empties them (they are keyed by row IDs).
BACKUP_LEFT_OUT = ("sample_thumbs_dir", "thumbs_dir")
BACKUP = {
    "format": 1,  # the archive's layout (backup.json "format"); a restore refuses a newer one
    "credentials": False,  # camera passwords in the backup: off unless the user ticks it
    "max_restore_gb": 50,  # largest backup a restore takes
    "free_margin_mb": 200,  # free disk space kept on top of what a restore needs
    "chunk_kb": 1024,  # streamed download: size of each piece
    "hold_requests_s": 120,  # requests made while a restore swaps the data wait this long for it
    "release_wait_s": 60,  # a restore waits this long for the stopped runtime's work to let go of the database
}

SUPERVISOR_URL = "http://supervisor"
INGRESS_PROXY_IP = "172.30.32.2"
# Outside Home Assistant the names a request may be sent to besides an address and VISIONSTATE_ALLOWED_HOSTS.
LOCAL_HOST_NAMES = ("localhost",)


@dataclass
class Settings:
    """Settings resolved from the app options file and environment variables."""

    data_dir: Path
    media_dir: Path
    frontend_dir: Path
    bundled_models_dir: Path
    log_level: str = "info"
    mqtt_host: str = ""
    mqtt_port: int = 1883
    mqtt_username: str = ""
    mqtt_password: str = ""
    discovery_prefix: str = "homeassistant"
    port: int = 8099
    supervisor_token: str = ""
    ha_url: str = ""
    ha_token: str = ""
    # Outside Home Assistant (no Ingress): the addresses and networks that may use the app, comma
    # separated (``192.168.1.0/24, 10.0.0.5``); empty = every address. Loopback (the container itself) always may.
    allowed_clients: str = ""
    # Outside Home Assistant: the host names the app may be opened by, comma separated
    # (``visionstate.lan, vs.example.com``), besides an address and localhost (DNS rebinding).
    allowed_hosts: str = ""

    @property
    def models_dir(self) -> Path:
        return self.data_dir / "models"

    @property
    def faces_dir(self) -> Path:
        """Faces taught to object sensors: in the app's own storage, never in the media folder
        (Home Assistant's media browser shows that to every user)."""
        return self.data_dir / "faces"

    @property
    def heads_dir(self) -> Path:
        return self.data_dir / "heads"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "visionstate.db"

    @property
    def samples_dir(self) -> Path:
        """Training images (and the boxes taught to object sensors): in the app's own storage, like
        the database that lists them, so a backup holds both."""
        return self.data_dir / "samples"

    @property
    def old_samples_dir(self) -> Path:
        """Where training images were kept before they moved to ``samples_dir`` (read until moved)."""
        return self.media_dir / "samples"

    @property
    def sample_thumbs_dir(self) -> Path:
        """Thumbnails of training images: next to them, left out of backups (made again when asked for)."""
        return self.data_dir / "thumbs" / "sample"

    @property
    def history_dir(self) -> Path:
        return self.media_dir / "history"

    @property
    def thumbs_dir(self) -> Path:
        return self.media_dir / "thumbs"

    @property
    def clips_dir(self) -> Path:
        """Sound clips of the history: in the app's own storage, never in the media folder (Home
        Assistant's media browser shows that to every user, and a clip may hold people's voices)."""
        return self.data_dir / "clips"

    @property
    def is_supervised(self) -> bool:
        return bool(self.supervisor_token)

    @property
    def allowed_networks(self) -> list[ipaddress.IPv4Network | ipaddress.IPv6Network]:
        """``allowed_clients`` as networks (an address is a network of one); ValueError names a wrong entry."""
        networks = []
        for entry in (e.strip() for e in self.allowed_clients.split(",")):
            if entry:
                try:
                    networks.append(ipaddress.ip_network(entry, strict=False))
                except ValueError:
                    raise ValueError(f"VISIONSTATE_ALLOWED_CLIENTS: {entry!r} is not an address or a network") from None
        return networks

    @property
    def allowed_host_names(self) -> frozenset[str]:
        """``allowed_hosts`` as the names a request's Host header may give (lower case, no port)."""
        return frozenset(n.strip().lower().rstrip(".") for n in self.allowed_hosts.split(",") if n.strip())

    def ensure_dirs(self) -> None:
        for path in (
            self.data_dir,
            self.models_dir,
            self.heads_dir,
            self.faces_dir,
            self.samples_dir,
            self.sample_thumbs_dir,
            self.history_dir,
            self.thumbs_dir,
            self.clips_dir,
        ):
            path.mkdir(parents=True, exist_ok=True)


def load_settings() -> Settings:
    """The app's settings: its options in Home Assistant (``options.json``), else environment
    variables (``VISIONSTATE_<OPTION>``, for running it outside Home Assistant), else defaults."""
    env = os.environ
    data_dir = Path(env.get("VISIONSTATE_DATA", "/data"))
    options: dict = {}
    options_file = data_dir / "options.json"
    if options_file.exists():
        options = json.loads(options_file.read_text(encoding="utf-8"))

    def opt[T: (str, int)](name: str, default: T) -> T:
        value = options.get(name)
        if value in (None, ""):
            value = env.get(f"VISIONSTATE_{name.upper()}", default)
        return type(default)(value)

    return Settings(
        data_dir=data_dir,
        media_dir=Path(env.get("VISIONSTATE_MEDIA", f"/media/{APP_SLUG}")),
        frontend_dir=Path(env.get("VISIONSTATE_FRONTEND", "/app/frontend/dist")),
        bundled_models_dir=Path(env.get("VISIONSTATE_BUNDLED_MODELS", "/opt/visionstate/models")),
        log_level=opt("log_level", "info"),
        mqtt_host=opt("mqtt_host", ""),
        mqtt_port=opt("mqtt_port", 1883),
        mqtt_username=opt("mqtt_username", ""),
        mqtt_password=opt("mqtt_password", ""),
        discovery_prefix=opt("discovery_prefix", "homeassistant"),
        port=int(env.get("VISIONSTATE_PORT", 8099)),
        supervisor_token=env.get("SUPERVISOR_TOKEN", ""),
        ha_url=env.get("HA_URL", ""),
        ha_token=env.get("HA_TOKEN", ""),
        allowed_clients=env.get("VISIONSTATE_ALLOWED_CLIENTS", ""),
        allowed_hosts=env.get("VISIONSTATE_ALLOWED_HOSTS", ""),
    )
