# Licence plate recognition: research and plan

Recognising **which car** it is by its licence plate: the household's own cars first, and the text
of plates it does not know. It applies to the `objects` sensor kind. Phases 1 and 2 are built (§10 says
what was decided, what the benchmark measured and where the build differs from this plan); how it
works now is in [`SCOPE.md`](SCOPE.md) §5. Research done 2026-11-08, licence statements read from
the model pages and their issue trackers that day (§4). This plan keeps apart what the maintainer
asked for (§1), what was proposed (§2–§9) and what is not yet checked (marked *unverified*).

## 1. What the maintainer asked for (2026-11-08)

- Plates of **as many countries as possible**.
- **First priority:** recognise the household's own plates.
- **Also:** read plates it does not know and send them to Home Assistant.

## 2. Proposal: a part of object sensors, like faces

The same reasons as for faces ([`FACE_RECOGNITION_PLAN.md`](FACE_RECOGNITION_PLAN.md) §2): the
detector already finds `car`, `truck`, `bus` and `motorcycle` boxes, so a plate is looked for only
inside a vehicle box, and nothing runs while no vehicle is there. Own labels (`{key, name,
parent}`), keeping an answer while a box stays (`keep_iou`), the review queue, the Quality tab and
export exist already (SCOPE §5, *Teaching object sensors*).

An own car can then be known two ways, which help each other: by how it looks (an own label under
`car`, as "Our car" is today) and by its plate. A plate decides when it is read; the look decides
when the plate is not seen (from the side, too far, at night).

## 3. How one check would flow

1. The detector finds vehicle boxes (as now).
2. **Plate detector** on each vehicle box, cut from the full frame (not the detector's smaller
   input), at most a few vehicles per check (a setting, like `FACES["max_faces"]`).
3. Each plate found is straightened (it is a flat rectangle: the four corners, like a reading
   region) and **read** to text.
4. **Matching:** the text is compared with the household's plates, allowing for the characters a
   reader confuses (`0/O`, `1/I`, `8/B`, `5/S`, `2/Z`) and a missing character at the edge. A plate
   counts after it was read the same way on more than one frame while its box stayed (`keep_iou`).
5. A match makes the vehicle box that car (an own label). No match: an **unknown plate** with its
   text, if the user turned that on (§6).

## 4. Models found (licences as stated on 2026-11-08)

The repository rule applies: weights in a registry are pinned and checked on real inputs. As with
faces, the hard question is the licence of the **weights and their training data**.

### Plate detectors

