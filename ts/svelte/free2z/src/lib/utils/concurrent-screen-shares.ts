/** Small, SDK-independent model for the screenshares currently published in a room. */
export type ScreenShareParticipant = {
  id: string;
  name?: string | null;
  screenShareEnabled?: boolean;
  screenShareTracks?: { video?: MediaStreamTrack | null };
};

export type ScreenShareItem = { id: string; label: string };

/** One share per participant: RealtimeKit exposes one screenshare video track per peer. */
export function collectScreenShares(
  participants: Iterable<ScreenShareParticipant>,
): ScreenShareItem[] {
  return [...participants]
    .filter((participant) => Boolean(participant.screenShareEnabled))
    .map((participant) => ({
      id: participant.id,
      label: participant.name?.trim() || `Participant ${participant.id}`,
    }))
    .sort(
      (left, right) =>
        left.label.localeCompare(right.label) ||
        left.id.localeCompare(right.id),
    );
}

export function limitScreenShares<T extends ScreenShareItem>(
  items: T[],
  limit = 4,
): T[] {
  return items.slice(0, limit);
}

/** Keep subscriptions aligned with active, provider-authorized publishers. */
export function diffScreenShareSubscriptions(
  subscribedIds: Iterable<string>,
  activeIds: Iterable<string>,
) {
  const subscribed = new Set(subscribedIds);
  const active = new Set(activeIds);
  return {
    subscribe: [...active].filter((id) => !subscribed.has(id)),
    unsubscribe: [...subscribed].filter((id) => !active.has(id)),
  };
}

/**
 * Shares that get a grid tile. The grid holds `limit` tiles; every share stays
 * selectable, and choosing one that is past the limit swaps it into the last
 * tile so a fifth (or later) publisher is never unreachable.
 */
export function pickVisibleScreenShares<T extends ScreenShareItem>(
  items: T[],
  selectedId: string,
  limit = 4,
): T[] {
  const visible = limitScreenShares(items, limit);
  if (!selectedId || visible.some((item) => item.id === selectedId))
    return visible;
  const selected = items.find((item) => item.id === selectedId);
  if (!selected || limit < 1) return visible;
  return [...visible.slice(0, limit - 1), selected];
}

export type ScreenShareNotice =
  | { kind: "overflow"; visible: number; total: number }
  | { kind: "unsupported" }
  | { kind: "limitReached"; max: number };

/** What the local participant should be told about sharing limits. */
export function screenShareNotices(input: {
  total: number;
  visible: number;
  /** The preset allows this participant to publish a screen share. */
  canShare: boolean;
  /** The browser exposes navigator.mediaDevices.getDisplayMedia. */
  deviceCanShare: boolean;
  selfSharing: boolean;
  /** RealtimeKit preset maxScreenShareCount; zero or negative means no limit. */
  maxShares: number;
}): ScreenShareNotice[] {
  const notices: ScreenShareNotice[] = [];
  if (input.total > input.visible)
    notices.push({
      kind: "overflow",
      visible: input.visible,
      total: input.total,
    });
  if (input.canShare && !input.selfSharing) {
    if (!input.deviceCanShare) notices.push({ kind: "unsupported" });
    else if (input.maxShares > 0 && input.total >= input.maxShares)
      notices.push({ kind: "limitReached", max: input.maxShares });
  }
  return notices;
}

/** Mirrors the check RealtimeKit's own screen-share toggle uses to hide itself. */
export function deviceCanScreenShare(
  nav: { mediaDevices?: object } | undefined = typeof navigator === "undefined"
    ? undefined
    : navigator,
): boolean {
  return Boolean(nav?.mediaDevices && "getDisplayMedia" in nav.mediaDevices);
}

const STAGE_HOLD = new Set(["OFF_STAGE", "REQUESTED_TO_JOIN_STAGE"]);

/**
 * Publish permission, matching RealtimeKit 2.2 `enableScreenShare`.
 * `ALLOWED` may publish. `CAN_REQUEST` may publish only after the stage
 * hold lifts. Anything else may not. Missing stage state stays held.
 */
