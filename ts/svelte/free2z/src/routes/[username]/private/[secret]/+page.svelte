<script lang="ts">
  import { onMount, onDestroy, beforeUpdate, tick } from "svelte";
  import { browser } from "$app/env";
  import { get } from "svelte/store";
  import { goto } from "$app/navigation";
  import { page } from "$lib/kit-stores";
  import { apiPathSegment } from "$lib/api/path-segment.js";
  import { authStore } from "$lib/stores/auth";
  import { liveStreamStore } from "$lib/stores/liveStreamStore";
  import { apiFetch } from "$lib/api/config";
  import { StreamService } from "$lib/services/stream";
  import { initRtkMeeting } from "$lib/utils/rtk-manager";
  import type RealtimeKitClient from "@cloudflare/realtimekit";
  import { generateConfig } from "@cloudflare/realtimekit-ui";
  import { withoutNativeRecording } from "$lib/utils/recording-controls";
  import HostRecordingControls from "$lib/components/stream/HostRecordingControls.svelte";
  import ConcurrentScreenShares from "$lib/components/stream/ConcurrentScreenShares.svelte";
  import MeetingRecordingNotice from "$lib/components/stream/MeetingRecordingNotice.svelte";
  import VideoEffectsPanel from "$lib/components/stream/VideoEffectsPanel.svelte";
  import { defineCustomElements } from "@cloudflare/realtimekit-ui/loader";
  import {
    Loader2,
    Copy,
    Check,
    AlertCircle,
    WifiOff,
    RefreshCw,
  } from "@lucide/svelte";
  import Button from "$lib/components/ui/button/button.svelte";
  import { toast, captureAccountToast } from "$lib/toast.js";
  import { locale, tStore as t } from "$lib/i18n";
  import { getRtkTranslator } from "$lib/rtk-i18n";
  import RtkAudioHealth from "$lib/components/stream/RtkAudioHealth.svelte";
  import { streamRetryDelay } from "$lib/utils/stream-recovery";

  let meeting: RealtimeKitClient | null = null;
  let serverRecording = false;
  let recordingTimer: ReturnType<typeof setInterval> | undefined;
  let wasOffline = false;
  let focusBeforeOffline: HTMLElement | null = null;
  let hostMeetingError = false;
  const abort = new AbortController();
  // Disable native recording before attaching the meeting: its provider-default
  // recorder does not use Free2Z's deployed capture route.
  function recordingSafeMeeting(node: HTMLElement, current: RealtimeKitClient) {
    let generation = 0;
    async function apply(next: RealtimeKitClient) {
      const ownGeneration = ++generation;
      const element = node as HTMLElement & {
        componentOnReady(): Promise<unknown>;
        loadConfigFromPreset: boolean;
        config: unknown;
        meeting: RealtimeKitClient;
      };
      try {
        await element.componentOnReady();
        if (ownGeneration !== generation || abort.signal.aborted) return;
        element.loadConfigFromPreset = false;
        element.config = withoutNativeRecording(
          generateConfig(next.self.config, next).config,
        );
        element.meeting = next;
        hostMeetingError = false;
      } catch {
        if (ownGeneration === generation) hostMeetingError = true;
      }
    }
    void apply(current);
    return {
      update: apply,
      destroy() {
        generation++;
      },
    };
  }

  let loading = true;
  let error: string | null = null;
  let cleanup: (() => void) | null = null;
  let copied = false;
  let encrypted = false;
  let callNeedsReload = false;
  let boundRoom: { username: string; secret: string } | null = null;
  let retryCount = 0;
  let recoveryInProgress = false;
  let privateJoinGeneration = 0;
  let privateJoinInProgress: Promise<void> | null = null;
  let retryTimer: ReturnType<typeof setTimeout> | undefined;
  let disconnectTimer: ReturnType<typeof setTimeout> | undefined;
  $: isOffline = $liveStreamStore.isOffline;
  $: connectionStatus = $liveStreamStore.connectionStatus;

  function canRestoreFocus(target: HTMLElement | null) {
    return Boolean(
      target?.isConnected &&
      !target.matches(":disabled") &&
      !target.closest("[inert], [hidden]") &&
      target.getClientRects().length > 0,
    );
  }

  // Capture before Svelte applies inert to the meeting, then move focus only
  // after the offline action is present in the DOM. Reconnecting stays a
  // passive status announcement and does not take or contain focus.
  beforeUpdate(() => {
    if (!browser) return;
    if (isOffline === wasOffline && (isOffline || !focusBeforeOffline)) return;
    wasOffline = isOffline;
    if (isOffline) {
      const active = document.activeElement;
      focusBeforeOffline = active instanceof HTMLElement ? active : null;
      void tick().then(() => {
        const reconnect = document.querySelector<HTMLButtonElement>(
          '[data-testid="private-call-reconnect"]',
        );
        if (!abort.signal.aborted && isOffline && reconnect?.isConnected)
          reconnect.focus();
      });
      return;
    }

    const target = focusBeforeOffline;
    const active = document.activeElement;
    const reconnect = document.querySelector(
      '[data-testid="private-call-reconnect"]',
    );
    if (
      active &&
      active !== document.body &&
      active !== reconnect &&
      active !== target
    ) {
      focusBeforeOffline = null;
      return;
    }
    void tick().then(() => {
      if (
        !abort.signal.aborted &&
        !isOffline &&
        target === focusBeforeOffline &&
        (document.activeElement === document.body ||
          document.activeElement === reconnect ||
          document.activeElement === target) &&
        canRestoreFocus(target)
      ) {
        focusBeforeOffline = null;
        target?.focus();
      }
    });
  });
  $: if (connectionStatus === "connected") {
    clearTimeout(retryTimer);
    clearTimeout(disconnectTimer);
    retryTimer = undefined;
    retryCount = 0;
    error = null;
  } else if (connectionStatus === "disconnected" && !isOffline) {
    clearTimeout(disconnectTimer);
    disconnectTimer = setTimeout(() => {
      if (connectionStatus === "disconnected" && !isOffline) scheduleRetry();
    }, 20_000);
  } else if (connectionStatus === "failed" && !isOffline) {
    scheduleRetry();
  }

  function scheduleRetry() {
    if (
      retryTimer ||
      recoveryInProgress ||
      isOffline ||
      document.visibilityState === "hidden" ||
      callNeedsReload ||
      abort.signal.aborted
    )
      return;
    const delay = streamRetryDelay(retryCount);
    retryCount++;
    retryTimer = setTimeout(() => {
      retryTimer = undefined;
      void recoverPrivateStream();
    }, delay);
  }

  async function recoverPrivateStream() {
    if (
      recoveryInProgress ||
      isOffline ||
      callNeedsReload ||
      abort.signal.aborted
    )
      return;
    recoveryInProgress = true;
    clearTimeout(retryTimer);
    clearTimeout(disconnectTimer);
    retryTimer = undefined;
    disconnectTimer = undefined;
    // An online/visibility event can arrive while the first token request is
    // still pending. Let that join settle before considering recovery; starting
    // another token request here can create two provider meetings for one room.
    const currentJoin = privateJoinInProgress;
    if (currentJoin) {
      try {
        await currentJoin;
      } finally {
        recoveryInProgress = false;
        if (
          !meeting &&
          !isOffline &&
          !callNeedsReload &&
          !abort.signal.aborted
        ) {
          scheduleRetry();
        }
      }
      return;
    }
    const leave = cleanup;
    cleanup = null;
    meeting = null;
    try {
      if (leave) await leave();
      if (!abort.signal.aborted) await joinPrivateStream();
    } finally {
      recoveryInProgress = false;
      // joinPrivateStream can request a retry while this recovery owns the
      // single-flight guard. Re-arm it only after dropping that guard, or a
      // transient token/provider failure leaves the call stuck indefinitely.
      if (!meeting && !isOffline && !callNeedsReload && !abort.signal.aborted) {
        scheduleRetry();
      }
    }
  }

  function handleOffline() {
    liveStreamStore.setOffline(true);
  }
  function handleOnline() {
    liveStreamStore.setOffline(false);
    if (!meeting && !callNeedsReload) scheduleRetry();
  }
  function handleVisibilityChange() {
    if (document.visibilityState !== "visible" || isOffline) return;
    if (connectionStatus === "failed") scheduleRetry();
    if (connectionStatus === "disconnected") {
      clearTimeout(disconnectTimer);
      disconnectTimer = setTimeout(() => {
        if (connectionStatus === "disconnected" && !isOffline) scheduleRetry();
      }, 20_000);
    }
  }

  $: username = $page.params.username;
  $: secret = $page.params.secret;
  $: currentUser = $authStore.creator;
  $: isOwner = Boolean(
    currentUser?.username &&
    username &&
    currentUser.username.toLowerCase() === username.toLowerCase(),
  );

  $: if (
    boundRoom &&
    (boundRoom.username !== username || boundRoom.secret !== secret)
  ) {
    invalidateCall();
  }

  let accountGeneration = 0;
  let unsubscribeAccount: (() => void) | null = null;
  function accountKey() {
    const actor = get(authStore).creator;
    return actor ? `${actor.id}:${actor.username}` : null;
  }

  function invalidateCall(accountChanged = false) {
    privateJoinGeneration++;
    abort.abort();
    callNeedsReload = true;
    loading = false;
    if (accountChanged) {
      error = $t(
        "privateCall.accountChanged",
        "Your account changed. Reload to join this call with the current account.",
      );
    }
    const leave = cleanup;
    cleanup = null;
    // Local capabilities must disappear even if the provider never finishes leaving.
    if (meeting && get(liveStreamStore).meeting === meeting) {
      liveStreamStore.reset();
    }
    meeting = null;
    if (leave)
      void Promise.resolve(leave()).catch(() =>
        console.warn("Leaving the private room failed"),
      );
  }

  async function refreshRecording() {
    if (!username || !secret) return;
    try {
      const response = await apiFetch(
        `/api/dyte/${apiPathSegment(username)}/private/${apiPathSegment(secret)}/recording-visibility`,
        { method: "GET", timeoutMs: 8000 },
      );
      if (!response.ok) return;
      const body = (await response.json()) as { recording?: boolean };
      serverRecording = body.recording === true;
    } catch {
      // Keep the last answer. A missed poll must not hide an active recording.
    }
  }

  onMount(() => {
    void refreshRecording();
    recordingTimer = setInterval(() => void refreshRecording(), 8000);
    let boundAccount = accountKey();
    let joinStarted = false;
    defineCustomElements();
    window.addEventListener("offline", handleOffline);
    window.addEventListener("online", handleOnline);
    document.addEventListener("visibilitychange", handleVisibilityChange);
    if (!navigator.onLine) handleOffline();
    // Bootstrap can retry a failed session read. Join only after it resolves;
    // subsequent synchronous identity changes invalidate all issued credentials.
    unsubscribeAccount = authStore.subscribe((state) => {
      const next = accountKey();
      if (next !== boundAccount) {
        boundAccount = next;
        accountGeneration++;
        if (joinStarted) invalidateCall(true);
      }
      if (
        !joinStarted &&
        state.status === "authenticated" &&
        state.creator &&
        !abort.signal.aborted
      ) {
        joinStarted = true;
        void joinPrivateStream();
      } else if (!joinStarted && state.status === "anonymous") {
        loading = false;
        error = $t(
          "privateCall.errors.joinFailed",
          "Failed to join the private call.",
        );
      }
    });
    if (get(authStore).status === "unknown") {
      void authStore.checkAuth({ silent: true }).catch(() => {
        if (abort.signal.aborted) return;
        loading = false;
        error = $t(
          "privateCall.errors.joinFailed",
          "Failed to join the private call.",
        );
      });
    }
  });

  onDestroy(() => {
    privateJoinGeneration++;
    clearInterval(recordingTimer);
    abort.abort();
    if (browser) {
      window.removeEventListener("offline", handleOffline);
      window.removeEventListener("online", handleOnline);
      document.removeEventListener("visibilitychange", handleVisibilityChange);
    }
    clearTimeout(retryTimer);
    clearTimeout(disconnectTimer);
    unsubscribeAccount?.();
    if (cleanup) cleanup();
  });

  function joinPrivateStream(): Promise<void> {
    if (privateJoinInProgress) return privateJoinInProgress;
    const generation = ++privateJoinGeneration;
    const join = performPrivateJoin(generation);
    privateJoinInProgress = join;
    const clearJoin = () => {
      if (privateJoinInProgress === join) privateJoinInProgress = null;
    };
    void join.then(clearJoin, clearJoin);
    return join;
  }

  async function performPrivateJoin(joinGeneration: number) {
    const operationNotice = captureAccountToast();
    if (!username || !secret) {
      error = $t(
        "privateCall.errors.missingCredentials",
        "The username or secret link is missing.",
      );
      loading = false;
      return;
    }

    loading = true;
    error = null;
    clearTimeout(retryTimer);
    retryTimer = undefined;

    const actor = accountKey();
    const generation = accountGeneration;
    const room = { username: username!, secret: secret! };
    boundRoom = room;
    const actorUsername = get(authStore).creator?.username;
    const ownerAtJoin = Boolean(
      actorUsername &&
      actorUsername.toLowerCase() === room.username.toLowerCase(),
    );
    const isCurrentJoin = () => {
      const params = get(page).params;
      return (
        !abort.signal.aborted &&
        joinGeneration === privateJoinGeneration &&
        generation === accountGeneration &&
        actor === accountKey() &&
        params.username === room.username &&
        params.secret === room.secret
      );
    };

    try {
      // Bind recording controls to the same room as this token, even if the
      // route changes while joining or SvelteKit reuses this page component.
      // 1. Get Auth Token
      const { auth_token, e2ee } = await StreamService.joinPrivateStream(
        room.username,
        room.secret,
        abort.signal,
      );

      if (!isCurrentJoin()) {
        if (!abort.signal.aborted) invalidateCall();
        return;
      }
      encrypted = e2ee === true;

      // 2. Initialize Meeting
      const { cleanup: cleanupFn, meeting: meetingInstance } =
        await initRtkMeeting({
          authToken: auth_token,
          signal: abort.signal,
          streamType: "private",
          isHost: ownerAtJoin, // Owner joins as host; non-owners join as participants for this private stream.
          // The exact behavior of the 'private' stream type is defined by initRtkMeeting and should
          // remain consistent with how "Private (Beta)" is presented in the UI (e.g., 1-on-1 behavior).
          defaults: {
            audio: true,
            video: true,
          },
        });
      if (!isCurrentJoin()) {
        cleanupFn();
        if (!abort.signal.aborted) invalidateCall();
        return;
      }
      cleanup = cleanupFn;
      meeting = meetingInstance;

      if (meetingInstance) {
        meetingInstance.self.on(
          "roomLeft",
          async ({ state }: { state: string }) => {
            if (!isCurrentJoin() || callNeedsReload) return;
            if (state === "left" || state === "ended") {
              if (cleanup) {
                const leave = cleanup;
                cleanup = null;
                await leave();
              }
              if (!isCurrentJoin()) return;
              operationNotice.success($t("privateCall.ended", "Call ended"));
              if (ownerAtJoin) {
                goto(`/${room.username}/dashboard/pages`);
              } else {
                goto(`/${room.username}`);
              }
            }
          },
        );
      }
    } catch (err: any) {
      if (!isCurrentJoin()) return;
      console.error("Failed to join stream");
      error = $t(
        "privateCall.errors.joinFailed",
        "Failed to join the private call.",
      );
      if (!isOffline) scheduleRetry();
    } finally {
      if (joinGeneration === privateJoinGeneration) loading = false;
    }
  }

  async function copyToClipboard() {
    const operationNotice = captureAccountToast();
    const url = window.location.href;
    try {
      await navigator.clipboard.writeText(url);
      copied = true;
      operationNotice.success(
        $t("privateCall.linkCopied", "Secret URL copied to the clipboard"),
      );
      setTimeout(() => (copied = false), 2000);
    } catch {
      console.error("Failed to copy");
      operationNotice.error(
        $t("privateCall.errors.copyFailed", "Failed to copy the URL"),
      );
    }
  }