| Model | Licence | Training data | Notes |
|---|---|---|---|
| **YOLOv9 plate detectors** ([open-image-models](https://github.com/ankandrew/open-image-models), `yolo-v9-t-256` … `yolo-v9-s-608-license-plate-end2end`) | Code MIT. Weights: no licence stated; the author trained with a modified fork of the GPL-3.0 YOLOv9 and says he does not know whether GPL applies to the weights ([issue #22](https://github.com/ankandrew/open-image-models/issues/22)) | About 11k images "scrapped from the web (mostly from free/open datasets)", not named ([issue #14](https://github.com/ankandrew/open-image-models/issues/14)) | ONNX, end-to-end (NMS inside), several input sizes. Hosted as GitHub release assets, not on Hugging Face. Used by the widely used fast-alpr. |
| **Own: D-FINE fine-tuned on plates** | D-FINE is Apache-2.0 (already in `detectors.json`) | Open Images V7 class *Vehicle registration plate*: boxes CC BY 4.0, images listed as CC BY 2.0 (*unverified* per image) | Clean licence; worldwide photos from Flickr. Means training a detector ourselves (like the wheel reader: `tools/`), which the non-goals list as "custom-trained detectors" — a decision for the maintainer. |
| Global License Plate Dataset (74 countries, 5M images) | CC BY-NC-ND 4.0 | — | Not usable (no commercial use, no derivatives). |
| Ultralytics YOLO plate models | AGPL-3.0 | — | Not usable in an Apache-2.0 app. |

### Plate readers

| Model | Licence | Training data | Notes |
|---|---|---|---|
| **fast-plate-ocr global** ([fast-plate-ocr](https://github.com/ankandrew/fast-plate-ocr), `cct-xs-v2-global-model`, `cct-s-v2-global-model` recommended) | Repository MIT; weights: no licence stated (questions closed as duplicates, [fast-alpr #50](https://github.com/ankandrew/fast-alpr/issues/50)) | "A custom dataset plus synthetic data" ([issue #89](https://github.com/ankandrew/fast-plate-ocr/issues/89)); the older global model: 85k+ plates from 65+ countries; Indian plates left out | Made for plates: fixed-length output, and the v2 models also say the plate's region (country). Very small and fast (under 1 ms on a GPU; CPU *unverified*). GitHub release assets. |
| **PP-OCRv6 tiny / small** | Apache-2.0 | PaddleOCR's | Already in `readers.json` (tiny is bundled). General text, so any country's characters, but it knows nothing of plate layouts (two-line plates, the country strip, stickers). Costs no new model: the baseline to beat. |
| Own plate reader | Apache-2.0 (ours) | Plates drawn by our own code (like `tests/displays.py`) plus CC-licensed photos | A project like the wheel reader. Only if the two above are not good enough. |

**Leaning (a proposal):** phase 0 measures **PP-OCRv6 on plates** found by the YOLOv9 detector,
against fast-plate-ocr, on real frames. The licence choice is the same as for faces (§9 question 1).

## 5. Own plates (first priority)

- **Typed, not taught:** the user writes the plate (`AB 12345`) on a car; spaces and dashes are
  ignored. Proposal: a car is an own label under `car` (or `truck`, `motorcycle`), so it can have
  both a plate and taught boxes.
- One binary sensor per own car, as an own label has today (`on` while it is seen), and its count.
- **Shared by every camera**, like people for faces: a car is the household's, not one sensor's.
  (*Proposal*; per sensor is simpler.)
- A plate read close to an own plate but not the same (one character off) is asked in Review:
  "Is this AB 12345?" — an answer teaches nothing to a model, only confirms the match rule works.

## 6. Unknown plates (second priority)

- An entity with the **last unknown plate's text**, sent only when it changes (SCOPE §8: no change
  at every check), plus the plate as a picture like the snapshot entities (*proposal*).
- **Off by default**, turned on per sensor after a confirmation saying what it means (§7).
- Proposal: no list of every plate ever seen inside VisionState; the history keeps the read as it
  keeps other results, under its usual retention. Home Assistant's own recorder keeps the entity's
  states; the confirmation says so.

## 7. Privacy and the law (not legal advice)

- A plate is personal data in the EU and EEA: it points to a person through the register.
- A camera that sees only the user's own drive is a household matter; one that sees a public road
  or a neighbour's property is not, and reading the plates of passers-by is then processing other
  people's data (the EU Court in *Ryneš*, C-212/13, for cameras that cover a public space). Rules
  differ per country.
- So: own plates only need the user's own plates (no one else's data is kept: a plate that does
  not match is dropped); unknown plates are off by default, and the confirmation names the
  public-road question. Nothing leaves the machine except to Home Assistant, as everywhere else.

## 8. Plan

- **Phase 0 — measure** (no code in the app): the user's own cameras (dev app, *Camera use*),
  frames with the household's cars at the usual distances, by day and at night (IR glare on plates
  is *unverified*). How many pixels a plate needs, whether HA's snapshot is sharp enough or the
  stream is needed, and which reader does best. Done in a script in `/VisionStateLocal/`, nothing in
  the repository.
- **Phase 1 — own plates:** detector and reader in a new registry `plates.json`, downloaded on
  first use, the typed plates, matching, the binary sensor per car, Review for a near match, export
  and backup of the plates (`settings.BACKUP_PARTS`), tests with drawn plates and a CC0 photo.
- **Phase 2 — unknown plates:** the entity, the confirmation, history.

## 9. Open questions for the maintainer

1. **Licence bar:** the plate models found say nothing about their weights' licence, and the
   detector's training code is a GPL fork. Options: (a) offer them as a download the user accepts,
   naming that (as SFace for faces); (b) only Apache/MIT-clean models: PP-OCRv6 as reader and our
   own D-FINE plate detector trained on Open Images; (c) (a) now and (b) later.
2. **Own cars shared by every camera**, or per sensor?
3. **Unknown plates:** only the last one as an entity, or also an event per plate (an automation
   "plate seen")? Kept in history like other results, or not at all?
4. **Target machine:** must it run on a Raspberry Pi 4, like faces?

## 10. Decisions and the build

The maintainer's answers to §9 (2026-11-08):

1. **Licence bar:** like faces — preferably one model usable without accepting anything, and
   another one besides. Built: the default **PP-OCR small (open)** (PP-OCRv6 small text detection
   and recognition, Apache-2.0, PaddleOCR's own data), and **Plate model, fast** (YOLOv9-t-384
   plate finder + fast-plate-ocr `cct-xs-v2-global`) and **Plate model, accurate** (YOLOv9-t-640
   + `cct-s-v2-global`), chosen only after accepting that no licence is stated for their weights
   (`plate_model_accepted`, a tick box under Settings → AI model). Their files are GitHub release
   assets, not on Hugging Face: pinned by SHA-256 (a replaced file fails the download).
2. **Cars shared by every camera**: yes (the DB setting `cars`).
3. **Unknown plates as an event**, so Home Assistant keeps their history: an `event` entity per
   sensor, *known_car* and *unknown_plate*; each event is also a history row with the frame.
4. **Raspberry Pi 4** ideally; extra models that do not run there are fine. *Plate model, fast*
   is the one for a Pi (about 25 ms per vehicle on a desktop CPU).

**The benchmark** (`/VisionStateLocal/plates/`: 64 photos of cars from Wikimedia Commons, CC0 to
CC BY-SA, eight countries — Norway, Sweden, Denmark, Finland, Germany, the Netherlands, the United
Kingdom, France —, 53 with a legible plate; vehicles found by D-FINE S, every finder × reader).
*Any*: one of a vehicle's reads is the plate; *near*: within one confusable step
(`plates.distance` ≤ 1); time: median per vehicle on 4 threads of a desktop CPU.

| Finder + reader | Any | Near | ms |
|---|---|---|---|
| YOLOv9-t-640 + cct-s-v2 (*accurate*) | 51 | 51 | 63 |
| YOLOv9-t-384 + cct-xs-v2 (*fast*) | 50 | 51 | 26 |
| YOLOv9-s-608 + cct-s-v2 | 51 | 52 | 101 |
| PP-OCR det small + cct-s-v2 | 48 | 51 | 60 |
| **PP-OCR det small + PP-OCR rec small** (*open*) | 39 | 47 | 45 |
| PP-OCR det tiny + PP-OCR rec small | 34 | 46 | 35 |
| PP-OCR det tiny + PP-OCR rec tiny | 21 | 36 | 32 |

The plate reader made for plates is what matters: PP-OCR adds or confuses characters (an EU band's
country letter, I for L). Two changes raised the open model from 37 to 39 (*near* 45 to 47):
stretching the contrast of a plate before it is read, and reading the two lines of a two-line
plate one by one. The text finder also finds stickers and badges (*WAISER123*), which is why a
read must look like a plate and an unknown plate needs two equal reads.

**Where the build differs from §3–§9:**

- No review question for a near match yet (§5): a read one step off names the car when a second
  check agrees, as a pending face does. Questions can come when real cameras show they are needed.
- Phase 0 was a benchmark on Commons photos, not the maintainer's cameras: the thresholds
  (`PLATES`) are first tried on the dev app and adjusted there, as for faces.
- No *last unknown plate* text entity (§6): the event carries the plate, and Home Assistant
  keeps events.
- A sticker read better than the plate does not hide it: the read closest to a car's plate wins.

**A car's look and its plate** (asked for 2026-11-09: a car the look says is ours, read one
character off, should count; configurable). A car can be taught by its look like an own label;
when the look says a car, a read within the sensor's look distance (up to two characters) of its
plate names it at once. The plate still overrules the look: an exact read of another car, or a far
plate read the same way `unknown_after` times. No new model or measurement: the look is the
sensor's taught boxes, as before. A far plate overrules only a look whose cars have a plate given
(found 2026-11-11: a car taught by its look with no plate lost its name to its own plate, read as
unknown, and made *unknown_plate* events): without one there is no plate to disagree with, and
the read is shown as that car's (plate state `look`).

