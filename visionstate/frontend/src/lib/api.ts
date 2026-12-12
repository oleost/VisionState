// Typed client for the backend. Every URL the UI uses is built here.
import type {
  CameraLight,
  AppConfig,
  BackupInfo,
  BackupPart,
  Car,
  PlateStatus,
  RestoreResult,
  ObjectSettings,
  FaceLimitsInfo,
  FaceOverrides,
  FaceProblem,
  FaceStatus,
  ImportResult,
  ModelKind,
  SpeedTestInfo,
  SpeedTestRun,
  People,
  PhotoResult,
  Camera,
  Detection,
  EsphomeCheck,
  EsphomeConfiguration,
  EsphomeDevice,
  MediaPlayer,
  SensorDevice,
  HaEntity,
  HistoryFacets,
  HistoryFilter,
  HistoryPage,
  LightHold,
  Quality,
  ReadPreview,
  ReadingQuality,
  ReadingSettings,
  ReminderInfo,
  ReminderRules,
  ReviewRules,
  Roi,
  ReviewItem,
  SampleItem,
  Sensor,
  SensorInput,
  SettingsInfo,
  SoundPreview,
  SoundSettings,
  SoundRecording,
  AdviceItem,
  SoundTaught,
  Status,
  StorageInfo,
  Taught,
  TeachLimitsInfo,
  TeachOverrides,
  TeachInput,
} from './types';

// Relative on purpose: the app lives below a dynamic Home Assistant Ingress path.
const BASE = 'api/v1/';

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
  ) {
    super(message);
  }
}

/** The server's reason as a sentence: a validation error's detail is a list of fields and messages. */
function detailText(detail: unknown): string {
  if (typeof detail === 'string') return detail;
  if (!Array.isArray(detail)) return JSON.stringify(detail);
  return detail
    .map((d: { msg?: string; loc?: unknown[]; type?: string }) => {
      const msg = String(d.msg ?? '').replace(/^Value error, /, '');
      return d.type === 'value_error' ? msg : `${String(d.loc?.at(-1) ?? 'Value')}: ${msg}`;
    })
    .join('; ');
}

async function errorFrom(resp: Response): Promise<ApiError> {
  let message = resp.statusText;
  try {
    const body = await resp.json();
    message = detailText(body.detail);
  } catch {
    /* not JSON */
  }
  return new ApiError(resp.status, message);
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const resp = await fetch(BASE + path, init);
  if (!resp.ok) throw await errorFrom(resp);
  if (resp.status === 204) return undefined as T;
  return resp.json() as Promise<T>;
}

const send = (method: string, body?: unknown): RequestInit => ({
  method,
  headers: { 'Content-Type': 'application/json' },
  body: body === undefined ? undefined : JSON.stringify(body),
});

const qs = (params: Record<string, string | number | boolean | undefined | null>) =>
  new URLSearchParams(
    Object.entries(params)
      .filter(([, v]) => v !== undefined && v !== null && v !== '')
      .map(([k, v]) => [k, String(v)]),
  ).toString();

/** Like `qs`, with a list as one parameter per value (`sensor=1&sensor=2`). */
const listQs = (params: Record<string, string | number | boolean | (string | number)[] | undefined | null>) => {
  const search = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (Array.isArray(v)) v.forEach((x) => search.append(k, String(x)));
    else if (v !== undefined && v !== null && v !== '') search.append(k, String(v));
  }
  return search.toString();
};

export interface HistoryPageOptions {
  order?: 'newest' | 'oldest';
  /** 0: only the total. */
  limit?: number;
  cursor?: string | null;
  /** Only rows newer than this cursor (what arrived since). */
  newerThan?: string | null;
}

/** A person box on the frame a check analysed, or on a history frame. */
export interface FaceBoxInput {
  frame_id?: string;
  history_id?: number;
  box: [number, number, number, number];
}

