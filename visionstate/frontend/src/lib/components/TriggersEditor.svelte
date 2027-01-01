<script lang="ts">
  // "When to check": interval (can be off), trigger entities (optionally only one state of each)
  // with follow-up burst, and optional change detection. The light is with the camera (LightEditor).
  // Defaults and limits come from the backend (GET /config → trigger_defaults / trigger_limits).
  import { app } from '../app.svelte';
  import { pct } from '../format';
  import type { Triggers } from '../types';
  import EntityPicker from './EntityPicker.svelte';

  let {
    triggers = $bindable(),
    interval_s = $bindable(),
    liveScore = null,
    turning = false,
    readings = false,
  }: {
    triggers: Triggers;
    interval_s: number;
    liveScore?: number | null;
    turning?: boolean;
    /** A reading sensor: it can take another picture after a rejected reading. */
    readings?: boolean;
  } = $props();

  const limits = $derived(app.config?.trigger_limits);
  const intervalLimits = $derived(app.config?.sensor_limits.interval_s);
  const maxEntities = $derived(app.config?.trigger_max_entities ?? 20);
  // A turning dial checks this often while it moves, triggers or not.
  const burstUsed = $derived(turning || triggers.entities.length > 0 || triggers.change_detection);
</script>

{#if limits && intervalLimits}
  <div class="col triggers">
    <div class="block">
      <div class="line">
        <label class="check">
          <input type="checkbox" bind:checked={triggers.regular} aria-label="Regular check" />
          <span class="col" style="gap:2px">
            <strong>Regular check</strong>
            <span class="xsmall faint">
              {#if triggers.regular}
                The safety net, counted from the last check — so it rarely runs when triggers are frequent.
              {:else}
                Off: only checks when triggered, once after start-up and with the <em>check now</em> button in Home Assistant.
              {/if}
            </span>
          </span>
        </label>
        {#if triggers.regular}
          <span class="row"
            ><span class="small muted">every</span>
            <input
              class="input sm num"
              type="number"
              min={intervalLimits[0]}
              max={intervalLimits[1]}
              step="1"
              bind:value={interval_s}
              aria-label="Seconds between regular checks"
            /> s</span
          >
        {/if}
      </div>
    </div>

    <div class="block col">
      <span class="col" style="gap:2px">
        <strong>Check when these change</strong>
        <span class="xsmall faint">
          Motion sensors, door contacts, the garage opener… Any state change starts a check — or only one state,
          for example <span class="mono">on</span>.
        </span>
      </span>
      <EntityPicker bind:value={triggers.entities} bind:states={triggers.only_states} max={maxEntities} />
    </div>

    <div class="block col">
      <label class="check">
        <input type="checkbox" bind:checked={triggers.change_detection} />
        <span class="col" style="gap:2px">
          <strong>Detect changes in the image</strong>
          <span class="xsmall faint">Compares the region often and only runs the AI when it changed. No motion sensor needed.</span>
        </span>
      </label>
      {#if triggers.change_detection}
        <label class="line sub">
          <span class="small">Compare the region every</span>
          <span class="row"
            ><input
              class="input sm num"
              type="number"
              min={limits.change_interval_s[0]}
              max={limits.change_interval_s[1]}
              step="0.5"
              bind:value={triggers.change_interval_s}
            /> s</span
          >
        </label>
        <label class="line sub">
          <span class="col" style="gap:2px">
            <span class="small">React when this much of the region changes</span>
            <span class="xsmall faint">
              {#if liveScore !== null}Changed just now: <span class="mono">{pct(liveScore, 1)}</span> — keep the threshold above what changes when nothing happens.{:else}Save and wait a moment to see the measured change here.{/if}
            </span>
          </span>
          <span class="row"
            ><input
              class="input sm num"
              type="number"
              min={limits.change_share[0] * 100}
              max={limits.change_share[1] * 100}
              step="0.1"
              value={+(triggers.change_share * 100).toFixed(1)}
              oninput={(e) => (triggers.change_share = Number(e.currentTarget.value) / 100)}
            /> %</span
          >
        </label>
      {/if}
    </div>

    <div class="block col" class:dim={!burstUsed}>
      <span class="col" style="gap:2px">
        <strong>{turning ? 'While it turns' : 'After a trigger'}</strong>
        <span class="xsmall faint">
          {#if turning}
            The dial is read this often while the needle moves (or after a trigger), until it has stood still for
            this long.
          {:else}
            Keep checking for a while to catch both the movement and the final state.
          {/if}
        </span>
      </span>
      <div class="row wrap small">
        <!-- Each value stays with its unit when the line wraps on a phone. -->
        <span class="row group">check every
        <input
          class="input sm num"
          type="number"
          min={limits.burst_interval_s[0]}
          max={limits.burst_interval_s[1]}
          step="0.5"
          bind:value={triggers.burst_interval_s}
          aria-label="Seconds between checks after a trigger"
        /> s</span>
        <span class="row group">for
        <input
          class="input sm num"
          type="number"
          min={limits.burst_duration_s[0]}
          max={limits.burst_duration_s[1]}
          step="5"
          bind:value={triggers.burst_duration_s}
          aria-label="How long to keep checking after a trigger"
        /> s</span>
      </div>
    </div>

    {#if readings && !turning}
      <div class="block col">
        <label class="check">
          <input type="checkbox" bind:checked={triggers.retry_rejected} data-testid="retry-rejected" />
          <span class="col" style="gap:2px">
            <strong>Take another picture when a reading is rejected</strong>
            <span class="xsmall faint">
              Once, instead of waiting for the next check. Helps when glare, mist on the glass or a turning wheel
              spoils a single picture.
            </span>
          </span>
        </label>
        {#if triggers.retry_rejected}
          <label class="line sub">
            <span class="small">Wait before the other picture</span>
            <span class="row"
              ><input
                class="input sm num"
                type="number"
                min={limits.retry_after_s[0]}
                max={limits.retry_after_s[1]}
                step="5"
                bind:value={triggers.retry_after_s}
              /> s</span
            >
          </label>
        {/if}
      </div>
    {/if}
  </div>
{/if}

<style>
  .group {
    gap: var(--space-2);
  }
  .triggers {
    gap: 0;
  }
  .block {
    padding: var(--space-3) 0;
    border-top: 1px solid var(--c-border);
  }
  .block:first-child {
    border-top: none;
    padding-top: 0;
  }
  .line {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: var(--space-4);
    color: var(--c-text-2);
  }
  .sub {
    padding-left: 26px;
  }
  .check {
    display: flex;
    gap: var(--space-2);
    align-items: flex-start;
  }
  .check input {
    margin-top: 3px;
  }
  .dim {
    opacity: 0.55;
  }
</style>