**One list of cars** (asked for 2026-11-09: own labels such as *Tesla* and the plate cars did not
hang together). Every named vehicle is a car of the household, shared by every sensor, with no
plate, one or several; its look is taught per camera. Own labels of a vehicle class move into
the list by themselves (same key: same taught boxes and entities). A car named by its look alone
is an entity only of the sensors its look was taught on, or that read plates.

**Cars that look the same** (asked for 2026-11-09: two white Model Ys with their own plates).
A look cannot tell them apart, so it no longer tries: a car can share another car's look (*Kind →
The same look as*). That car stands for the look (on whenever one of them is seen) and each car
under it is named by its plate only. Proposed instead of a per-car "known by its plate only"
switch, which would lose "a white Tesla is there" side-on. **How it was known** also became an
entity per car (asked the same day), next to the on/off sensor rather than in its state, which
stays on/off for the automations that use it.

**Learning a car's look from its plate** (asked for 2026-11-09: when it is sure of the plate but
not of the car, learn; switchable, sensible defaults). On by default: plates are off by default,
and an exact read at high confidence is the surest label the app gets without the user. Limits
(`PLATES` *learn_*): a high read score, at most once an hour per car and camera (a parked car
gives the same picture for hours), a cap of boxes per car and camera, never past the sensor's
taught-box limit. The boxes are ordinary taught boxes marked *by its plate*.

