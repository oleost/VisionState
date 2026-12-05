# Speaker identification: research and plan

Recognising **who is speaking** (`Ole`, `Kari`, *someone unknown*) on a sound sensor, opt-in per
sensor, so that a voice assistant can personalise its answer, and Home Assistant can know who is
talking in a room. Proposed 2026-12-05 (hruba202, with the maintainer's points of the same day);
**not built, not decided** where §11 lists a question. How sound sensors work now is in
[`SCOPE.md`](SCOPE.md) §5 and [`SOUND_PLAN.md`](SOUND_PLAN.md), faces in
[`FACE_RECOGNITION_PLAN.md`](FACE_RECOGNITION_PLAN.md), the ESP32 firmware in
[`ESP32_PLAN.md`](ESP32_PLAN.md). Numbers marked *to measure* are not measured yet.

## 1. The idea in one paragraph

A sound sensor can switch on **Recognise voices**. When it hears speech, it turns a few seconds of
it into a **voice embedding** (a speaker model, §5), compares it with the voices taught for each
person and publishes the name, or `unknown`, as one Home Assistant sensor. The people are the ones
faces already have (the **People** page): one person, a face and a voice. Nothing of the speech is
kept: windows are embedded and forgotten, and a taught voice is stored only as embeddings. On a
voice satellite made with VisionState's firmware the sensor is attached to the satellite's own
device, which is what Home Generative Agent (HGA) 3.46.0 reads to personalise an answer (§9).

## 2. What changes in the scope

SCOPE.md §2 lists speaker recognition as a non-goal and SOUND_PLAN.md §6 says "no speaker
recognition" (the maintainer's decision, 2026-10-29). The maintainer reopened it on 2026-12-05:
now that the ESP32 firmware can be a voice satellite, following what HGA expects makes sense. This
plan keeps the rest of the promise and changes its wording:

- **Old:** "it hears what kind of sound it is, never what is said."
- **New:** "it hears what kind of sound it is, never what is said; if you turn it on, it can also
  tell whose voice it is."

Still a non-goal: transcription, keywords, emotions read from a voice (EU AI Act Art. 5, SOUND_PLAN
§6), and anything that authorises (§6).

## 3. What it promises, and what not

**Promised (once phase 0 has measured it):** telling apart the few people of one household who
were taught, on a microphone close to them (a satellite on a desk or a wall), from a wake word or a
short command.

**Not promised:**
- a security function: a recording of a voice is that voice (no liveness check), and the name
  must never unlock or disarm anything. HGA already follows this rule ("the name personalizes and
  never authorizes");
- a far microphone (a camera across the room), a TV or music behind the voice, two people talking
  at once (the embedding of a mix is neither of them);
- children's voices as reliably as adults' (they change quickly, and models learn from adults),
  a cold or a whisper;
- every language equally: the model learned from VoxCeleb, celebrities on YouTube, mostly in
  English (§5). It is measured in Czech in phase 0.

## 4. How it would flow

Two ways to get the voice, because a satellite and any other stream differ:

**A. Any sound sensor** (a camera, an ESP32 microphone without an assistant):
1. The sound sensor already scores *Speech* in every loud window (SOUND_PLAN §4).
2. While *Speech* is above its threshold, the windows are kept **in memory only** as one
   *utterance*, up to `SPEAKER["max_utterance_s"]` (proposed 6 s). The audio is already there:
   the stream's thread keeps the last `SOUND["buffer_s"]` in memory, and a window of
   `SOUND["window_s"]` is analysed every `SOUND["hop_s"]` while it is loud enough.
3. The utterance ends after `SPEAKER["gap_s"]` (proposed 0.8 s) without speech, or at the maximum.
   It is embedded once (a mean of window embeddings, or the whole utterance: phase 0) and forgotten.
4. Shorter than `SPEAKER["min_speech_s"]` (proposed 1 s): no name, `unknown`. A wrong name is
   worse than none.
5. **Compare** with each person's voices as faces do: cosine to the mean of the person's best
   taught embeddings, a threshold *and* a margin over the next person, an ask band between
   (FACE_RECOGNITION_PLAN §3 step 6). The thresholds belong to the model, in its registry entry.
6. **Publish** the name, or `unknown`; hold it for `SPEAKER["hold_s"]` (proposed 15 s) after the
   last speech, then `unknown`.

**B. A voice satellite made with VisionState's firmware.** Today the firmware *pauses
VisionState's stream from the wake word* until the answer has played (ESP32_PLAN §4: "a spoken
command and the box's own answers are not VisionState's business"), while the device's switch
*VisionState pauses for the assistant* is on (`esphome/packages/voice-assistant.yaml`, on by
default). A pause does not stop the stream: it carries digital silence, samples that are exactly
zero (`visionstate_stream.cpp`), so the stream keeps its pace. VisionState can tell that from a
quiet room, whose microphone always gives some noise: a run of exact zeros is the pause. So
VisionState never hears the command. Two steps:

- **B1. The wake word only (no firmware change).** The pause starts at the wake word, so the wake
  word itself is in VisionState's ring buffer (the last seconds of the stream) just before the
  pause. A pause that starts (the first window of exact zeros) is the signal: the second or so
  before it is embedded at once. The
  name is then ready **before the command is even spoken**, long before speech-to-text ends and
  HGA reads the sensor. A fixed phrase ("Okay Nabu") is also the easier case for a speaker model
  (text-dependent). *To measure:* how much of the wake word is in the buffer before the pause, with
  the wake word in Home Assistant (`use_wake_word`, the pause comes later) and on the device
  (`micro_wake_word`, the pause comes at once); accuracy on ~1 s.
- **B2. The command too (opt-in, a firmware change).** Turning *VisionState pauses for the
  assistant* off already sends the command to VisionState today, but unmarked, so it would be
  classified, clipped and kept in history like any sound, and the answer would be heard too. What
  B2 adds: a choice to pause only for the answer (the pause is one flag now, set from the start of
  listening to the end of the answer: `voice-assistant-ha-wake-word.yaml` `on_listening` /
  `on_end`), and a mark on the windows while the assistant listens, so VisionState uses them
  **only** for the voice embedding, never for sound classes, clips, history or review. The answer
  the speaker plays stays paused, as now (it is not a person of the house). The device already knows the phase
  (`voice_assistant` start, end of speech, answer played); how the mark travels is a firmware
  question (§11, 4): a flag in the stream, or the phase read from Home Assistant's
  `assist_satellite.*` state through `ha_events.py`. More audio than B1, so more accurate, but the
  name comes only after the end of the command.

**Timing on a satellite** (the maintainer's question):
- **A new command resets the name (required).** When the pause starts (B1) or the assistant starts
  listening (B2), the sensor goes to `unknown` at once, so a request can never carry the previous
  speaker's name: HGA takes whatever the state is as the current speaker (§9). This matters more
  than how soon the name goes back to `unknown` afterwards.
- **The name comes early.** B1: target under 0.5 s after the wake word. B2: target under 0.3 s
  after the end of speech; speech-to-text needs that long or longer (a local Whisper about 0.5–2 s,
  *to measure* on the P4 and the WROOM-32), so HGA should see the name when it reads the sensor.
- **When it is late,** HGA reads `unknown` and does not name the speaker: it fails safe.
- **Follow-ups** without a wake word (a continued conversation): B1 keeps the name until the
  satellite is idle again plus `SPEAKER["hold_s"]`; another person answering a follow-up keeps the
  first name (B2 catches it). Documented, not hidden.
- **Freshness for HGA:** attributes `heard_at` (when the voice was heard) and `utterance` (a
  counter) let an integration ignore a name older than its request (a proposal for HGA, §9).

## 5. Model

The maintainer's choice (2026-12-05): **WeSpeaker ResNet34-LM**.

| Model | Licence | Size | Notes |
|---|---|---|---|
| **WeSpeaker ResNet34-LM** (`Wespeaker/wespeaker-voxceleb-resnet34-LM`) | Weights CC BY 4.0 (following VoxCeleb); code Apache-2.0 | Official ONNX, 26.5 MB | Trained on VoxCeleb2; "LM" is its large-margin fine-tuning. A 256-dimension embedding. |
| SpeechBrain ECAPA-TDNN | Apache-2.0 | ~80 MB (PyTorch) | No official ONNX: a conversion of our own to pin and test. |
| 3D-Speaker (ERes2Net, CAM++) | Code Apache-2.0 | 20–30 MB | No licence found for the weights, and the 200k-speaker training data is not described. Not usable. |

What follows for the code:
- **The features are ours.** WeSpeaker's ONNX takes 80-dimension log-mel filterbank features
  (as WeSpeaker's recipe makes them, Kaldi style, 25 ms frames every 10 ms, with mean
  normalisation; the model card does not say, so phase 0 reads them from the repository's
  `config.yaml` and the reference code), not the waveform as CED does
  (SOUND_PLAN §5). The app computes them in NumPy; a test compares them with the reference
  implementation's features on a real recording, and the embedding of a known speaker with the one
  WeSpeaker's own code gives (the registry rule: tested on real inputs). A small mismatch here
  silently costs accuracy.
- **Attribution:** CC BY 4.0 asks for it. The registry entry carries the licence and training data
  (as `faces.json`), shown under **Settings → AI model**, and the README/DOCS list it with the
  other models.
- **Not bundled:** pinned by Hugging Face revision and SHA-256, downloaded when the first sensor
  turns voices on (FACE_RECOGNITION_PLAN §8).
- **Changing the model means teaching every voice again:** no speech is kept, so there is nothing
  to embed again (unlike faces, whose crops are kept). The registry has one speaker model; the
  confirmation for a new one says so.
- *To measure:* time per second of audio on x86 and a Raspberry Pi 4 (the minimum target); accuracy
  on a far-field ESP32 microphone and in Czech.

## 6. Privacy and the law

Not legal advice; points to design for and to say plainly in DOCS.md.

- **A voiceprint is biometric data** (GDPR Art. 9), as a face template is. The household exemption
  holds while the microphone does not pick up public space or the neighbours (*Ryneš*, C-212/13).
- **EU AI Act:** at home, a natural person in a purely personal activity is outside the Act
  (Art. 2(10)); VisionState, free and not monetised, is not placed on the market
  (FACE_RECOGNITION_PLAN §5 — the same reasoning). Identifying a speaker from a general microphone
  is remote biometric identification as recognising a face from a general camera is.
- **Norway** (straffeloven § 205 a): nothing is recorded; windows are embedded and forgotten.

Design rules (the maintainer's, 2026-12-05, and FACE_RECOGNITION_PLAN §5 applied to voices):
1. **Off by default**, on per sound sensor, after a confirmation that says what is stored.
2. **No speech audio kept, ever:** not in clips (they stay silenced where speech is, SOUND_PLAN §6),
   not for teaching, not for review. Only embeddings.
3. **Only a human adds a voice.** A recognised voice never teaches itself (drift).
4. **Embeddings are biometric data:** kept in `/data`, in backups (DOCS.md: encrypt backups), never
   in a sensor export unless ticked, deleted with the person.
5. **Never authorises.** DOCS.md says not to unlock, disarm or pay on it.
6. On a satellite, the command leaves the device for VisionState only with B2's switch on (§4).

## 7. People and teaching

- **Shared with faces** (the maintainer, 2026-12-05): a person on the People page gets a *Voice*
  section beside *Faces*. A person may have only a voice, only a face, or both.
- **Teaching a voice: *Record my voice*** on the person's card, choosing a sound sensor (the
  microphone the person will use matters: a satellite's voice is taught on the satellite). The
  person talks for `SPEAKER["teach_s"]` (proposed 20–30 s, any words; the card suggests reading a
  short text shown on screen); the windows are embedded live and dropped; the card shows a meter
  of usable speech.
- **On a satellite (B1):** teaching from the wake word: *Say the wake word five times* — the pause
  marks each one, so the right second is embedded.
- **Linking to a Home Assistant person (proposed):** a person may be linked to a `person.*` entity.
  HGA reads only the sensor's state and matches it to a person's name (case ignored), id or entity
  id (§9), so a linked person's state is that Home Assistant person's name, exact by construction;
  the entity is also an attribute for other integrations.
- **Review:** there is no clip to play (rule 2), so "Was this Kari?" has nothing to show. Proposed:
  no review questions for voices in the first release; the Quality tab (§8) shows look-alikes.
  (§11, 3.)
- **Limits as for faces:** at most `SPEAKER["max_per_person"]` taught recordings per person, a
  look-alike notice when two people come close, *Forget voice*.

## 8. Where it would go in the code

Following the existing structure (names are proposals):

- `speakers.json` next to `faces.json` and `sounds.json` (the model, its features, thresholds,
  licence and training data), never bundled; loaded in `engine/models.py` on first use, released
  when no sensor uses it.
- a new speakers.py next to `faces.py`: filterbank features, embedding, comparison (pure logic in
  `logic.py` where it can be).
- The utterance collector (§4 A) and the pause signal (§4 B1) in the sound sensor's listening loop,
  which must survive anything as it does now.
- Data: a voice is a row of embeddings per person and source sensor (no file); a new database
  version with its kept backup in `tests/assets/backups/`; the `faces` part of
  `settings.BACKUP_PARTS`, beside the people and their faces (a voice belongs to a person, and
  a restore that leaves faces out leaves voices out too).
- API: `api/faces.py` (people) gains voices, or a new api/voices.py beside it.
- Settings: a `SPEAKER` block in `settings.py`, `recognise_voices` in the sound defaults, exposed
  through `GET /api/v1/config`.
- Entities (MQTT discovery, new unique IDs that never change):
  - `sensor.<sensor>_speaker`: state the person's name (a linked person's Home Assistant name,
    §7) or `unknown`; attributes `person` (`person.*`, when linked), `heard_at`, `utterance`, and
    `confidence` rounded to a step (SCOPE §8: publish only changes, no score at every window).
  - Later, as faces: *<name> heard by* and *<name> last heard*.
- **On a satellite** (the maintainer, 2026-12-05): the speaker sensor's discovery `device` is
  `{"connections": [["mac", "<mac>"]]}` with the MAC the firmware reports, so Home Assistant
  attaches it to the ESPHome device the satellite already is. *To check on a real Home
  Assistant:* that a device block with only `connections` (no name, model or manufacturer) does not
  rename or change the ESPHome device; that removing the sensor leaves the device; that
  `connections` matches the MAC format ESPHome registers. The other sound sensors of that stream
  stay on the sensor's own device. On other streams the speaker sensor stays on the sensor's own
  device.
- **Firmware** (B2 only): the switch and the mark (§4); a firmware version that the Live tab
  checks, as it does for other features.
- Tests: CC0 / public-domain speech of the same real people several times (LibriVox readers are
  public domain recordings; each source in `tests/assets/README.md`); household voices stay in
  `/VisionStateLocal/`.

## 9. Home Generative Agent (HGA)

What HGA 3.46.0 expects (its release notes, *Speaker Recognition on Voice Satellites*): a sensor
whose state names the recognised voice, **on the same device as the satellite** the request comes
from, picked under *Speaker recognition sensors*. When the voice matches a Home Assistant person,
that person's memories are used, and each voice has its own conversation history; a voice never
authorises (a Critical Action PIN belongs to the voice that asked).

Its configuration docs (*Speaker Recognition on Voice Satellites*, v3.46.0) add: only the sensor
on the device the request came from counts; the **state** is matched to a person's name (case
ignored), id or entity id (`person.alex`), and a name two people share matches neither; `unknown`,
an empty state and `unavailable` all read as "not recognised"; and there is **no freshness check**:
"a value left over from an earlier utterance is taken as the current speaker".

So VisionState needs: the device attachment (§8), the name or `unknown`, and, above all, the reset
at the start of a new command (§4), since HGA cannot tell an old name from a new one. Proposed for
HGA, separately: ignore a name whose `heard_at` is older than the request's start. hruba202
contributes to HGA and can propose it there.

## 10. Plan

| Phase | What | Done when |
|---|---|---|
| **0. Spike** | Filterbank parity with WeSpeaker's reference; time per second on x86 and a Pi 4; accuracy on public-domain speech and, locally, on household voices in Czech (hruba202's ESP32-P4 and WROOM-32 satellites); the wake word alone (B1) against a whole command; how much of the wake word is in the buffer before the pause; end of speech → name, and when speech-to-text ends (the P4). | Thresholds and the shortest usable speech with numbers, a verdict on B1. Or "not good enough on these microphones", a valid outcome. |
| **1. Voices on any sound sensor** | §4 A; the model download; *Record my voice*; the speaker sensor; People page *Voice*; forgetting; backup. | A public-domain speaker is recognised in a backend test; e2e on desktop, Android and iPhone. |
| **2. Satellites** | B1 (no firmware change); the device attachment by MAC; timing as in §4; then B2's switch in the firmware. | HGA names the right person on a real satellite; a new command never carries the previous name. |
| **3. Quality** | Look-alikes, per-person meter, thresholds suggested from use; *<name> heard by* / *last heard*. | — |
| **4. Later** | Review without audio (§11, 3); teaching by voice through the assistant ("remember my voice"). | — |

## 11. Open questions for the maintainer

1. **Wording in SCOPE.md §2 and SOUND_PLAN.md §6** (§2): is the new sentence right?
2. **B1 before B2?** The wake word only needs no firmware change and keeps the command on the
   device; B2 is more accurate. Start with B1 and add B2 only if phase 0 says it is needed?
3. **Review for voices:** none at first (no audio to play), or a question asked right after the
   utterance ("Was that Kari, just now?") answered within a minute, when the person still remembers?
4. **B2's mark:** a flag in the stream, or the `assist_satellite.*` state from Home Assistant?
5. **On which sensors:** any sound sensor (your point), but should a camera's far microphone warn
   that it may be unreliable, from the level and *Speech* score it sees?
6. **The People page:** a person with a voice and no face — shown with an initial instead of a face?

## 12. Pitfalls to avoid

- **Every utterance is another chance of a wrong name.** Threshold *and* margin, `unknown` below,
  and a minimum of speech.
- **A stale name on a new request** — reset at the command's start (§4).
- **The assistant's own answer** heard as a person: on a satellite it stays paused; on other
  streams, a speaker in the room (TV, radio, an assistant) is a voice too, and enrolled people are
  only matched, never added.
- **Feature mismatch** (§5): our filterbank against the reference, tested.
- **Channel mismatch:** a voice taught on a phone and heard on an ESP32 microphone sounds
  different. Teach on the microphone used.
- **Learning from its own answers** drifts: only a human teaches a voice.
- **Changing the model loses every voice** (no audio kept): say so before.
- **CPU on a Pi 4:** the embedding runs once per utterance, not per window; measured in phase 0.
