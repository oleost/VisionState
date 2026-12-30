# Wheel reader

The models VisionState reads mechanical counters (water and gas meters) with: a small CNN that
looks at one wheel and tells how far it has turned — a distribution over 100 positions around
the wheel (0.0, 0.1, … 9.9). The app (`visionstate/backend/visionstate/readers.py`,
`WheelReader`) splits the region into one cell per wheel and finds the most likely value whose
wheel positions fit together (a wheel only turns while the wheel to its right goes 9 → 0).

This folder holds everything needed to make the model again. Nothing here is part of the app
image; the data never goes into the repository (it lives in `VisionStateLocal/`, ignored by git).

## The released models

| Id | File | Size | Inputs | Outputs |
|---|---|---|---|---|
| `wheels-v1` | `wheels-v1.onnx` | 2.2 MB, 565 k parameters | `cells`: N × 1 × 48 × 32, grey 0…1 | `logits`: N × 100 |
| `wheels-v2` | `wheels-v2.onnx` | 6.1 MB, 1.5 M parameters | `cells` as v1; `context`: N × 1 × 48 × 64, each cell with half a cell of the frame on each side | `logits`: N × 100 (log probabilities of both nets, averaged); `embedding`: N × 512 |
| `wheels-v3` | `wheels-v3.onnx` | as wheels-v2 | as wheels-v2 | as wheels-v2 |

Cell preprocessing (must match `readers.wheel_cells`, and `readers.wheel_context_cells` for the
context): grey from each pixel's darkest colour channel, resized to 32 × 48 (64 × 48 with
context, bilinear), autocontrast with 1 % cut-off, divided by 255. wheels-v2 is a one-cell net
and a context net in one file (`export_v2.py`); its confidence is the weakest wheel's.

Licence: Apache-2.0. Trained on data that may be used for anything:

