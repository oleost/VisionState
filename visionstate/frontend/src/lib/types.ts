// Shapes returned by the backend API (/api/v1).

export interface Roi {
  x: number;
  y: number;
  w: number;
  h: number;
  /** Polygon corners [[x, y], ...]; absent for a plain rectangle (x/y/w/h is the bounding box). */
  points?: [number, number][] | null;
}

export interface StateDef {
  id?: number;
  key: string;
  name: string;
  color: string;
}

export interface Triggers {
  /** The regular interval check; off = only triggers (and once after start-up). */
  regular: boolean;
  entities: string[];
  /** entity id → the only new state that triggers; entities not listed trigger on any change. */
  only_states: Record<string, string>;
  burst_interval_s: number;
  burst_duration_s: number;
  change_detection: boolean;
  change_interval_s: number;
  change_share: number;
  /** A light or switch turned on before a check takes its frame, and off afterwards ('' = none). */
  light_entity: string;
  light_delay_s: number;
  /** When the light is switched on (config light_when): 'always', or 'dark' (only for a dark frame). */
  light_when: string;
  /** How strong an ESP32 camera's own flash is for this sensor's pictures, in percent of full. */
  flash_level: number;
  /** How an ESP32 camera of ours is set up for this sensor's pictures; null = its kind's preset. */
  camera: CameraSettings | null;
}

/** An ESP32 camera's settings for a sensor (config camera); exposure_ms 0 is automatic exposure. */
export interface CameraSettings {
  size: string;
  quality: number;
  clock_mhz: number;
  exposure_ms: number;
  gain: number;
  /** How bright the automatic exposure aims, -2 to 2 (0: the camera's own aim). */
  ae_level: number;
}

export interface CameraPreset {
  name: string;
  description: string;
  settings: CameraSettings;
}

export interface ReviewRules {
  enabled: boolean;
  below: number;
  cooldown_s: number;
  flip_limit: number;
  flip_window_s: number;
  spot_rate: number;
}

/** A reminder in Home Assistant when frames have waited for review a long time (Settings). */
export interface ReminderRules {
  enabled: boolean;
  /** Remind when the oldest frame has waited this many days … */
  after_days: number;
  /** … and at least this many frames wait. */
  min_items: number;
  /** Remind again every repeat_days while they still wait. */
  repeat: boolean;
  repeat_days: number;
  /** Also push with this notify service ('notify.mobile_app_…'); '' = only the notification in Home Assistant. */
  notify_service: string;
}

/** The reminder and when the one that is up now was sent (null: none is up). */
export interface ReminderInfo extends ReminderRules {
  sent_at: string | null;
}

/** Per-sensor overrides: null = use the global value. */
export type ReviewOverrides = { [K in keyof ReviewRules]: ReviewRules[K] | null };

export interface TriggerInfo {
  source: 'entity' | 'change' | 'person';
  detail: string;
  at: number;
}

export type SensorStatus = 'ok' | 'untrained' | 'unavailable' | 'disabled' | 'speed_test';

/**
 * 'single_state' learns the user's own states; 'objects' finds common objects; 'reading' reads a
 * number from a display; 'sound' hears sounds in a stream. Only state sensors are trained.
 */
export type SensorKind = 'single_state' | 'objects' | 'reading' | 'sound';

/** 'auto': windows a set number of dB above the background it learns are analysed; 'fixed': above a fixed level. */
export type SoundLevel = 'auto' | 'fixed';

/** What a sound sensor listens for and when (defaults: config sound_defaults). */
export interface SoundSettings {
  /** The model's sounds it listens for (config sounds). */
  sounds: string[];
  level: SoundLevel;
  above_db: number;
  fixed_db: number;
  /** A sound stays heard this long after it was last heard. */
  clear_after_s: number;
  /** Keep the seconds around a sound that was heard (speech silenced first). */
  clips: boolean;
  /** Clips of a camera stream show its video too (off: sound only). */
  video: boolean;
  /** Own sounds learn what the room sounds like. */
  learn_room: boolean;
  /** A sound's own threshold (missing: the model's). */
  thresholds: Record<string, number>;
}

/** An own sound of a sound sensor, taught from clips. */
export interface OwnSound {
  key: string;
  name: string;
}

export interface SoundLive {
  key: string;
  name: string;
  own: boolean;
  threshold: number;
  model_threshold: number;
  on: boolean;
  /** The last analysed window's score (0 while quiet). */
  score: number;
  /** The last window: the model held back by a clip that is not this sound (a built-in one taught with clips). */
  held: boolean;
}

export interface SensorSound extends SoundSettings {
  custom: OwnSound[];
  live: SoundLive[];
  /** The level of each half second, newest last (dBFS). */
  levels: number[];
  /** The level a window must reach to be analysed (null: not learned yet). */
  line: number | null;
  analysed: boolean;
  /** Nothing but digital silence for a while: a microphone not wired, broken or muted. */
  dead_silent: boolean;
  /** The stream's audio and video, once it was opened. */
  stream: { codec: string; sample_rate: number; channels: number; video: { codec: string; width: number; height: number } | null } | null;
}

/** POST /sounds/preview: a stream listened to for a few seconds (new sensor wizard). */
export interface SoundPreview {
  ok: boolean;
  error?: string;
  model_error?: string;
  stream: SensorSound['stream'];
  seconds?: number;
  levels?: number[];
  sounds?: { key: string; score: number }[];
}

/** GET /sensors/{id}/sounds/taught: clips taught to a sound sensor. */
export interface SoundTaught {
  clips: { id: number; label: string; origin: string; created_at: string }[];
  counts: Record<string, number>;
  sounds: (OwnSound & { clips: number })[];
  /** Windows of the room kept as "other". */
  room: number;
  trained: boolean;
  /** The built-in sounds it listens for: taught with clips of theirs (`clips`, label = key) and of what they are
   * not (`not_clips`, label = `not:key`), held back how often since the app started, and a threshold from the answers. */
  builtin: {
    key: string;
    name: string;
    clips: number;
    not_clips: number;
    held: number;
    threshold: number;
    model_threshold: number;
    advice: ThresholdAdvice;
  }[];
}

/** One threshold a sensor decides by, the answers about it and a suggestion (GET sensors/{id}/advice): `key` is
 * "threshold" (states, readings), "sound:<key>", "teach:match_similarity" or "faces:match_similarity". */
