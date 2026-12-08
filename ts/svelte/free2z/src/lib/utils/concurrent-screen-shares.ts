import type RealtimeKitClient from "@cloudflare/realtimekit";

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

/** Own only subscriptions initiated here; automatic modes retain SDK control. */
export function manageScreenShareSubscriptions(
  meeting: Pick<RealtimeKitClient, "participants" | "self">,
  report: (failure: "subscribe" | "unsubscribe" | null) => void,
) {
  const owned = new Set<string>();
  const pending = new Set<string>();
  let desired = new Set<string>();
  let disposed = false;
  let closed = false;

  function close() {
    closed = true;
    meeting.participants.off?.("viewModeChanged", reconcile);
    meeting.self.off?.("roomLeft", close);
    owned.clear();
    pending.clear();
  }

  function reconcile() {
    if (closed) return;
    // setViewMode preserves manualProducerConfig. Keep our ownership while
    // automatic mode manages media, then release it when MANUAL returns.
    if (meeting.participants.viewMode === "MANUAL") {
      for (const id of owned) {
        if (!disposed && desired.has(id)) continue;
        owned.delete(id);
        void meeting.participants
          .unsubscribe([id], ["screenshareVideo"])
          .catch(() => {
            if (!disposed) report("unsubscribe");
          });
      }
      if (!disposed)
        for (const id of desired) {
          if (
            owned.has(id) ||
            pending.has(id) ||
            meeting.participants.joined?.get?.(id)?.manualProducerConfig
              ?.screenshareVideo
          )
            continue;
          pending.add(id);
          void meeting.participants
            .subscribe([id], ["screenshareVideo"])
            .then(() => {
              if (closed) return;
              pending.delete(id);
              owned.add(id);
              if (!disposed) report(null);
              reconcile();
            })
            .catch(() => {
              if (closed) return;
              pending.delete(id);
              if (!disposed) report("subscribe");
              // A rejection needs a later room event to retry, not a promise loop.
              if (disposed && owned.size === 0 && pending.size === 0) close();
            });
        }
    }
    if (disposed && owned.size === 0 && pending.size === 0) close();
  }

  meeting.participants.on?.("viewModeChanged", reconcile);
  meeting.self.on?.("roomLeft", close);
  return {
    update(ids: string[]) {
      desired = new Set(ids);
      reconcile();
    },
    dispose() {
      disposed = true;
      desired.clear();
      // An automatic mode rejects manual unsubscribe. Retain only the cleanup
      // listener until MANUAL returns or roomLeft ends the meeting lifetime.
      reconcile();
    },
  };
}
