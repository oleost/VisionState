<script lang="ts">
  // What else a reading sensor reads in its picture (docs/READINGS_PLAN.md §8), and where its own gauge is
  // (docs/GAUGE_PLAN.md): placed on the meter face or panel round its region, straightened the way the
  // region is read (the backend's imaging.meter_face), like the pointer dials in DialsEditor. Each item is a
  // box, its own region, of any type — a display, a counter (with pointer dials of its own), a turning dial or
  // a gauge (the circle inside a square box, on its needle's pivot and as wide as the needle is long) — set up
  // with the same editors as the sensor's own reading. Drag one to move it, its handle to size it. A gauge's
  // scale is set by tapping its marks, and its needle's colour by tapping the needle. Mouse and touch.
  import { app } from '../app.svelte';
  import type { Gauge, GaugeMark, ItemRead, PlaneBox, ReadPreview, ReadingItem, ReadingSettings } from '../types';
  import { DISPLAY_ITEM_NEW, GAUGE_NEW } from '../ui';
  import { extraDigits, readingUnit, valueDecimals } from '../reading';
  import DialsEditor from './DialsEditor.svelte';
  import Icon from './Icon.svelte';
  import ReadingEditor from './ReadingEditor.svelte';
  import ReadingParams from './ReadingParams.svelte';

  type Circle = { x: number; y: number; r: number };
  // What is dragged: the sensor's own gauge (index -1) or an item; its body or its handle.
  type Drag = { mode: 'move' | 'size'; index: number; start: [number, number]; circle?: Circle; box?: PlaneBox };
  type Tapping = 'marks' | 'colour' | null;
  type Kind = 'gauge' | 'display' | 'counter' | 'dial';

  let {
    preview,
    reading = $bindable(),
    sourceType,
    source,
    threshold = null,
    intervalS = null,
  }: {
    preview: ReadPreview | null;
    reading: ReadingSettings;
    sourceType: string;
    source: string;
    /** The sensor's threshold and check interval (Settings; the wizard has the defaults). */
    threshold?: number | null;
    intervalS?: number | null;
  } = $props();

  const limits = $derived(app.config!.reading_dials);
  const maxItems = $derived(app.config?.reading_max_items ?? 12);
  const box = $derived(preview?.face_box ?? null);
  const regionWidth = $derived(preview?.region_width ?? 1);
  const ownGauge = $derived(reading.display === 'gauge');
  const sensorThreshold = $derived(threshold ?? app.config!.sensor_defaults.threshold);
  const interval = $derived(intervalS ?? app.config!.sensor_defaults.interval_s);

  let surface = $state<HTMLDivElement>();
  let picture = $state<HTMLImageElement>();
  let drag: Drag | null = null;
  // The sensor's own gauge (-1) or an item: the one whose card is open.
  let selected = $state(-2);
  let tapping = $state<Tapping>(null);
  let fresh = false; // tapping marks starts the scale over with the first tap
  // A counter item's card shows its pointer dials on its own face instead of its settings.
  let itemDials = $state(false);

  const round = (n: number) => Math.round(n * 1e4) / 1e4;
  const clamp = (n: number, lo: number, hi: number) => Math.min(hi, Math.max(lo, n));
  /** A gauge and a turning dial are round: the circle inside a square box. */
  const isRound = (item: ReadingItem) => item.display === 'gauge' || item.display === 'dial';

  function planePoint(e: PointerEvent): [number, number] {
    const r = surface!.getBoundingClientRect();
    const [x0, y0, x1, y1] = box!;
    return [x0 + ((e.clientX - r.left) / r.width) * (x1 - x0), y0 + ((e.clientY - r.top) / r.height) * (y1 - y0)];
  }

  /** The circle inside the region: where the sensor's own gauge is until it is placed (dials.gauge_circle). */
  const inside = (): Circle => ({ x: regionWidth / 2, y: 0.5, r: Math.min(regionWidth, 1) / 2 });
  /** The sensor's own gauge (index -1), or the circle inside a round item's box. */
  function circleOf(index: number): Circle {
    if (index >= 0) {
      const b = reading.items[index].box;
      return { x: b.x + b.w / 2, y: b.y + b.h / 2, r: Math.min(b.w, b.h) / 2 };
    }
    const g = reading.gauge;
    return g && g.x != null && g.y != null && g.r != null ? { x: g.x, y: g.y, r: g.r } : inside();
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

  /** A box kept on the face; a round item's square. */
  function keptBox(b: PlaneBox, square = false): PlaneBox {
    const [x0, y0, x1, y1] = box!;
    let w = clamp(b.w, 0.1, x1 - x0);
    let h = clamp(b.h, 0.1, y1 - y0);
    if (square) w = h = Math.min(Math.max(w, h), x1 - x0, y1 - y0);
    return { x: round(clamp(b.x, x0, x1 - w)), y: round(clamp(b.y, y0, y1 - h)), w: round(w), h: round(h) };
  }

  function gaugeOf(index: number): Gauge {
    return index === -1 ? (reading.gauge ?? {}) : (reading.items[index].gauge ?? {});
  }

  function setGauge(index: number, g: Gauge) {
    if (index === -1) reading.gauge = g;
    else reading.items[index] = { ...reading.items[index], gauge: g };
  }

  function select(index: number) {
    if (selected !== index) {
      tapping = null;
      itemDials = false;
    }
    selected = index;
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
    select(index);
    drag =
      index >= 0
        ? { mode, index, start: planePoint(e), box: { ...reading.items[index].box } }
        : { mode, index, start: planePoint(e), circle: circleOf(-1) };
  }

  function move(e: PointerEvent) {
    if (!drag) return;
    const p = planePoint(e);
    const [dx, dy] = [p[0] - drag.start[0], p[1] - drag.start[1]];
    if (drag.box) {
      const b = drag.box;
      const item = reading.items[drag.index];
      const round = isRound(item);
      // A round one sizes from its centre's side: its square grows with the larger move.
      const grow = round ? Math.max(dx, dy) : 0;
      const next =
        drag.mode === 'move' ? { ...b, x: b.x + dx, y: b.y + dy } : round ? { ...b, w: b.w + grow, h: b.h + grow } : { ...b, w: b.w + dx, h: b.h + dy };
      reading.items[drag.index] = { ...item, box: keptBox(next, round) };
      return;
    }
    const c = drag.circle!;
    const next = drag.mode === 'move' ? { ...c, x: c.x + dx, y: c.y + dy } : { ...c, r: Math.hypot(p[0] - c.x, p[1] - c.y) };
    setGauge(-1, { ...gaugeOf(-1), ...keptCircle(next) });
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
    const c = circleOf(selected);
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

  const KIND_NAMES: Record<Kind, string> = { gauge: 'Gauge', display: 'Display', counter: 'Counter', dial: 'Turning dial' };

  /** A new item beside the region, or beside the last item: the reading defaults, as the type it is. */
  function add(kind: Kind) {
    if (!box || reading.items.length >= maxItems) return;
    const { items: _items, ...defaults } = $state.snapshot(app.config!.reading_defaults);
    const key = newKey(kind);
    const count = reading.items.filter((i) => kindOf(i) === kind).length + 1;
    const last = reading.items.at(-1);
    const right = last ? last.box.x + last.box.w + 0.6 : regionWidth + 0.6;
    const side = 2 * GAUGE_NEW.radius;
    const place: Record<Kind, PlaneBox> = {
      gauge: { x: right, y: 0.5 - GAUGE_NEW.radius, w: side, h: side },
      dial: { x: right, y: 0.5 - GAUGE_NEW.radius, w: side, h: side },
      display: { x: right, y: 0.2, ...DISPLAY_ITEM_NEW },
      counter: { x: right, y: 0.2, w: DISPLAY_ITEM_NEW.w * 1.5, h: DISPLAY_ITEM_NEW.h },
    };
    const type: Record<Kind, Partial<ReadingItem>> = {
      gauge: { display: 'gauge', mode: 'value', decimals: 1, gauge: { marks: GAUGE_NEW.marks.map((m) => ({ ...m })) } },
      dial: { display: 'dial', mode: 'flow' },
      display: { mode: 'value' },
      counter: { display: 'counter', mode: 'counter', counter_reader: 'wheels' },
    };
    const item: ReadingItem = {
      ...defaults,
      straighten: true,
      ...type[kind],
      key,
      name: `${KIND_NAMES[kind]} ${count}`,
      box: keptBox(place[kind], kind === 'gauge' || kind === 'dial'),
      threshold: null,
    };
    reading.items = [...reading.items, item];
    select(reading.items.length - 1);
  }

  function kindOf(item: ReadingItem): Kind {
    return item.display === 'gauge' || item.display === 'dial' || item.display === 'counter' ? item.display : 'display';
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

  // An item turned into a gauge or a turning dial (its type chosen in its card) gets a square box.
  $effect(() => {
    if (!box) return;
    reading.items.forEach((item, i) => {
      if (isRound(item) && item.box.w !== item.box.h) reading.items[i] = { ...item, box: keptBox(item.box, true) };
    });
  });

  const readOf = (key: string): ItemRead | undefined => preview?.items?.find((r) => r.key === key);
  /** A counter item's read, as the preview its pointer dials are placed on (its own face). */
  const dialsPreview = (read: ItemRead | null | undefined): ReadPreview | null =>
    read?.face ? ({ ...read, image: '', read_image: read.read_image ?? '', dials: read.dials ?? [] } as unknown as ReadPreview) : null;

  /** Where a needle points, drawn from the pivot. */
  function needleEnd(c: Circle, angle: number | null | undefined) {
    if (angle == null) return null;
    const a = (angle * Math.PI) / 180;
    return { x: c.x + Math.sin(a) * c.r, y: c.y - Math.cos(a) * c.r };
  }

  /** A turning dial's needle: its position is a tenth of a turn per unit (0–10). */
  const dialAngle = (position: number | null | undefined) => (position == null ? null : position * 36);

  /** A mark's tick on the circle. */
  function tick(c: Circle, m: GaugeMark) {
    const a = (m.angle * Math.PI) / 180;
    return { x1: c.x + Math.sin(a) * c.r * 0.82, y1: c.y - Math.cos(a) * c.r * 0.82, x2: c.x + Math.sin(a) * c.r * 1.08, y2: c.y - Math.cos(a) * c.r * 1.08 };
  }

  const pctX = (x: number) => `${((x - box![0]) / (box![2] - box![0])) * 100}%`;
  const pctY = (y: number) => `${((y - box![1]) / (box![3] - box![1])) * 100}%`;
  const colourCss = (c: [number, number, number] | null | undefined) => (c ? `rgb(${c[0]}, ${c[1]}, ${c[2]})` : 'transparent');
  const nameOf = (index: number) => (index === -1 ? 'This gauge' : reading.items[index]?.name || reading.items[index]?.key);
  const itemThreshold = (item: ReadingItem) => item.threshold ?? (item.display === 'gauge' ? app.config!.gauge_threshold : sensorThreshold);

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
          {#if item && !isRound(item)}
            <rect x={item.box.x} y={item.box.y} width={item.box.w} height={item.box.h} class="thing" class:selected={selected === index}
              onpointerdown={(e) => start(e, index, 'move')} role="presentation" />
          {:else}
            {@const c = circleOf(index)}
            {@const read = item ? readOf(item.key) : null}
            {@const n = needleEnd(c, !item ? preview.gauge_needle : item.display === 'dial' ? dialAngle(read?.needle) : read?.gauge_needle)}
            <circle cx={c.x} cy={c.y} r={c.r} class="thing" class:selected={selected === index} onpointerdown={(e) => start(e, index, 'move')} role="presentation" />
            {#if selected === index && (!item || item.display === 'gauge')}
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
        {#if item && !isRound(item)}
          <span class="label" style:left={pctX(item.box.x + item.box.w / 2)} style:top={pctY(item.box.y)}>{nameOf(index)}</span>
          <span class="handle" style:left={pctX(item.box.x + item.box.w)} style:top={pctY(item.box.y + item.box.h)}
            onpointerdown={(e) => start(e, index, 'size')} title="Drag to size it" role="presentation" data-testid="item-size"></span>
        {:else}
          {@const c = circleOf(index)}
          <span class="label" style:left={pctX(c.x)} style:top={pctY(c.y - c.r)}>{nameOf(index)}</span>
          <span class="handle" style:left={pctX(item ? item.box.x + item.box.w : c.x + c.r)} style:top={pctY(item ? item.box.y + item.box.h : c.y)}
            onpointerdown={(e) => start(e, index, 'size')} title="Drag to size it" role="presentation" data-testid="item-size"></span>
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
        The dashed box is the region. Put a gauge's circle on its needle's pivot, as wide as the needle is long; a turning
        dial's round the dial; a display's or counter's box round its digits. Drag to move, drag the handle to size.
      {/if}
    </p>
    <div class="row wrap" style="gap:8px">
      {#each ['gauge', 'display', 'counter', 'dial'] as const as kind (kind)}
        <button class="btn sm" onclick={() => add(kind)} disabled={reading.items.length >= maxItems} data-testid="item-add-{kind}">
          <Icon name="plus" size={14} /> {KIND_NAMES[kind]}
        </button>
      {/each}
      {#if !things.length}<span class="xsmall faint">More to read in the same picture? Each gets its own entities.</span>{/if}
    </div>
    <p class="xsmall faint" style="margin:0" data-testid="dials-or-items">
      A small dial that gives a counter more decimals (×0.1, ×0.01 …) belongs to the counter: add it under its
      <em>Dials</em>. A turning dial here is a reading of its own (a flow), never added to the counter; one dial can be both.
    </p>
    {#each things as index (index)}
      {@const item = index >= 0 ? reading.items[index] : null}
      {@const g = gaugeOf(index)}
      {@const isGauge = !item || item.display === 'gauge'}
      {@const read = item ? readOf(item.key) : null}
      <div class="thing-card col" class:selected={selected === index} data-testid="item-card">
        <div class="row wrap head">
          <button class="btn sm ghost name" onclick={() => (selected === index ? (selected = -2) : select(index))} aria-expanded={selected === index}>
            <Icon name={selected === index ? 'chevron-down' : 'chevron'} size={14} /> <strong>{nameOf(index)}</strong>
          </button>
          <span class="xsmall muted grow" data-testid="item-read">
            {#if item && read?.error}
              <span class="warn-text">{read.error}</span>
            {:else if (item ? read?.off_scale : preview.off_scale)}
              <span class="warn-text">The needle points outside the scale</span>
            {:else if item?.display === 'dial'}
              {#if read?.needle != null}Needle at <strong class="mono">{read.needle.toFixed(1)}</strong> of 10{:else if read}<span class="warn-text">No needle found</span>{:else}Not read yet{/if}
            {:else if item && read?.wrong_digit_count}
              <span class="warn-text">Read {read.text.length} digits: make the box cover the {item.digits + extraDigits(item)} wheels</span>
            {:else if item ? read?.value : preview.value}
              Reads <strong class="mono">{item ? read?.value : preview.value}</strong>
              {item ? readingUnit(item) : reading.unit}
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
            {@const canDial = item.display === 'counter' && item.counter_reader === 'wheels'}
            <label class="field" style="max-width:360px">
              Name
              <input class="input" value={item.name} maxlength="60" oninput={(e) => (reading.items[index] = { ...item, name: e.currentTarget.value })} />
            </label>
            {#if canDial}
              <div class="row wrap" style="gap:8px" role="group" aria-label="What the card edits">
                <button class="btn sm" class:primary={!itemDials} aria-pressed={!itemDials} onclick={() => (itemDials = false)}>Settings</button>
                <button class="btn sm" class:primary={itemDials} aria-pressed={itemDials} onclick={() => (itemDials = true)} data-testid="item-edit-dials">
                  Dials{item.dials.length ? ` (${item.dials.length})` : ''}
                </button>
              </div>
            {/if}
            {#if canDial && itemDials}
              <p class="small muted">
                The small dials beside its wheels (×0.1, ×0.01 …), placed on its own face, straightened the way it is read.
              </p>
              <DialsEditor preview={dialsPreview(read)} bind:dials={reading.items[index].dials} decimals={item.decimals} />
            {:else}
              <ReadingEditor bind:value={reading.items[index]} seen={read?.text} {sourceType} {source} roi={read?.roi ?? null} item />
              <ReadingParams
                bind:threshold={() => itemThreshold(item), (v) => (reading.items[index] = { ...reading.items[index], threshold: v })}
                bind:maxStep={reading.items[index].max_step}
                bind:changeLimit={reading.items[index].change_limit}
                bind:maxRate={reading.items[index].max_rate}
                bind:spotRate={reading.items[index].spot_rate}
                bind:rateWindow={reading.items[index].rate_window_min}
                bind:flowWindow={reading.items[index].flow_window_s}
                mode={item.mode}
                unit={item.unit}
                decimals={valueDecimals(item)}
                hasDials={extraDigits(item) > 0}
                intervalS={interval}
              />
            {/if}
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