export interface AdviceItem {
  key: string;
  name: string;
  /** What passing the threshold means for it: "published", "accepted", "heard", "recognised". */
  verb: string;
  threshold: number;
  limits: [number, number];
  advice: ThresholdAdvice;
}

/** A threshold suggested from review answers (one way for every sensor kind): how many "yes" and "no" pass now, and
 * with the suggested threshold (none without enough answers or a better one); whether one threshold separates them. */
export interface ThresholdAdvice {
  yes: number;
  no: number;
  current: { threshold: number; yes_passed: number; no_passed: number };
  suggested: { threshold: number; yes_passed: number; no_passed: number } | null;
  separable: boolean;
}

/** 'flow': how fast a turning dial goes round (only with the 'dial' display). */
export type ReadingMode = 'counter' | 'value' | 'time_left' | 'flow';
/** 'counter' is a mechanical counter with rolling digit wheels, 'dial' a turning dial; the others are
 * digital displays. */
export type ReadingDisplay = 'auto' | 'led' | 'lcd' | 'counter' | 'dial' | 'gauge';
/** What is being read, as chosen first in the reading editor ('display' covers auto, led and lcd). */
export type ReadingType = 'display' | 'counter' | 'dial' | 'gauge';
/** What reads a mechanical counter: each wheel's position, or the wheels as text (OCR). */
export type CounterReader = 'wheels' | 'ocr';

/** Counters: how fast the value may go up — learned from its readings, a fixed rate, a fixed
 * change per reading, or no limit. */
export type ChangeLimit = 'auto' | 'fixed' | 'step' | 'off';

/** A counter's limit as it is now (backend change_limit.py). */
export interface CounterLimit {
  /** Days with readings it learns from, and how many it needs before the learned limit applies. */
  days: number;
  needed: number;
  /** Learned: the busiest rise per hour and per day (null until learned). */
  per_hour: number | null;
  per_day: number | null;
  /** What "auto" allows per hour once learned, with its room to spare (null until learned). */
  rate: number | null;
  /** How much the last reading could go up (null: no limit). */
  allowed: number | null;
  /** Read with confidence over the limit since the last accepted reading. */
  held: boolean;
}

export type WheelBox = [left: number, top: number, right: number, bottom: number];

export interface ReadingSettings {
  mode: ReadingMode;
  decimals: number;
  unit: string;
  device_class: string;
  display: ReadingDisplay;
  /** Mechanical counters only: the number of wheels inside the region. */
  digits: number;
  /** Mechanical counters only: what reads the wheels. */
  counter_reader: CounterReader;
  /** counter_reader "wheels": the wheel reader's id ("" = the default). */
  wheel_reader: string;
  /** Crop overrides by zero-based wheel index, relative to the upright reading region. */
  wheel_boxes: Record<number, WheelBox>;
  /** Read the region straightened: four corners, the first edge its top (imaging.region_image). */
  straighten: boolean;
  /** counter_reader "wheels": the meter's pointer dials, ×0.1 first (each one more decimal). */
  dials: Dial[];
  /** Values and times left, and counters with change_limit "step": the largest change between two
   * readings (0 = no limit). */
  max_step: number;
  change_limit: ChangeLimit;
  /** change_limit "fixed": how much the counter may go up per hour (0 = no limit); "auto": until it
   * learned (0 = the standard rate). */
  max_rate: number;
  /** Share of accepted readings also sent to the review queue (rejected ones always go there). */
  spot_rate: number;
  /** Counters: the rate entity in Home Assistant is the change over about this many minutes. */
  rate_window_min: number;
  /** A turning dial: what one turn is, in the unit. */
  per_turn: number;
  /** A turning dial that turns anticlockwise. */
  ccw: boolean;
  /** A turning dial: the flow is the turns over about this many seconds. */
  flow_window_s: number;
  /** A gauge ("gauge" display): its circle, scale, needle colour and the change that is sent. */
  gauge: Gauge;
  /** Further things read in the same picture, each with its own entities (docs/READINGS_PLAN.md). */
  items: ReadingItem[];
}

/** A mark of a gauge's scale: where it is (degrees clockwise from the top) and its value. */
export interface GaugeMark {
  angle: number;
  value: number;
}

/** A gauge (settings.READING_DEFAULTS["gauge"]): its circle in the plane (units of the region's height;
 * none: the circle inside the region), its marks (the first where the scale starts), whether the scale
 * runs anticlockwise, the needle's colour (null: auto) and the change that is sent (null: the default). */
export interface Gauge {
  x?: number | null;
  y?: number | null;
  r?: number | null;
  marks?: GaugeMark[];
  ccw?: boolean;
  colour?: [number, number, number] | null;
  min_change?: number | null;
}

/** An item's place: a box in the plane, in units of the region's height from its top-left (a gauge's and a
 * turning dial's: the square round its circle). */
export interface PlaneBox {
  x: number;
  y: number;
  w: number;
  h: number;
}

/** A further thing a reading sensor reads in its picture (settings.READING_ITEM_DEFAULTS): any type, with the
 * reading settings of its own; its box is its region, read straightened. */
export type ReadingItem = Omit<ReadingSettings, 'items'> & {
  key: string;
  name: string;
  box: PlaneBox;
  /** null: the sensor's (a gauge's: the gauge default). */
  threshold?: number | null;
};

/** An item as a test read read it: its region in the picture, and for a counter its face and pointer dials. */
export interface ItemRead {
  key: string;
  roi: Roi | null;
  text: string;
  value: string | null;
  score: number;
  read_image?: string;
  gauge_needle?: number | null;
  off_scale?: boolean;
  needle?: number | null;
  face?: string;
  face_box?: [number, number, number, number];
  region_width?: number;
  dials?: DialRead[];
  wrong_digit_count?: boolean;
  error?: string;
}

/** An item's published value and last read (the sensor's view). */
export interface ItemState {
  value: string | null;
  last: (ReadingResult & { needle?: number | null; error?: string }) | null;
  has_image: boolean;
  /** Why it could not be read at all (a reader that failed to load). */
  error: string | null;
}

/** One period on a reading sensor's Quality tab (today, 7 days, 30 days). */
export interface ReadingPeriod {
  days: number;
  reads: number;
  accepted: number;
  rejected: number;
  by_reason: Record<string, number>;
}

