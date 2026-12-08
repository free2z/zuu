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

/** Observe SDK-managed media; subscription policy belongs to the meeting owner.
 * RealtimeKit's video map is shared by camera and screen video. A renderer must
 * not acquire or release those subscriptions on behalf of another component.
 */
export function observeScreenShares(
  meeting: Pick<RealtimeKitClient, "participants" | "self">,
  refresh: () => void,
) {
  const joined = meeting.participants.joined;
  type Peer = NonNullable<ReturnType<typeof joined.get>>;
  const peers = new Map<string, Peer>();
  const sync = () => {
    for (const [id, peer] of peers) {
      if (joined?.get?.(id) !== peer) {
        peer.off?.("screenShareUpdate", refresh);
        peers.delete(id);
      }
    }
    if (typeof joined?.values === "function") {
      for (const peer of joined.values()) {
        if (!peers.has(peer.id)) {
          peer.on?.("screenShareUpdate", refresh);
          peers.set(peer.id, peer);
        }
      }
    }
    refresh();
  };
  const events = [
    "participantJoined",
    "participantLeft",
    "participantsUpdate",
    "participantsCleared",
  ] as const;
  for (const event of events) joined?.on?.(event, sync);
  meeting.self?.on?.("screenShareUpdate", refresh);
  meeting.self?.on?.("roomJoined", sync);
  meeting.self?.on?.("roomLeft", sync);
  sync();
  return () => {
    for (const event of events) joined?.off?.(event, sync);
    meeting.self?.off?.("screenShareUpdate", refresh);
    meeting.self?.off?.("roomJoined", sync);
    meeting.self?.off?.("roomLeft", sync);
    for (const peer of peers.values()) peer.off?.("screenShareUpdate", refresh);
    peers.clear();
  };
}