**Plates seen at an angle** (asked for 2026-11-09: straightened automatically). `plates.straighten`
turns the cut plate level and its characters upright, from an edge map of the plate (the turn
that makes its row sums most uneven, then the shear that does the same for its columns); the
plate is read both ways and the reader's surer read is kept, so a plate seen straight on loses
nothing. Measured on the benchmark's vehicles turned and sheared by hand (a script in the local benchmark folder; exact reads
of 53, straightening off → on; turn in degrees, shear as x moved per y):

| Turn, shear | open | fast | accurate |
|---|---|---|---|
| 0, 0 | 39 → 40 | 50 → 50 | 51 → 51 |
| 8, 0 | 31 → 32 | 49 → 49 | 49 → 49 |
| −15, 0 | 15 → 18 | 48 → 49 | 47 → 47 |
| 22, 0 | 14 → 15 | 45 → 46 | 42 → 42 |
| 0, 0.3 | 32 → 33 | 48 → 49 | 48 → 48 |
| 10, −0.3 | 18 → 19 | 43 → 46 | 43 → 44 |
| −12, 0.25 | 14 → 16 | 45 → 46 | 46 → 46 |

It costs 5–15 ms per plate read. The models made for plates hardly need it (their finder and
reader were trained on plates at angles). The open model loses most of its reads at an angle
before reading: its text finder finds the turned text badly (the plate cut too short, or not
found). Measuring the text's own direction for the cut (as PP-OCR's own pipeline does) was tried
and read fewer plates, also straight on; left out.