export interface ReadingQuality {
  periods: ReadingPeriod[];
  /** One entry per day, oldest first, today last. */
  daily: { day: string; reads: number; accepted: number; rejected: number }[];
  /** What the user said about stored readings. */
  verified: {
    misread_rejected: number;
    right_rejected: number;
    misread_accepted: number;
    right_accepted: number;
    waiting: number;
    /** Accepted readings nobody checked whose frame is kept (they go into the export too). */
    unchecked: number;
  };
  /** Readings to share: not exported yet or answered since ("new"), and exported before ("shared"). */
  export: { new: number; shared: number };
  items: Prediction[];
}

/** What the number reader makes of a fresh frame (new sensor wizard). */
/** A pointer dial: its circle in units of the region's height from its top-left corner, in the plane
 * the counter is read in (straightened); ccw = it turns anticlockwise. */
export interface Dial {
  x: number;
  y: number;
  r: number;
  ccw: boolean;
}

/** A pointer dial as read: where its needle was found (0.0-9.9; null = none seen) and how sure (0-1). */
export interface DialRead {
  needle: number | null;
  certainty: number;
}

export interface ReadPreview {
  image: string;
  read_image: string;
  text: string;
  score: number;
  value: string | null;
  /** A mechanical counter read with another number of digits than it has wheels. */
  wrong_digit_count: boolean;
  /** Counters read by a wheel reader: the meter face around the region, straightened as it is read, and
   * the part of the plane it shows ([x1, y1, x2, y2] in units of the region's height): where dials go. */
  face?: string;
  face_box?: [number, number, number, number];
  /** The region in the same units: from 0, 0 to region_width, 1. */
  region_width?: number;
  dials: DialRead[];
  /** A turning dial: where its needle points (0.0-9.9), null when none was found. */
  needle?: number | null;
  /** A gauge: where its needle points (degrees clockwise from the top), whether off its scale. */
  gauge_needle?: number | null;
  off_scale?: boolean;
  /** Each item as read. */
  items?: ItemRead[];
}

/** The last read of a reading sensor; reason = why it was rejected (null = accepted). */
export interface ReadingResult {
  text: string;
  score: number;
  value: string | null;
  reason: string | null;
  /** A counter read one step below its value: the last wheel turning; the value stays, no rejection. */
  settling?: boolean;
  at: number;
}

export interface SensorReading extends ReadingSettings {
  /** The published value (formatted), null until the first accepted reading. */
  value: string | null;
  last: ReadingResult | null;
  has_image: boolean;
  /** The camera's picture has another size than the region was drawn on: readings are held. */
  camera_changed: { from: [number, number]; to: [number, number]; since: number } | null;
  /** Counters only. */
  limit: CounterLimit | null;
  /** Each item's published value and last read, by key. */
  item_states: Record<string, ItemState>;
}

/**
 * One object found in a frame; box = [x1, y1, x2, y2] normalised to the whole frame. After the
 * sensor was taught (see backend teach.py): `filtered` boxes do not count, `label` is an own label,
 * `was` the detector's class when it was taught as another one, `rescued` a box the detector was
 * unsure about, and `match` the taught box it resembles.
 */
export interface Detection {
  key: string;
  score: number;
  box: [number, number, number, number];
  filtered?: boolean;
  label?: string;
  /** Named by the plate of a car that shares another car's look: that car (it counts for both). */
  group?: string;
  was?: string;
  rescued?: boolean;
  match?: { id: number; label: string; similarity: number };
  /** Kept its taught answer: the same object at the same place, a little less alike. */
  kept?: boolean;
  /** May be this own label, but not clearly: asked about in the review queue. */
  ask?: { id: number | null; label: string; similarity: number; face?: boolean };
  /** Person boxes of a sensor that recognises faces: what the face search found (see FaceInfo). */
  face?: FaceInfo;
  /** Vehicle boxes of a sensor that reads licence plates: what was read (see PlateInfo). */
  plate?: PlateInfo;
  /** On a history frame: taught from it since (its label is the answer; filtered: "not it"). */
  taught?: boolean;
}

/**
 * The face search in one person box: `box` the face (normalised to the frame), `problem` why it
 * cannot be used (null: usable) — 'none' no face, 'cut' by the frame's edge, 'small', 'turned',
 * 'unsure', 'poor' (too blurry, dark or grainy for the face model to tell who; 'blurry' only in
 * older history rows); `state` what a
 * usable face is: 'match' (it is `label`), 'pending' (a second check must agree), 'ask' (maybe
 * `candidate`), 'unknown', 'unclear' (matched nobody, but too small or turned to call a stranger).
 */
export interface FaceInfo {
  box?: [number, number, number, number];
  problem: FaceProblem | null;
  face_px?: number; // the face's width in the frame, in pixels
  state?: 'match' | 'pending' | 'ask' | 'unknown' | 'unclear';
  label?: string;
  candidate?: string | null;
  similarity?: number;
  kept?: boolean;
}

export type FaceProblem = 'none' | 'cut' | 'small' | 'turned' | 'blurry' | 'unsure' | 'poor';

/** Recognising people by their face on an object sensor (defaults: config face_defaults), with its
 * own face limits: an unset (or null) one follows the global value. */
export interface FaceSettings extends FaceOverrides {
  enabled: boolean;
  /** Put faces nobody was taught for in the review queue ("Who is this?"). */
  ask_unknown: boolean;
  /** Check every second while someone nobody is named for is there, and look on the stream between the checks. */
  burst: boolean;
}

/** The tunable face limits: the smallest face (its width in pixels) and the similarities. */
export type FaceKey = 'min_face_px' | 'match_similarity' | 'sure_similarity' | 'ask_similarity' | 'keep_similarity';
export type FaceLimits = Record<FaceKey, number>;
export type FaceOverrides = Partial<Record<FaceKey, number | null>>;

/** GET /face-limits: the face model's defaults, what the user set and the result. */
export interface FaceLimitsInfo {
  model: string;
  defaults: FaceLimits;
  values: FaceOverrides;
  effective: FaceLimits;
}

/** GET /people: the people (shared by every object sensor that recognises faces). */
export interface People {
  model: FaceStatus;
  /** The sensors that recognise faces. */
  sensors: number[];
  people: Person[];
  /** Pairs of people whose closest faces come near the match threshold. */
  look_alikes: { a: string; b: string; similarity: number }[];
}