</script>

<svelte:head>
  <!-- Set by hooks.server.ts for a document request; this covers in-app navigation. -->
  <meta name="referrer" content="strict-origin" />
  <title
    >{$t("privateCall.metaTitle", "Private call with {username} · Free2Z", {
      username: username || "",
    })}</title
  >
  <meta
    name="description"
    content={$t(
      "privateCall.metaDescription",
      "Join a private Free2Z call with {username}.",
      { username: username || "" },
    )}
  />
</svelte:head>

<div class="relative flex h-screen w-full flex-col bg-black">
  {#if loading && !meeting && !isOffline}
    <div
      class="flex flex-1 flex-col items-center justify-center gap-4 text-white"
    >
      <Loader2 class="h-10 w-10 animate-spin" />
      <p>{$t("privateCall.initializing", "Initializing private call...")}</p>
    </div>
  {:else if error || callNeedsReload}
    <div
      class="flex flex-1 flex-col items-center justify-center gap-4 p-8 text-center text-white"
    >
      <div
        class="mb-2 flex h-16 w-16 items-center justify-center rounded-full bg-red-500/20 text-red-500"
      >
        <AlertCircle class="h-8 w-8" />
      </div>
      <h3 class="text-xl font-bold">
        {$t("privateCall.unableToJoin", "Unable to Join")}
      </h3>
      <p class="text-gray-300">
        {error ||
          $t(
            "privateCall.linkChanged",
            "The private call link changed. Reload to join the selected call.",
          )}
      </p>
      <Button
        class="mt-4 rounded-full bg-white/10 px-6 py-2 font-medium text-white hover:bg-white/20"
        onclick={() => window.location.reload()}
      >
        {$t("privateCall.tryAgain", "Try Again")}
      </Button>
    </div>
  {:else if meeting}
    <div
      class="relative flex min-h-0 flex-1 flex-col"
      inert={isOffline ||
        connectionStatus === "disconnected" ||
        connectionStatus === "failed"}
    >
      <div
        data-testid="private-call-header"
        class="flex shrink-0 flex-wrap items-center gap-2 border-b border-white/10 px-3 py-2"
      >
        <Button variant="secondary" size="sm" onclick={copyToClipboard}>
          {#if copied}
            <Check class="mr-2 h-4 w-4" />
            {$t("privateCall.copied", "Copied")}
          {:else}
            <Copy class="mr-2 h-4 w-4" />
            {$t("privateCall.copyLink", "Copy Link")}
          {/if}
        </Button>
        {#if isOwner && boundRoom && boundRoom.username === username && boundRoom.secret === secret && !encrypted && meeting.self.permissions.canRecord}
          <HostRecordingControls
            username={boundRoom.username}
            privateSecret={boundRoom.secret}
          />
        {/if}
        <!-- #1416: outgoing-video preview and opt-in background effects. -->
        <VideoEffectsPanel {meeting} />
      </div>
      <div class="relative flex min-h-0 w-full flex-1 flex-col">
        <!-- @ts-ignore -->
        <rtk-meeting
          mode="fill"
          use:recordingSafeMeeting={meeting}
          show-setup-screen={true}
          t={getRtkTranslator($locale)}
          class="min-h-0 w-full flex-1"
        ></rtk-meeting>
        <ConcurrentScreenShares {meeting} />
        <MeetingRecordingNotice {meeting} {serverRecording} />
      </div>
      <RtkAudioHealth
        {meeting}
        mode="call"
        onReconnect={recoverPrivateStream}
      />
      {#if hostMeetingError}
        <div role="alert" class="shrink-0 bg-red-950 p-3 text-sm text-white">
          {$t(
            "dashboard.stream.recordingControls.interfaceError",
            "The meeting interface could not be prepared. Reload before starting a recording.",
          )}
        </div>
      {/if}
    </div>
  {/if}
  {#if isOffline}
    <div
      class="absolute inset-0 z-50 flex flex-col items-center justify-center gap-4 bg-black/80 p-8 text-center text-white"
      role="status"
    >
      <WifiOff class="h-8 w-8 text-yellow-400" />
      <h3 class="text-xl font-bold">
        {$t("stream.offlineTitle", "You are Offline")}
      </h3>
      <p>
        {$t(
          "stream.offlineDescription",
          "Please check your internet connection.",
        )}
      </p>
      <Button
        data-testid="private-call-reconnect"
        onclick={recoverPrivateStream}
      >
        <RefreshCw class="mr-2 h-4 w-4" />{$t("stream.reconnect", "Reconnect")}
      </Button>
    </div>
  {/if}
  {#if meeting && (connectionStatus === "disconnected" || connectionStatus === "failed") && !isOffline}
    <div
      class="pointer-events-none absolute inset-0 z-40 flex items-center justify-center bg-black/70 text-white"
      role="status"
    >
      <div class="flex flex-col items-center gap-3">
        <Loader2 class="h-8 w-8 animate-spin" />
        <p>
          {$t(
            connectionStatus === "failed"
              ? "stream.retryingConnection"
              : "stream.reconnecting",
            connectionStatus === "failed"
              ? "Retrying connection..."
              : "Reconnecting...",
          )}
        </p>
      </div>
    </div>
  {/if}
</div>
