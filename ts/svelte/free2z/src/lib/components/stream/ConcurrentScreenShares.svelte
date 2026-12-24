<script lang="ts">
  import type RealtimeKitClient from "@cloudflare/realtimekit";
  import { onDestroy, onMount } from "svelte";
  import { t } from "$lib/i18n";
  import {
    collectScreenShares,
    deviceCanScreenShare,
    performScreenShare,
    pickVisibleScreenShares,
    screenShareControl,
    screenShareJoined,
    screenShareNotices,
    type ScreenShareItem,
    type ScreenShareNotice,
  } from "$lib/utils/concurrent-screen-shares";

  export let meeting: RealtimeKitClient;
  let allShares = [] as ScreenShareItem[];
  let shares = [] as ScreenShareItem[];
  let notices = [] as ScreenShareNotice[];
  let unsupportedDismissed = false;
  let selectedId = "";
  let error = "";
  let rejection = "";
  let showStart = false;
  let showStop = false;
  let showAnother = false;
  let showOneScreen = false;
  let busy = false;
  let revision = 0;
  let disposed = false;
  const owned = new Set<string>();
  const pending = new Map<string, number>();
  let generation = 0;
  let stopListening = () => {};
  const MAX_SHARES = 4;
  function alreadySubscribed(id: string) {
    return Boolean(
      meeting.participants.joined?.get?.(id)?.manualProducerConfig
        ?.screenshareVideo,
    );
  }

  function participants() {
    const joined = meeting.participants?.joined;
    // Some lightweight integrations intentionally expose no participant map.
    // In that case there are no discoverable remote shares to render.
    return [
      ...(typeof joined?.values === "function" ? joined.values() : []),
      ...(meeting.self ? [meeting.self] : []),
    ];
  }

  function selfCanShare() {
    const start = screenShareControl({ ...controlInput(), intent: "start" });
    if (start.action !== "blocked") return true;
    return (
      start.reason === "roomLimit" ||
      start.reason === "oneScreen" ||
      start.reason === "unsupported"
    );
  }

  function controlInput() {
    return {
      joined: screenShareJoined(meeting.self?.roomState),
      permission: meeting.self?.permissions?.canProduceScreenshare,
      stageStatus: meeting.stage?.status,
      stageKnown: Boolean(meeting.stage),
      deviceCanShare: deviceCanScreenShare(),
      selfSharing: Boolean(meeting.self?.screenShareEnabled),
      activeShares: collectScreenShares(participants()).length,
      maxShares: presetMaxShares(),
      screenShareTracks: meeting.self?.screenShareTracks,
    };
  }

  function updateControls() {
    const input = controlInput();
    const start = screenShareControl({ ...input, intent: "start" });
    const stop = screenShareControl({ ...input, intent: "stop" });
    showStart = start.action === "start";
    showAnother = start.action === "share-another";
    showStop = stop.action === "stop";
    showOneScreen = start.action === "blocked" && start.reason === "oneScreen";
  }

  async function run(intent: "start" | "stop") {
    if (busy || disposed) return;
    const self = meeting.self;
    if (!self?.enableScreenShare || !self?.disableScreenShare) return;
    const decision = screenShareControl({ ...controlInput(), intent });
    busy = true;
    try {
      const result = await performScreenShare(decision, self, () =>
        Boolean(meeting.self?.screenShareEnabled),
      );
      if (disposed) return;
      if (result === "rejected")
        rejection = t(
          "live.screenShares.rejected",
          "The room did not accept that screen share. Screens already being shared stay up.",
        );
      else if (result === "stopFailed")
        rejection = t(
          "live.screenShares.stopError",
          "Your screen share could not be stopped. It is still on.",
        );
      else rejection = "";
      refresh();
    } finally {
      busy = false;
    }
  }

  function presetMaxShares() {
    const max = Number(meeting.self?.config?.maxScreenShareCount);
    return Number.isFinite(max) ? max : -1;
  }

  function select(id: string) {
    selectedId = id;
    refresh();
  }

  function label(share: ScreenShareItem) {
    return share.id === meeting.self?.id
      ? t("live.screenShares.you", "You")
      : share.label;
  }

  function noticeText(notice: ScreenShareNotice) {
    switch (notice.kind) {
      case "overflow":
        return t(
          "live.screenShares.overflow",
          "Showing {visible} of {total} shared screens. Choose a name to switch screens.",
          { visible: notice.visible, total: notice.total },
        );
      case "unsupported":
        return t(
          "live.screenShares.unsupported",
          "This browser cannot share a screen. You can still watch shared screens here.",
        );
      case "limitReached":
        return t(
          "live.screenShares.limitReached",
          "This room allows {max} shared screens at once, and all are in use. You can share when someone stops.",
          { max: notice.max },
        );
    }
  }

  function refresh() {
    if (disposed) return;
    revision += 1;
    const all = collectScreenShares(participants());
    if (!all.some((share) => share.id === selectedId))
      selectedId = all[0]?.id ?? "";
    const visible = pickVisibleScreenShares(all, selectedId, MAX_SHARES);
    allShares = all;
    shares = visible;
    notices = screenShareNotices({
      total: all.length,
      visible: visible.length,
      canShare: selfCanShare(),
      deviceCanShare: deviceCanScreenShare(),
      selfSharing: Boolean(meeting.self?.screenShareEnabled),
      maxShares: presetMaxShares(),
    });
    updateControls();
    const remoteIds = visible
      .map((share) => share.id)
      .filter((id) => id !== meeting.self.id);
    const desired = new Set(remoteIds);
    for (const id of [...pending.keys()]) {
      if (!desired.has(id)) {
        pending.delete(id);
        generation += 1;
      }
    }
    for (const id of [...owned]) {
      if (desired.has(id)) continue;
      owned.delete(id);
      pending.delete(id);
      generation += 1;
      void meeting.participants
        .unsubscribe([id], ["screenshareVideo"])
        .catch(() => {
          if (!disposed)
            error = t(
              "live.screenShares.unsubscribeError",
              "A screen share ended, but its video subscription could not be released.",
            );
        });
    }
    for (const id of remoteIds) {
      if (owned.has(id) || pending.has(id) || alreadySubscribed(id)) continue;
      const requestGeneration = ++generation;
      pending.set(id, requestGeneration);
      void meeting.participants
        .subscribe([id], ["screenshareVideo"])
        .then(() => {
          if (pending.get(id) !== requestGeneration || disposed) {
            // A stale completion can only be undone when this component initiated it.
            void meeting.participants
              .unsubscribe([id], ["screenshareVideo"])
              .catch(() => {});
            return;
          }
          pending.delete(id);
          owned.add(id);
          error = "";
        })
        .catch(() => {
          if (pending.get(id) === requestGeneration && !disposed) {
            pending.delete(id);
            error = t(
              "live.screenShares.subscribeError",
              "A shared screen is available, but this device could not subscribe to its video.",
            );
          }
        });
    }
  }

  // RealtimeKit emits screenShareUpdate through the aggregate joined map for
  // remote peers; self publishes its own event on meeting.self.
  onMount(() => {
    const joined = meeting.participants.joined;
    if (
      !joined ||
      typeof joined.on !== "function" ||
      typeof joined.off !== "function"
    ) {
      refresh();
      return;
    }
    joined.on("participantsUpdate", refresh);
    joined.on("participantLeft", refresh);
    joined.on("participantsCleared", refresh);
    meeting.self?.on?.("screenShareUpdate", refresh);
    meeting.self?.on?.("roomJoined", refresh);
    meeting.self?.on?.("roomLeft", refresh);
    // Preset permissions and stage access can change mid-room.
    meeting.self?.permissions?.on?.("permissionsUpdate", refresh);
    meeting.stage?.on?.("stageStatusUpdate", refresh);
    // Individual remote peers emit screenShareUpdate; joined is an aggregate
    // map that does not rebroadcast this event. Keep every peer listener exact.
    const peerListeners = new Map<
      string,
      {
        peer: typeof joined extends Map<string, infer P> ? P : never;
        fn: () => void;
      }
    >();
    const syncPeerListeners = () => {
      if (typeof joined.values !== "function") return;
      const peers = joined.values();
      if (!peers || typeof peers[Symbol.iterator] !== "function") return;
      for (const [id, entry] of peerListeners)
        if (!joined.has(id)) {
          entry.peer.off("screenShareUpdate", entry.fn as never);
          peerListeners.delete(id);
        }
      for (const peer of peers)
        if (!peerListeners.has(peer.id)) {
          const fn = () => refresh();
          peer.on("screenShareUpdate", fn as never);
          peerListeners.set(peer.id, { peer, fn });
        }
    };
    const update = () => {
      syncPeerListeners();
      refresh();
    };
    joined.on("participantsUpdate", update);
    joined.on("participantLeft", update);
    syncPeerListeners();
    refresh();
    stopListening = () => {
      joined.off("participantsUpdate", refresh);
      joined.off("participantLeft", refresh);
      joined.off("participantsCleared", refresh);
      joined.off("participantsUpdate", update);
      joined.off("participantLeft", update);
      meeting.self?.off?.("screenShareUpdate", refresh);
      meeting.self?.off?.("roomJoined", refresh);
      meeting.self?.off?.("roomLeft", refresh);
      meeting.self?.permissions?.off?.("permissionsUpdate", refresh);
      meeting.stage?.off?.("stageStatusUpdate", refresh);
      for (const { peer, fn } of peerListeners.values())
        peer.off("screenShareUpdate", fn as never);
      peerListeners.clear();
    };
  });

  onDestroy(() => {
    disposed = true;
    stopListening();
    for (const id of owned)
      void meeting.participants
        .unsubscribe([id], ["screenshareVideo"])
        .catch(() => {});
    owned.clear();
    pending.clear();
    generation += 1;
  });