export interface Person {
  key: string;
  name: string;
  /** Their own entity: the slug of the sensor that sees them now ('not_seen': none), and when and
   * on which sensor they were last seen. */
  seen: { now: string; at: number | null; sensor_id: number | null; sensor_name: string | null };
  /** When the oldest taught face was taught. */
  oldest: string | null;
  /** `sensor_name`: the camera it was taught on (null once that sensor is deleted); `suspect`:
   * the person a face is closer to than to its own (possibly the wrong name). */
  faces: {
    id: number;
    origin: string;
    is_night: boolean;
    created_at: string;
    sensor_id: number | null;
    sensor_name: string | null;
    suspect: string | null;
  }[];
}

/** POST /people/photos: faces added from photos or videos, and the files that had none usable. */
export interface PhotoResult {
  label: string | null;
  name: string | null;
  added: number;
  skipped: { file: string; message: string }[];
  faces: number | null;
}

/** POST /import: the new sensor; `faces_off` / `plates_off`: it recognised faces / read licence
 * plates where it was exported (now off). */
export interface ImportResult {
  id: number;
  skipped: number;
  faces_off: boolean;
  plates_off: boolean;
}

/** The face model: chosen, loaded, downloading (bytes), embedding the taught faces (count) or why it failed. */
export interface FaceStatus {
  model: string;
  loaded: boolean;
  loading: boolean;
  progress: { done: number; total: number } | null;
  /** The taught faces being embedded with a newly loaded model: how many of how many. */
  embedding: { done: number; total: number } | null;
  error: string;
  downloaded: boolean;
}

/** A vehicle box's plate (backend engine/plates.py): the read, and whose car it is. `state`:
 * 'match' (a car of the household), 'pending' (close to one: one more read must agree), 'unknown'
 * (read the same way on two checks), 'look' (no car's plate, on a car its look names that has no plate
 * given: that car), 'reading' (not yet). `event`: this frame made a plate event. */
export interface PlateInfo {
  text: string;
  score: number;
  box: [number, number, number, number];
  car: string | null;
  state: 'match' | 'pending' | 'unknown' | 'look' | 'reading';
  sure?: boolean;
  kept?: boolean;
  /** Named because the car's taught look agreed with a plate read a little off. */
  look?: boolean;
  event?: 'known_car' | 'unknown_plate';
}

/** A car of the household, shared by every sensor (GET /cars). */
export interface Car {
  key: string;
  name: string;
  /** Its plates, separated by commas; empty: known by its look only. */
  plate: string;
  /** The kind of vehicle: car, truck, bus or motorcycle. */
  parent: string;
  /** The sensors its look was taught on (GET /cars only). */
  taught?: { sensor: number; name: string; boxes: number }[];
  /** Another car whose look it shares (the same model and colour): told apart by their plates. */
  look?: string;
}

export interface PlateSettings {
  enabled: boolean;
  /** Plates of cars it does not know make an event in Home Assistant. */
  unknown: boolean;
  /** When a car's taught look agrees, a plate read this far off (about characters) names it; 0 = never. */
  look_distance: number;
  /** Learn a car's look from its plate: a sure plate on a car its look does not know is taught. */
  learn: boolean;
  /** Check every second while a vehicle comes, and read its plate on the stream between the checks. */
  burst: boolean;
}

export interface PlateStatus {
  model: string;
  loaded: boolean;
  loading: boolean;
  progress: { done: number; total: number } | null;
  error: string;
  downloaded: boolean;
}

export interface PlateModelInfo extends BackboneInfo {
  data: string;
  /** Its licence and training data allow any use: chosen without accepting anything. */
  open: boolean;
}

export interface FaceModelInfo extends BackboneInfo {
  /** What its makers say it was trained on. */
  data: string;
  detector: { name: string; license: string; data: string; source: string };
}

/** An object sensor's review question ("Is this Our car?"), in a history row's `probs.ask`. About a
 * face ("Is this Kari?", "Who is this?" when label is the unknown key): `face` is the face's box. */
export interface ObjectQuestion {
  label: string;
  similarity: number;
  box: [number, number, number, number];
  detected: string;
  face?: [number, number, number, number];
  /** About a face: the closest face taught as that person, to compare with. */
  example?: number | null;
}

/** An own label of an object sensor: a kind of one of its objects, e.g. "Our car" (parent "car"). */
/** How a car of the household is known: by its plate, its taught look, or both. */
export type IdentifiedBy = 'plate_and_look' | 'plate' | 'look';

export interface OwnLabel {
  key: string;
  name: string;
  parent: string;
  /** A person (shared by every sensor, GET /people): added by the backend while the sensor recognises faces. */
  face?: boolean;
  /** A car of the household (shared by every sensor, GET /cars): added while the sensor reads plates
   * or when its look was taught on this sensor. */
  car?: boolean;
  /** A car that shares another car's look: that car. */
  look?: string;
}

export interface ObjectSettings {
  classes: string[];
  min_size: number;
  clear_after_s: number;
  /** Compare boxes with what was taught; off = the detector alone. */
  use_taught: boolean;
  /** The shape of an object's snapshot: free, or width:height. */
  snapshot_aspect: string;
  /** A new snapshot once its boxes differ this much (0 to 1) from the last one's; 0: only when the count changes. */
  snapshot_move: number;
  /** This sensor's own teaching limits; a missing one follows the global value. */
  teach?: TeachOverrides;
  faces?: FaceSettings;
  plates?: PlateSettings;
}

export type TeachKey = 'match_similarity' | 'keep_similarity' | 'ask_similarity' | 'rescue_similarity' | 'rescue_floor';
export type TeachLimits = Record<TeachKey, number>;
/** Teaching limits that may be unset (null): globally the state model's default, on a sensor the global value. */
export type TeachOverrides = Partial<Record<TeachKey, number | null>>;

/** GET /teach-limits: the global teaching limits. */
export interface TeachLimitsInfo {
  backbone: string;
  defaults: TeachLimits;
  values: TeachOverrides;
  effective: TeachLimits;
}

export interface ObjectLive {
  key: string;
  /** Own labels: the object they are a kind of. */
  parent: string | null;
  /** A car that shares another car's look: that car. */
  group?: string | null;
  /** A car of the household that is here: how it was known. */
  identified_by?: IdentifiedBy | null;
  on: boolean;
  count: number;
  score: number;
  last_seen: number | null;
}

