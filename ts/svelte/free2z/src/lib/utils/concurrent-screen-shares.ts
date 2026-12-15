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
