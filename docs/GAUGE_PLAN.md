# Gauges: research and plan

A reading sensor that reads **needles on scales**: a pressure gauge on a boiler or a water pump, a
dial thermometer on a heating pipe, a hygrometer, a float gauge on an oil tank, an aneroid
barometer, and **every gauge of an engine panel** at once (a boat's or a generator's: rev counter,
coolant temperature, oil pressure, fuel, battery voltage). Each gauge reports the value its needle
points at (1.8 bar, 62 °C, 45 %). It applies to the `reading` sensor kind. Researched and planned
with the maintainer on 2026-12-12 (§1, §3). No user has asked for it yet. Discussion #82 (the level of
the water in a well) might be solved by a float gauge if the well has one.

## 1. What was asked, and what is proposed

**Asked for** (the maintainer, 2026-12-12):
- Gauges, "low-hanging fruit for us": reuse what the pointer dials and turning dials have, and improve
  those parts at the same time where the research finds a way.
- With three photos of engine panels: "we should be able to read all of this": the rev counter,
  temperature, oil pressure, fuel and voltage gauges, the warning lamps (water temperature, oil
  pressure low, voltage low, battery charge), the hour meter's display and a digital voltmeter.
- **Several gauges in one picture, built for from the start.**
- The scale set from marks the user points at; a needle off the scale rejected (both as proposed).
- **How much a value must change before it is sent: a setting**, as some want to catch pressure
  surges and the like.
- The needle's colour as a setting, "probably": find out which colours are usual (§2).
- What other programs do (§2); and many more pictures than the first dozen (§2).

**Proposed here** (not asked for; each for the maintainer to decide): the long-needle path in the needle reader, the needle's colour taken from a tap on
the needle, the outputs, and the order of §7.

## 2. What we learned

**Gauges in a home** (2026-12-12):

| Gauge | Scale | Needle | Notes |
|---|---|---|---|
| Boiler or heating pressure | 0–4 bar | black, often with a red set or drag pointer | 270°; rests on a stop pin a little below 0 without pressure |
| Water pump or well pressure | 0–6, 0–10 bar, 0–1.6 MPa, psi | black with a counterweight | some have two scales (bar and psi) |
| Dial thermometer on a pipe | 0–120 °C, °F | black or red, thin | small (40–80 mm): needs enough pixels |
| Hygrometer, thermo-hygrometer | 0–100 % | thin black; a hair hygrometer's scale is **not linear** | a thermo-hygrometer has two dials on one face |
| Float gauge on an oil tank | 0–1 or litres | short, wide | an arc of 90° or less |
| Aneroid barometer | 950–1050 hPa, inHg | thin black, plus a **set hand** in brass | the set hand is moved by hand |
| Engine panel: rev counter | 0–40 ×100 rpm, about 240° | red, long | an hour meter's LCD below the hub |
| Engine panel: temperature, oil pressure | °F and °C, bar and psi: **two scales** on one face | red | black face, white print, a dark hub cap hiding the needle's root |
| Engine panel: fuel | E – ½ – F: **no numbers** | red | the user gives the marks values (0, 50, 100 %) |
| Engine panel: voltmeter | 8–16 V | red | |