export interface SensorObjects extends ObjectSettings {
  custom: OwnLabel[];
  live: ObjectLive[];
  detections: Detection[];
  /** Boxes taught so far, faces taught on this camera (the people are shared: GET /people), and the
   * objects whose boxes are compared with the boxes. */
  taught: number;
  taught_faces: number;
  taught_keys: string[];
  /** Of the last person boxes looked at for a face, how many had a usable one, and why the others not. */
  face_stats: {
    looked: number;
    usable: number;
    problems: Partial<Record<FaceProblem, number>>;
    frame: [number, number] | null; // width and height of the last frame looked at
    min_face_px: number | null; // the smallest face it was looked at with
  };
}

/** One taught box; label "none" = not what the detector said, detected null = a box it missed. */
export interface TaughtBox {
  id: number;
  label: string;
  detected: string | null;
  score: number | null;
  origin: string;
  created_at: string;
}

export interface Taught {
  use_taught: boolean;
  labels: (OwnLabel & { active: boolean })[];
  examples: TaughtBox[];
  /** History frames where an object was filtered away, newest first. */
  filtered: Prediction[];
}

/** What to teach about one box (POST /sensors/{id}/taught). */
export interface TeachInput {
  frame_id?: string | null;
  history_id?: number | null;
  box: [number, number, number, number];
  detected: string | null;
  score?: number | null;
  label?: string;
  new_label?: string;
  parent?: string;
}

export interface ObjectLabel {
  key: string;
  name: string;
  group: string;
}

export interface Live {
  available: boolean | null;
  error: string;
  published: string | null;
  top: string | null;
  confidence: number;
  probs: Record<string, number>;
  last_run: number | null;
  in_burst: boolean;
  /** Seconds between checks of that burst (a trigger's, looking for a face while a person is there, reading a plate). */
  burst_interval_s?: number | null;
  change_score: number | null;
  last_trigger: TriggerInfo | null;
  /** Why the sensor's light could not be switched ('' = fine). */
  light_error: string;
  /** The frame the last check analysed (GET .../frame?frame_id=), while it is still cached. */
  frame_id: string | null;
  /** [width, height] of the last frame plates were looked for in; null before that or without plates. */
  frame_size?: [number, number] | null;
}

export interface ModelSummary {
  backbone: string;
  version: number;
  trained_at: string;
  n_samples: number;
  accuracy: number | null;
  train_seconds: number;
}

export interface Counts {
  per_state: Record<string, { day: number; night: number }>;
  labelled: number;
  unlabelled: number;
}

/** An ESP32 camera of ours behind a sensor's snapshot address (settings.CAMERA_USES keys). */
export interface SensorCamera {
  /** Its firmware takes a sensor's settings (1.5.0 on); older firmware only a preset. */
  settings: boolean;
  /** How the camera said it is set up with its last picture, and the time between its pictures. */
  now: CameraSettings | null;
  frame_ms: number | null;
  /** Its camera chip (OV2640, OV3660 …), firmware 1.5.0 on. */
  chip: string | null;
  /** The other sensors on the camera that want it set up otherwise: it switches between them. */
  others: string[];
}

export interface Sensor {
  id: number;
  slug: string;
  name: string;
  kind: SensorKind;
  source_type: string;
  source: string;
  roi: Roi | null;
  interval_s: number;
  threshold: number;
  debounce: number;
  enabled: boolean;
  /** Values go to Home Assistant; off: its entities stay unavailable (a sensor being tuned). */
  publish: boolean;
  /** Off: it has no entities in Home Assistant at all. */
  in_ha: boolean;
  /** What can be chosen under its Settings → Home Assistant. */
  ha_entities: HaEntityOption[];
  triggers: Triggers;
  /** Set when the source is an ESP32 camera of ours (esphome/): only then its set-up can be chosen. */
  camera: SensorCamera | null;
  review: ReviewOverrides;
  review_effective: ReviewRules;
  /** The sensor's main entity in Home Assistant; null when it sends none (not in Home Assistant). */
  entity_id: string | null;
  entity_ids: string[];
  states: StateDef[];
  objects: SensorObjects | null;
  reading: SensorReading | null;
  sound: SensorSound | null;
  status: SensorStatus;
  trained: boolean;
  training: boolean;
  live: Live;
  model: ModelSummary | null;
  counts: Counts;
}

/** One of a sensor's entities on its Home Assistant tab: whether it is sent, and what it is. */
export interface HaEntityOption {
  id: string;
  name: string;
  on: boolean;
  /** An object sensor's: the class or own label it belongs to, and what it is of that object. */
  object?: string;
  column?: 'detected' | 'count' | 'snapshot' | 'identified' | 'value' | 'raw' | 'problem' | 'accepted' | 'reader_image';
}

export interface SensorInput {
  name: string;
  kind?: SensorKind;
  source_type: string;
  source: string;
  roi: Roi | null;
  states: { key?: string; name: string; color?: string }[];
  objects?: ObjectSettings;
  reading?: ReadingSettings;
  sound?: SoundSettings;
  interval_s?: number;
  threshold?: number;
  debounce?: number;
  enabled?: boolean;
  publish?: boolean;
  in_ha?: boolean;
  ha_entities?: Record<string, boolean>;
  triggers?: Triggers;
  review?: Partial<ReviewOverrides>;
}

