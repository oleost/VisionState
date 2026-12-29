<script lang="ts">
  // Where a gauge sensor's gauge is (docs/GAUGE_PLAN.md): a circle on its needle's pivot, as wide as the
  // needle is long, placed on the meter face round its region, straightened the way the region is read
  // (the backend's imaging.meter_face), like the pointer dials in DialsEditor. Drag it to move it, its
  // handle to size it. Its scale is set by tapping its marks, and its needle's colour by tapping the
  // needle. Mouse and touch (pointer events).
  import { app } from '../app.svelte';
  import type { Gauge, GaugeMark, ReadPreview } from '../types';
  import Icon from './Icon.svelte';

  type Circle = { x: number; y: number; r: number };
  type Drag = { mode: 'move' | 'size'; start: [number, number]; circle: Circle };
  type Tapping = 'marks' | 'colour' | null;

  let { preview, gauge = $bindable() }: { preview: ReadPreview | null; gauge: Gauge } = $props();

  const limits = $derived(app.config!.reading_dials);
  const box = $derived(preview?.face_box ?? null);
  const regionWidth = $derived(preview?.region_width ?? 1);

  let surface = $state<HTMLDivElement>();
  let picture = $state<HTMLImageElement>();
  let drag: Drag | null = null;
  let tapping = $state<Tapping>(null);
  let fresh = false; // tapping marks starts the scale over with the first tap

  const round = (n: number) => Math.round(n * 1e4) / 1e4;
  const clamp = (n: number, lo: number, hi: number) => Math.min(hi, Math.max(lo, n));

  function planePoint(e: PointerEvent): [number, number] {
    const r = surface!.getBoundingClientRect();
    const [x0, y0, x1, y1] = box!;
    return [x0 + ((e.clientX - r.left) / r.width) * (x1 - x0), y0 + ((e.clientY - r.top) / r.height) * (y1 - y0)];
  }

  /** Where it is placed, else the circle inside the region (dials.gauge_circle). */
  const circle = $derived<Circle>(
    gauge.x != null && gauge.y != null && gauge.r != null
      ? { x: gauge.x, y: gauge.y, r: gauge.r }
      : { x: regionWidth / 2, y: 0.5, r: Math.min(regionWidth, 1) / 2 },
  );

  function keptCircle(c: Circle): Circle {
    const [x0, y0, x1, y1] = box!;
    const reach = limits.dial_reach;
    return {
      x: round(clamp(c.x, Math.max(x0, -reach), Math.min(x1, regionWidth + reach))),
      y: round(clamp(c.y, Math.max(y0, -reach), Math.min(y1, 1 + reach))),
      r: round(clamp(c.r, limits.dial_radius[0], limits.dial_radius[1])),
    };
  }

  function start(e: PointerEvent, mode: Drag['mode']) {
    if (!box || tapping) return;
    e.stopPropagation();
    e.preventDefault();
    try {
      surface!.setPointerCapture(e.pointerId);
    } catch {
      /* pointer no longer active: moves still bubble to the surface */
    }
    drag = { mode, start: planePoint(e), circle };
  }

  function move(e: PointerEvent) {
    if (!drag) return;
    const p = planePoint(e);
    const c = drag.circle;
    const next =
      drag.mode === 'move'
        ? { ...c, x: c.x + p[0] - drag.start[0], y: c.y + p[1] - drag.start[1] }
        : { ...c, r: Math.hypot(p[0] - c.x, p[1] - c.y) };
    gauge = { ...gauge, ...keptCircle(next) };
  }

  function end() {
    drag = null;
  }

  /** A tap on the picture while marks or the needle's colour are being tapped. */
  function tap(e: PointerEvent) {
    if (!tapping || !box) return;
    e.preventDefault();
    if (tapping === 'colour') {
      const colour = sample(e);
      if (colour) gauge = { ...gauge, colour };
      tapping = null;
      return;
    }
    const p = planePoint(e);
    const c = circle;
    const angle = Math.round((((Math.atan2(p[0] - c.x, -(p[1] - c.y)) * 180) / Math.PI + 360) % 360) * 10) / 10;
    const marks = fresh ? [] : [...(gauge.marks ?? [])];
    fresh = false;
    const last = marks.at(-1);
    const step = marks.length >= 2 ? marks.at(-1)!.value - marks.at(-2)!.value : 10;
    marks.push({ angle, value: last ? last.value + step : 0 });
    gauge = { ...gauge, marks };
  }

  /**
   * The needle's colour where the picture was tapped. A finger is wider than a needle: near the tap, the pixels
   * unlike the face (what most of a wide square round it is) nearest to it are the needle's, its own colour the
   * most unlike the face among them, and the mean of the pixels near the tap of about that colour is taken (not
   * print of another colour beside it); where none is unlike the face, the colour right there.
   */
  function sample(e: PointerEvent): [number, number, number] | null {
    const img = picture;
    if (!img?.naturalWidth) return null;
    const r = img.getBoundingClientRect();
    const w = img.naturalWidth;
    const h = img.naturalHeight;
    const x = clamp(Math.round(((e.clientX - r.left) / r.width) * w), 0, w - 1);
    const y = clamp(Math.round(((e.clientY - r.top) / r.height) * h), 0, h - 1);
    const scale = w / Math.max(1, r.width); // picture pixels per screen pixel
    const canvas = document.createElement('canvas');
    canvas.width = w;
    canvas.height = h;
    const ctx = canvas.getContext('2d');
    if (!ctx) return null;
    ctx.drawImage(img, 0, 0);
    type Pixel = { rgb: [number, number, number]; x: number; y: number; d: number }; // d: how far from the tap
    const square = (reach: number): Pixel[] => {
      const x0 = clamp(x - reach, 0, w - 1);
      const y0 = clamp(y - reach, 0, h - 1);
      const sw = Math.min(2 * reach + 1, w - x0);
      const data = ctx.getImageData(x0, y0, sw, Math.min(2 * reach + 1, h - y0)).data;
      const pixels: Pixel[] = [];
      for (let i = 0; i < data.length; i += 4) {
        const k = i / 4;
        const [px, py] = [x0 + (k % sw), y0 + Math.floor(k / sw)];
        pixels.push({ rgb: [data[i], data[i + 1], data[i + 2]], x: px, y: py, d: Math.hypot(px - x, py - y) });
      }
      return pixels;
    };
    const apart = (a: number[], b: number[]) => Math.hypot(a[0] - b[0], a[1] - b[1], a[2] - b[2]);
    const near = square(Math.max(1, Math.round(10 * scale))); // about a fingertip
    const wide = square(Math.max(4, Math.round(60 * scale))); // mostly the face
    const face = [0, 1, 2].map((k) => wide.map((p) => p.rgb[k]).sort((a, b) => a - b)[wide.length >> 1]);
    const unlike = near.filter((p) => apart(p.rgb, face) > 60).sort((a, b) => a.d - b.d);
    // The nearest is often an edge, half face: the needle's own colour is the most unlike the face close to it.
    const first = unlike[0];
    const core = first
      ? unlike
          .filter((p) => Math.hypot(p.x - first.x, p.y - first.y) <= Math.max(3, 4 * scale))
          .reduce((best, p) => (apart(p.rgb, face) > apart(best.rgb, face) ? p : best), first)
      : null;
    const chosen = core ? unlike.filter((p) => apart(p.rgb, core.rgb) < 50) : square(0);
    const mean = [0, 1, 2].map((k) => Math.round(chosen.reduce((sum, p) => sum + p.rgb[k], 0) / chosen.length));
    return [mean[0], mean[1], mean[2]];
  }

  function startTapping(mode: Exclude<Tapping, null>) {
    tapping = tapping === mode ? null : mode;
    fresh = mode === 'marks';
  }

  function setMark(k: number, value: number) {
    if (!Number.isFinite(value)) return;
    gauge = { ...gauge, marks: (gauge.marks ?? []).map((m, i) => (i === k ? { ...m, value } : m)) };
  }

  function removeMark(k: number) {
    gauge = { ...gauge, marks: (gauge.marks ?? []).filter((_, i) => i !== k) };
  }

  /** Where the needle points, drawn from the pivot. */
  const needle = $derived.by(() => {
    const angle = preview?.gauge_needle;
    if (angle == null) return null;
    const a = (angle * Math.PI) / 180;
    return { x: circle.x + Math.sin(a) * circle.r, y: circle.y - Math.cos(a) * circle.r };
  });

  /** A mark's tick on the circle. */
  function tick(c: Circle, m: GaugeMark) {
    const a = (m.angle * Math.PI) / 180;
    return { x1: c.x + Math.sin(a) * c.r * 0.82, y1: c.y - Math.cos(a) * c.r * 0.82, x2: c.x + Math.sin(a) * c.r * 1.08, y2: c.y - Math.cos(a) * c.r * 1.08 };
  }

  const pctX = (x: number) => `${((x - box![0]) / (box![2] - box![0])) * 100}%`;
  const pctY = (y: number) => `${((y - box![1]) / (box![3] - box![1])) * 100}%`;
  const colourCss = (c: [number, number, number] | null | undefined) => (c ? `rgb(${c[0]}, ${c[1]}, ${c[2]})` : 'transparent');