**Needle colours** (makers' pages, 2026-12-12): gauges for industry and the home mostly have a
**black needle on a white face** (WIKA, Bourdon, Baumer under EN 837-1), some a white one. Engine and
boat gauges mostly have a **red needle on a black face** (VDO, Faria), also white, yellow or orange,
and lit from behind at night. Many pressure gauges have a second, **red drag pointer** ("tell-tale")
that the needle pushes up and leaves at the highest pressure until it is reset; a white one
keeps the lowest. A barometer's set hand is brass. So two needles on one face are common, and their
colour is what tells them apart.

**What other programs do** (2026-12-12):

| Program | What it does |
|---|---|
| ESPHome `analog_gauge_reader` (pull request 22989, open, not merged) | several dials from one ESP32 camera frame; per dial its crop, needle type, a **colour to look for**, a **centre circle to ignore** (a hub cap), the angle range, direction, value range and a **calibration map**; per dial a value, needle angle and confidence entity; a frame where a dial has no needle is dropped and the last values stay |
| ha-gauge-reader (Home Assistant app, OpenCV, no licence) | one gauge: its centre, start angle, sweep, min and max typed in by hand |
| manometer-reader (ESP32-CAM and a Python service, OpenCV) | one 0–3 bar gauge: adaptive threshold, Hough lines; a light pulsed round each picture; low and high alerts |
| Commercial gauge reading (iFactory, Conduct Science, Noema and others) | **up to about 12 gauges per camera**, calibrated per gauge, alarm levels; a detector finds each gauge and a classic reader reads it (an IEEE 2022 study found that pairing the most robust) |
| Open Gauge Reader (Apache-2.0, heads on SmolVLM-256M) | reads gauges it has never seen, the printed numbers too; **about 33 s a photo on a CPU** by its README |
| Research | reading the scale from its print (Reitsma et al., *Under pressure*, ICRA 2024: under 2 % error); keypoint models trained on drawn gauges (arXiv 2308.14583); large vision-language models still read gauges poorly (MeasureBench, arXiv 2510.26865) |

What VisionState takes from them: several gauges per picture is the usual case; a calibration by
marks; the needle's colour as a setting; the hub cap left out; the last value kept when a needle is
not found (every reading does that already). Alarm levels are Home Assistant's work (automations).

**The needle reader we have, on gauges** (`dials.read_needle`, at 96 px as
`settings.READING["dial_size"]` and at 192 px): on four photos from Wikimedia Commons it read the
**counterweight instead of the tip** (180° off) of a pump gauge, took a printed number for the needle
of a hygrometer, and failed on a dusty manometer. It was made for the short dials of water meters:
it takes thin parts away to lose print and the circle, and that also takes away a long, thin
needle's tip.

**A long-needle path, tried in a script** (not built): the needle is the **longest run of "ink" that
starts at the hub**. For each of 720 angles the ink along the ray from the hub outwards is sampled.
The run may start up to 0.45 of the radius out, behind a hub cap, and gaps of a few samples are
bridged. Print is not joined to the hub, the ticks lie on the outer ring, and a counterweight is
short, so the needle reaches furthest. The hub is searched within 0.1–0.15 of the radius of the
circle's centre. It takes 21 ms a dial with 5×5 hub places, at 192 px; 96 px is too small for a thin
needle.

*Ink* can be:
- anything unlike the face (darker, lighter or redder);
- red only;
- the colour of the needle where the user taps it (the ESPHome component's colour target).

**Measured** (2026-12-12; angles of a needle's pivot to its tip, 6° is about 2 % of a 270° scale):

| Set | Reader we have | Long path: anything unlike the face | Long path: needle colour |
|---|---|---|---|
| 4 Commons photos, the circle moved by up to 0.1 of its radius, 6 cuts each | 1 of 4 right | right on 3, the dusty one in 5 of 6 | — |
| 10 gauges of two engine panels (the maintainer's photos), 6 cuts each | — | within about 9°, white print on a black face counts as ink | **red: all 60 within about 5°**, reflections included |
| 418 labelled photos of Open Analog Gauge Keypoints (below), circle on the labelled pivot | within 6°: 23 % (none found: 16 %) | within 6°: 48 %, within 15°: 68 %, turned round: 9 % | **tapped: within 3°: 48 %, within 6°: 66 %, within 15°: 77 %**, turned round: 7 % |

- The keypoint photos are "in the wild": museum pieces, product photos, gauges at an angle that
  was not straightened, faces with two scales (within 6°: 57 % tapped) and second pointers (65 %).
  A camera that is fixed in place, a region that is straightened and the Review answers
  of §6 should do better. No result here comes from a picture the reader was tuned on, except the
  four Commons photos.

**As built** (`dials.read_long_needle`, 2026-12-12; the benchmark is scripts/bench3.py and
scripts/bench_variant.py in /VisionStateLocal/gauges/). Two changes from the script above made
the most difference: when several pivots give an equally long run, the one nearest the middle wins
(runs are counted in samples, so ties are common, and the middle is where the user put the circle);
and the angle is the main axis of the needle's own ink along the run, not the ray from the pivot found,
so a pivot found beside the needle's line no longer tilts it.

| 418 keypoint photos | within 3° | within 6° | within 15° | no needle | turned round |
|---|---|---|---|---|---|
| auto, circle on the pivot | 57 % | 63 % | 67 % | 9 % | 9 % |
| tapped colour, circle on the pivot | 69 % | 75 % | 80 % | 4 % | 5 % |
| tapped colour, circle moved by up to 0.05 of the needle's length | 69 % | 76 % | 80 % | 4 % | — |
| tapped colour, moved by up to 0.1 | 63 % | 73 % | 79 % | 3 % | — |

- **How sure it is** tells good reads from bad (tapped): of the reads with a certainty of 0.3 or more
  (77 % of them) 84 % are within 6°; from 0.5 (55 %) 88 %; from 0.7 (31 %) 93 %. A gauge's default
  threshold belongs near 0.3–0.5, lower than a display's.
- The ten engine panel gauges: all 60 cuts within about 2° (the two that were off by 7° by eye were
  the eye's error: the needle as found lies on the needle). The three Commons photos in the tests:
  within 2–4°. About 80 ms a dial on a desktop CPU (auto tries red first, then anything).
- Drawn gauges in the tests: within 1.5° round the whole scale on a white face with a black needle and
  counterweight and on a black face with a red needle under a hub cap, within 2° with the circle 0.1
  off the pivot, and a tapped black needle read past a red drag pointer.
- **The reader we have is not replaced:** on the 72 real dials of `tests/assets/meter_readings`
  the long path differs from it on 30 (no pale-pointer path, wide pointers, dim red needles), and on
  the US gas meter's test dials (`gas_test_dials.jpg`) the reader we have is the better one.
- A digital voltmeter and an hour meter's LCD are digital displays, read today. The warning lamps are
  a state sensor's work today, but it needs pictures of each lamp lit, and an alarm lamp is seldom
  lit (§6).

**Home Assistant units** (UnitOfPressure in homeassistant/const.py, dev branch, 2026-12-12): the
`pressure` device class takes mPa, Pa, hPa, kPa, bar, cbar, mbar, mmHg, inHg, inH₂O, psi and atm,
**not MPa and not kgf/cm²**, both common on gauges. `humidity` takes %; `temperature` °C, °F and K;
`voltage` μV, mV, V, kV and MV. rpm has no device class. None of `pressure`, `humidity` and
`voltage` is in `settings.READING_DEVICE_CLASSES` yet.

**Pictures** (2026-12-12). Tests may use CC0 and public-domain pictures (`tests/assets/README.md`),
or gauges our own code draws. A local benchmark in `/VisionStateLocal/` may use any picture whose
licence allows it, with its source listed.

| Source | What | For |
|---|---|---|
| Open Analog Gauge Keypoints (Hugging Face, v1.2) | 678 real gauge photos, each with its needle's pivot and tip marked, 213 with the scale's ends and the reading; each photo's author, licence and source page listed. **130 are CC0 or public domain** (73 CC0, 57 public domain: ammeters, barometers, voltmeters, pressure gauges, hygrometers, rev counters …); the others CC BY or CC BY-SA. The labels are CC BY or CC BY-SA | the benchmark (all 678, with their labels); tests: the 130, labelled by us |
| Wikimedia Commons, searched by licence template | 585 candidates for 15 searches; about a third are gauges a test can use, among them panels of several gauges | tests |
| Openverse (CC0 and the public domain mark, Commons left out) | about 230 for 13 searches: Flickr, rawpixel, StockSnap, Europeana. The Dutch defence image bank (NIMH, CC0) has panels of many manometers from submarines, and a diesel control panel | tests, after each source page is checked |
| Drawn by `tests/displays.py` | gauges and engine panels of any kind: black or white faces, red, black and white needles, hub caps, two scales, a drag pointer, glare, turned and seen at an angle; their angles are exact | tests, the e2e seed, the fake camera |
| The maintainer's three engine panel photos | product photos, licence unknown | local only, never in the repository |

## 3. Decisions (2026-12-12) and proposals

**Decided by the maintainer:**

1. **Several gauges in one picture, from the start**, and several *types* in one picture (an engine
   panel's gauges with its hour meter's display). First built as items of one reading sensor; changed
   the same day: **a sensor per gauge**, the sensors on one camera sharing their pictures and light
   ([`READINGS_PLAN.md`](READINGS_PLAN.md)).
2. **The scale is set by pointing at its marks.** On the straightened picture (shown large, with
   each needle as found), the user taps the first and the last mark of a gauge's scale and types
   their values (0 and 4 bar; E and F as 0 and 100 %). More marks are optional and make an uneven
   scale right (a hair hygrometer). Between two marks the value goes in a straight line with the
   angle. The scale runs clockwise from the first mark unless the marks say otherwise.
3. **Off the scale:** a needle a little below the first mark (a stop pin at 0) reads as the first
   value. One further out, in the gap between the ends, is rejected with a new problem key,
   off_scale, and goes to Review like any rejected reading.
4. **The change that is sent is a setting per gauge:** a value is published when it differs from the
   last one sent by at least this much. 0 sends every change, for pressure surges. The default is a
   small share of the scale's span, above a still needle's jitter (a degree or two), so Home
   Assistant does not get a row at every check (`docs/SCOPE.md` §8).
5. **The needle's colour is a setting per gauge** (§2).

**Chosen by Claude, as the maintainer asked ("judge what is best"), 2026-12-12:**

- **A gauge is a type of reading sensor** (display `gauge`), beside a digital display, a mechanical
  counter and a turning dial. Its place is a circle in the plane of the sensor's region centred on the
  needle's **pivot**, its radius the needle's length (as a counter's pointer dials, `dials.dial_box`);
  without one, the circle inside the region. It is placed and sized in `GaugeEditor`, where its marks
  and the needle's colour are tapped too.
- **A gauge's settings:** the marks of its scale, unit, device class and decimals, the needle's
  colour, and the change that is sent. Its value entity has the gauge's unit and device class
  (`pressure`, `temperature`, `humidity`, `voltage`, or none for rpm and fuel in %).
- **The needle's colour: tapped on the needle**, offered as the gauge is placed (the editor shows the
  needle as found, and a tap on the real one takes its colour); *auto* (red when a long red needle is
  found, otherwise anything unlike the face) until then. A tapped colour read real photos best (§2:
  within 6° from 48 % to 66 %), and a tap on the black needle also leaves out a red drag pointer and a
  brass set hand. This is the ESPHome component's colour target, set by a tap instead of typed.

**Proposed (for the maintainer to decide):**

- **The long-needle path** joins `dials.read_needle` as a path of its own (§2), in `dials.py`, shared:
  a turning dial can use it for a sweep hand across a whole face (a US water meter's; no picture of
  one yet).
- **Pressure surges** (decision 4): a change from one check to the next of more than a setting starts
  a burst of checks, the turning dial's mechanism (the trigger's `burst_interval_s` for
  `burst_duration_s`), so the peak is seen while it lasts. A surge of milliseconds (a water hammer)
  falls between any camera's pictures; **a drag pointer** keeps it: it can be a gauge of its own on
  the same circle, its colour tapped on the red pointer, reporting the highest value since it was
  reset.

## 4. Settings

A gauge's settings (`settings.READING_DEFAULTS["gauge"]`, carried by export, import and backup): its
circle, marks, unit, device class, decimals, needle colour and the change that is sent. Tunables in a new block of `settings.py`: the cut size (192), the ray's
reach, how far the hub is searched, how far below the first mark still counts as it, the default
change that is sent, and the threshold a new gauge sensor starts with (a gauge's certainty runs lower than a display's
confidence).

## 5. Improvements to what exists, found on the way

- **`pressure`, `humidity` and `voltage` for every reading** in `settings.READING_DEVICE_CLASSES` and
  `settings.HA_DEVICE_CLASS_UNITS`, with Home Assistant's unit lists (§2): a digital display of
  pressure, humidity or voltage (the panel's digital voltmeter) gains them too. MPa and kgf/cm²
  stay without a device class (Home Assistant would refuse the entity), or the UI offers to report
  an MPa scale in bar or kPa.
- **A sweep hand for turning dials** through the long-needle path (§3), once there is a picture to try.
- **Several readings in one picture** for every type, not only gauges: a sensor each, sharing the
  camera's pictures and light ([`READINGS_PLAN.md`](READINGS_PLAN.md)).
- The reader we have stays the one for the small dials of water and gas meters (§2).

## 6. Later (not planned)

- **The scale suggested from its print:** the number reader we ship (`readers.py`, PP-OCR) reads the
  printed numbers round a dial, and their angles give the marks; the user confirms them.
- **Review answers as marks:** a *misread* answer with the right value gives a mark at the angle that
  was read, so the scale gets more exact with use, like the thresholds from answers every kind
  has.
- **Warning lamps without pictures of them lit:** a lamp learned dark from the pictures that come,
  and *on* when clearly brighter or redder than it has been. It applies to `single_state` (a lamp, a
  router's LED, a washing machine's *done*), not to gauges, and needs a plan of its own.
- **Finding the gauges in a picture by itself** (the commercial programs' detector), instead of
  placing them; only if placing them by hand turns out to be a chore.
- **A gauge model**, only if the long-needle path falls short on real cameras (as in
  [`POINTER_DIAL_PLAN.md`](POINTER_DIAL_PLAN.md) §6). The models of §2 are too slow on a CPU today.

## 7. Order and status

| Step | What | Status |
|---|---|---|
| 1 | The long-needle path in `dials.py` (auto and a tapped colour); a local benchmark on Open Analog Gauge Keypoints; drawn gauges in `tests/displays.py`; CC0 and public-domain photos in the tests; the reader we have untouched | **built** (`tests/test_gauges.py`) |
| 2 | Items ([`READINGS_PLAN.md`](READINGS_PLAN.md)) | built, then **dropped**: a sensor per gauge |
| 3 | The gauge as a reading sensor: the scale (marks, off the scale, the change that is sent), `pressure`, `humidity` and `voltage`, its circle, marks and the tapped colour placed on the straightened picture (`GaugeEditor`); the fake camera's gauge and engine panel (`scripts/fake_camera.py`); e2e on desktop, Pixel and iPhone | **built** |
| 3b | Bursts on a pressure surge, a drag pointer's highest value | later |
| 4 | Tried on real gauges (the maintainer's, a user's), by day and at night | planned |

## 8. Risks and open questions

- **Glare in the glass**, which the meters tried so far did not have. The engine panel photos read
  well through it; a camera at night with its own light will show more.
- **Small gauges far away:** a 50 mm thermometer three metres from a camera is a few dozen pixels;
  a 192 px cut is then mostly blur. The wizard should say when a gauge is too small, as it does for
  small pictures elsewhere.
- **An engine that runs** shakes the panel and the camera: a blurred needle, and a rev counter
  that moves between checks.
- **Two scales on one face** read worst on real photos (§2): the inner scale's print can reach the
  hub. A tapped colour helps.
- At night without light, no needle is found; the values stay, and *problem* says why.

## 9. References

- [`TURNING_DIAL_PLAN.md`](TURNING_DIAL_PLAN.md): the turning dial's region and bursts, which gauges
  reuse; [`POINTER_DIAL_PLAN.md`](POINTER_DIAL_PLAN.md): the needle reader and `DialsEditor`.
- ESPHome pull request 22989 (`analog_gauge_reader`), esphome/esphome on GitHub.
- ha-gauge-reader (booroondook-eng) and manometer-reader (ksahlen) on GitHub.
- Open Gauge Reader and Open Analog Gauge Keypoints (denys-cherniavskyi, GitHub and Hugging Face).
- dgomes/analog-gauge-reader (GitHub, MIT): angle and two calibration marks.
- Leon-Alcazar et al., *Learning to Read Analog Gauges from Synthetic Data* (arXiv 2308.14583).
- Reitsma et al., *Under pressure: learning-based analog gauge reading in the wild* (ICRA 2024,
  arXiv 2404.08785).
- MeasureBench (arXiv 2510.26865).
- Home Assistant's UnitOfPressure (homeassistant/const.py) and DEVICE_CLASS_UNITS
  (homeassistant/components/sensor/const.py), in the home-assistant/core repository.
- Drag pointers: HAWE fluid lexicon, *drag indicator*; Brannan, *tell-tale pointer*.