export interface AppConfig {
  version: string;
  sensor_defaults: { interval_s: number; threshold: number; debounce: number };
  sensor_limits: Record<'interval_s' | 'threshold' | 'debounce', [number, number]>;
  state_palette: string[];
  max_states: number;
  unknown_state: string;
  source_types: Record<string, string>;
  video: { frame_interval_s: number; dedupe_distance: number; max_frames: number };
  quality: { min_samples_per_state: number; min_night_samples: number; cv_folds: number };
  trigger_defaults: Triggers;
  trigger_limits: Record<
    'burst_interval_s' | 'burst_duration_s' | 'change_interval_s' | 'change_share' | 'light_delay_s' | 'flash_level',
    [number, number]
  >;
  light_domains: string[];
  /** A view with live frames renews its hold on a sensor's light this often; a lease runs out after lease_s. */
  light_view: { renew_s: number; lease_s: number };
  trigger_max_entities: number;
  review_defaults: ReviewRules;
  roi_max_points: number;
  review_limits: Record<Exclude<keyof ReviewRules, 'enabled'>, [number, number]>;
  reminder_defaults: ReminderRules;
  reminder_limits: Record<'after_days' | 'min_items' | 'repeat_days', [number, number]>;
  sensor_kinds: SensorKind[];
  /** Settings → Backup: the parts (the ones not optional are always in it), camera passwords ticked by default or not. */
  backup: { parts: { key: BackupPart; optional: boolean }[]; credentials: boolean; max_restore_gb: number };
  object_sensor_defaults: { interval_s: number; threshold: number; debounce: number };
  object_defaults: ObjectSettings;
  object_limits: Record<'min_size' | 'clear_after_s' | 'snapshot_move', [number, number]>;
  object_max_classes: number;
  object_labels: ObjectLabel[];
  object_popular: string[];
  /** Teaching object sensors: the label of a box that is not what the detector said. */
  teach: { none_label: string; max_labels: number; tunable: TeachKey[]; limits: Record<TeachKey, [number, number]> };
  face_defaults: FaceSettings;
  face_limits: Record<FaceKey, [number, number]>;
  /** The key (and entity) of a face nobody was taught for. */
  face_unknown_key: string;
  /** burst_interval_s: seconds between checks while waiting for a face (FaceSettings.burst). */
  faces: {
    max_people: number;
    max_faces_per_person: number;
    suggest_faces: number;
    stats_window: number;
    burst_interval_s: number;
  };
  plate_defaults: PlateSettings;
  /** The classes a plate is looked for in, how many cars there can be, the plate entity's events. */
  plates: {
    vehicles: string[];
    max_cars: number;
    /** A sensor reading plates on a smaller picture (longest side) is warned about. */
    small_frame_px: number;
    events: string[];
    limits: { look_distance: [number, number] };
    /** Seconds between checks while a car comes (PlateSettings.burst). */
    burst_interval_s: number;
  };
  reading_sensor_defaults: { interval_s: number; threshold: number; debounce: number };
  reading_defaults: ReadingSettings;
  reading_limits: Record<
    'decimals' | 'digits' | 'max_step' | 'max_rate' | 'spot_rate' | 'rate_window_min' | 'per_turn' | 'flow_window_s',
    [number, number]
  >;
  /** Unit of a counter → [unit of its rate (a turning dial's flow), device class, factor from per hour]. */
  reading_rate_units: Record<string, [string, string | null, number]>;
  /** A counter's standard limit: this many steps of its last digit a minute. */
  counter_standard_steps_per_min: number;
  /** The same for a counter with pointer dials. */
  counter_standard_steps_per_min_dials: number;
  reading_modes: ReadingMode[];
  reading_displays: ReadingDisplay[];
  counter_readers: CounterReader[];
  /** The wheel readers a counter can read with (the default is in reading_defaults). */
  wheel_readers: { id: string; name: string; description: string }[];
  reading_device_classes: string[];
  /** Mechanical counters: the share of each digit field's width that is read. */
  reading_counter_cell_share: number;
  /** Pointer dials: at most max_dials, radius within dial_radius, centre at most dial_reach outside the
   * region (both in units of the region's height). */
  reading_dials: { max_dials: number; dial_radius: [number, number]; dial_reach: number };
  /** Items of a reading sensor besides its own reading (settings.READING["max_items"]). */
  reading_max_items: number;
  /** The threshold of a gauge item without its own (settings.GAUGE["threshold"]). */
  gauge_threshold: number;
  /** Longest "What meter is this?" text of a readings export. */
  reading_export_meter_max_chars: number;
  storage_defaults: { history_max_gb: number };
  storage_limits: Record<'history_days' | 'history_max_gb', [number, number]>;
  /** Browsing the history: page sizes, time windows offered (hours) and how often it looks for new rows. */
  history: { page_size: number; max_page_size: number; max_filter_values: number; window_presets_h: number[]; poll_s: number };
  /** What a history row can be, per sensor kind (names are unique across kinds). */
  history_events: Record<SensorKind, string[]>;
  sound_sensor_defaults: { interval_s: number; threshold: number; debounce: number };
  sound_defaults: SoundSettings;
  sound_limits: Record<'above_db' | 'fixed_db' | 'clear_after_s' | 'threshold', [number, number]>;
  sound_levels: SoundLevel[];
  /** Thresholds suggested from review answers: from at least `min_answers` answers. */
  advice: { min_answers: number };
  /** An ESP32 camera of ours: a sensor's settings, their choices and the presets that fill them in. */
  camera: {
    presets: Record<string, CameraPreset>;
    preset_by_kind: Record<string, string>;
    sizes: string[];
    clocks_mhz: number[];
    /** The exposure a sensor gets when it is switched to fixed (settings.CAMERA_FIXED_EXPOSURE_MS). */
    fixed_exposure_ms: number;
    gains: number[];
    limits: Record<'quality' | 'exposure_ms' | 'ae_level', [number, number]>;
  };
  /** When a sensor's light is switched on: key → name. */
  light_when: Record<string, string>;
  /** The ESP32 guide (settings.ESPHOME). */
  esphome: {
    port: number;
    username: string;
    password_chars: number;
    kinds: Record<string, string>;
    boards: Record<string, EsphomeBoard>;
    /** The first firmware that takes a picture with its own flash, and the longest it keeps it on before it. */
    flash_firmware: string;
    flash_max_s: number;
  };
  sound: {
    hop_s: number;
    window_s: number;
    live_levels: number;
    max_sounds: number;
    max_custom: number;
    max_taught: number;
    own_threshold: number;
    floor_db: number;
    record_max_s: number;
    record_after_s: number;
    record_min_s: number;
  };
  /** The model's sounds a sensor can listen for. */
  sounds: { key: string; name: string; group: string; threshold: number; device_class: string; icon: string }[];
  /** The sounds LabelPicker shows first. */
  sound_popular: string[];
}

export interface Status {
  version: string;
  benchmark_running: boolean;
  sensors: number;
  review_count: number;
  backbone: string | null;
  backbone_name: string | null;
  backbone_error: string;
  detector: string | null;
  detector_name: string | null;
  detector_error: string;
  reader: string | null;
  reader_name: string | null;
  reader_error: string;
  /** Mechanical counters read wheel by wheel: the wheel readers loaded (each on first use). */
  wheel_readers: string[];
  wheel_reader_name: string | null;
  wheel_reader_error: string;
  /** The sound model (loaded on first use by a sound sensor). */
  sound_model: string | null;
  sound_model_name: string | null;
  sound_model_error: string;
  /** The face model, and how many people and sensors that recognise faces there are. */
  faces: FaceStatus & { people: number; sensors: number };
  /** The plate model, and how many cars and sensors that read plates there are. */
  plates: PlateStatus & { cars: number; sensors: number };
  mqtt: { connected: boolean; host: string | null; error: string };
  home_assistant: boolean;
  ha_events: { enabled: boolean; connected: boolean; entities: number; error: string };
  supervised: boolean;
}

