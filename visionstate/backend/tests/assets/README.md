# Test photos

Real photos for the object detector tests (the detector must find real objects, so synthetic
drawings do not work). All are CC0 (public domain dedication) from Wikimedia Commons, scaled
down to 640 px.

| File | What the tests expect | Source |
|---|---|---|
| `driveway.jpg` | cars and one person | [TGSIs in car park driveway Townsville 104 9310.jpg](https://commons.wikimedia.org/wiki/File:TGSIs_in_car_park_driveway_Townsville_104_9310.jpg) |
| `beach.jpg` | one person and several dogs | [Dog owner walking his dogs on the beach..JPG](https://commons.wikimedia.org/wiki/File:Dog_owner_walking_his_dogs_on_the_beach..JPG) |
| `plate_car.jpg` | one car seen from the front; the plate tests draw a plate of their own over its real one (`car_with_plate` in `tests/displays.py`) | [2014 Tour de France. Team car Tinkoff-Saxo. Free image Spielvogel. No copyright.jpg](https://commons.wikimedia.org/wiki/File:2014_Tour_de_France._Team_car_Tinkoff-Saxo._Free_image_Spielvogel._No_copyright.jpg) (cut to 640 × 534) |
| `cat.jpg` | one cat | [House cat sitting next to apartment entrance door looking off to side.jpg](https://commons.wikimedia.org/wiki/File:House_cat_sitting_next_to_apartment_entrance_door_looking_off_to_side.jpg) |

The face tests use NASA portraits, works of the US federal government and so in the public domain,
from Wikimedia Commons, scaled down:

| File | Who | Source |
|---|---|---|
| `face_williams_2006.jpg` | Suni Williams | [Sunita Williams.jpg](https://commons.wikimedia.org/wiki/File:Sunita_Williams.jpg) |
| `face_williams_2018.jpg` | Suni Williams, twelve years later | [Sunita Williams in 2018.jpg](https://commons.wikimedia.org/wiki/File:Sunita_Williams_in_2018.jpg) |
| `face_wilmore.jpg` | Butch Wilmore | [Barry Wilmore.jpg](https://commons.wikimedia.org/wiki/File:Barry_Wilmore.jpg) |
| `face_crew.jpg` | Williams (left) and Wilmore, 2024 | [Boeing CFT Crew Portrait-Sunita Williams and Barry Wilmore (KSC-20240404-PH-NAS01 0001).jpg](https://commons.wikimedia.org/wiki/File:Boeing_CFT_Crew_Portrait-Sunita_Williams_and_Barry_Wilmore_(KSC-20240404-PH-NAS01_0001).jpg) |
| `face_group.jpg` | A crew of nine with both of them | [The official Expedition 71 crew portrait with CFT crew.jpg](https://commons.wikimedia.org/wiki/File:The_official_Expedition_71_crew_portrait_with_CFT_crew.jpg) |

`counter_red.jpg` is the counter of a real water meter (seven wheels, the last three red, read
as `0632289`): one image from the checked readings a user exported from VisionState and shared
in [issue #40](https://github.com/oleost/VisionState/issues/40) under CC0 (the export's
LICENSE.txt), cut to the sensor's region. `counter_turning.jpg` is another image of the same
export (`0632590`, the second-to-last wheel half way from 8 to 9 while the last shows 0), cut to
the region the same way.

`meter_dials.jpg` is a real water meter with five wheels and four pointer dials (pale, drop-shaped
needles in a picture with a greenish cast; by eye `979.1540`, the ×0.0001 dial just past 9.9): an
image from the readings a user exported from VisionState and shared in
[issue #59](https://github.com/oleost/VisionState/issues/59) under CC0 (the export's LICENSE.txt),
as exported (the meter's face straightened).

`meter_readings/` holds frames of three more meters with their dials' pictures, from the readings three
users exported from VisionState and shared in
[issue #59](https://github.com/oleost/VisionState/issues/59) under CC0 (the exports' LICENSE.txt),
as exported. `pedro-0442-dial1.jpg` and `pedro-1005-dial1.jpg` (dim pictures, needles by eye at
1.75 and 2.4) come from the same user's export in
[issue #86](https://github.com/oleost/VisionState/issues/86), also under CC0. The `grandalos-*` frames and
dials (a pale grey pointer under infrared, by eye at 7.6, 4.7, 2.6, 1.5 and 4.6 for 0001, 0013, 0016,
0018 and 0020) come from the readings exported in
[discussion #92](https://github.com/oleost/VisionState/discussions/92), also under CC0; the
`grandalos-b-*` ones (a last wheel that runs ahead of the needle, and in 0140 a pale pointer by eye
at 0.95) from his second export in [issue #96](https://github.com/oleost/VisionState/issues/96),
under CC0 too; the `grandalos-c-*` dials (the same pale pointer by day, in a colour picture: by eye at 2.4, 5.1 and 7.9 for 0021, 0036 and 0044) from his third export there, under CC0, with two frames of it (0487 and 0413: a last wheel caught turning from 0 to 1 while the infrared camera took the picture, which wheels-v2 read as 6). `readings.json` lists each frame's region and its value as read by eye, not the
reader's or the user's answer (two answers in the export contradict the needles).
`grandalos-d-0001-dial1.jpg` (the pale pointer in evening light with a slight purple tint, by eye at
4.9) is from his fourth export in issue #96, under CC0; `grandalos-e-0551` (at 1291.998, the pointer at 8,
with the three wheels before it caught turning to 1292.00, whose wheels run ahead) from his fifth export there, under CC0. The `jpbede-*`
frames and dials (a last wheel that stands still a quarter of a digit low, value by eye) are from the readings
exported in [issue #105](https://github.com/oleost/VisionState/issues/105), under CC0. `dharp-0116-dial.jpg` is a turning dial (a US
gas meter's ½ foot test dial) with its light off, nearly black, cut from a picture in the readings
exported in [issue #88](https://github.com/oleost/VisionState/issues/88), also under CC0.

`gas_test_dials.jpg` is the index of a US gas meter: four wheels with "00" painted after them and
two test dials with black needles and counterweights, "½ FOOT" (by eye at 9.5, near the top) and
"2 FEET" (at 4.65, down), read clockwise:
[Gas meter indicator.jpg](https://commons.wikimedia.org/wiki/File:Gas_meter_indicator.jpg) from
Wikimedia Commons (public domain), scaled down to 640 × 480.

Gauges (`tests/test_gauges.py`), each cut square round its needle's pivot and scaled down to half,
the needle's angle by eye (degrees clockwise from the top):

| File | What it shows | Source |
|---|---|---|
| `gauge_hygrometer_ussr.jpg` | a black needle and counterweight on an uneven 0–100 % scale, at 32° | [Hygrometer USSR 1987.jpg](https://commons.wikimedia.org/wiki/File:Hygrometer_USSR_1987.jpg) (public domain, own work of Schekinov Alexey Victorovich) |
| `gauge_hygrometer_barigo.jpg` | a thin needle with a tail, at 7° | [Absorptionshygrometer (Firma Barigo).jpg](https://commons.wikimedia.org/wiki/File:Absorptionshygrometer_(Firma_Barigo).jpg) (CC0, own work of Rhetos) |
| `gauge_pump_mpa.jpg` | 0–1.6 MPa, a wide counterweight, the needle on its stop at 0 (227°) | [2026-09-30 Велобайк-Бережковская, манометр 01.jpg](https://commons.wikimedia.org/wiki/File:2026-09-30_Велобайк-Бережковская,_манометр_01.jpg) (CC0, own work) |

`lcd.png` is drawn by `tests/displays.py` (our own, no licence questions) and used by the CI smoke
test for the number reader; the reading tests draw their displays on the fly.

The demo sensors (`scripts/seed_demo.py`, the README screenshots) use:

| File | What | Source |
|---|---|---|
| `demo_driveway.jpg` | A driveway seen from above: Tom and a girl with a parcel, two cars (the silver one's plate MK19 HBW readable), a bicycle and a cat; sharpened lightly (unsharp mask) | Made by the maintainer with Google Gemini (AI, no real people), CC0 |
| `demo_tom.jpg` | Tom alone on the same driveway: a face to teach on the camera | Made by the maintainer with Google Gemini (AI, no real people), CC0 |
| `demo_tom_photo.jpg` | Tom close up, as a photo from a phone: a face to teach with Add photos | Made by the maintainer with Google Gemini (AI, no real people), CC0 |
| `demo_garage.jpg` | A garage door from inside, cut; the script draws it open and half open | [Utility building interior view of wood panel overhead garage doors](https://commons.wikimedia.org/wiki/File:UTILITY_BUILDING_INTERIOR_VIEW_OF_WOOD_PANEL_OVERHEAD_GARAGE_DOORS,_LOOKING_NORTHWEST._-_Tucson_Plant_Materials_Center,_General_Utility_Building,_3241_North_Romero_Road,_HABS_ARIZ,10-TUCSO,32C-7.tif), HABS (public domain) |

"Tom" is a made-up name. The water meter is `counter_turning.jpg` above.

`backups/` holds a backup made by each database version and backup format (`backup-format<F>-schema<S>.zip`),
drawn by our own code (`tests/backup_fixture.py`): every later version's tests restore each of
them. Never change or remove one; add the next with `python -m tests.backup_fixture`.

## Test sounds

Real recordings for the sound sensor tests (the sound model must hear real sounds: drawn ones are
not heard as what they are). All are CC0 (public domain dedication) from Freesound, as listed in
the CC0 part of the FSD50K data set (its clip metadata gives each clip's licence and uploader): six
seconds of each (the part the tests use), 16 kHz mono, as AAC in `sounds/`.

| File | What the tests expect | Source (Freesound, uploader) |
|---|---|---|
| `sounds/siren.m4a` | a siren | [fire.wav](https://freesound.org/s/53448/), guitarguy1985 |
| `sounds/dog_bark.m4a` | a small dog barking | [Small Dog Barking](https://freesound.org/s/361544/), josepharaoh99 |
| `sounds/smoke_alarm.m4a` | a smoke alarm in the next room | [Smoke detector alarm, distant neighboring room](https://freesound.org/s/369847/), SpliceSound |
| `sounds/speech.m4a` | a woman speaking (numbers in German) | [Numbers 0-9, German, Female Voice](https://freesound.org/s/414063/), Kinoton |
