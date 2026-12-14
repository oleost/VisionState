// UI constants: polling intervals, labels and tones. Change behaviour of the UI here.
import type { BackupPart, CounterReader, ReadingDisplay, ReadingMode, ReadingType, SensorKind, SensorStatus } from './types';

/** Refresh intervals in milliseconds. */
export const POLL = {
  status: 10_000,
  dashboard: 5_000,
  sensor: 2_000,
  liveFrame: 2_000,
  thumbnail: 15_000,
  /** The ESP32 guide looks for the new device in Home Assistant. */
  esp32Devices: 5_000,
  /** A sound sensor's ESP32: its microphone's controls on the Live tab. */
  device: 10_000,
};

export const TOAST_MS = 5_000;

/** Settings → Support VisionState: the ways to support it (as in .github/FUNDING.yml). */
export const SUPPORT_LINKS = [
  { label: 'GitHub Sponsors', href: 'https://github.com/sponsors/oleost' },
  { label: 'Buy me a coffee', href: 'https://buymeacoffee.com/o1ep' },
  { label: 'Patreon', href: 'https://www.patreon.com/AirBound' },
];

/** Shown on a sensor that is held back: readings, or what is sent to Home Assistant (its Settings → Home Assistant). */
export const CAMERA_CHANGED = { label: 'Camera changed', help: 'Readings are held: check the region' };
export const DEAD_SILENT = {
  label: 'Pure silence',
  help: 'The stream has been pure digital silence for a while, quieter than any room: is the microphone wired, or muted (on an ESP32, its Microphone switch or mute switch)?',
};
export const NOT_SENT = { label: 'Values not sent', help: 'Its entities in Home Assistant are unavailable until you choose “Send values” under its Settings → Home Assistant.' };
export const NOT_IN_HA = { label: 'Not in Home Assistant', help: 'It has no entities in Home Assistant. Choose “Send values” under its Settings → Home Assistant to create them.' };
/** A sensor's Settings → Home Assistant: what it has there. */
export type HaMode = 'send' | 'hold' | 'none';
export const HA_MODES: Record<HaMode, { label: string; help: string }> = {
  send: { label: 'Send values', help: 'Its entities exist and follow what the sensor finds.' },
  hold: { label: 'Don’t send values', help: 'Its entities stay, but are unavailable: no values, no statistics. For tuning a sensor before it is used.' },
  none: { label: 'Not in Home Assistant', help: 'No entities at all: the sensor is used here in VisionState only.' },
};

/** Browser storage key of the light switch in views with live frames (a per-viewer convenience). */
export const LIGHT_HOLD_STORAGE_KEY = 'visionstate.lightWhileViewing';
/** At most this many toasts on screen; older ones make room (labelling fast stacked them over the page). */
export const TOAST_MAX = 2;

/** Settings → Backup: what each part of a backup holds. */
export const BACKUP_PARTS: Record<BackupPart, { label: string; help: string }> = {
  sensors: { label: 'Sensors and settings', help: 'Every sensor, its trained model and the app’s settings (always included)' },
  samples: { label: 'Training images', help: 'Labelled images and taught boxes' },
  faces: { label: 'People and their faces', help: 'Everyone taught by face, with their face images' },
  history: { label: 'History', help: 'Stored frames, sound clips, readings and the review queue' },
  models: { label: 'Downloaded AI models', help: 'Downloaded again when needed if left out' },
};

export type Tone = 'ok' | 'warn' | 'danger' | 'muted' | 'info';

/** CSS colour for each tone (see tokens.css). */
export const TONE_COLOR: Record<Tone, string> = {
  ok: 'var(--c-accent)',
  warn: 'var(--c-warn)',
  danger: 'var(--c-danger)',
  muted: 'var(--c-muted)',
  info: 'var(--c-info)',
};

export const SENSOR_STATUS: Record<SensorStatus, { label: string; tone: Tone }> = {
  ok: { label: 'Good', tone: 'ok' },
  untrained: { label: 'Needs training', tone: 'warn' },
  speed_test: { label: 'Paused: speed test', tone: 'warn' },
  unavailable: { label: 'Camera unavailable', tone: 'danger' },
  disabled: { label: 'Paused', tone: 'muted' },
};