</script>

{#if preview?.face && box}
  <div class="col" style="gap:var(--space-2)">
    <div
      class="surface"
      class:tapping={!!tapping}
      bind:this={surface}
      onpointerdown={tap}
      onpointermove={move}
      onpointerup={end}
      onpointercancel={end}
      role="presentation"
      data-testid="gauge-editor"
    >
      <img src={preview.face} alt="The gauge, straightened" draggable="false" bind:this={picture} />
      <svg viewBox="{box[0]} {box[1]} {box[2] - box[0]} {box[3] - box[1]}" preserveAspectRatio="none" aria-hidden="true">
        <rect x="0" y="0" width={regionWidth} height="1" class="region" />
        <circle cx={circle.x} cy={circle.y} r={circle.r} class="thing selected" onpointerdown={(e) => start(e, 'move')} role="presentation" />
        {#each gauge.marks ?? [] as m, k (k)}
          {@const t = tick(circle, m)}
          <line x1={t.x1} y1={t.y1} x2={t.x2} y2={t.y2} class="mark" class:first={k === 0} />
        {/each}
        {#if needle}<line x1={circle.x} y1={circle.y} x2={needle.x} y2={needle.y} class="needle" />{/if}
      </svg>
      <span class="handle" style:left={pctX(circle.x + circle.r)} style:top={pctY(circle.y)} onpointerdown={(e) => start(e, 'size')}
        title="Drag to size the gauge" role="presentation" data-testid="gauge-size"></span>
    </div>
    <p class="help">
      {#if tapping === 'marks'}
        Tap the first mark of the scale, then the next ones in order (at least the last); type each mark's value below.
      {:else if tapping === 'colour'}
        Tap the needle.
      {:else}
        The dashed box is the region. Put the circle on the needle's pivot, as wide as the needle is long: drag to move,
        drag the handle to size.
      {/if}
    </p>
    <span class="xsmall muted" data-testid="gauge-read">
      {#if preview.off_scale}
        <span class="warn-text">The needle points outside the scale</span>
      {:else if preview.value}
        Reads <strong class="mono">{preview.value}</strong>
      {:else if preview.gauge_needle == null}
        <span class="warn-text">No needle found</span>
      {:else}
        <span class="warn-text">No value: check the marks</span>
      {/if}
    </span>
    <div class="row wrap" style="gap:8px">
      <button class="btn sm" class:primary={tapping === 'marks'} aria-pressed={tapping === 'marks'} onclick={() => startTapping('marks')} data-testid="tap-marks">
        {tapping === 'marks' ? 'Done' : 'Tap the marks'}
      </button>
      <button class="btn sm" class:primary={tapping === 'colour'} aria-pressed={tapping === 'colour'} onclick={() => startTapping('colour')} data-testid="tap-colour">
        <span class="swatch" style:background={colourCss(gauge.colour)}></span> {gauge.colour ? 'Needle colour' : 'Tap the needle'}
      </button>
      {#if gauge.colour}<button class="btn sm ghost" onclick={() => (gauge = { ...gauge, colour: null })}>Any colour</button>{/if}
      <button class="btn sm" onclick={() => (gauge = { ...gauge, ccw: !gauge.ccw })} aria-pressed={!!gauge.ccw}>
        {gauge.ccw ? 'Scale runs anticlockwise' : 'Scale runs clockwise'}
      </button>
    </div>
    {#each gauge.marks ?? [] as m, k (k)}
      <div class="row mark-row">
        <span class="xsmall muted mono">{k === 0 ? 'Start' : `Mark ${k + 1}`} · {Math.round(m.angle)}°</span>
        <input class="input mono" type="number" step="any" value={m.value} aria-label="Value of mark {k + 1}" oninput={(e) => setMark(k, e.currentTarget.valueAsNumber)} data-testid="mark-value" />
        <button class="btn sm ghost" onclick={() => removeMark(k)} aria-label="Remove mark {k + 1}"><Icon name="trash" size={14} /></button>
      </div>
    {/each}
    {#if (gauge.marks ?? []).length < 2}<span class="xsmall warn-text">A scale needs at least two marks.</span>{/if}
    <label class="field" style="max-width:260px">
      Send a new value when it changed by at least
      <input class="input" type="number" min="0" step="any" value={gauge.min_change ?? ''} placeholder="1 % of the scale"
        oninput={(e) => (gauge = { ...gauge, min_change: e.currentTarget.value === '' ? null : Math.max(0, e.currentTarget.valueAsNumber) })} />
      <span class="hint">0 sends every change.</span>
    </label>
  </div>
{:else}
  <p class="small muted">The picture to place it on shows here once the region has been read.</p>
{/if}

<style>
  .surface {
    --handle: 16px;
    position: relative;
    overflow: hidden;
    background: var(--c-sunken);
    border-radius: var(--radius-sm);
    user-select: none;
    -webkit-user-select: none;
    -webkit-touch-callout: none;
    touch-action: none;
  }
  .surface.tapping {
    cursor: crosshair;
  }
  @media (pointer: coarse) {
    .surface {
      --handle: 26px;
    }
  }
  img {
    display: block;
    width: 100%;
    height: auto;
    pointer-events: none;
  }
  svg {
    position: absolute;
    inset: 0;
    width: 100%;
    height: 100%;
    pointer-events: none;
  }
  .region {
    fill: none;
    stroke: var(--c-accent);
    stroke-width: 2px;
    stroke-dasharray: 6 5;
    vector-effect: non-scaling-stroke;
  }
  .thing {
    fill: var(--c-accent);
    fill-opacity: 0.1;
    stroke: var(--c-accent);
    stroke-width: 2px;
    vector-effect: non-scaling-stroke;
    pointer-events: all;
    cursor: move;
  }
  .surface.tapping .thing {
    pointer-events: none;
  }
  .thing.selected {
    stroke-width: 3px;
  }
  .needle {
    stroke: var(--c-badge);
    stroke-width: 3px;
    stroke-linecap: round;
    vector-effect: non-scaling-stroke;
  }
  .mark {
    stroke: var(--c-warn);
    stroke-width: 3px;
    vector-effect: non-scaling-stroke;
  }
  .mark.first {
    stroke: var(--c-info);
  }
  .handle {
    position: absolute;
    width: var(--handle);
    height: var(--handle);
    transform: translate(-50%, -50%);
    box-sizing: border-box;
    border-radius: 999px;
    background: var(--c-bg);
    border: 2px solid var(--c-accent);
    cursor: nwse-resize;
    touch-action: none;
  }
  .surface.tapping .handle {
    pointer-events: none;
  }
  .help {
    margin: 0;
    font-size: var(--fs-sm);
    color: var(--c-faint);
  }
  .mark-row {
    gap: 8px;
    align-items: center;
  }
  .mark-row .input {
    max-width: 9em;
  }
  .mark-row span {
    min-width: 7.5em;
  }
  .swatch {
    display: inline-block;
    width: 12px;
    height: 12px;
    border-radius: 3px;
    border: 1px solid var(--c-border-strong);
  }
  .warn-text {
    color: var(--c-warn);
  }
</style>