</script>

{#if showStart || showStop || showAnother}
  <div
    class="flex flex-wrap items-center gap-2 px-2 py-1"
    data-testid="screen-share-controls"
  >
    {#if showStart}
      <button
        type="button"
        class="cursor-pointer rounded px-3 py-2 text-sm focus-visible:outline focus-visible:outline-2 disabled:cursor-not-allowed"
        data-testid="screen-share-start"
        disabled={busy}
        onclick={() => void run("start")}
      >
        {t("live.screenShares.start", "Share your screen")}
      </button>
    {/if}
    {#if showAnother}
      <button
        type="button"
        class="cursor-pointer rounded px-3 py-2 text-sm focus-visible:outline focus-visible:outline-2 disabled:cursor-not-allowed"
        data-testid="screen-share-another"
        disabled={busy}
        onclick={() => void run("start")}
      >
        {t("live.screenShares.shareAnother", "Share another screen")}
      </button>
    {/if}
    {#if showStop}
      <button
        type="button"
        class="cursor-pointer rounded px-3 py-2 text-sm focus-visible:outline focus-visible:outline-2 disabled:cursor-not-allowed"
        data-testid="screen-share-stop"
        disabled={busy}
        onclick={() => void run("stop")}
      >
        {t("live.screenShares.stop", "Stop sharing")}
      </button>
    {/if}
  </div>
{/if}
{#if showOneScreen}
  <p
    class="px-2 py-1 text-sm text-amber-200"
    role="note"
    data-testid="screen-share-notice-oneScreen"
  >
    {t(
      "live.screenShares.oneScreen",
      "You can share one screen at a time. This one stays up until you stop it.",
    )}
  </p>
{/if}
{#if rejection}
  <p
    class="px-2 py-1 text-sm text-amber-200"
    role="note"
    data-testid="screen-share-notice-rejected"
  >
    {rejection}
  </p>
{/if}
{#each notices.filter((notice) => notice.kind !== "overflow" && !(notice.kind === "unsupported" && unsupportedDismissed)) as notice (notice.kind)}
  <p
    class="flex items-center gap-2 px-2 py-1 text-sm text-amber-200"
    role="note"
    data-testid="screen-share-notice-{notice.kind}"
  >
    <span>{noticeText(notice)}</span>
    {#if notice.kind === "unsupported"}
      <button
        type="button"
        class="cursor-pointer rounded px-2 py-1 underline focus-visible:outline focus-visible:outline-2"
        onclick={() => (unsupportedDismissed = true)}
      >
        {t("live.screenShares.dismiss", "Dismiss")}
      </button>
    {/if}
  </p>
{/each}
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
      {#each allShares as share (share.id)}
        <button
          type="button"
          aria-pressed={selectedId === share.id}
          class="cursor-pointer rounded px-3 py-2 text-sm focus-visible:outline focus-visible:outline-2"
          onclick={() => select(share.id)}
        >
          {label(share)}
        </button>
      {/each}
    </div>
    {#each notices.filter((notice) => notice.kind === "overflow") as notice (notice.kind)}
      <p class="text-sm text-gray-300" data-testid="screen-share-overflow">
        {noticeText(notice)}
      </p>
    {/each}
    {#if error}<p role="status" class="text-sm text-amber-200">
        {error}
      </p>{/if}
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