export const REVIEW_REASONS: Record<string, { label: string; tone: Tone; help: string }> = {
  low_confidence: { label: 'Low confidence', tone: 'warn', help: 'The AI was unsure about this frame.' },
  flip: { label: 'Flip-flopping', tone: 'info', help: 'The state changed several times in a short period.' },
  spot_check: { label: 'Spot check', tone: 'muted', help: 'A random confident frame, to catch silent mistakes.' },
  rejected: { label: 'Rejected reading', tone: 'warn', help: 'The reading did not pass the checks; the last value was kept.' },
  ask: { label: 'Is it yours?', tone: 'info', help: 'This may be one of your own labels, but the AI is not sure. Your answer is taught.' },
  unsure: { label: 'Was it this sound?', tone: 'info', help: 'The sound was heard, but only just. Listen to the clip; your answer is kept and can teach the sensor.' },
  near: { label: 'Almost heard', tone: 'info', help: 'The sound was almost heard, not quite. Listen to the clip; a “yes” can suggest a lower threshold.' },
};

/**
 * Review rule fields as shown in the UI. `scale` converts the stored value to the displayed one
 * (fractions → %, seconds → minutes). Limits come from the backend config.
 */
export const REVIEW_FIELDS = [
  { key: 'below', label: 'Send to review when the AI is less sure than', unit: '%', scale: 100, step: 1 },
  { key: 'cooldown_s', label: 'At most one review per sensor every', unit: 'min', scale: 1 / 60, step: 1 },
  { key: 'flip_limit', label: 'Flip-flopping: the state changes', unit: 'times', scale: 1, step: 1 },
  { key: 'flip_window_s', label: '… within', unit: 'min', scale: 1 / 60, step: 1 },
  { key: 'spot_rate', label: 'Random spot checks of confident frames', unit: '%', scale: 100, step: 0.5 },
] as const;

/** The teaching limits a user can change (settings.TEACH_TUNABLE), in the order shown. */
export const TEACH_FIELDS = [
  {
    key: 'match_similarity',
    label: 'Recognised as a box you taught from',
    help: 'How close a box must be to one you taught to take its answer.',
  },
  {
    key: 'keep_similarity',
    label: 'Keeps that answer, while it stays in place, down to',
    help: 'A parked car stays "Our car" when the light changes a little.',
  },
  {
    key: 'ask_similarity',
    label: 'Asks you in the review queue from',
    help: 'Between this and the first value, a box that may be one of your own labels is asked about.',
  },
  {
    key: 'rescue_similarity',
    label: 'Finds a missed object again from',
    help: 'Once you drew a box the AI missed, unsure boxes this close to it count.',
  },
  {
    key: 'rescue_floor',
    label: 'Looks again at AI boxes down to',
    help: 'The weakest AI confidence looked at for missed objects.',
  },
] as const;

/** The wizard warns of a low-resolution stream: a picture whose longest side is below this, or a
 * camera entity or URL whose name says so (Reolink "fluent", "sub" streams, "low"). */
export const SMALL_FRAME_PX = 1280;
export const LOW_STREAM_NAME = /(^|[^a-z])(fluent|sub|low|lowres)([^a-z]|$)/i;

/** Files a phone offers for faces: photos (its camera or gallery), short videos, ZIP archives. */
export const PHOTO_ACCEPT = 'image/*,video/*,.zip';

/** The faces' limits, on the Settings page and an object sensor's Faces card (in this order). */
export const FACE_FIELDS = [
  {
    key: 'min_face_px',
    label: 'Smallest face',
    help: 'Its width in the picture. Smaller faces are not used: they are easily mistaken.',
    unit: 'px',
  },
  {
    key: 'match_similarity',
    label: 'Recognised as a person from',
    help: 'How close a face must be to the faces you taught; a second check must agree.',
  },
  {
    key: 'sure_similarity',
    label: 'Sure at once from',
    help: 'Named in the first check, without waiting for a second one.',
  },
  {
    key: 'ask_similarity',
    label: 'Asks you in the review queue from',
    help: 'Between this and the first similarity: "Is this Kari?"',
  },
  {
    key: 'keep_similarity',
    label: 'Keeps the name, while they stay, down to',
    help: 'Someone who stays where they were keeps their name as their face turns.',
  },
] as const;

