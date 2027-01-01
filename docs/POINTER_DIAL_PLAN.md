# Pointer dials: research and plan

Reading the small **pointer dials** many water meters have beside their counter (×0.1, ×0.01,
×0.001, ×0.0001 m³), so a reading sensor gives litres instead of whole cubic metres. It applies to the `reading` sensor kind only,
mechanical counters. Asked for in issue #59 (a meter of five wheels and four dials). Researched and
decided with the maintainer on 2026-10-29; phase 2 is built and in the betas, tried on real
meters by day so far (§8, and what is left in §10); phase 1 was built and taken out again (§4).

## 1. The idea in one paragraph

The counter stays exactly as it is: its region, straightening, the wheel reader. A mechanical
counter can add **pointer dials**: in the same picture, the user adds a small circle on each dial
(*+ Add dial*), the first one ×0.1, the next ×0.01 and so on. Each dial is read as a position from
0.0 to 9.9 by finding its needle, and the wheels and the dials are put together in **one** decode,
the one the wheel reader already does for its wheels (`readers.wheel_decode`): every wheel and dial
must agree with its neighbour, so a dial near 9.9 or 0.0 is settled by the dial to its right, and
the last wheel's digit by the ×0.1 dial. The value gets as many more decimals as there are dials,
and every check a counter has (never lower, a learned limit) applies to the total. Without dials,
the last wheel is rounded to the nearest digit, as before.

## 2. What we learned

**The meter in issue #59** (a photo in its thread): five wheels for whole cubic metres and four
dials around the face, ×0.1 on the right, ×0.01 below it, ×0.001 at the bottom and ×0.0001 on the
left — not in a row, each its own size. The needles are short red arrows on a red hub, the scales
clockwise with 0 at the top. The last wheel turns all the time with the ×0.1 dial: at about .3 it
already shows the next digit coming. The dials are about 60 pixels across in that picture.

**The user's two problems**, which are not the same:
1. *Resolution:* whole cubic metres; at about 6 m³ a month a new value comes every five days, and
   may land in the next month.
2. *"The last digit advances too early" (at .5 or .7):* our own rounding. The wheel reader knows
   how far the last wheel has turned (0.0–9.9) and makes it a digit with `floor(value + 0.5)` in
   `WheelReader.read_counter`: half way, it is read as the next digit. Reading a meter is the other
   way round: the digit a wheel has passed counts until it has fully turned.

**Other meters.** European water meters often have three or four dials (×0.1 down to ×0.0001),
placed differently on every make, mostly clockwise. Older electricity and gas meters have rows of
dials turning in turn clockwise and anticlockwise. The usual way to read them: the number the
needle has passed, and when it stands on a number, the dial to its right decides. So dials must be
placed freely, one by one, with a direction each.