| Data | Licence | Use |
|---|---|---|
| Drawn wheels (`synth.py`, 600 000 cells): fonts from Google Fonts (`fonts.py`, pinned) | SIL OFL 1.1 (the fonts; drawn images are not covered) | training |
| [Word-Wheel Water Meter Dataset](https://doi.org/10.5061/dryad.7d7wm3860) (Sci Data 2026), recognition crops | CC0 | training (labels: the nearest digit per wheel) |
| Checked readings exported from VisionState and shared in issues [#32](https://github.com/oleost/VisionState/issues/32) and [#40](https://github.com/oleost/VisionState/issues/40) | CC0 (the export's LICENSE.txt) | training; `wheels-v1` was evaluated with #40 0001–0017 held out, then trained on all of it |
| wheels-v2 also: drawn rows of wheels (`rows.py`), and the exports of two water meters of 2026-10-23 (the maintainer's and pedromfa's, #40), 0.8.0 on | OFL fonts; CC0 | training; evaluated leaving each meter out, then trained on both |
| wheels-v3 also: drawn rows with a wheel caught turning (`rows.py ghosts`), and three exports of a water meter with a dial (grandalos, discussion #92 and issue #96, 2026-12-03, -06 and -07) | OFL fonts; CC0 | training; the recipe evaluated with the export of 12-07 left out, then trained on all three |

Results of `wheels-v1` (2026-10-09; whole reading exact, last digit rounded):

| Set | Wheel reader | PP-OCRv6 small | PP-OCRv6 tiny |
|---|---|---|---|
| #40 water meter with red wheels (ESP32 camera), 0001–0017 held out | 17/17 | 15/17 | 8/17 (5 too high) |
| Two water meters never seen in training (test only, GPL images kept locally) | 30–33/35 and 15–18/18, none too high | 30/35 (2 too high), 15/18 (1 too high) | — |
| Dryad test set (2,400 photos), right way up | 97.7 % | — | — |

Trained without the #40 images it read them just as well. The remaining misses are ±1 on a
half-turned last wheel. Known weaknesses and what comes next are in the plan below.

## Making it again

Python 3.12 with CUDA PyTorch (any NVIDIA GPU; training takes about 10 minutes on an RTX 4080):

```
py -3.12 -m venv VisionStateLocal/wheel/.venv
VisionStateLocal/wheel/.venv/Scripts/python -m pip install -r tools/wheelreader/requirements.txt --extra-index-url https://download.pytorch.org/whl/cu128
cd tools/wheelreader
PY=../../VisionStateLocal/wheel/.venv/Scripts/python
$PY fonts.py                       # fonts into VisionStateLocal/wheel/fonts
$PY data.py synth 600000 synth 1000
$PY data.py dryad                  # needs the Dryad download, see below
$PY data.py pedromfa               # needs the shared exports, see below
$PY train.py s1_synth synth:1 --epochs 20                        # picks the Dryad orientation
$PY train.py wheels synth:1 dryad_train:1 pedro_train:0.15 pedro_test:0.03 --epochs 25 --width 16 --dryad-orient $(realpath ../../VisionStateLocal/wheel/runs/s1_synth.pt)
$PY export.py ../../VisionStateLocal/wheel/runs/wheels.pt 16     # ONNX next to it, with a timing
$PY evaluate.py ../../VisionStateLocal/wheel/runs/wheels.pt --width 16 --shift 2
```

- **Dryad:** download the dataset from <https://datadryad.org/dataset/doi:10.5061/dryad.7d7wm3860>
  (2.6 GB, needs a free log-in), put the zip in `VisionStateLocal/`, take
  `Word-Wheel_Water_Meter_Dataset.zip` out of it into `VisionStateLocal/dryad-wordwheel/` and
  extract its `recognition/` folder into `VisionStateLocal/dryad-wordwheel/rec/` (Python's
  `zipfile`; `unzip` with a wildcard misses the sub-folders). About a third of the crops are upside down
  without a flag: `data.py` keeps both orientations and `train.py --dryad-orient` keeps the one a
  model trained on drawn wheels finds more likely.
- **Shared exports:** the zips attached to issues #32 and #40, extracted into
  `VisionStateLocal/pedromfa-watermeter/`, `pedromfa-watermeter-esp/` and
  `pedromfa-watermeter-issue40/`.
- `baseline.py` (backend venv) reads the same sets with the app's text reader for comparison;
  `items.py` also knows local test-only sets that are not redistributable (GPL), which are
  skipped when they are missing.

Results of `wheels-v2` (2026-10-24): leaving each meter out, five training runs against
`wheels-v1` on the same frames, about 1,300 frames read by eye, through the app's rules (70 %,
never down): wrong values published 0 in 19 of 20 runs and sets (one: 2 litres), wheels-v1 3, 2,
1 and 0; frames right +4.4 and +1.4 points on the maintainer's meter (significant), +0.6 and +0.1
on pedromfa's. Trained on all of it: 28 of 33 free Openverse photos (wheels-v1 26), Dryad six
digits 94.0 % (90.2 %). Weaker: it publishes less often on a meter seen from the side whose last
wheel turns. Details: the plan, §4.1.

Results of `wheels-v3` (2026-12-07), through the app's rules with each export's dial: on the meter
of issue #96, with its export of 12-07 left out, wheels-v2 published 9 wrong values and held 163
readings as *went down*, three of five runs of the recipe none; wheels-v3 itself (trained on that
export too) 0 and 0 on both of its newer exports; no significant difference on every other set.
Details: the plan, §4.5.

### Making wheels-v2 again

After the steps above, and `$PY rows.py build 300000`:

```
$PY exports.py olee <maintainer export> 2026-10-18 8   # labels read by eye (frames.json in the export)
$PY exports.py pede <pedromfa export> 2026-10-20 8
CELL="synth:1 rows:0.5 dryad_train:1 pede_a:0.03 pede_b:0.03 pede_a_moved:0.08 pede_b_moved:0.08 olee_a:0.03 olee_b:0.03 olee_a_moved:0.08 olee_b_moved:0.08"
CTX="rows_ctx:2 dryad_train_ctx:1 pede_a_ctx:0.03 pede_b_ctx:0.03 pede_a_moved_ctx:0.08 pede_b_moved_ctx:0.08 olee_a_ctx:0.03 olee_b_ctx:0.03 olee_a_moved_ctx:0.08 olee_b_moved_ctx:0.08"
# teachers: pairs trained as below without --teacher, each on one meter only, several --seed
$PY distill.py t16 <teacher pairs, a.pt+b.pt+...> synth rows dryad_train pede_a pede_b pede_a_moved pede_b_moved olee_a olee_b olee_a_moved olee_b_moved
O="--epochs 25 --width 16 --dryad-orient ../../VisionStateLocal/wheel/runs/s1_synth.pt --teacher t16 --teacher-t 0.3 --alpha 0.7"
$PY train.py final_cell $CELL $O
$PY train.py final_ctx $CTX $O --input 64 --ema 0.999
$PY export_v2.py runs/final_cell.pt runs/final_ctx.pt wheels-v2.onnx
```

The released teacher was 16 pairs (5 seeds per meter trained before the frames were read by eye,
3 after).

wheels-v2 and wheels-v3 were trained while `rows.py` still drew `rows` and `rows_ctx` as unrelated
wheels, so their teacher's answers on the drawn rows were partly wrong (issue #103). To make the
released files again, use the scripts as they were before that was fixed; with today's scripts the
same recipe gives a more confident model that is no better (the plan, §4.6).

### Making wheels-v3 again

As wheels-v2 (the same teacher `t16`), with `$PY rows.py ghosts 100000` and the three exports of issue #96:

```
$PY exports.py gra3 <export of 2026-12-03> 2099 8      # 2099: every reading for training
$PY exports.py gra6 <export of 2026-12-06> 2099 8
$PY exports.py gra7t <export of 2026-12-07> 2099 8
G="gra3_a:0.01 gra6_a:0.03 gra3_a_moved:0.02 gra6_a_moved:0.08 gra7t_a:0.03 gra7t_a_moved:0.08"
GC="gra3_a_ctx:0.01 gra6_a_ctx:0.03 gra3_a_moved_ctx:0.02 gra6_a_moved_ctx:0.08 gra7t_a_ctx:0.03 gra7t_a_moved_ctx:0.08"
$PY train.py v3_cell $CELL rows_ghost:0.3 $G $O --seed 4
$PY train.py v3_ctx $CTX rows_ghost_ctx:0.6 $GC $O --seed 4 --input 64 --ema 0.999
$PY export_v2.py runs/v3_cell.pt runs/v3_ctx.pt wheels-v3.onnx
```

Five runs (`--seed` 0–4) were made and each replayed through the app's rules on every export with
dials; seed 4 was released. Runs differ: check every run before choosing one (the plan, §4.5).

## Candidates and the benchmark

The next model (a one-cell net and a context net read together, `context.py`) is built and
measured with these; each script's docstring says how to run it:

| Script | Does |
|---|---|
| `rows.py` | drawn rows of wheels, so a cell can sit off-centre with its neighbour in view |
| `exports.py` | labels and cells from a shared export (only readings with `"box"`); `eye.json` and `frames.json` in the export folder hold labels read by eye |
| `bench.py` | the benchmark: `eval` (with a replay through *went down* and the change limit), `geometry` (the region's edges moved) and `compare` (paired, with a bootstrap interval); a model spec of several `.pt` files joined with `+` is an ensemble |
| `distill.py` | an ensemble's probabilities on the training sets, for `train.py --teacher` |
| `temporal.py` | decoding over the time series instead of frame by frame |
| `fit_boxes.py` | regions fitted to the labels (dropped: the export says where the region was) |
| `export_v2.py` | the pair as one ONNX file with a second output, the embedding |

A candidate is measured **leaving one meter out**: trained without the meter it is tested on,
several training runs (`--seed`), each compared with wheels-v1 on the same frames. Results and
what was tried are in the plan.

What is planned next (benchmark, wheels-v2 and more): [`docs/WHEEL_READER_PLAN.md`](../../docs/WHEEL_READER_PLAN.md).

A new model is a new registry entry (`readers.json`, `wheel_readers`) with a new id, hosted on
Hugging Face with its revision and SHA-256 pinned; released entries are never changed.