/** The model comparison under Settings → AI model: one row per kind, in the order shown. */
export const MODEL_KINDS = [
  {
    key: 'backbones',
    title: 'State sensors',
    text: 'Turns the region into numbers that a small model per sensor learns your states from. A larger model tells similar states (and taught objects) apart better.',
    per: 'check',
  },
  {
    key: 'detectors',
    title: 'Object sensors',
    text: 'Finds people, vehicles and animals. Larger models find more small, far-off and partly hidden objects.',
    per: 'check',
  },
  {
    key: 'face_models',
    title: 'Faces (object sensors)',
    text: 'Tells who a person is from their face; downloaded when a sensor recognises faces. Its size includes the face finder.',
    per: 'face',
  },
  {
    key: 'plate_models',
    title: 'Licence plates (object sensors)',
    text: 'Finds and reads the plate of a vehicle; downloaded when a sensor reads plates. Its size includes the plate finder.',
    per: 'check',
  },
  { key: 'readers', title: 'Displays', text: 'Reads the digits of a display; small helps on unusual fonts.', per: 'check' },
  { key: 'wheel_readers', title: 'Mechanical counters', text: 'Reads each wheel of a counter.', per: 'check' },
] as const;
export const MODEL_COMPARE_NOTE =
  'Rough numbers: extra memory once loaded, and time on 4 cores of a desktop PC. A Raspberry Pi 4 takes about 20–40 times as long; a check only runs when it is due or something changed.';

export const SAMPLE_ORIGINS: Record<string, string> = {
  snapshot: 'Snapshot',
  upload: 'Upload',
  video: 'Video frame',
  review: 'Review',
  import: 'Import',
  history: 'History',
  recording: 'Recorded from the stream',
  plate: 'Learned from its plate',
};

/** How a car of the household that is here was known (ObjectLive.identified_by). */
export const IDENTIFIED_BY: Record<string, string> = {
  plate_and_look: 'by its plate and look',
  plate: 'by its plate',
  look: 'by its look',
};

export const SENSOR_TABS = [
  { id: 'live', label: 'Live' },
  { id: 'label', label: 'Label' },
  { id: 'dataset', label: 'Dataset' },
  { id: 'quality', label: 'Quality' },
  { id: 'history', label: 'History' },
  { id: 'settings', label: 'Settings' },
] as const;
export type SensorTab = (typeof SENSOR_TABS)[number]['id'];

/**
 * The tabs of a sensor per kind, in order (most used first: now, what happened, what it learned, how
 * well it does); the first one is where the sensor opens. Settings is
 * not among them: it is the button beside Pause (SensorPage). Dataset is what the sensor was taught
 * (a state sensor's images and its upload, an object sensor's boxes, a sound sensor's own sounds);
 * Quality how well it does.
 */
export const TABS_BY_KIND: Record<SensorKind, SensorTab[]> = {
  single_state: ['label', 'history', 'dataset', 'quality'],
  objects: ['live', 'history', 'dataset'],
  reading: ['live', 'history', 'quality'],
  sound: ['live', 'history', 'dataset'],
};

/** Tabs of earlier versions, so a kept link still opens the right place. */
export const OLD_TABS: Record<string, { tab: SensorTab; section?: SettingsSection }> = {
  upload: { tab: 'dataset' },
  'home-assistant': { tab: 'settings', section: 'home-assistant' },
};

/**
 * The sections of a sensor's Settings, in order, per kind, with what they are called there. On a
 * phone they are a list to pick from; on a wider screen a menu beside the open one.
 */
export const SETTINGS_SECTIONS = ['general', 'region', 'detect', 'checks', 'home-assistant', 'export'] as const;
export type SettingsSection = (typeof SETTINGS_SECTIONS)[number];
export const SETTINGS_SECTION_LABELS: Record<SensorKind, Partial<Record<SettingsSection, string>>> = {
  single_state: { general: 'General', region: 'Region', detect: 'States', checks: 'Checks and output', 'home-assistant': 'Home Assistant', export: 'Export or delete' },
  objects: { general: 'General', region: 'Region', detect: 'Objects', checks: 'Checks and output', 'home-assistant': 'Home Assistant', export: 'Export or delete' },
  // A reading's region and how it is read go together: the digits are drawn over the region (as in the wizard).
  reading: { general: 'General', detect: 'Region and reading', checks: 'Checks and output', 'home-assistant': 'Home Assistant', export: 'Export or delete' },
  sound: { general: 'General', detect: 'Listening', checks: 'Review', 'home-assistant': 'Home Assistant', export: 'Export or delete' },
};