**How AI-on-the-edge-device does it** (the ESP32 project many use for meters, read 2026-10-29):
digit and analog regions of their own; the analog pointers read by a small model (`ana-cont`, a
value 0–9.99 from a 32×32 picture, trained on more than 2,800 pictures of the author's cameras);
digits and pointers put together per picture with one threshold, `AnalogToDigitTransitionStart`
(9.2 by default, 6–8 for meters whose last digit turns early). Its issue #4112 shows the weak
point: decided per picture without history, a premature digit is accepted on early-turning meters;
an opt-in history-based reconciliation was added later. No licence was found for the model or its
pictures, so neither is used here (CLAUDE.md: test images and model data need a licence that fits).

## 3. Decisions (2026-10-29)

- **The counter is not changed.** Dials are an optional addition to a mechanical counter; a
  counter without them reads as it does today.
- **One view, not a second picture.** The dials are on the same meter face as the wheels: the
  region editor shows both, with a switch *Edit: Counter | Dials* above the picture, so a drag never
  moves the wrong thing on a phone. The wizard asks *Has the meter pointer dials?* after the reading
  test and opens the same view; Settings has the same switch on its Region card.
- **Needles are read without a model first** (§5): a red or dark needle on a light dial is found by
  its colour and contrast, its angle from the centre gives the position. A model only if that is
  not good enough (phase 3).
- **One decode for wheels and dials**, not a threshold per transition (§5).
- **Dials are read in the plane the counter is read in** (`imaging.reading_plane`): the region
  straightened (issue #58) when *Correct rotation and perspective* is on, else its box. The dials lie in the
  same plane as the wheels, so the same transform makes a dial seen at an angle round and puts its
  0 at the region's top.
- **Dials are placed on the straightened meter face, not on the camera picture** (decided while
  building it): the editor shows the plane around the region (`imaging.meter_face`), so a circle
  drawn there is the dial as it is read. Placed on the camera picture, a dial seen at an angle
  would be an ellipse, and a region's width and height come from its corners only (the mean of
  opposite edges): positions taken from anything else than that plane land beside the dial.
- **Phase 1 first**, on its own: it was to fix problem 2 for every counter and give one more
  decimal. Taken out again (§4).

## 4. Phase 1: the last wheel's fraction (taken out)

Built for 0.12.0b1 and taken out again in 0.12.0b2 (the maintainer's call, 2026-10-29): the last
wheel's digit as `floor` of its position instead of rounded, and its tenth as one more digit
(`reading["fraction"]`, on for new counters). Why it went:

- The meter of issue #59 has dials, and the ×0.1 dial settles the last wheel better (§5); with
  dials the fraction was not used.
- Without dials, `floor` is a whole digit off whenever the reader puts a wheel at rest a little
  below its digit (4 seen as 3.95 reads 3), and wheels at rest sit off their digit each its own
  way on real meters (`WHEEL_READER_PLAN.md`). Rounding is wrong by one only half way, while the
  wheel turns, and *settling* already covers that.
- It was turned on without the benchmark measure it needed, and its tenth jittered.

A sensor that stored `fraction` reads as one without it (`settings.extra_digits`). Kept from it:
how many digits a reading has is `settings.extra_digits` / `value_decimals` (now the dials), used by
`parse`, `format_value`, the digit-count check, Home Assistant's display precision and the rate's
precision; a reading up to `READING["settle_steps_fine"]` steps below the value is *settling*
(`readers.settling`), as the last dial's digit jitters. Coming back to it needs the fraction
measured on the shared real meters first (`tools/wheelreader`).

## 5. Phase 2: pointer dials

**Settings** (in a mechanical counter's reading settings, so they go with export, import and a
backup): `reading["dials"]`, a list of circles in the plane the counter is read in (centre and
radius in units of the region's height, from its top-left corner, so they move with the region)
and a direction (`ccw`, clockwise by default); the order gives the factor (×0.1 first). At most
`READING["max_dials"]`, within `dial_radius` and `dial_reach` (`DialIn` in `api/common.py`).

**Reading a needle** (`dials.read_needle`, no model):
1. The dial is cut from the plane, `dial_margin` larger than its circle, and scaled to `dial_size`
   pixels (`dials.read_needles`).
2. The needle: pixels inside the numbers that are `dial_red_contrast` redder than the dial's face
   (red less the larger of green and blue, against the face's median), so a pale needle in a
   picture with a colour cast counts as well as a bright red one — the first real meter (issue
   #59) had pale pink, drop-shaped needles and a greenish picture, and a fixed threshold found
   none of them; and red at all (more red than green and blue), so a black needle on a blue-grey
   face is not taken for red. Where there is no red (a black needle, or a red one an infrared camera
   sees grey), the pixels darker than half way between the darkest and the face that are joined to
   the middle (`dials._dark_needle`): print inside the dial is not joined to it, and a needle that
   touches print or the circle is read again with thin lines taken away
   ([`TURNING_DIAL_PLAN.md`](TURNING_DIAL_PLAN.md) §2: black needles with a counterweight). In an
   infrared picture where that finds none, a pale pointer by its shape (`dials._pale_pointer`, §10).
3. Its hub (`dials._hub`): the middle of the needle's thick part, what is left with
   `dial_hub_erode` peeled off its edges — a hub, or a drop's round body. The needle is looked for
   again round it, so a circle placed up to half a radius beside the dial reads the same; a thin
   needle without a hub seen turns round the circle's centre.
4. Its direction: the mean direction from the hub of its `dial_tip_share` pixels farthest from the
   hub (the tip), so neither the hub, a drop's body nor the short tail turns it. 0 at the top, in
   the dial's direction: the position (0.0–9.9).
5. Its certainty: how much the tip's pixels agree on one direction (from `dial_spread_floor`,
   none, to 1); the position becomes a wrapped Gaussian over the decode's 100 bins, `dial_sigma_bins`
   wide (narrow for a clear needle). Less needle than `dial_min_needle` of the dial: not read (an
   even distribution, *No needle found*).
6. A wide pointer (`dials._wide_pointer`, `dial_wide_pointer`): one real meter (issue #59) has a
   bar across the whole ×0.001 dial, a red outline round a dark middle. There is no hub and no tip
   to take a direction from, and which end counts is hard to see, so its long axis is used and both
   ends get a peak (`Needle.ends`); the dials around it settle which end counts in the decode, and
   the confidence counts its share of that end.

**Putting it together.** `readers.wheel_decode` finds the most likely value of all wheels at
once, right to left, with one rule between neighbours: a wheel stands on its digit and only turns
while the wheel to its right goes from 9 to 0. Dials are added as more "wheels" to the right of the
last wheel, and the decode gets a second kind of link between neighbours:
- *step* (as today, between the wheels): stands on its digit, turns while its neighbour passes 9;
- *smooth* (from the last wheel to the ×0.1 dial, and between the dials): its position is its
  digit plus its right neighbour's position / 10.

So the last wheel's digit is decided by the ×0.1 dial, a dial at 9.9 or 0.0 by the dial to its
right — the way a person reads a meter, done for all dials together. A meter whose last wheel turns
early (from 7 instead of 9, as #4112 describes) still decodes right while the wheel is less than
half a digit off what the dial says; how early a meter's wheel turns could later be learned from
its own readings, as a counter's change limit is.

A wheel says which digit it is on, but not its tenth as exactly as a needle does, and real meters
differ: on two the wheels follow the needle, one lagging it by a steady 0.2 of a digit; on a third
the last wheel stands on its digit until the ×0.1 dial is at about 9.8. A place in the value
therefore accepts a wheel within `dial_wheel_slack_bins` behind it and `dial_wheel_ahead_bins` ahead,
or standing on its digit at `dial_wheel_stand_weight` (`readers.dial_wheel_weights`), so that a
wheel that could be either follows. From `dial_wheel_exact_from` of a digit on it may not be ahead:
there a wheel standing on the next digit would pass for one nearly there. On some meters the last
wheel runs ahead of the needle instead (issue #96: by up to 0.17 of a digit before 8, and at x.9
with the needle at 7.7–8.5), and those limits read it a digit too high. So each counter learns how
far its own runs ahead (`readers.wheel_lead`, `dial_wheel_lead_*`): every accepted new value says
how many bins further ahead than the default allows there the wheel was seen (`readers.lead_sample`,
when the ×0.1 needle was clear; before and from `dial_wheel_exact_from` alike, so they add up), and
from `dial_wheel_lead_min` of them on, the default grows by the fewest bins that leave at most
`dial_wheel_lead_outside` of them further ahead, never less than the default. (A first try counted
the bins ahead without the default: a wheel one bin ahead from 0.8 on — his main case — then counted
as much as one in the middle of the digit, and on the dev test's frames it never learned.) A wheel that is seen ahead is no wheel that stands on its digit, so
the guard is only lifted where the meter's own readings show it. The engine keeps the last
`dial_wheel_lead_samples` (`LiveState.wheel_leads`) and takes them from the history after a restart
(`engine/reading.py`); nothing new is stored. 
A last wheel that stands on its digit may also rest *beside* it (issue #105: a quarter of a digit low,
in every picture). Read as it is seen, that wheel fits no place in the value once the dial is past 3,
and past 6 it fits the digit before: a whole m³ too low, and sure. So each counter also learns where
its wheel rests (`readers.wheel_rest`, `dial_wheel_rest_*`): every reading, rejected ones too, as they
all were on that meter, says where the wheel was seen at which place of the needle
(`readers.rest_sample`), and the newest per 0.1 of the needle is kept (`LiveState.wheel_rests`). When
the needle moved over `dial_wheel_rest_span` numbers and the wheel did not move with it, its distance
to the digit is taken off before the decode; a wheel that follows its needle never passes for one that
stands. After a restart it comes from the history, from readings of the same region, dials and wheel
reader. How far the region is off
is found from the wheels before the last, not by fitting the last one to the needle. The confidence
counts the share of each wheel that fits, and is never more than the least clear wheel's share,
whatever the reader's rule: a needle says the last wheel's tenth, not its digit, and wheels-v1's
"mean" let five clear wheels hide a last one torn between 0 and 6 (issue #96, below).

One picture can still not tell two of these meters apart: a last wheel on a clean 8 with the ×0.1 dial
at 9.9 is 7.99 where the wheel gets there early and 8.99 where it stands on its digit (issue #59: 188.99
published for 187.99). The last value decides (`readers.settle_turning_wheel`, on the engine's reading,
not in the wizard's preview, which has none): the closer of the two, but never lower to below it. Without
a last value the reading stays and counts as unsure (`dial_wheel_undecided_score`).

**What it gives.** The value with as many more decimals as there are dials (the counter's
decimals plus the dials); the confidence the wheels' (as before) times the weakest dial's share
(its needle's probability within `wheel_weakest_bins` of where the value puts it — a needle is
never as sharp as a wheel the model knows, so not its probability at one position); the
plausibility checks of a counter on the total. Nothing new is sent to Home Assistant: the same
value, finer (the rate entity gains the most). *What the reader sees* shows each dial with the
needle it found drawn on it and its position; Review and Quality show the same picture for a stored
reading (made again from its frame, `GET /history/{id}/seen`), History and the readings export
carry the dials (a format version more).

**Interface** (`DialsEditor.svelte`, on the meter face `POST /preview/read` returns: `face`,
`face_box`, `region_width`, and each dial's needle).
- Wizard and Settings: a mechanical counter read by the wheel reader gets *Edit: Counter | Dials*
  (`CounterDialsSwitch.svelte`) above the picture; *Counter* is the region editor, *Dials* the dial
  editor, with the hint *Has the meter pointer dials?* while there are none.
- *Dials* in Settings reads a fresh frame with the settings being edited each time it opens, and at
  *Read now*. *Add dial* puts a circle beside the last one (the first below the counter), labelled with its
  factor (×0.1, ×0.01 …); drag it to move it, its handle to size it; per dial where its needle was
  found, *Clockwise / Anticlockwise* and remove. Touch-first, like the region editor.
- Live: the dials in *What the reader sees*, after the wheels, each with the needle it found drawn
  on it.

**Tests.** Dials drawn by our own code beside the drawn counter (`visionstate/backend/tests/displays.py`):
clockwise and anticlockwise, a needle between two numbers and near 0, a red needle in greyscale (a
night camera), seen at an angle and turned; the fake camera serves a counter with dials. A test per
link rule of the decode (a dial at 9.9 settled by the next, the last wheel settled by the ×0.1
dial, an early-turning wheel).

## 6. Phase 3: a dial model (only if needed)

If needles are not read well enough without a model — night pictures, black needles, glare — a
small dial reader like the wheel reader: a position distribution from the dial's picture, trained on
drawn dials and pictures whose licence fits, measured on the same benchmark, published and pinned
like the wheel readers (`readers.json`). The decode and the interface stay the same.

## 7. Risks and open questions

- **Small dials.** About 60 pixels across in the issue's picture: enough for a needle, not for much
  less. DOCS.md says how close the camera should be.
- **Night.** A red needle under infrared is grey; the dark-needle path has to carry it, a pale one
  the shape (§10), or phase 3.
- **How a meter's last wheel moves.** Both kinds are read (§5). In the last tenth of a digit they
  look alike, and a standing wheel may be read one too low there.
- **More to set up.** Every dial is a circle to place; the defaults (size, direction) must make the
  usual meter a matter of four taps.
- **Exports from users** would settle most of these: a readings export (Quality tab) and a picture
  by day and by night from the meter of issue #59.

## 8. Order and status

| Step | What | Status |
|---|---|---|
| 1 | The last wheel's fraction, `floor` instead of rounding (§4) | taken out |
| 2 | Drawn dials in the tests, the needle reader, the decode with *smooth* links (§5) | **built** (in the betas) |
| 3 | Dials in the settings, the editor (*Edit: Counter \| Dials*, *Add dial*), Live, History, export (§5) | **built** (in the betas) |
| 4 | Tried on more real meters, by day and at night, and on a phone (§10) | started: real meters by day, one under infrared |
| 5 | A dial model, only if step 4 shows the needle reader is not good enough (§6) | if needed |

## 9. References

- Issue #59 in this repository (the meter, the two problems).
- AI-on-the-edge-device: [parameters](https://jomjol.github.io/AI-on-the-edge-device-docs/Parameters/),
  [analog/digit transition on water meters](https://jomjol.github.io/AI-on-the-edge-device-docs/Watermeter-specific-analog---digit-transition/),
  [issue #4112](https://github.com/jomjol/AI-on-the-edge-device/issues/4112) (premature digit
  transitions; history-based reconciliation), and its analog model,
  [neural-network-analog-needle-readout](https://github.com/jomjol/neural-network-analog-needle-readout)
  (no licence found).
- [`WHEEL_READER_PLAN.md`](WHEEL_READER_PLAN.md): the wheel reader and its benchmark.

## 10. What is built, and what is left

Built, phase 2 of §5 (on top of the straightening of issue #58): settings and API (`settings.py`, `DialIn` in `api/common.py`, `/config` → `reading_dials`), the
needle reader (`dials.py`), the joint decode (`readers.wheel_decode` links, `read_counter`), the
plane and meter face (`imaging.Plane`, `reading_plane`, `meter_face`), the engine
(`engine/models.read_number` reads the needles from the frame before the region is straightened),
history rows with the dials as read (`probs["dials"]`), the readings export (format 7: each dial's
picture), MQTT precision, the UI (`DialsEditor.svelte`, the wizard switch, the Settings card). Tests: `tests/test_dials.py` (decode links, needles
clockwise and anticlockwise, greyscale, no needle, a drawn meter turned and at an angle, the
preview and a sensor end to end with History and export), the e2e test *a water meter with pointer
dials* (every gesture, on desktop, Pixel and iPhone), and `scripts/fake_camera.py` `/meter.jpg`
and `/meter-region.json` (a drawn meter with four dials, `&turn`, `&tilt`, `&ccw`).

Left (for whoever takes it on):
- **More real meters.** Three real meters are in the tests: `tests/assets/meter_dials.jpg` (pale
  drops, daylight; read as by eye, also with the circles placed beside the dials) and
  `tests/assets/meter_readings/` (frames from two exports with dials recorded, values checked by eye:
  one dial, and four dials with a wide pointer). The photo in issue #59 (thin red needles on red
  hubs, not CC0: tried locally only) reads right too. More exports, by day and by night, from other meters: are the needles found under glass with glare, is the
  confidence sensible, does the last wheel agree with the ×0.1 dial?
- **Night pictures.** The dark-needle path is tested on a drawn dial made grey, on drawn black needles
  and on a real US gas meter's black test dials (`tests/assets/gas_test_dials.jpg`); one real
  infrared meter, with a pale pointer, glare and a dark rim, is read by its shape (below). Red needles
  under infrared are not yet seen on a real meter; if they fail, that is the case for phase 3 (§6).
- **A pink picture hides the needle, and the reader is still sure** (issue #86, an export of
  2026-11-16: an ESP32-CAM with its flash, about 5 % of its pictures pink). When the dial's face is
  itself reddish (its median redness 16–24 where a normal picture has 0–5), the needle's thin part
  is no longer `dial_red_contrast` redder than the face: only the hub is found, and the "tip" is a
  few pixels at its edge, often nearly opposite the real needle. Step 5's certainty only measures
  how well those pixels agree, so it said 0.996–1.0 for needles read 4–5 digits off, and the value
  was accepted. Of 739 readings, 9 misread and 26 *unsure* were among the 53 pink ones, 2 misread
  among the 686 others. Tried on that export, not built:
  - *Balancing the dial on its own face* (each colour scaled so the face's median is grey) before
    looking for red read all 8 pink pictures checked by eye right, with high certainty. On normal
    pictures it moved 13 of about 700 needles, 3 of them for the worse — so only for a face with a
    cast, if at all.
  - *No certainty without a needle that reaches out*: a tip that stays near the hub is not a
    needle; low certainty lets the wheels decide. A safety net whatever the cause.
  The cast came when that camera moved to our ESP32 firmware (1 of the same meter's 173 pictures
  before it; two other ESP32-CAMs with it show none), so the camera is where it is fixed first; the
  reader's part waits until after the next stable release.
- **A dim picture hides the needle the same way** (issue #86, exports of 2026-11-18 and -20: the
  same camera, a third to a half of its pictures at half the usual brightness, the flash on). Built:
  when what is red enough does not reach `dial_needle_reach` of the radius, it grows into what is
  joined to it and `dial_red_weak` of the contrast redder (`dials._needle_mask`). Tried on the dial
  pictures of both exports (about 1,800, the wheel's fraction as truth) and tolbag's 1,446: the 5
  dim needles not found and 1 read opposite were read right, 10 others moved by 0.3 at most (the
  larger moves nearer the needle by eye, one less sure), none of tolbag's. On bright pictures made
  dim (half the brightness, a purple cast) the needles read sure and wrong went from 11 to 4. Not built: a lower threshold for a dim face —
  on the whole dial (the cast became needle) or only when nothing is red enough (more needles
  found, but more of them sure and wrong) — and the reach alone as a safety net (it turned 10
  needles read right into none). Neither the pink pictures' needles (the same mechanism) nor the
  reason for the dim pictures (asked in #86) are settled by it.
- **A pale pointer under infrared** (discussion #92, issue #96, an export of 2026-12-03: IR all the
  time, a wide grey drop-shaped ×0.1 pointer on a white face). The pointer is only about 30 grey
  levels darker than the face (about 150 against 185), the numerals about 90, and the light falls off
  to one side, so no grey level parts pointer and face: `_dark_needle` found only print, no needle in
  any of its 17 dial pictures, and every reading was held as *unsure*. Tried on single pictures first
  and not good enough: a lower line when the middle is not dark (the hub has glare and is as light as
  the face); the picture divided by the face's brightness round it, or with a fitted plane of light
  taken away, then what is joined to the middle (the shadowed side of the hub's glass and the ring
  round the glare become needle, the pointer's outer half fades into the face); the darkest
  direction in one ring between hub and numerals (the numerals win).

  Built (`dials._pale_pointer`, the `dial_pale_*` settings): the darkest drop-shaped wedge, each
  band of distances from the centre compared with the face beside it at the same distance, so the
  light's fall-off cancels; thin print is closed away first, and the median of the bands counts, so
  print or glare at one distance does not make a pointer. First it was looked for only where the
  picture had no colour (infrared), then also where the dial itself had none (the same meter by day),
  for fear that in a picture with colour a glare or a camera turned away would pass for one. His
  export of 2026-12-08 (evening light, a slight purple tint: colourfulness about 10 where 4 counted
  as grey) left all 8 dials unread again, so it is now looked for whenever no needle is found: on
  every exported dial picture of grandalos, pedromfa and tolbag only his readings change (tolbag's
  one dial without a needle, a glare, gets a pointer at 0.55, its reading unsure as before), and of
  issue #88's 692 turning-dial pictures two, nearly black (its light off), got a pointer that is not
  there, sure of it — so not on a face whose median is darker than `dial_pale_face`, which leaves
  all 692 as they were. A colour cast over the whole dial is taken away first (each colour scaled to
  the same mean), so a tinted dial reads like the grey one. How sure: how much the wedge
  stands out over the darkest direction away from it. Measured with the dial benchmark (every
  exported dial picture of grandalos, pedromfa 2026-11-18 and tolbag, 2,328): only grandalos's 17
  change, all read as by eye within about 0.2; on the 1,892 needles the reader finds by colour the
  wedge alone is within half a digit for 91-96 % of those that stand out by half and more than a
  digit off for 0.6 % at any certainty, which set `dial_pale_sure`. Read with the wheels, his 17
  readings give a value that only goes up (1288.257 to .275, the last wheel agreeing), 9 of them
  over the default threshold; the 8 others stand out less and stay *unsure*. By day (that meter's exports
  of 2026-12-06 and -07: the camera's picture with colour, the dial grey) no dial had been read in
  any of 202 pictures; read as a dial without colour, 198 are within the readings' values (all 66
  of 12-06, 132 of 135 of 12-07; the misses stand out little and are less sure). On pedromfa's and
  tolbag's 1,886 dial pictures by day the dial always has colour, so nothing changes there.

  His answers round where the reader does not: on the readings he checked the pale pointer sits
  about half a digit below the middle of the digit he gave, the same all round the dial (not a
  circle placed off centre), and his digit is the nearest number to the pointer for 84–100 % of
  them, the number it has passed for 0–71 %. By eye on enlarged pictures the read follows the
  pointer, so a dial gives the digit passed (like the wheels) and a pointer on its number may be a
  digit below his answer; the evening export's 8 read 1290.694 with the pointer at 4.7–4.9 where he
  gave .695.

  Not built, an alternative if single pictures are not enough on another meter: an *empty dial*,
  the median of the sensor's history frames of a dial (print, glare and shading stand still, the
  needle moves), a picture minus it leaving the needle's outer half (on the 13 pictures with the
  same region it agreed with the pointer by eye).

  Not proposed: the last wheel's fraction (§4) in place of a dial without a needle. Measured against
  needles read with certainty 0.8 or more, the wheel lags the needle by its own amount on each meter
  — pedromfa's by a median 1.8 tenths (p10–p90 −2.4 to −0.6, 827 pictures), tolbag's by 0.5 (−1.0 to
  +0.1, 363) — and zapadee's stands on its digit until about 9.8, so the tenth would be wrong in a way
  each meter has its own, and on a meter where the needle is only sometimes missing the value would
  move between the two.
- **A last wheel that rests beside its digit** (issue #105, jpbede's export of 2026-12-30: 125
  readings, the last wheel at 5.8 with the needle anywhere from 3.7 to 5.8). In the pictures the digit
  sits 20 pixels lower than on the other wheels, of 80 from digit to digit. Against the values
  read by eye, 0 of 116 readings were right and sure; with the wheel's place learned as the readings came in 43, none of them
  wrong (the others came before it was learned, or have an unclear needle), and 102 with it known from
  the start. A whole turn of the ×0.1 dial drawn on with his wheel: a sure 45.x from 46.6 on before,
  right and sure throughout with it. On pedromfa's, tolbag's and grandalos's exports, started at some 40
  places in each, no wheel passed for one that stands. Not chosen: more slack behind the needle (reads
  the digit before from half way on), a crop of its own for the wheel (the model reads the digit's place
  in its window, wherever the crop is).
  The next export (2027-01-01, 355 readings) shows his wheel turning from 6 to 7 while the needle goes
  from about 9.3 to 0.3, read right throughout, and resting 0.25–0.28 low after it.
- **Red specks apart from the needle** (issue #105, the same meter): a reflection's edge gives a pixel
  or a few of false colour, which were taken for the needle's tip or made it a wide pointer: the needle
  was read the wrong way round, often sure of it. Of the 197 readings 0.17.1b1 took, 54 had the ×0.001
  needle over 0.3 off. The exported dials read right, because saving them as JPEG evens such colour out. One
  speck drawn on them gives what the app had read in 126 of 131 cases, mostly with a single pixel, at the
  reflection. So red parts of at most `dial_speck` are left out (`dials._without_specks`), except close to
  a bigger one (`dial_speck_near`): there a printed number cuts a dark tip off. With it 124 of those 126
  read right. Every dial of four exports read before and after: pedromfa's ×0.1 circle touches the red
  ring of the dial beside it, whose edge had pulled the needle up to half a number off or made it a wide
  pointer in 107 of 865 pictures, and tolbag's ×0.0001 was over a number off in a few; those checked by
  eye are right now. Not chosen: a median over the redness (3 × 3 pixels: a speck of that size stays), a
  rule by direction (no better), larger specks (a cut-off tip is as large).
- **A last wheel that runs ahead of its needle** (issue #96, grandalos's second export of
  2026-12-06: 204 readings under infrared, 126 accepted and none of them wrong, 77 held, about 12 of
  those wrong). The wrong ones were a digit too high: his wheel shows x.9 with the needle at 7.7–8.5,
  which the default limits take for a wheel standing on the next digit (in many the wheel model had
  read the wheel right). Measured against needles read with certainty 0.8 or more, his wheel is
  ahead of the needle by up to 0.17 of a digit, pedromfa's lags (median −0.18, standing as far as −0.9
  at needle 6–9) and tolbag's lags a little. Built: each counter learns how far its wheel runs ahead
  (§5). Replayed in time order on every reading with dials of the three meters, each learning from
  its own accepted values: grandalos's learns (2, 1) after a few dozen and its wrong readings go from
  11 to 1 (one answer in the export is a slip: 1289.368 where the readings before and after say
  .357–.360), 131 to 141 accepted, none of them wrong; pedromfa's and tolbag's keep the default and read
  as before. Tried and not built: `dial_wheel_exact_from` 9 for every meter (as good for grandalos,
  but 2 of pedromfa's 865 then read a digit low and accepted); the last wheel's confidence from all of
  it that fits instead of its probability where the value puts it (with wheels-v1's "mean" rule 4
  wrong readings became sure). Fixed with it: `settle_turning_wheel` missed a wheel seen at 1.9, 2.9
  or 3.9 (in floats 3 − 2.9 is more than 0.1), and a dark dial whose only dark parts were thin lines
  crashed the search for a wide pointer (6 of his dial pictures) — the lines alone now are no
  needle, and the pale pointer is looked for. Then on a running app (the dev app on a test Home
  Assistant): his 203 pictures put back at their place in a camera picture and shown one after
  another as a snapshot camera. The sensor learned (2, 1) after about 40, kept it over a restart, and
  its value only went up. One picture there (his 0163, re-encoded) read its last wheel's 0 as a 6 with
  wheels-v1 (6 of 10 against 0's 3 — the needle on 1 fits either) and was accepted as sure (0.84,
  the "mean" over the wheels), 0.06 m³ too high, so the next 30 right readings were held as lower.
  Since then the least clear wheel caps the confidence of a counter with dials (§5); none of the
  1,400 exported readings of the three meters changes, and those pictures in a row give 144 accepted,
  none wrong, where they gave 119 and one wrong. Still left on that meter: about 35 readings held
  because the pale pointer stands out too little.
- **By hand on a phone** (the UI routine in CLAUDE.md): placing four dials on a real meter face at
  390 px, and how small the face gets when the region is small in the picture.
- **A meter whose last wheel snaps** instead of turning with the ×0.1 dial (§7): the *smooth* link
  from the last wheel to the first dial may then read it a digit off near the turn; a setting or a
  learned link if a real meter shows it.
- Answer issue #59 at the stable release (what to set: the dials, *Correct rotation and perspective*).
