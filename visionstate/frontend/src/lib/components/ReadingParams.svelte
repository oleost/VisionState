<script lang="ts">
  // When a reading sensor (or one of its items: no debounce of its own) accepts a value. Limits come from the
  // backend config.
  import { app } from '../app.svelte';
  import type { ChangeLimit, CounterLimit, ReadingMode } from '../types';

  let {
    threshold = $bindable(),
    debounce = $bindable(),
    maxStep = $bindable(),
    changeLimit = $bindable(),
    maxRate = $bindable(),
    spotRate = $bindable(),
    rateWindow = $bindable(),
    flowWindow = $bindable(),
    mode,
    unit,
    decimals,
    hasDials = false,
    intervalS,
    limit = null,
  }: {
    threshold: number;
    /** The sensor's (an item has none of its own: not shown). */
    debounce?: number;
    maxStep: number;
    changeLimit: ChangeLimit;
    maxRate: number;
    spotRate: number;
    rateWindow: number;
    /** A turning dial: the flow over this many seconds. */
    flowWindow: number;
    mode: ReadingMode;
    unit: string;
    /** Of the whole value (settings.value_decimals). */
    decimals: number;
    hasDials?: boolean;
    intervalS: number;
    /** What the counter's limit learned so far (from the sensor's view). */
    limit?: CounterLimit | null;
  } = $props();

  const limits = $derived(app.config?.sensor_limits);
  const stepLimits = $derived(app.config?.reading_limits.max_step ?? [0, 1e9]);
  const rateLimits = $derived(app.config?.reading_limits.max_rate ?? [0, 1e9]);
  const amount = (n: number) => `${Number(n.toPrecision(3))}${unit ? ` ${unit}` : ''}`;
  const round = (n: number) => Number(n.toPrecision(6));
  // The standard limit: steps of the last digit a minute, per hour or per check.
  const standardSteps = $derived(
    (hasDials ? app.config?.counter_standard_steps_per_min_dials : app.config?.counter_standard_steps_per_min) ?? 0,
  );
  const standardRate = $derived(round(standardSteps * 10 ** -decimals * 60));
  // Per check: in steps of the last digit, at least one.
  const standardStep = $derived(round(Math.max(1, Math.round((standardRate * intervalS) / 3600 / 10 ** -decimals)) * 10 ** -decimals));
  const learnedRate = $derived(changeLimit === 'auto' ? (limit?.rate ?? null) : null);
  const limitHint = $derived.by(() => {
    if (changeLimit === 'off') return 'Only a counter that reads lower than before is rejected.';
    if (changeLimit === 'fixed') return 'Time the app was away (or the readings unsure) allows more.';
    if (changeLimit === 'step') return 'The same for every reading, however long the app was away.';
    if (limit?.per_hour != null && limit.per_day != null)
      return `Learned from ${limit.days} days: up to ${amount(limit.per_hour)} an hour and ${amount(limit.per_day)} a day on a busy day, with room to spare.`;
    if (!limit) return 'Learned from its own readings; the rate below until then.';
    return `Learning from its readings: ${limit.days} of ${limit.needed} days. The rate below until then.`;
  });
  // A limit chosen without a value of its own starts at the standard one (0 would be no limit).
  function chooseLimit(value: ChangeLimit) {
    changeLimit = value;
    if (value === 'fixed' && !maxRate) maxRate = learnedRate ?? standardRate;
    if (value === 'step' && !maxStep) maxStep = standardStep;
  }
  const spotLimits = $derived(app.config?.reading_limits.spot_rate ?? [0, 1]);
  const windowLimits = $derived(app.config?.reading_limits.rate_window_min ?? [1, 1440]);
  const flowLimits = $derived(app.config?.reading_limits.flow_window_s ?? [10, 3600]);
  const flow = $derived(mode === 'flow');
</script>