**On a real doorbell** (2026-11-15, the maintainer's own car parked about 4 m away, dev app). On
the doorbell's sub-stream (640×480) its plate was about 42 px wide: in 12 frames none of the three
models read it right (*accurate* came within one character twice), and each check read it
differently. On its main stream (2560×1920) every model read it right in 8 of 8 frames, and in
the app, three minutes per model, *fast* and *accurate* read it right at all 19 checks and the open
model at 18 (one read with an extra letter counted as the same plate); a second car parked
there was named by its plate and read again only every `recheck_every` checks. DOCS' "about 80 pixels, the main stream" stands. A
parked car read differently at every check had made an *unknown_plate* event per new misreading
(217 in nine hours); now a plate or car stays announced while it is seen, a read within
`PLATES["same_plate_distance"]` of it counts as the same, and a new event comes only after it was
gone `event_cooldown_s`. At night the doorbell's infrared made the plate a white blob that no
model read (sub-stream). An unknown plate is read at every check; only a sure match with a car of
the household is carried over (`recheck_every`).

**Left:** real cameras at night on a main stream (infrared on a reflecting plate), the open model's text finder on
plates at an angle, a plate reader that is open *and* made for plates (trained on plates drawn by
our own code, like the wheel reader), and letters outside A–Z (Ü, Ø).

## 11. Reading a plate while a car passes (proposed 2026-11-24, built 2026-11-25)

**Status:** built after a test with a car coming home (below), at the maintainer's request: a
burst while a vehicle comes (`logic.steer_plate_burst`, `PLATES["burst_*"]`), the plate finder
in the stream's scan (`ChecksMixin.stream_scan`, `plates.look_rank`) and reads between the checks
(`PlatesMixin._plates_between`, `PLATES["scan_reads"]`) that count like a check's own. Points 1-4
below were the proposal; the burst is a plate burst of its own beside the face burst rather than
one shared burst, as the two end for different reasons (a person named or gone; a vehicle named
or standing still).

**What the test showed** (the maintainer's doorbell, a car turning in and someone walking from it
to the door, recorded from the camera's stream and replayed; kept locally):

- the plate was read exactly on most frames for about 3.6 s as the car turned in (finder and
  reader on every fourth frame: the exact plate, reader score 0.85-1.0, plates 47-96 px wide),
  and not at all once it was parked (side-on);
- change detection did not see the car coming: its measure then, the mean difference over the
  region, moved by 0.001-0.002 (the threshold was 0.04) until the car was in the drive, and by
  0.004-0.014 as the person walked up; the regular checks (every 10 s there) found the car only
  after its plate could no longer be read. Change detection now counts the share of the region
  that changed a lot, which fires as the car comes into view (docs/SCOPE.md, triggers); without
  it, a shorter interval or a camera that looks along the drive helps;
- the whole app replayed against a copy of that Home Assistant's sensors, people and cars (the
  camera faked as a Home Assistant camera whose stream comes 6-8 s late, as measured there):
  with the stream kept open (`RUNTIME["stream_standby_s"]`) and the plate burst holding for
  `PLATES["burst_hold_s"]`, the car was named by its plate and the person by their face in the
  runs after these were added; before the hold was long enough, one run missed the person (found
  only at the door).

**On the maintainer's Home Assistant (0.16.0b13):** two parked cars, one half behind the other,
which the detector found only now and then, kept a burst going for an hour (each time it was
found again it counted as come), and with every frame decoded and the plate finder running the
app grew until the host (8 GB, Home Assistant itself using 3.2) ran out of memory and killed it.
Since 0.16.0b14 a vehicle where one was in the last `PLATES["burst_seen_s"]` has not come, and a
burst lasts `PLATES["burst_max_s"]` at most. The plate scan adds about 60 MB at the peak of a burst
(measured on the recording).

**Too far to read (measured 2026-11-27):** on the same doorbell (2560 px wide) a car
somewhere far in view was found and lost 66 times in a day, 35-140 px wide; each time it could
start a burst, and a burst that ran its `burst_max_s` then rested, starting none for a car that
came home in that minute. The only reads of boxes that narrow were nonsense. On the recording the
car coming home was 100-117 px on the road like the cars passing, and read right first at a 248-px
box (a 47-px plate: about a fifth of the box); reads below that scored under `PLATES["min_score"]`.
Since then a vehicle narrower than `PLATES["min_vehicle_px"]` (`plates.readable`) is not read,
starts no burst and is not scanned between the checks (before, the limit was 60 px and only for
reading). Change detection still checks the far car while it comes, and the first check that finds
it near enough starts the burst: on the recording that check came before the plate could be read.
The limit is in pixels of the picture, not a share of it, because what a reader needs is pixels on
the plate, whatever the camera: on a 640-px sub-stream a vehicle must fill a quarter of the picture,
where its plate is still too small to read. It is the same for every class in
`settings.VEHICLE_CLASSES`, and set well below what can be read, not at it: a car's plate is a fifth
to a third of its box seen from the front or the back (less from an angle), a motorcycle's (at the
back only, two lines of smaller characters) about a quarter of its box seen from behind, a truck's
or a bus's less; at the limit every one of them has a plate of at most about 50 px, below the 80 px
DOCS.md asks of a camera and close to the 45 px under which nothing was read right. Not measured on
a real motorcycle yet (no recording of one).