/** What a new sensor does, as asked first in the wizard: look at the picture, or listen. */
export const SENSOR_MODE_INFO = {
  picture: { title: 'Watch the picture', text: 'States, objects or a number in a camera image.', icon: 'camera' },
  sound: {
    title: 'Listen',
    text: 'Sounds in a camera’s audio or a microphone stream: sirens, alarms, a dog, your own doorbell.',
    icon: 'sound',
  },
} as const;

/** The picture kinds as offered in the new sensor wizard. */
export const SENSOR_KIND_INFO: Record<Exclude<SensorKind, 'sound'>, { title: string; text: string; example: string }> = {
  single_state: {
    title: 'States',
    text: 'Your own states, learned from a few labelled examples.',
    example: 'e.g. garage door open / closed / partial',
  },
  objects: {
    title: 'Objects',
    text: 'People, cars, animals and more. Works right away, no training.',
    example: 'e.g. a person or a car in the driveway',
  },
  reading: {
    title: 'Reading',
    text: 'A number from a display or counter. Works right away, no training.',
    example: 'e.g. kWh on the power meter, minutes left on the washer',
  },
};

/** Reading modes as offered in the UI; `units` are suggestions for the unit field. */
export const READING_MODE_INFO: Record<ReadingMode, { title: string; text: string; units: string[] }> = {
  counter: {
    title: 'Counter',
    text: 'Only goes up — power, water or gas meters. Works in the Energy dashboard.',
    units: ['kWh', 'm³', 'L', 'Wh', 'gal', 'ft³', 'CCF', 'MCF'],
  },
  value: { title: 'Value', text: 'Any number that can go up and down — prices, readouts.', units: ['kr', 'NOK', 'kr/L', '€', '°C'] },
  time_left: { title: 'Time left', text: 'A countdown like 1:25 on an appliance. Reported in minutes.', units: [] },
  flow: { title: 'Flow', text: 'How fast the dial goes round, as a flow.', units: ['ft³', 'gal', 'm³', 'L', 'kWh'] },
};

export const READING_DISPLAY_INFO: Record<ReadingDisplay, string> = {
  auto: 'Auto (recommended)',
  led: 'Light digits on dark (LED)',
  lcd: 'Dark digits on light (LCD)',
  counter: 'Mechanical counter',
  dial: 'Turning dial',
  gauge: 'Gauge',
};

/** What reads a mechanical counter (reading editor). */
export const COUNTER_READER_INFO: Record<CounterReader, string> = {
  wheels: 'Wheel reader (recommended)',
  ocr: 'Text reader',
};

/** What is being read, as offered first in the reading editor. */
export const READING_TYPE_INFO: Record<ReadingType, { title: string; text: string; example: string }> = {
  display: {
    title: 'Digital display',
    text: 'LCD or LED digits, or a printed number.',
    example: 'e.g. a power meter display, a washer, a price sign',
  },
  counter: {
    title: 'Mechanical counter',
    text: 'Digit wheels that roll behind a window.',
    example: 'e.g. a water or gas meter',
  },
  dial: {
    title: 'Turning dial',
    text: 'A needle that goes round while gas, water or power flows.',
    example: "e.g. a gas meter's 2 ft³ test dial, a water meter's sweep hand",
  },
  gauge: {
    title: 'Gauge',
    text: 'A needle on a scale: pressure, temperature, fuel, volts.',
    example: 'e.g. a manometer, a boiler thermometer, an engine panel',
  },
};
/** Modes that make sense per type (a mechanical counter shows no countdown; a turning dial gives a flow). */
export const READING_TYPE_MODES: Record<ReadingType, ReadingMode[]> = {
  display: ['counter', 'value', 'time_left'],
  counter: ['counter', 'value'],
  dial: ['flow'],
  gauge: ['value'],
};

/** The scale a new gauge starts with (ReadingEditor): a common 270° sweep from lower left, set to the gauge's own
 * marks by tapping them. */
export const GAUGE_NEW = {
  marks: [
    { angle: 225, value: 0 },
    { angle: 135, value: 100 },
  ],
};

/** Units offered for a gauge. */
export const GAUGE_UNITS = ['bar', 'kPa', 'psi', '°C', '°F', '%', 'V', 'rpm', 'mbar', 'hPa'];

/** A new pointer dial (DialsEditor): its radius in units of the counter region's height, and how far
 * beside the last dial it is put (in its radii). */