{#if limits}
  <div class="col params">
    <label class="line">
      <span>{flow ? 'Count a needle when the reader is at least' : 'Accept a reading when the reader is at least'}</span>
      <span class="row"
        ><input
          class="input sm num"
          type="number"
          min={limits.threshold[0] * 100}
          max={limits.threshold[1] * 100}
          step="5"
          value={Math.round(threshold * 100)}
          oninput={(e) => (threshold = Number(e.currentTarget.value) / 100)}
        /> % sure</span
      >
    </label>
    {#if !flow && debounce !== undefined}
    <label class="line">
      <span>Publish a new value after this many equal readings in a row</span>
      <span class="row"
        ><input class="input sm num" type="number" min={limits.debounce[0]} max={limits.debounce[1]} step="1" bind:value={debounce} /></span
      >
    </label>
    {/if}
    {#if flow}
      <label class="line">
        <span class="col" style="gap:2px">
          <span>Flow over the last</span>
          <span class="xsmall faint">Shorter follows an appliance turning on and off more closely; longer is steadier.</span>
        </span>
        <span class="row"
          ><input
            class="input sm num"
            type="number"
            min={flowLimits[0]}
            max={flowLimits[1]}
            step="5"
            bind:value={flowWindow}
            aria-label="Flow over the last seconds"
          /> s</span
        >
      </label>
    {:else if mode === 'counter'}
      <label class="line">
        <span class="col" style="gap:2px">
          <span>Limit how fast the counter may go up</span>
          <span class="xsmall faint">{limitHint}</span>
        </span>
        <select
          class="input sm"
          value={changeLimit}
          onchange={(e) => chooseLimit(e.currentTarget.value as ChangeLimit)}
          aria-label="Limit how fast the counter may go up"
        >
          <option value="auto">Learn it</option>
          <option value="fixed">Fixed rate</option>
          <option value="step">Fixed per reading</option>
          <option value="off">No limit</option>
        </select>
      </label>
      {#if changeLimit === 'auto' || changeLimit === 'fixed'}
        <label class="line">
          <span>Reject a reading that goes up faster than</span>
          <span class="row"
            ><input
              class="input sm num"
              type="number"
              min={rateLimits[0]}
              max={rateLimits[1]}
              step="any"
              value={learnedRate != null ? round(learnedRate) : changeLimit === 'auto' ? maxRate || standardRate : maxRate}
              disabled={learnedRate != null}
              oninput={(e) => (maxRate = Number(e.currentTarget.value))}
              aria-label="Largest rise per hour"
            />
            {unit ? `${unit}/h` : 'per hour'}</span
          >
        </label>
      {:else if changeLimit === 'step'}
        <label class="line">
          <span>Reject a reading that goes up more than</span>
          <span class="row"
            ><input
              class="input sm num"
              type="number"
              min={stepLimits[0]}
              max={stepLimits[1]}
              step="any"
              bind:value={maxStep}
              aria-label="Largest rise per reading"
            />
            {unit}</span
          >
        </label>
      {/if}
    {:else}
      <label class="line">
        <span>Reject a reading that changes more than (0 = no limit)</span>
        <span class="row"
          ><input class="input sm num" type="number" min={stepLimits[0]} max={stepLimits[1]} step="any" bind:value={maxStep} />
          {mode === 'time_left' ? 'min' : unit}</span
        >
      </label>
    {/if}
    <label class="line">
      <span class="col" style="gap:2px">
        <span>Spot-check accepted readings</span>
        <span class="xsmall faint">This share goes to the review queue too, to find misreads that passed every check.</span>
      </span>
      <span class="row"
        ><input
          class="input sm num"
          type="number"
          min={spotLimits[0] * 100}
          max={spotLimits[1] * 100}
          step="1"
          value={Math.round(spotRate * 100)}
          oninput={(e) => (spotRate = Number(e.currentTarget.value) / 100)}
          aria-label="Share of accepted readings to spot-check"
        /> %</span
      >
    </label>
    {#if mode === 'counter'}
      <label class="line">
        <span class="col" style="gap:2px">
          <span>Rate over the last</span>
          <span class="xsmall faint">For the <em>Rate</em> entity in Home Assistant (off there until you turn it on), e.g. to spot a leak.</span>
        </span>
        <span class="row"
          ><input
            class="input sm num"
            type="number"
            min={windowLimits[0]}
            max={windowLimits[1]}
            step="1"
            bind:value={rateWindow}
            aria-label="Rate over the last minutes"
          /> min</span
        >
      </label>
    {/if}
    <p class="xsmall muted">
      {#if flow}A needle that is not found, or jumps and is not where the next reading puts it, is not counted; such
        readings are listed in the history and wait in the review queue. The flow is the turns counted in the time above.
      {:else}
      Rejected readings keep the last value; every one of them is listed in the history and waits in the review queue.{/if}
      {#if mode === 'counter'}A counter that reads lower than before is always rejected. Readings over the limit are
        accepted when several in a row agree — unless the jump looks like one misread digit; those wait for your answer.{/if}
    </p>
  </div>
{/if}

<style>
  .params {
    gap: var(--space-3);
  }
  .line {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: var(--space-4);
    font-size: var(--fs-base);
    color: var(--c-text-2);
  }
</style>
