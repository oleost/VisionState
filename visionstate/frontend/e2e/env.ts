// Ports and paths shared by the Playwright config and the tests.
export const APP_PORT = Number(process.env.VS_E2E_PORT ?? 8199);
export const CAMERA_PORT = Number(process.env.VS_E2E_CAMERA_PORT ?? 8198);
export const CAMERA_URL = `http://127.0.0.1:${CAMERA_PORT}`;
/** Python interpreter with the backend requirements (e.g. ../backend/.venv/Scripts/python on Windows). */
export const PYTHON = process.env.VS_PYTHON ?? 'python';

export const SENSOR_NAME = 'Garage door';
/** An object sensor looking at a real photo (a person with dogs, see backend/tests/assets). */
export const OBJECT_SENSOR_NAME = 'Beach';
export const PHOTO_URL = (name: string) => `${CAMERA_URL}/photo/${name}.jpg`;
/** An object sensor that recognises faces, looking at two NASA astronauts (public domain); taught one of them. */
export const FACE_SENSOR_NAME = 'Crew';
/** A reading sensor looking at a drawn LCD counter. */
export const READING_SENSOR_NAME = 'Power meter';
export const DISPLAY_URL = (text: string, style: 'lcd' | 'led' = 'lcd') =>
  `${CAMERA_URL}/display.jpg?text=${encodeURIComponent(text)}&style=${style}`;
/** A reading sensor looking at a drawn mechanical counter (rolling digit wheels). */
export const COUNTER_SENSOR_NAME = 'Water meter';
export const COUNTER_URL = (value: number, digits = 7, decimals = 3) =>
  `${CAMERA_URL}/counter.jpg?value=${value}&digits=${digits}&decimals=${decimals}`;
/** The same counter, the camera turned by `turn` degrees (issue #58), and the region of its wheels in it. */
export const TURNED_COUNTER_URL = (value: number, turn: number) => `${COUNTER_URL(value)}&turn=${turn}`;
export const TURNED_COUNTER_REGION = (turn: number) => `${CAMERA_URL}/counter-region.json?digits=7&turn=${turn}`;
/** The window with the seven wheels in that frame (backend/tests/displays.py, counter_box(7)). */
export const COUNTER_BOX = { x: 99 / 800, y: 118 / 360, w: 602 / 800, h: 130 / 360 };
/** A sound sensor listening to the fake camera's stream with sound (H.264 video and AAC). */
export const SOUND_SENSOR_NAME = 'Hallway';
export const SOUND_CAMERA_URL = `${CAMERA_URL}/camera.ts`;
/** An ESP32-like microphone: sound only, as WAV. */
export const SOUND_WAV_URL = `${CAMERA_URL}/sound.wav`;
/** Plays a sound once in the fake camera's streams (CC0 recordings, or "chime": a drawn doorbell). */
export const PLAY_URL = (sound: 'siren' | 'dog_bark' | 'smoke_alarm' | 'speech' | 'chime', gain = 1) =>
  `${CAMERA_URL}/play?sound=${sound}&gain=${gain}`;
/** A drawn water meter: a counter of `digits` whole m³ and four pointer dials (×0.1 first), the camera turned by
 * `turn` degrees and tilted; its region and its dials as a sensor stores them (scripts/fake_camera.py). */
export const METER_URL = (value: number, turn = 0, tilt = 0) =>
  `${CAMERA_URL}/meter.jpg?value=${value}&digits=5&dials=4&turn=${turn}&tilt=${tilt}`;
export const METER_REGION = (turn = 0, tilt = 0) => `${CAMERA_URL}/meter-region.json?digits=5&dials=4&turn=${turn}&tilt=${tilt}`;
/** A turning dial: a drawn gas meter test dial whose needle goes round `rpm` times a minute (scripts/fake_camera.py). */
export const DIAL_SENSOR_NAME = 'Gas dial';
export const DIAL_URL = (rpm = 3) => `${CAMERA_URL}/dial.jpg?rpm=${rpm}`;
/** A drawn engine panel: an LCD hour meter between two gauges (needles at `left` and `right` degrees from the top);
 * the hour meter's region and each gauge's circle as a sensor stores them (scripts/fake_camera.py). */
export const PANEL_URL = (left: number, right: number) => `${CAMERA_URL}/panel.jpg?left=${left}&right=${right}`;
export const PANEL_REGION = `${CAMERA_URL}/panel-region.json`;
/** One drawn gauge (0-10 bar over 270° from lower left), its needle at `angle` degrees from the top. */
export const GAUGE_URL = (angle: number) => `${CAMERA_URL}/gauge.jpg?angle=${angle}`;