export const DIAL_NEW = { radius: 0.6, gap: 2.4 };

/** Default Home Assistant device class for a unit (the user can change it). ft³ and CCF have none: in the US they are
 * used for water and gas alike. */
export const UNIT_DEVICE_CLASS: Record<string, string> = {
  kWh: 'energy',
  Wh: 'energy',
  'm³': 'water',
  L: 'water',
  gal: 'water',
  MCF: 'gas',
  kr: 'monetary',
  NOK: 'monetary',
  '€': 'monetary',
  '°C': 'temperature',
  '°F': 'temperature',
  bar: 'pressure',
  mbar: 'pressure',
  hPa: 'pressure',
  kPa: 'pressure',
  psi: 'pressure',
  V: 'voltage',
};

/** Domains listed first when picking trigger entities (the most useful triggers). */
export const TRIGGER_DOMAINS_FIRST = ['binary_sensor', 'cover', 'switch', 'input_boolean', 'lock', 'light', 'button', 'sensor'];
export const ENTITY_SEARCH_LIMIT = 50;
/** Mirrors ENTITY_ID in the backend (api/common.py). */
export const ENTITY_ID_PATTERN = /^[a-z0-9_]+\.[a-z0-9_]+$/;

export const TRIGGER_SOURCES: Record<string, string> = {
  entity: 'Entity changed',
  change: 'Image changed',
  person: 'Person seen',
  vehicle: 'Vehicle seen',
};

/** Placeholder the backend puts where credentials were removed from an exported URL (redact.MASK). */
export const REDACTED_MARK = '***';

/** Beta versions look like 0.4.1b1 (mirrors scripts/channel.py). */
export const BETA_VERSION_PATTERN = /^\d+\.\d+\.\d+b\d+$/;

/** History events (backend settings.HISTORY_EVENTS) as offered in the filter. */
export const HISTORY_EVENTS: Record<string, string> = {
  change: 'State changed',
  flagged: 'Sent to review',
  appeared: 'Detected',
  cleared: 'Cleared',
  filtered: 'Filtered away',
  asked: 'Asked “is it yours?”',
  face_seen: 'Face seen, not named',
  plate_seen: 'Licence plate read',
  value: 'New value',
  rejected: 'Rejected reading',
  verified: 'Checked by hand',
  heard: 'Heard',
  quiet: 'No longer heard',
  near: 'Almost heard',
};

/** What a sensor's History tab lists, per kind (the History page lists all of it). */
export const HISTORY_INTRO: Record<SensorKind, string> = {
  single_state: 'State changes and frames flagged for review. Tap a frame to see it whole; use “Add as” to turn it into training data — especially when the AI got it wrong.',
  objects: 'When each object appeared and cleared. Tap a row to see the frame with what the AI found, and tap a box there to correct it.',
  reading: 'Every new value and every rejected reading (readings you verified are kept for good). Tap a row to see the frame; the Quality tab sums them up.',
  sound: 'When each sound was heard and when it stopped. With clips on, tap a row to listen (and watch, on a camera) — and teach the clip as one of your own sounds.',
};

export const TIMELINE_HOURS = 24;
export const DATASET_PAGE_SIZE = 120;

/** The speed test: how often the page asks how it goes, and the kinds of model it tests. */
export const SPEED_TEST_POLL_MS = 1_000;
export const SPEED_TEST_ROLES: Record<string, string> = {
  backbones: 'State models',
  detectors: 'Object detectors',
  face_models: 'Face recognition (for each person seen)',
  plate_models: 'Licence plates (for each vehicle seen)',
  readers: 'Text and number readers',
  wheel_readers: 'Wheel readers',
  sound_models: 'Sound models',
};

/** How an INMP441 is wired to an ESP32 (the ESP32 guide): the microphone's pin, and the board's —
 *  a power pin, or the key of a pin in the board's settings (settings.ESPHOME). */
export const INMP441_WIRING: { mic: string; board: string; pin?: string }[] = [
  { mic: 'VDD', board: '3V3' },
  { mic: 'GND', board: 'GND' },
  { mic: 'SCK', board: '', pin: 'mic_sck' },
  { mic: 'WS', board: '', pin: 'mic_ws' },
  { mic: 'SD', board: '', pin: 'mic_sd' },
  { mic: 'L/R', board: 'GND' },
];