/** GET /entities: an entity of Home Assistant, to pick one from. */
export interface HaEntity {
  entity_id: string;
  name: string;
  domain: string;
  state: string;
}

export interface Camera {
  entity_id: string;
  name: string;
  state: string;
  /** It has a stream in Home Assistant: a sound sensor can listen to it. */
  stream: boolean;
}

export interface SampleItem {
  id: number;
  labels: string[];
  origin: string;
  is_night: boolean;
  use_roi: boolean;
  created_at: string;
  suggestion: { key: string; confidence: number } | null;
}

export interface Prediction {
  id: number;
  sensor_id: number;
  created_at: string;
  state_key: string;
  published_key: string | null;
  confidence: number;
  probs: Record<string, number>;
  is_change: boolean;
  review_reason: 'low_confidence' | 'flip' | 'spot_check' | 'rejected' | 'ask' | 'unsure' | 'near' | null;
  reviewed: boolean;
  has_frame: boolean;
  /** Sound sensors: the seconds around a sound (with the camera's video when `clip_video`). */
  has_clip?: boolean;
  clip_video?: boolean;
  /** Object sensors: state_key = the class or own label, published_key = 'on' | 'off' | 'filtered' | 'ask' |
   * 'face' (a face nobody is named for, or a visit's best look when no face could be used). */
  detections: Detection[] | null;
  /** Reading sensors: did the reader read the right number (null = not verified)? */
  read_ok: boolean | null;
  /** Reading sensors: the right value, when the user gave it for a misread. */
  correct_value: string | null;
}

/** Which history rows (api/history.py HistoryFilter); several values of one filter match any of them. */
export interface HistoryFilter {
  sensor?: number[];
  key?: string[];
  event?: string[];
  waiting?: boolean;
  since?: string;
  until?: string;
}

export interface HistoryPage {
  items: Prediction[];
  total: number;
  /** Cursor of the next page, null on the last. */
  next: string | null;
  /** Cursor of the newest row the filter matches (to ask what arrived since). */
  newest: string | null;
}

/** What each filter could still find: rows matching the rest of the filter. */
export interface HistoryFacets {
  sensors: { id: number; count: number }[];
  keys: { sensor_id: number; key: string; count: number }[];
  events: { event: string; count: number }[];
}

export interface ReviewItem extends Prediction {
  sensor: {
    id: number;
    name: string;
    kind: SensorKind;
    roi: Roi | null;
    states: StateDef[];
    reading: ReadingSettings | null;
    /** Object sensors: the own labels a question can be about. */
    labels: OwnLabel[];
    /** Sound sensors: the sounds it listens for and its own sounds an answer can name. */
    sounds: { key: string; name: string; own: boolean }[];
  };
}

export interface Tip {
  level: 'ok' | 'warn';
  title: string;
  text: string;
  action: 'label' | 'upload' | 'review' | 'suspects' | null;
}

export interface Suspect {
  sample_id: number;
  label: string;
  predicted: string;
  confidence: number;
  /** The user said the label is right: no longer "possibly mislabelled", still in its matrix cell. */
  verified: boolean;
}

export interface Quality {
  sensor: Sensor;
  counts: Counts;
  confusion: { keys: string[]; matrix: number[][] } | null;
  accuracy: number | null;
  suspects: Suspect[];
  tips: Tip[];
  targets: AppConfig['quality'];
}

export interface BackboneInfo {
  id: string;
  name: string;
  description: string;
  installed: boolean;
  /** Downloaded (not included in the app): it can be deleted while not in use. */
  downloaded: boolean;
  /** Why it cannot be deleted now ("" if it can). */
  in_use: string;
  size: number;
  license: string;
  source: string;
  /** Rough extra memory once loaded, and the time of one check (4 threads of a desktop CPU). */
  ram_mb: number;
  time_ms: number;
  /** Rank within its kind, 1-5. */
  accuracy: number;
}

/** The AI models a user chooses, by their list in GET /settings. */
export type ModelKind = 'backbones' | 'detectors' | 'face_models' | 'plate_models' | 'readers';

/** A part of a full backup (settings.BACKUP_PARTS). */
export type BackupPart = 'sensors' | 'samples' | 'faces' | 'history' | 'models';

/** GET /backup: bytes on disk per part, and the free space. */
export interface BackupInfo {
  parts: Record<BackupPart, number>;
  free: number;
}

/** POST /backup/restore: what came back; `masked`: sensors whose camera password must be entered again. */
export interface RestoreResult {
  sensors: number;
  people: number;
  parts: BackupPart[];
  app_version: string | null;
  exported_at: string | null;
  masked: { id: number; name: string }[];
}

/** GET /storage: disk use and the history limits (whichever is reached first applies). */
export interface StorageInfo {
  history_bytes: number;
  history_frames: number;
  oldest_history: string | null;
  training_bytes: number;
  training_images: number;
  free_bytes: number;
  limited_by_size: boolean;
  history_days: number;
  history_max_gb: number;
}

export type DetectorInfo = BackboneInfo;

export interface SettingsInfo {
  backbone: string;
  backbones: BackboneInfo[];
  detector: string;
  detectors: DetectorInfo[];
  reader: string;
  readers: DetectorInfo[];
  /** The wheel reader new counters get; each counter names its own. */
  wheel_reader: string;
  wheel_readers: DetectorInfo[];
  /** The wheel readers counters read with. */
  wheel_readers_in_use: string[];
  /** Recognising faces on object sensors: the recogniser chosen; downloaded when a sensor turns faces on. */
  face_model: string;
  face_models: FaceModelInfo[];
  /** Licence plates on object sensors: the plate model chosen; downloaded when a sensor turns plates on. */
  plate_model: string;
  plate_models: PlateModelInfo[];
  /** Threads per model run: the user's choice, 0 = automatic (one per core, `threads_auto`); at most `threads_max`. */
  inference_threads: number;
  /** Null where the app cannot count the cores (a PC running it for development): ONNX Runtime does. */
  threads_auto: number | null;
  threads_max: number;
  options: Record<string, string | number>;
}

