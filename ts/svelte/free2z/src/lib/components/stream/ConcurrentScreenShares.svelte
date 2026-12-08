<script lang="ts">
  import type RealtimeKitClient from "@cloudflare/realtimekit";
  import { onDestroy, onMount } from "svelte";
  import { t } from "$lib/i18n";
  import {
    collectScreenShares,
    observeScreenShares,
    limitScreenShares,
  } from "$lib/utils/concurrent-screen-shares";

  export let meeting: RealtimeKitClient;
  let shares = [] as ReturnType<typeof collectScreenShares>;
  let selectedId = "";
  let disposed = false;
  let stopListening = () => {};
  const MAX_SHARES = 4;

  function participants() {
    const joined = meeting.participants?.joined;
    // Some lightweight integrations intentionally expose no participant map.
    // In that case there are no discoverable remote shares to render.
    return [
      ...(typeof joined?.values === "function" ? joined.values() : []),
      ...(meeting.self ? [meeting.self] : []),
    ];
  }

  function refresh() {
    if (disposed) return;
    const all = limitScreenShares(
      collectScreenShares(participants()),
      MAX_SHARES,
    );
    shares = all;
    if (!all.some((share) => share.id === selectedId))
      selectedId = all[0]?.id ?? "";
  }

  onMount(() => {
    stopListening = observeScreenShares(meeting, refresh);
  });

  onDestroy(() => {
    disposed = true;
    stopListening();
  });
</script>

{#if shares.length}
  <section
    class="flex max-h-72 min-h-0 flex-col gap-2 overflow-auto"
    aria-label={t("live.screenShares.title", "Shared screens")}
    data-testid="concurrent-screen-shares"
  >
    <div
      class="flex flex-wrap gap-2"
      aria-label={t("live.screenShares.choose", "Choose a shared screen")}
    >
      {#each shares as share (share.id)}
        <button
          type="button"
          aria-pressed={selectedId === share.id}
          class="cursor-pointer rounded px-3 py-2 text-sm focus-visible:outline focus-visible:outline-2"
          onclick={() => (selectedId = share.id)}
        >
          {share.id === meeting.self.id
            ? t("live.screenShares.you", "You")
            : share.label}
        </button>
      {/each}
    </div>
    <div
      class="grid min-h-0 grid-cols-1 gap-2 md:grid-cols-2"
      data-testid="screen-share-grid"
    >
      {#each shares as share (share.id)}
        <div
          class="relative min-h-40 overflow-hidden rounded bg-black {selectedId ===
          share.id
            ? 'ring-2 ring-primary'
            : ''}"
          aria-label={`Screen shared by ${share.label}`}
        >
          <!-- @ts-ignore RealtimeKit custom element supports self and remote peers. -->
          <rtk-screenshare-view
            {meeting}
            participant={share.id === meeting.self.id
              ? meeting.self
              : meeting.participants.joined.get(share.id)}
            size="lg"
            class="h-full w-full"
          ></rtk-screenshare-view>
          <span
            class="absolute bottom-2 left-2 rounded bg-black/75 px-2 py-1 text-sm text-white"
          >
            {share.label}
          </span>
        </div>
      {/each}
    </div>
  </section>
{/if}