**Why.** A car driving in shows a readable plate for a few seconds, like a face walking up to a
door; the regular checks (every `interval_s`, or a change-detection burst) may miss them all. Faces
had the same problem, and what fixed it there:

- *a burst of checks* while someone nobody is named for is there (`logic.steer_face_burst`,
  `FACES["burst_*"]`): about one a second, going on while they walk away and starting again when
  they come closer. Plates have no burst of their own;
- *looking between the checks* on a stream kept open (`sources.RtspStream` with a `Scan`, the
  `Look`s it keeps, `FACES["scan_*"]`): a cheap detector (YuNet for faces) on the region where the
  thing was in the last check, in a frame every `FACES["scan_interval_s"]`, keeping the best look
  of each `FACES["scan_slot_s"]`; the check analyses the frame of the best look and recognises a few
  of the others too. On a recording of three walks the sharpest-frame pick named the person in two,
  the scan in all three (at a check every 1, 2 or 3 s), and nobody wrongly. A Home Assistant camera
  is read over WebRTC for this (`FrameGrabber._grab_ha_stream`, `webrtc.WebRtcFeed`);
- *agreement across observations*: two looks that agree name the person in the same check; a
  name never confirmed is asked about when the visit ends.

**Proposal.**

1. Make the burst general: "something to identify is there and not identified yet" (an unnamed
   face, or a vehicle without a known plate) keeps the burst going; `steer_face_burst` and
   `FaceBurst` become a shared burst with the reasons as inputs, not a copy for plates.
2. A plate `Scan`: the plate finder (`plates.PlateModel`'s detector; YOLO finders are fast) on each
   vehicle box of the last check, grown as the vehicle moves, ranked by the plate's width in pixels,
   its finder score and how level it is (`plates.straighten` gives the angle). `RtspStream` already
   takes any `Scan`; the focus would be the vehicles' boxes instead of the head regions (one stream,
   one scan: a scan that runs both finders when both are looked for).
3. Read the best few looks of each check (the reader is the expensive part) and count agreement
   the way `PLATES["same_plate_distance"]` already does for reads in a row: two reads of the same
   plate from different moments name the car in that check.
4. Keep everything that already exists for plates: events and their cooldown, `recheck_every`
   for a car named by an exact read, unknown plates, learning a car's look.

**How to test it first** (as for faces): record a car driving in and out a few times from the
stream, replay the recording through the ways of picking frames, and compare (plates read right,
how soon, wrong reads). Recording tool and replay scripts: the maintainer's local folder
(not in the repository); the recordings stay local.

**Open questions for the maintainer:** which camera sees cars arrive; whether a vehicle without a known plate should start a burst at all on a busy road
(a limit per hour, or only in the sensor's region); whether to do it before or after faces at
night.