/** POST /lights/hold: is the light on, and how long until frames are taken in it (null: not on). */
export interface LightHold {
  on: boolean;
  wait_s: number | null;
  error: string;
}

/** The speed test (GET /benchmark). */
export interface SpeedTestModel {
  role: string;
  id: string;
  name: string;
  description: string;
  installed: boolean;
  download_size: number;
  available: boolean;
  current: boolean;
  ram_mb: number;
  time_ms: number;
  accuracy: number;
}

export interface SpeedTestInfo {
  sensors: {
    id: number;
    name: string;
    kind: SensorKind;
    source_type: string;
    interval_s: number;
    models: SpeedTestModel[];
  }[];
  rounds: number;
  run: SpeedTestRun | null;
}

export interface SpeedTestTiming {
  median: number;
  p95: number;
}

export interface SpeedTestResult {
  role: string;
  id: string;
  name: string;
  status: 'done' | 'skipped' | 'failed' | 'cancelled';
  error: string;
  current: boolean;
  download_s?: number | null;
  load_ms?: number;
  rounds?: number;
  camera?: SpeedTestTiming | null;
  decode?: SpeedTestTiming | null;
  ai?: SpeedTestTiming | null;
  total?: SpeedTestTiming | null;
  picture?: string | null;
  picture_kb?: number;
  memory_loaded_mb?: number;
  memory_peak_mb?: number;
  window_s?: number;
  hop_s?: number;
  sound_ready_ms?: number;
}

export interface SpeedTestRun {
  state: 'running' | 'finished' | 'cancelled' | 'failed';
  step: string;
  index: number;
  total: number;
  round: number;
  rounds: number;
  downloaded_mb: number;
  error: string;
  sensor: { id: number; name: string; kind: SensorKind; source_type: string; interval_s: number };
  results: SpeedTestResult[];
  started_at: number;
  finished_at: number | null;
  deleted: string[];
  kept: boolean;
  machine: {
    version: string;
    cpus: number | null;
    memory_mb: number | null;
    arch: string | null;
    /** 0: counted by ONNX Runtime (off Linux). */
    threads: number;
    threads_auto: boolean;
    cpu_flags: string[];
  };
}

/** An own sound recorded from a sound sensor's stream, stopped: what the trimmer shows. */
export interface SoundRecording {
  id: string;
  seconds: number;
  /** Where Stop was pressed (seconds from Start); the rest came after, for the stream's delay. */
  stop_s: number;
  muted_s: number;
  /** The loudest sample of each 1/peaks_per_s second, 0…1. */
  peaks: number[];
  peaks_per_s: number;
}

/** A board the ESP32 guide writes a configuration for, with its default pins. */
export interface EsphomeBoard {
  name: string;
  description: string;
  kinds: string[];
  /** What lights while VisionState listens or looks; null on a board without an LED. */
  light: string | null;
  /** The firmware has run on one; otherwise only built, not tried on a board yet. */
  tried: boolean;
  /** The board's pins; a board without mute_pin takes no mute switch. */
  pins: Record<string, string>;
  /** About the wiring, below its table. */
  wiring_note?: string;
  /** Its camera takes the first I2S port (an ESP32-CAM). */
  camera_i2s?: boolean;
  /** 'built_in': a microphone on the board (nothing to wire); otherwise an INMP441 is wired to it. */
  microphone?: string;
  /** The Wi-Fi bands it joins (its radio), as the guide says them. */
  wifi: string;
}

export interface EsphomeConfiguration {
  name: string;
  friendly_name: string;
  /** The whole file, with {{field}} where the page puts the user's values (never sent to VisionState). */
  yaml: string;
  fields: string[];
  port: number;
  username: string;
  sound: boolean;
  picture: boolean;
  /** A voice assistant too (its answer on a media player in Home Assistant). */
  assistant: boolean;
}

export interface EsphomeCheckPart {
  ok: boolean;
  status: number | null;
  detail?: string;
  bytes?: number;
}

export interface EsphomeCheck {
  addresses: { sound?: string; picture?: string };
  sound?: EsphomeCheckPart;
  picture?: EsphomeCheckPart;
}

/** What a sensor's light is to its camera (POST camera-light). */
export interface CameraLight {
  /** The flash of the ESP32 of ours the sensor takes its pictures from, offered as its light; `device` its name. */
  flash: string | null;
  device: string | null;
  /** The light chosen is a device's flash: 'own' the camera takes the picture with it itself; switched through Home
   * Assistant: 'firmware' (older than settings.ESPHOME flash_firmware), 'camera_entity' (looked at through the
   * device's camera entity), 'other_source' (the pictures come from another address). Null: a light like any other. */
  light: 'own' | 'firmware' | 'camera_entity' | 'other_source' | null;
  light_device?: string | null;
  firmware?: string | null;
  error: string | null;
}

/** A sound sensor's ESPHome device (GET sensors/{id}/device): its microphone's controls. */
export interface SensorDevice {
  name: string;
  address: string;
  /** Our firmware (settings.ESPHOME["model"]): it has a version to compare. */
  ours: boolean;
  firmware: string | null;
  latest: string | null;
  outdated: boolean;
  controls: {
    entity_id: string;
    /** switch, number, text (a media player): the microphone's and assistant's (Live tab); select: the camera's (its settings). */
    kind: 'switch' | 'number' | 'select' | 'text';
    name: string;
    state: string | null;
    min?: number | null;
    max?: number | null;
    step?: number | null;
    options?: string[];
  }[];
}

/** A media player in Home Assistant (GET esphome/media-players), for a voice assistant's Answer on. */
export interface MediaPlayer {
  entity_id: string;
  name: string;
  /** The integration it comes through (one speaker is often there several times). */
  integration: string;
  state: string | null;
}

export interface EsphomeDevice {
  entity_id: string;
  name: string;
  address: string;
  /** Its flash (an ESP32-CAM), offered as the light for checks in the dark. */
  light: string | null;
  /** Our firmware (settings.ESPHOME["model"]), with a camera or a microphone: offered as a sensor's source. */
  ours: boolean;
  camera: boolean;
  microphone: boolean;
}