export interface Frame {
  frameId: string | null;
  url: string; // object URL; caller revokes it
}

export interface UploadOptions {
  stateKey?: string | null;
  frameIntervalS?: number;
  useRoi?: boolean;
}

export interface UploadResult {
  created: number;
  sample_ids: number[];
  errors: string[];
}

export const api = {
  config: () => request<AppConfig>('config'),
  status: () => request<Status>('status'),
  settings: () => request<SettingsInfo>('settings'),
  speedTest: () => request<SpeedTestInfo>('benchmark'),
  speedTestRun: () => request<{ run: SpeedTestRun | null }>('benchmark/run'),
  startSpeedTest: (sensorId: number, models: { role: string; id: string }[], keep: boolean) =>
    request<{ run: SpeedTestRun }>('benchmark', send('POST', { sensor_id: sensorId, models, keep })),
  cancelSpeedTest: () => request<{ run: SpeedTestRun | null }>('benchmark/cancel', send('POST')),
  /** The last results as a text file (copying is not allowed everywhere). */
  speedTestReportUrl: `${BASE}benchmark/report`,
  saveSettings: (body: {
    backbone: string;
    detector?: string;
    reader?: string;
    face_model?: string;
    plate_model?: string;
    plate_model_accepted?: boolean;
    inference_threads?: number;
  }) =>
    request<SettingsInfo>('settings', send('PUT', body)),
  storage: () => request<StorageInfo>('storage'),
  saveStorage: (body: { history_days: number; history_max_gb: number }) =>
    request<StorageInfo>('storage', send('PUT', body)),
  cameras: () => request<Camera[]>('cameras'),
  entities: () => request<HaEntity[]>('entities'),
  /** Hold a sensor's light on while a view with live frames is open (renew it), or let go (`on: false`). */
  holdLight: (entityId: string, holder: string, delayS: number, on = true) =>
    request<LightHold>('lights/hold', send('POST', { entity_id: entityId, holder, delay_s: delayS, on })),
  previewUrl: (sourceType: string, source: string) =>
    `${BASE}preview?${qs({ source_type: sourceType, source, t: Date.now() })}`,
  /** A fresh frame (as a data URL) plus every object found in the region. */
  previewDetect: (sourceType: string, source: string, roi: Roi | null) =>
    request<{ image: string; width: number; height: number; detections: Detection[] }>(
      'preview/detect',
      send('POST', { source_type: sourceType, source, roi }),
    ),

  sensors: () => request<Sensor[]>('sensors'),
  sensor: (id: number) => request<Sensor>(`sensors/${id}`),
  createSensor: (body: SensorInput) => request<Sensor>('sensors', send('POST', body)),
  /** `objects` is merged into what the sensor has: only the fields sent change. */
  updateSensor: (
    id: number,
    body: Partial<Omit<SensorInput, 'objects' | 'sound'>> & {
      objects?: Partial<ObjectSettings>;
      sound?: Partial<Omit<SoundSettings, 'thresholds'>> & { thresholds?: Record<string, number | null> };
      clear_roi?: boolean;
    },
  ) =>
    request<Sensor>(`sensors/${id}`, send('PATCH', body)),
  deleteSensor: (id: number) => request<void>(`sensors/${id}`, send('DELETE')),
  classify: (id: number) => request(`sensors/${id}/classify`, send('POST')),
  /** A reading sensor's camera changed its picture size and the region is still right. */
  acceptPicture: (id: number) => request(`sensors/${id}/accept-picture`, send('POST')),
  retrain: (id: number) => request(`sensors/${id}/retrain`, send('POST')),

  async frame(id: number, cached = false): Promise<Frame> {
    const resp = await fetch(`${BASE}sensors/${id}/frame?${qs({ cached: cached || undefined, t: Date.now() })}`);
    if (!resp.ok) throw await errorFrom(resp);
    return { frameId: resp.headers.get('X-Frame-Id'), url: URL.createObjectURL(await resp.blob()) };
  },
  /** What the number reader makes of a fresh frame's region (new sensor wizard). */
  // sensorId: a sensor's own settings (a counter read as it reads, with the wheel lead it learned).
  previewRead: (sourceType: string, source: string, roi: Roi | null, reading: ReadingSettings, sensorId?: number) =>
    request<ReadPreview>(
      'preview/read',
      send('POST', { source_type: sourceType, source, roi, reading, sensor_id: sensorId ?? null }),
    ),
  /** The upright reading region before it is split into digit wheels. */
  previewReadingRegion: (sourceType: string, source: string, roi: Roi | null, straighten: boolean, signal: AbortSignal) =>
    request<{ image: string; width: number; height: number }>('preview/reading-region', {
      ...send('POST', { source_type: sourceType, source, roi, straighten }),
      signal,
    }),
  /** The image the reader saw in the last check; `at` busts the browser cache per check. */
  readingImageUrl: (id: number, at: number) => `${BASE}sensors/${id}/reading/image?${qs({ t: at })}`,
  itemImageUrl: (id: number, key: string, at: number) => `${BASE}sensors/${id}/reading/items/${encodeURIComponent(key)}/image?${qs({ t: at })}`,
  /** The exact frame a check analysed (while cached); stable URL, so the browser can cache it. */
  analysedFrameUrl: (id: number, frameId: string) => `${BASE}sensors/${id}/frame?${qs({ frame_id: frameId })}`,
  capture: (id: number, stateKey: string, frameId: string | null) =>
    request<{ id: number }>(`sensors/${id}/capture`, send('POST', { state_key: stateKey, frame_id: frameId })),

  upload(id: number, files: File[], opts: UploadOptions, onProgress?: (fraction: number) => void) {
    const form = new FormData();
    files.forEach((f) => form.append('files', f, f.name));
    if (opts.stateKey) form.append('state_key', opts.stateKey);
    if (opts.frameIntervalS) form.append('frame_interval_s', String(opts.frameIntervalS));
    if (opts.useRoi !== undefined) form.append('use_roi', String(opts.useRoi));
    return new Promise<UploadResult>((resolve, reject) => {
      const xhr = new XMLHttpRequest();
      xhr.open('POST', `${BASE}sensors/${id}/uploads`);
      xhr.upload.onprogress = (e) => e.lengthComputable && onProgress?.(e.loaded / e.total);
      xhr.onload = () => {
        if (xhr.status >= 200 && xhr.status < 300) resolve(JSON.parse(xhr.responseText));
        else {
          let msg = xhr.statusText;
          try {
            msg = JSON.parse(xhr.responseText).detail;
          } catch {
            /* ignore */
          }
          reject(new ApiError(xhr.status, msg));
        }
      };
      xhr.onerror = () => reject(new ApiError(0, 'Network error'));
      xhr.send(form);
    });
  },

  samples: (id: number, params: { filter?: string; state?: string; limit?: number; offset?: number }) =>
    request<{ total: number; items: SampleItem[] }>(`sensors/${id}/samples?${qs(params)}`),
  labelSamples: (id: number, sampleIds: number[], stateKey: string | null) =>
    request<{ updated: number }>(`sensors/${id}/samples/label`, send('POST', { sample_ids: sampleIds, state_key: stateKey })),
  acceptSuggestions: (id: number, sampleIds: number[]) =>
    request<{ updated: number }>(`sensors/${id}/samples/accept-suggestions`, send('POST', { sample_ids: sampleIds })),
  verifySamples: (id: number, sampleIds: number[]) =>
    request<{ verified: number }>(`sensors/${id}/samples/verify`, send('POST', { sample_ids: sampleIds })),
  deleteSamples: (id: number, sampleIds: number[]) =>
    request<{ deleted: number }>(`sensors/${id}/samples/delete`, send('POST', { sample_ids: sampleIds })),
  sampleImageUrl: (sampleId: number, size: 'thumb' | 'full' = 'thumb') => `${BASE}samples/${sampleId}/image?size=${size}`,

  quality: (id: number) => request<Quality>(`sensors/${id}/quality`),
  history: (filter: HistoryFilter, page: HistoryPageOptions = {}) =>
    request<HistoryPage>(
      `history?${listQs({ ...filter, order: page.order, limit: page.limit, cursor: page.cursor, newer_than: page.newerThan })}`,
    ),
  historyFacets: (filter: HistoryFilter) => request<HistoryFacets>(`history/facets?${listQs({ ...filter })}`),
  /** region: only what the sensor looked at (a reading: the region it was read in). */
  historyImageUrl: (predictionId: number, size: 'thumb' | 'full' | 'region' = 'full') =>
    `${BASE}history/${predictionId}/image?size=${size}`,
  /** A sound sensor's clip in the history (sound, or video with sound). */
  historyClipUrl: (predictionId: number) => `${BASE}history/${predictionId}/clip`,
  /** What the reader saw in a stored reading of a meter with pointer dials: wheels and needles. */
  historySeenUrl: (predictionId: number) => `${BASE}history/${predictionId}/seen`,
  exportUrl: (id: number, faces = false) => `${BASE}sensors/${id}/export${faces ? '?faces=true' : ''}`,

  teachLimits: () => request<TeachLimitsInfo>('teach-limits'),
  saveTeachLimits: (values: TeachOverrides) => request<TeachLimitsInfo>('teach-limits', send('PUT', values)),
  reviewRules: () => request<ReviewRules>('review-rules'),
  saveReviewRules: (rules: ReviewRules) => request<ReviewRules>('review-rules', send('PUT', rules)),
  reviewReminder: () => request<ReminderInfo>('review-reminder'),
  saveReviewReminder: (rules: ReminderRules) => request<ReminderInfo>('review-reminder', send('PUT', rules)),
  /** Sends a reminder now with these settings (saved or not); push_error: '' = pushed or no push chosen. */
  testReviewReminder: (rules: ReminderRules) => request<{ push_error: string }>('review-reminder/test', send('POST', rules)),
  notifyServices: () => request<string[]>('notify-services'),
  /** sensor: only that sensor's items (and total); `sensors` always counts the whole queue. */
  review: (sensor: number | null = null) =>
    request<{
      total: number;
      items: ReviewItem[];
      sensors: { id: number; name: string; count: number }[];
      sensor_name?: string | null; // with a sensor: its name (null: no such sensor)
    }>(sensor === null ? 'review' : `review?sensor=${sensor}`),
  /** Take every waiting item of one sensor out of the queue (as if each was skipped). */
  dismissReview: (sensorId: number) => request<{ dismissed: number }>(`review/sensors/${sensorId}/dismiss`, send('POST')),
  answerReview: (predictionId: number, action: 'confirm' | 'label' | 'skip', stateKey?: string) =>
    request(`review/${predictionId}`, send('POST', { action, state_key: stateKey })),
  /** An object sensor's question: is this box the own label it asks about? The answer is taught. */
  answerQuestion: (predictionId: number, action: 'yes' | 'no' | 'skip') =>
    request(`review/${predictionId}`, send('POST', { action })),
  /** A question about a face: yes, it is another person (`person`), a new person (`name`), or no/skip. */
  answerFace: (predictionId: number, action: 'yes' | 'no' | 'skip' | 'person' | 'new', person?: string, name?: string) =>
    request(`review/${predictionId}`, send('POST', { action, state_key: person ?? null, value: name ?? null })),
  /** A reading: did the reader read the right number? `value` = the right one, when it misread. */
  verifyReading: (predictionId: number, action: 'read_ok' | 'misread' | 'skip', value?: string) =>
    request(`review/${predictionId}`, send('POST', { action, value: value || null })),
  /** item: of one of its items (its key) instead of the sensor's own reading. */
  readingQuality: (id: number, item = 'reading') => request<ReadingQuality>(`sensors/${id}/reading-quality?${qs({ item })}`),
  /** ZIP of the readings to share (checked, then accepted ones nobody checked; only the region of
   * each), small enough for GitHub; `meter` = what the user says the meter is. */
  /** onlyNew: only the readings not exported before, or answered since. */
  readingExportUrl: (id: number, meter = '', onlyNew = false, item = 'reading') => {
    const query = new URLSearchParams();
    if (meter.trim()) query.set('meter', meter.trim());
    if (onlyNew) query.set('new', 'true');
    if (item !== 'reading') query.set('item', item);
    return `${BASE}sensors/${id}/reading-export${query.toString() ? `?${query}` : ''}`;
  },

  /** Object sensors: what was taught, and teaching one box (or forgetting it). */
  taught: (id: number) => request<Taught>(`sensors/${id}/taught`),
  teachBox: (id: number, body: TeachInput) =>
    request<{ id: number; label: string; seen: boolean | null }>(`sensors/${id}/taught`, send('POST', body)),
  forgetBox: (id: number, boxId: number) => request<void>(`sensors/${id}/taught/${boxId}`, send('DELETE')),
  /** Every taught box and every own label of the sensor. */
  forgetAll: (id: number) => request<void>(`sensors/${id}/taught`, send('DELETE')),
  removeLabel: (id: number, key: string) => request<void>(`sensors/${id}/labels/${encodeURIComponent(key)}`, send('DELETE')),

  /** Faces: taught on a sensor; the people (shared by every sensor), renamed, moved and forgotten. */
  people: () => request<People>('people'),
  checkFace: (id: number, body: FaceBoxInput) =>
    request<{ face: [number, number, number, number] | null; problem: FaceProblem | null; message: string }>(
      `sensors/${id}/faces/check`,
      send('POST', body),
    ),
  teachFace: (id: number, body: FaceBoxInput & { score?: number | null; person?: string; new_person?: string }) =>
    request<{ id: number; label: string; name: string; faces: number }>(`sensors/${id}/faces`, send('POST', body)),
  faceImageUrl: (faceId: number) => `${BASE}faces/${faceId}/image`,
  moveFace: (faceId: number, person: string) => request(`faces/${faceId}`, send('PATCH', { person })),
  forgetFace: (faceId: number) => request<void>(`faces/${faceId}`, send('DELETE')),
  renamePerson: (key: string, name: string) =>
    request<{ key: string; name: string }>(`people/${encodeURIComponent(key)}`, send('PATCH', { name })),
  /** A person (or, without a key, everyone) with their faces and entities on every sensor. */
  forgetPerson: (key: string) => request<void>(`people/${encodeURIComponent(key)}`, send('DELETE')),
  forgetPeople: () => request<void>('people', send('DELETE')),
  /** Faces from photos or short videos (a phone's camera or gallery) for a person or a new one. */
  addPhotos(who: { person: string } | { new_person: string }, files: File[]) {
    const form = new FormData();
    files.forEach((f) => form.append('files', f, f.name));
    if ('person' in who) form.append('person', who.person);
    else form.append('new_person', who.new_person);
    return request<PhotoResult>('people/photos', { method: 'POST', body: form });
  },
  retryFaces: () => request<FaceStatus>('faces/retry', send('POST')),
  cars: () => request<Car[]>('cars'),
  addCar: (car: Omit<Car, 'key'>) => request<Car>('cars', send('POST', car)),
  changeCar: (key: string, car: Omit<Car, 'key'>) => request<Car>(`cars/${encodeURIComponent(key)}`, send('PUT', car)),
  forgetCar: (key: string) => request<void>(`cars/${encodeURIComponent(key)}`, send('DELETE')),
  retryPlates: () => request<PlateStatus>('plates/retry', send('POST')),
  faceLimits: () => request<FaceLimitsInfo>('face-limits'),
  saveFaceLimits: (values: FaceOverrides) => request<FaceLimitsInfo>('face-limits', send('PUT', values)),
  /** Delete a downloaded AI model that is not in use; `kind` is its list in GET /settings. */
  deleteModel: (kind: ModelKind, id: string) =>
    request<SettingsInfo>(`models/${kind}/${encodeURIComponent(id)}`, send('DELETE')),

  backup: () => request<BackupInfo>('backup'),
  backupUrl: (leaveOut: BackupPart[], credentials: boolean) =>
    `${BASE}backup/export?${qs({ leave_out: leaveOut.join(','), credentials: credentials || undefined })}`,
  /** Replaces everything with a backup; XMLHttpRequest for the upload's progress (0–1), which fetch does not give. */
  restoreBackup(file: File, progress: (done: number) => void): Promise<RestoreResult> {
    return new Promise((resolve, reject) => {
      const xhr = new XMLHttpRequest();
      xhr.open('POST', `${BASE}backup/restore`);
      xhr.setRequestHeader('Content-Type', 'application/zip');
      xhr.upload.onprogress = (e) => e.lengthComputable && progress(e.loaded / e.total);
      xhr.onload = () => {
        let body: { detail?: unknown } & Partial<RestoreResult> = {};
        try {
          body = JSON.parse(xhr.responseText);
        } catch {
          /* not JSON */
        }
        if (xhr.status >= 200 && xhr.status < 300) resolve(body as RestoreResult);
        else reject(new ApiError(xhr.status, typeof body.detail === 'string' ? body.detail : xhr.statusText || 'Restore failed'));
      };
      xhr.onerror = () => reject(new ApiError(0, 'The upload was interrupted'));
      xhr.send(file);
    });
  },

  /** Sound sensors: listen to a stream for a few seconds (the wizard). */
  soundPreview: (sourceType: string, source: string) =>
    request<SoundPreview>('sounds/preview', send('POST', { source_type: sourceType, source })),
  soundTaught: (id: number) => request<SoundTaught>(`sensors/${id}/sounds/taught`),
  /** Teach a history clip as an own sound (`label`), a new one (`newName`) or another sound ('other'). */
  teachSoundClip: (id: number, historyId: number, label: string | null, newName?: string) =>
    request<{ id: number; label: string; made: boolean }>(
      `sensors/${id}/sounds/teach`,
      send('POST', { history_id: historyId, label, new_name: newName || null }),
    ),
  /** Teach recordings (their loudest seconds) as an own sound, a new one, or another sound. */
  uploadSoundClips(id: number, files: File[], label: string | null, newName?: string) {
    const form = new FormData();
    files.forEach((f) => form.append('files', f, f.name));
    if (newName) form.append('new_name', newName);
    else if (label) form.append('label', label);
    return request<{ added: { id: number; label: string; made: boolean }[] }>(`sensors/${id}/sounds/upload`, {
      method: 'POST',
      body: form,
    });
  },
  /** The ESP32 guide: the device's whole ESPHome file, with {{fields}} for the user's values (filled in the page). */
  /** `assistant`: a voice assistant too, its answer on that media player ('' later); null: only a microphone. */
  esphomeConfiguration: (
    board: string,
    kind: string,
    name: string,
    mute: boolean,
    assistant: string | null,
  ) => request<EsphomeConfiguration>('esphome/configuration', send('POST', { board, kind, name, mute, assistant })),
  /** Devices whose IP address Home Assistant shows, and ESPHome devices it found but has not added (`waiting`). */
  /** Home Assistant's media players with their integrations (a voice assistant's Answer on). */
  mediaPlayers: () => request<{ players: MediaPlayer[]; error: string | null }>('esphome/media-players'),
  esphomeDevices: () =>
    request<{ devices: EsphomeDevice[]; waiting: string[]; error: string | null }>('esphome/devices'),
  /** What a sensor's light is to its camera: the flash of the ESP32 of ours it looks through (offered), and how the
   * light chosen is switched (by the camera itself or through Home Assistant). A POST: the source may hold a password. */
  cameraLight: (sourceType: string, source: string, lightEntity: string) =>
    request<CameraLight>('camera-light', send('POST', { source_type: sourceType, source, light_entity: lightEntity })),
  /** Ask the device for its sound and its picture, as the sensor will. */
  sensorDevice: (id: number) => request<{ device: SensorDevice | null; error: string | null }>(`sensors/${id}/device`),
  setSensorDevice: (id: number, entityId: string, value: boolean | number | string) =>
    request<{ ok: boolean }>(`sensors/${id}/device`, send('POST', { entity_id: entityId, value })),
  esphomeCheck: (host: string, password: string, sound: boolean, picture: boolean) =>
    request<EsphomeCheck>('esphome/check', send('POST', { host, password, sound, picture })),
  /** The same check, with the stream's password the device tells through Home Assistant (firmware 1.3.0 on). */
  esphomeConnect: (entityId: string, sound: boolean, picture: boolean) =>
    request<EsphomeCheck & { told: boolean; detail?: string }>(
      'esphome/connect',
      send('POST', { entity_id: entityId, sound, picture }),
    ),
  /** Each threshold the sensor decides by, with how the review answers fare and a suggested one. */
  sensorAdvice: (id: number) => request<{ items: AdviceItem[] }>(`sensors/${id}/advice`),
  /** Set one of them (an AdviceItem's key). */
  applyAdvice: (id: number, key: string, threshold: number) =>
    request<{ ok: boolean }>(`sensors/${id}/advice/${encodeURIComponent(key)}`, send('POST', { threshold })),
  /** Record an own sound from the sensor's stream: Start, Stop (answers once the seconds after Stop came), trim. */
  startSoundRecording: (id: number) =>
    request<{ id: string; max_s: number; after_s: number }>(`sensors/${id}/sounds/recording`, send('POST')),
  stopSoundRecording: (id: number, recordingId: string) =>
    request<SoundRecording>(`sensors/${id}/sounds/recording/${recordingId}/stop`, send('POST')),
  soundRecordingUrl: (id: number, recordingId: string) => `${BASE}sensors/${id}/sounds/recording/${recordingId}/audio`,
  /** Teach the trimmed part (seconds from Start) as an own sound, a new one (`newName`) or another sound. */
  teachSoundRecording: (id: number, recordingId: string, startS: number, endS: number, label: string | null, newName?: string) =>
    request<{ id: number; label: string; made: boolean }>(
      `sensors/${id}/sounds/recording/${recordingId}/teach`,
      send('POST', { start_s: startS, end_s: endS, label: newName ? null : label, new_name: newName || null }),
    ),
  discardSoundRecording: (id: number, recordingId: string) =>
    request<void>(`sensors/${id}/sounds/recording/${recordingId}`, send('DELETE')),
  soundClipUrl: (sampleId: number) => `${BASE}sound-clips/${sampleId}`,
  forgetSoundClip: (sampleId: number) => request<void>(`sound-clips/${sampleId}`, send('DELETE')),
  forgetSound: (id: number, key: string) => request<void>(`sensors/${id}/sounds/${encodeURIComponent(key)}`, send('DELETE')),
  /** A sound sensor's question ("Was this a siren?"): yes, no, one of its own sounds, a new one, or skip. */
  answerSound: (predictionId: number, action: 'yes' | 'no' | 'sound' | 'new' | 'skip', key?: string, name?: string) =>
    request(`review/${predictionId}`, send('POST', { action, state_key: key ?? null, value: name ?? null })),

  importBundle(file: File) {
    const form = new FormData();
    form.append('file', file, file.name);
    return request<ImportResult>('import', { method: 'POST', body: form });
  },
};
