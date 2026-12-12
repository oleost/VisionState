<script lang="ts">
  // What else a reading sensor reads in its picture (docs/READINGS_PLAN.md), and where its own gauge is
  // (docs/GAUGE_PLAN.md): placed on the meter face or panel round its region, straightened the way the
  // region is read (the backend's imaging.meter_face), like the pointer dials in DialsEditor. A gauge is
  // a circle on its needle's pivot, as wide as the needle is long; a display a box round its digits.
  // Drag one to move it, its handle to size it. A gauge's scale is set by tapping its marks, and its
  // needle's colour by tapping the needle. Mouse and touch (pointer events).
  import { app } from '../app.svelte';
  import type { Gauge, GaugeMark, ItemRead, PlaneBox, ReadPreview, ReadingItem, ReadingSettings } from '../types';
  import { DISPLAY_ITEM_NEW, GAUGE_NEW, GAUGE_UNITS, READING_DISPLAY_INFO, UNIT_DEVICE_CLASS } from '../ui';
  import Icon from './Icon.svelte';

  type Circle = { x: number; y: number; r: number };
  // What is dragged: the sensor's own gauge (index -1) or an item; its body or its handle.
  type Drag = { mode: 'move' | 'size'; index: number; start: [number, number]; circle?: Circle; box?: PlaneBox };
  type Tapping = 'marks' | 'colour' | null;

  let { preview, reading = $bindable() }: { preview: ReadPreview | null; reading: ReadingSettings } = $props();

  const limits = $derived(app.config!.reading_dials);
  const maxItems = $derived(app.config?.reading_max_items ?? 12);
  const box = $derived(preview?.face_box ?? null);
  const regionWidth = $derived(preview?.region_width ?? 1);
  const ownGauge = $derived(reading.display === 'gauge');
  const deviceClasses = $derived((app.config?.reading_device_classes ?? []).filter((c) => c !== 'duration'));
  const decimalLimits = $derived(app.config?.reading_limits.decimals ?? [0, 4]);

  let surface = $state<HTMLDivElement>();
  let picture = $state<HTMLImageElement>();
  let drag: Drag | null = null;
  // The sensor's own gauge (-1) or an item: the one whose card is open.
  let selected = $state(-2);
  let tapping = $state<Tapping>(null);
  let fresh = false; // tapping marks starts the scale over with the first tap

  const round = (n: number) => Math.round(n * 1e4) / 1e4;
  const clamp = (n: number, lo: number, hi: number) => Math.min(hi, Math.max(lo, n));

  function planePoint(e: PointerEvent): [number, number] {
    const r = surface!.getBoundingClientRect();
    const [x0, y0, x1, y1] = box!;
    return [x0 + ((e.clientX - r.left) / r.width) * (x1 - x0), y0 + ((e.clientY - r.top) / r.height) * (y1 - y0)];
  }

  /** The circle inside the region: where the sensor's own gauge is until it is placed (dials.gauge_circle). */
  const inside = (): Circle => ({ x: regionWidth / 2, y: 0.5, r: Math.min(regionWidth, 1) / 2 });
  function circleOf(g: Gauge | undefined, own: boolean): Circle {
    if (g && g.x != null && g.y != null && g.r != null) return { x: g.x, y: g.y, r: g.r };
    return own ? inside() : { x: regionWidth + 1.2, y: 0.5, r: GAUGE_NEW.radius };
  }

  function keptCircle(c: Circle): Circle {
    const [x0, y0, x1, y1] = box!;
    const reach = limits.dial_reach;
    return {
      x: round(clamp(c.x, Math.max(x0, -reach), Math.min(x1, regionWidth + reach))),
      y: round(clamp(c.y, Math.max(y0, -reach), Math.min(y1, 1 + reach))),
      r: round(clamp(c.r, limits.dial_radius[0], limits.dial_radius[1])),
    };
  }

  function keptBox(b: PlaneBox): PlaneBox {
    const [x0, y0, x1, y1] = box!;
    const w = clamp(b.w, 0.1, x1 - x0);
    const h = clamp(b.h, 0.1, y1 - y0);
    return { x: round(clamp(b.x, x0, x1 - w)), y: round(clamp(b.y, y0, y1 - h)), w: round(w), h: round(h) };
  }

  function gaugeOf(index: number): Gauge {
    return index === -1 ? (reading.gauge ?? {}) : (reading.items[index].gauge ?? {});
  }

  function setGauge(index: number, g: Gauge) {
    if (index === -1) reading.gauge = g;
    else reading.items[index] = { ...reading.items[index], gauge: g };
  }

  function start(e: PointerEvent, index: number, mode: Drag['mode']) {
    if (!box || tapping) return;
    e.stopPropagation();
    e.preventDefault();
    try {
      surface!.setPointerCapture(e.pointerId);
    } catch {
      /* pointer no longer active: moves still bubble to the surface */
    }
    if (selected !== index) tapping = null;
    selected = index;
    const item = index >= 0 ? reading.items[index] : null;
    drag =
      item && item.display !== 'gauge'
        ? { mode, index, start: planePoint(e), box: { ...item.box! } }
        : { mode, index, start: planePoint(e), circle: circleOf(gaugeOf(index), index === -1) };
  }

  function move(e: PointerEvent) {
    if (!drag) return;
    const p = planePoint(e);
    const [dx, dy] = [p[0] - drag.start[0], p[1] - drag.start[1]];
    if (drag.box) {
      const b = drag.box;
      const next = drag.mode === 'move' ? { ...b, x: b.x + dx, y: b.y + dy } : { ...b, w: b.w + dx, h: b.h + dy };
      reading.items[drag.index] = { ...reading.items[drag.index], box: keptBox(next) };
      return;
    }
    const c = drag.circle!;
    const next = drag.mode === 'move' ? { ...c, x: c.x + dx, y: c.y + dy } : { ...c, r: Math.hypot(p[0] - c.x, p[1] - c.y) };
    setGauge(drag.index, { ...gaugeOf(drag.index), ...keptCircle(next) });
  }

  function end() {
    drag = null;
  }

  /** A tap on the picture while marks or the needle's colour are being tapped for the selected gauge. */
  function tap(e: PointerEvent) {
    if (!tapping || !box || selected < -1) return;
    e.preventDefault();
    const p = planePoint(e);
    const g = gaugeOf(selected);
    if (tapping === 'colour') {
      const colour = sample(e);
      if (colour) setGauge(selected, { ...g, colour });
      tapping = null;
      return;
    }
    const c = circleOf(g, selected === -1);
    const angle = Math.round((((Math.atan2(p[0] - c.x, -(p[1] - c.y)) * 180) / Math.PI + 360) % 360) * 10) / 10;
    const marks = fresh ? [] : [...(g.marks ?? [])];
    fresh = false;
    const last = marks.at(-1);
    const step = marks.length >= 2 ? marks.at(-1)!.value - marks.at(-2)!.value : 10;
    marks.push({ angle, value: last ? last.value + step : 0 });
    setGauge(selected, { ...g, marks });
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

  /** A key for a new item, never one taken (keys name its entities and stay once saved). */
  function newKey(kind: string): string {
    const taken = new Set(reading.items.map((i) => i.key));
    let n = 1;
    while (taken.has(`${kind}_${n}`)) n++;
    return `${kind}_${n}`;
  }

  /** A new item beside the region, or beside the last item. */
  function add(kind: 'gauge' | 'display') {
    if (!box || reading.items.length >= maxItems) return;
    const key = newKey(kind);
    const count = reading.items.filter((i) => (kind === 'gauge') === (i.display === 'gauge')).length + 1;
    const base = { key, name: `${kind === 'gauge' ? 'Gauge' : 'Display'} ${count}`, decimals: kind === 'gauge' ? 1 : 0, unit: '', device_class: '', max_step: 0 };
    const last = reading.items.at(-1);
    const right = last ? (last.display === 'gauge' ? circleOf(last.gauge, false).x + 2.2 : last.box!.x + last.box!.w + 1.2) : regionWidth + 1.2;
    const item: ReadingItem =
      kind === 'gauge'
        ? { ...base, display: 'gauge', gauge: { ...keptCircle({ x: right, y: 0.5, r: GAUGE_NEW.radius }), marks: GAUGE_NEW.marks.map((m) => ({ ...m })) } }
        : { ...base, display: 'auto', box: keptBox({ x: right - 0.2, y: 0.2, ...DISPLAY_ITEM_NEW }) };
    reading.items = [...reading.items, item];
    selected = reading.items.length - 1;
    tapping = null;
  }

  function remove(index: number) {
    reading.items = reading.items.filter((_, i) => i !== index);
    selected = -2;
    tapping = null;
  }

  function setMark(index: number, k: number, value: number) {
    if (!Number.isFinite(value)) return;
    const g = gaugeOf(index);
    const marks = (g.marks ?? []).map((m, i) => (i === k ? { ...m, value } : m));
    setGauge(index, { ...g, marks });
  }

  function removeMark(index: number, k: number) {
    const g = gaugeOf(index);
    setGauge(index, { ...g, marks: (g.marks ?? []).filter((_, i) => i !== k) });
  }

  function setUnit(index: number, unit: string) {
    const item = reading.items[index];
    const suggested = UNIT_DEVICE_CLASS[unit.trim()];
    reading.items[index] = { ...item, unit, device_class: suggested && !item.device_class ? suggested : item.device_class };
  }

  const readOf = (key: string): ItemRead | undefined => preview?.items?.find((r) => r.key === key);

  /** Where a needle points, drawn from the pivot. */
  function needleEnd(c: Circle, angle: number | null | undefined) {
    if (angle == null) return null;
    const a = (angle * Math.PI) / 180;
    return { x: c.x + Math.sin(a) * c.r, y: c.y - Math.cos(a) * c.r };
  }

  /** A mark's tick on the circle. */
  function tick(c: Circle, m: GaugeMark) {
    const a = (m.angle * Math.PI) / 180;
    return { x1: c.x + Math.sin(a) * c.r * 0.82, y1: c.y - Math.cos(a) * c.r * 0.82, x2: c.x + Math.sin(a) * c.r * 1.08, y2: c.y - Math.cos(a) * c.r * 1.08 };
  }

  const pctX = (x: number) => `${((x - box![0]) / (box![2] - box![0])) * 100}%`;
  const pctY = (y: number) => `${((y - box![1]) / (box![3] - box![1])) * 100}%`;
  const colourCss = (c: [number, number, number] | null | undefined) => (c ? `rgb(${c[0]}, ${c[1]}, ${c[2]})` : 'transparent');
  const nameOf = (index: number) => (index === -1 ? 'This gauge' : reading.items[index]?.name || reading.items[index]?.key);

  // The things on the picture: the sensor's own gauge first, then every item.
  const things = $derived([...(ownGauge ? [-1] : []), ...reading.items.map((_, i) => i)]);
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
      data-testid="items-editor"
    >
      <img src={preview.face} alt="The meter face or panel, straightened" draggable="false" bind:this={picture} />
      <svg viewBox="{box[0]} {box[1]} {box[2] - box[0]} {box[3] - box[1]}" preserveAspectRatio="none" aria-hidden="true">
        <rect x="0" y="0" width={regionWidth} height="1" class="region" />
        {#each things as index (index)}
          {@const item = index >= 0 ? reading.items[index] : null}
          {#if item && item.display !== 'gauge' && item.box}
            <rect x={item.box.x} y={item.box.y} width={item.box.w} height={item.box.h} class="thing" class:selected={selected === index}
              onpointerdown={(e) => start(e, index, 'move')} role="presentation" />
          {:else}
            {@const c = circleOf(gaugeOf(index), index === -1)}
            {@const n = needleEnd(c, index === -1 ? preview.gauge_needle : readOf(item!.key)?.gauge_needle)}
            <circle cx={c.x} cy={c.y} r={c.r} class="thing" class:selected={selected === index} onpointerdown={(e) => start(e, index, 'move')} role="presentation" />
            {#if selected === index}
              {#each gaugeOf(index).marks ?? [] as m, k (k)}
                {@const t = tick(c, m)}
                <line x1={t.x1} y1={t.y1} x2={t.x2} y2={t.y2} class="mark" class:first={k === 0} />
              {/each}
            {/if}
            {#if n}<line x1={c.x} y1={c.y} x2={n.x} y2={n.y} class="needle" />{/if}
          {/if}
        {/each}
      </svg>
      {#each things as index (index)}
        {@const item = index >= 0 ? reading.items[index] : null}
        {#if item && item.display !== 'gauge' && item.box}
          <span class="label" style:left={pctX(item.box.x + item.box.w / 2)} style:top={pctY(item.box.y)}>{nameOf(index)}</span>
          <span class="handle" style:left={pctX(item.box.x + item.box.w)} style:top={pctY(item.box.y + item.box.h)}
            onpointerdown={(e) => start(e, index, 'size')} title="Drag to size it" role="presentation" data-testid="item-size"></span>
        {:else}
          {@const c = circleOf(gaugeOf(index), index === -1)}
          <span class="label" style:left={pctX(c.x)} style:top={pctY(c.y - c.r)}>{nameOf(index)}</span>
          <span class="handle" style:left={pctX(c.x + c.r)} style:top={pctY(c.y)} onpointerdown={(e) => start(e, index, 'size')}
            title="Drag to size the gauge" role="presentation" data-testid="item-size"></span>
        {/if}
      {/each}
    </div>
    <p class="help">
      {#if tapping === 'marks'}
        Tap the first mark of {nameOf(selected)}'s scale, then the next ones in order (at least the last); type each
        mark's value below.
      {:else if tapping === 'colour'}
        Tap the needle of {nameOf(selected)}.
      {:else}
        The dashed box is the region. Put a gauge's circle on its needle's pivot, as wide as the needle is long; a display's
        box round its digits. Drag to move, drag the handle to size.
      {/if}
    </p>
    <div class="row wrap" style="gap:8px">
      <button class="btn sm" onclick={() => add('gauge')} disabled={reading.items.length >= maxItems} data-testid="item-add-gauge">
        <Icon name="plus" size={14} /> Gauge
      </button>
      <button class="btn sm" onclick={() => add('display')} disabled={reading.items.length >= maxItems} data-testid="item-add-display">
        <Icon name="plus" size={14} /> Display
      </button>
      {#if !things.length}<span class="xsmall faint">More gauges or displays in the same picture? Each gets its own entity.</span>{/if}
    </div>
    {#each things as index (index)}
      {@const item = index >= 0 ? reading.items[index] : null}
      {@const g = gaugeOf(index)}
      {@const isGauge = !item || item.display === 'gauge'}
      {@const read = item ? readOf(item.key) : null}
      <div class="thing-card col" class:selected={selected === index} data-testid="item-card">
        <div class="row wrap head">
          <button class="btn sm ghost name" onclick={() => { selected = selected === index ? -2 : index; tapping = null; }} aria-expanded={selected === index}>
            <Icon name={selected === index ? 'chevron-down' : 'chevron'} size={14} /> <strong>{nameOf(index)}</strong>
          </button>
          <span class="xsmall muted grow" data-testid="item-read">
            {#if item && read?.error}
              <span class="warn-text">{read.error}</span>
            {:else if (item ? read?.off_scale : preview.off_scale)}
              <span class="warn-text">The needle points outside the scale</span>
            {:else if item ? read?.value : preview.value}
              Reads <strong class="mono">{item ? read?.value : preview.value}</strong>
              {item ? item.unit : reading.unit}
            {:else if isGauge && (item ? read?.gauge_needle : preview.gauge_needle) == null && (item ? read : preview)}
              <span class="warn-text">No needle found</span>
            {:else if item && !read}
              Not read yet
            {:else}
              <span class="warn-text">No number found</span>
            {/if}
          </span>
          {#if item}
            <button class="btn sm ghost" onclick={() => remove(index)} aria-label="Remove {nameOf(index)}"><Icon name="trash" size={14} /></button>
          {/if}
        </div>
        {#if selected === index}
          {#if item}
            <div class="grid">
              <label class="field">
                Name
                <input class="input" value={item.name} maxlength="60" oninput={(e) => (reading.items[index] = { ...item, name: e.currentTarget.value })} />
              </label>
              {#if !isGauge}
                <label class="field">
                  Display
                  <select class="input" value={item.display} onchange={(e) => (reading.items[index] = { ...item, display: e.currentTarget.value as ReadingItem['display'] })}>
                    {#each ['auto', 'led', 'lcd'] as const as d (d)}<option value={d}>{READING_DISPLAY_INFO[d]}</option>{/each}
                  </select>
                </label>
              {/if}
              <label class="field">
                Unit
                <input class="input" list="item-units" value={item.unit} oninput={(e) => setUnit(index, e.currentTarget.value)} />
              </label>
              <label class="field">
                Home Assistant type
                <select class="input" value={item.device_class} onchange={(e) => (reading.items[index] = { ...item, device_class: e.currentTarget.value })}>
                  {#each deviceClasses as c (c)}<option value={c}>{c ? c.charAt(0).toUpperCase() + c.slice(1) : 'None'}</option>{/each}
                </select>
              </label>
              <label class="field">
                Digits after the point
                <input class="input" type="number" min={decimalLimits[0]} max={decimalLimits[1]} step="1" value={item.decimals}
                  oninput={(e) => {
                    const n = e.currentTarget.valueAsNumber;
                    if (Number.isInteger(n) && n >= decimalLimits[0] && n <= decimalLimits[1]) reading.items[index] = { ...item, decimals: n };
                  }} />
              </label>
            </div>
          {/if}
          {#if isGauge}
            <div class="col" style="gap:6px">
              <div class="row wrap" style="gap:8px">
                <button class="btn sm" class:primary={tapping === 'marks'} aria-pressed={tapping === 'marks'} onclick={() => startTapping('marks')} data-testid="tap-marks">
                  {tapping === 'marks' ? 'Done' : 'Tap the marks'}
                </button>
                <button class="btn sm" class:primary={tapping === 'colour'} aria-pressed={tapping === 'colour'} onclick={() => startTapping('colour')} data-testid="tap-colour">
                  <span class="swatch" style:background={colourCss(g.colour)}></span> {g.colour ? 'Needle colour' : 'Tap the needle'}
                </button>
                {#if g.colour}<button class="btn sm ghost" onclick={() => setGauge(index, { ...g, colour: null })}>Any colour</button>{/if}
                <button class="btn sm" onclick={() => setGauge(index, { ...g, ccw: !g.ccw })} aria-pressed={!!g.ccw}>
                  {g.ccw ? 'Scale runs anticlockwise' : 'Scale runs clockwise'}
                </button>
              </div>
              {#each g.marks ?? [] as m, k (k)}
                <div class="row mark-row">
                  <span class="xsmall muted mono">{k === 0 ? 'Start' : `Mark ${k + 1}`} · {Math.round(m.angle)}°</span>
                  <input class="input mono" type="number" step="any" value={m.value} aria-label="Value of mark {k + 1}" oninput={(e) => setMark(index, k, e.currentTarget.valueAsNumber)} data-testid="mark-value" />
                  <button class="btn sm ghost" onclick={() => removeMark(index, k)} aria-label="Remove mark {k + 1}"><Icon name="trash" size={14} /></button>
                </div>
              {/each}
              {#if (g.marks ?? []).length < 2}<span class="xsmall warn-text">A scale needs at least two marks.</span>{/if}
              <label class="field" style="max-width:260px">
                Send a new value when it changed by at least
                <input class="input" type="number" min="0" step="any" value={g.min_change ?? ''} placeholder="1 % of the scale"
                  oninput={(e) => setGauge(index, { ...g, min_change: e.currentTarget.value === '' ? null : Math.max(0, e.currentTarget.valueAsNumber) })} />
                <span class="hint">0 sends every change, to catch a pressure surge.</span>
              </label>
            </div>
          {/if}
        {/if}
      </div>
    {/each}
    <datalist id="item-units">{#each GAUGE_UNITS as u (u)}<option value={u}></option>{/each}</datalist>
  </div>
{:else}
  <p class="small muted">The picture to place them on shows here once the region has been read.</p>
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
  .label {
    position: absolute;
    transform: translate(-50%, -115%);
    padding: 0 6px;
    border-radius: var(--radius-pill);
    background: var(--c-accent);
    color: var(--c-accent-ink);
    font: 700 var(--fs-xs) / 1.5 var(--font-sans);
    pointer-events: none;
    white-space: nowrap;
    max-width: 40%;
    overflow: hidden;
    text-overflow: ellipsis;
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
  .thing-card {
    gap: 8px;
    padding: 6px 8px;
    border: 1px solid var(--c-border);
    border-radius: var(--radius-sm);
  }
  .thing-card.selected {
    border-color: var(--c-accent-line);
  }
  .head {
    gap: 8px;
    align-items: center;
  }
  .name {
    min-width: 0;
  }
  .grow {
    flex: 1 1 8em;
  }
  .grid {
    display: grid;
    grid-template-columns: repeat(3, minmax(0, 1fr));
    gap: var(--space-2);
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
  @media (max-width: 760px) {
    .grid {
      grid-template-columns: minmax(0, 1fr);
    }
  }
</style>