export function canPublishScreenShare(input: {
  permission?: string | null;
  stageStatus?: string | null;
  stageKnown: boolean;
}): boolean {
  if (input.permission === "ALLOWED") return true;
  if (input.permission !== "CAN_REQUEST") return false;
  if (!input.stageKnown || !input.stageStatus) return false;
  return !STAGE_HOLD.has(input.stageStatus);
}

/** A test double with no room state is treated as already joined. */
export function screenShareJoined(roomState: unknown): boolean {
  if (typeof roomState !== "string") return true;
  return roomState === "joined";
}

/**
 * RealtimeKit 2.2 exposes one `{ audio, video }` pair per peer. An array
 * would mean this SDK build can publish more than one share for one person.
 */
export function publishesOneScreenPerParticipant(tracks: unknown): boolean {
  return !Array.isArray(tracks);
}

export type ScreenShareControl =
  | { action: "start" }
  | { action: "stop" }
  | { action: "share-another" }
  | {
      action: "blocked";
      reason:
        | "unsupported"
        | "notJoined"
        | "notAllowed"
        | "offStage"
        | "roomLimit"
        | "oneScreen";
    };

export function screenShareControl(input: {
  intent: "start" | "stop";
  joined: boolean;
  permission?: string | null;
  stageStatus?: string | null;
  stageKnown: boolean;
  deviceCanShare: boolean;
  selfSharing: boolean;
  activeShares: number;
  /** Preset cap. Zero or negative means the provider set no cap. */
  maxShares: number;
  screenShareTracks: unknown;
}): ScreenShareControl {
  if (input.intent === "stop") {
    return input.selfSharing
      ? { action: "stop" }
      : { action: "blocked", reason: "notAllowed" };
  }
  if (!input.deviceCanShare)
    return { action: "blocked", reason: "unsupported" };
  if (!input.joined) return { action: "blocked", reason: "notJoined" };
  const publish = {
    permission: input.permission,
    stageStatus: input.stageStatus,
    stageKnown: input.stageKnown,
  };
  if (input.permission === "CAN_REQUEST" && !canPublishScreenShare(publish))
    return { action: "blocked", reason: "offStage" };
  if (!canPublishScreenShare(publish))
    return { action: "blocked", reason: "notAllowed" };
  // The meeting UI hides sharing while the stage hold is on, including for
  // a preset that would otherwise allow it. Do not publish past that hold.
  if (
    input.stageKnown &&
    input.stageStatus &&
    STAGE_HOLD.has(input.stageStatus)
  )
    return { action: "blocked", reason: "offStage" };
  // A second call replaces the track and a failed publish can drop it.
  if (
    input.selfSharing &&
    publishesOneScreenPerParticipant(input.screenShareTracks)
  )
    return { action: "blocked", reason: "oneScreen" };
  if (input.maxShares > 0 && input.activeShares >= input.maxShares)
    return { action: "blocked", reason: "roomLimit" };
  if (input.selfSharing) return { action: "share-another" };
  return { action: "start" };
}

function shareWasCancelled(error: unknown): boolean {
  if (!error || typeof error !== "object" || !("name" in error)) return false;
  const name = String((error as { name?: unknown }).name);
  return name === "NotAllowedError" || name === "AbortError";
}

/**
 * Start, add, or stop. A refusal never calls `disableScreenShare`, so a
 * share that is already up is not taken down by this control.
 */
export async function performScreenShare(
  decision: ScreenShareControl,
  sdk: {
    enableScreenShare: () => Promise<unknown>;
    disableScreenShare: () => Promise<unknown>;
  },
  sharingNow: () => boolean,
): Promise<"ok" | "rejected" | "cancelled" | "stopFailed" | "blocked"> {
  if (decision.action === "blocked") return "blocked";
  if (decision.action === "stop") {
    try {
      await sdk.disableScreenShare();
    } catch {
      return "stopFailed";
    }
    return sharingNow() ? "stopFailed" : "ok";
  }
  try {
    await sdk.enableScreenShare();
  } catch (error) {
    if (shareWasCancelled(error)) return "cancelled";
    return "rejected";
  }
  // RealtimeKit swallows a refused publish and resolves. Trust the flag.
  return sharingNow() ? "ok" : "rejected";
}
