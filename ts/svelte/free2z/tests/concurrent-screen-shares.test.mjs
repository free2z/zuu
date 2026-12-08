import test from "node:test";
import assert from "node:assert/strict";
import { EventEmitter } from "node:events";
import {
  collectScreenShares,
  limitScreenShares,
  observeScreenShares,
} from "../src/lib/utils/concurrent-screen-shares.ts";

const track = { id: "track", kind: "video" };

test("collects two simultaneous participant shares and excludes inactive tracks", () => {
  assert.deepEqual(
    collectScreenShares([
      {
        id: "b",
        name: "Bea",
        screenShareEnabled: true,
        screenShareTracks: { video: track },
      },
      {
        id: "a",
        name: "Ada",
        screenShareEnabled: true,
        screenShareTracks: { video: track },
      },
      {
        id: "c",
        name: "Cam",
        screenShareEnabled: false,
        screenShareTracks: { video: track },
      },
    ]),
    [
      { id: "a", label: "Ada" },
      { id: "b", label: "Bea" },
    ],
  );
});

test("a fifth simultaneous share stays off the four-share grid", () => {
  const participants = ["e", "d", "c", "b", "a"].map((id) => ({
    id,
    name: id.toUpperCase(),
    screenShareEnabled: true,
    screenShareTracks: { video: track },
  }));
  assert.deepEqual(
    limitScreenShares(collectScreenShares(participants), 4).map(
      (item) => item.id,
    ),
    ["a", "b", "c", "d"],
  );
});

test("missing permission is excluded and unhydrated screen shares remain discoverable", () => {
  assert.deepEqual(
    collectScreenShares([
      {
        id: "denied",
        name: "Denied",
        screenShareEnabled: false,
        screenShareTracks: { video: track },
      },
      { id: "unsupported", name: "Unsupported", screenShareEnabled: true },
    ]),
    [{ id: "unsupported", label: "Unsupported" }],
  );
});

function observerFixture() {
  const joinedEvents = new EventEmitter();
  const joined = Object.assign(new Map(), {
    on: joinedEvents.on.bind(joinedEvents),
    off: joinedEvents.off.bind(joinedEvents),
  });
  const peer = (id) =>
    Object.assign(new EventEmitter(), {
      id,
      name: id,
      screenShareEnabled: true,
      manualProducerConfig: { video: true, screenshareVideo: true },
    });
  joined.set("a", peer("a"));
  const self = peer("self");
  const videoSubscribed = new Map();
  const forbidden = () =>
    assert.fail("a renderer must not change SDK media subscriptions");
  const meeting = {
    self,
    participants: {
      joined,
      videoSubscribed,
      viewMode: "ACTIVE_GRID",
      subscribe: forbidden,
      unsubscribe: forbidden,
      setViewMode: forbidden,
    },
  };
  const states = [];
  const stop = observeScreenShares(meeting, () =>
    states.push(collectScreenShares([...joined.values(), self])),
  );
  return {
    joinedEvents,
    joined,
    peer,
    self,
    videoSubscribed,
    meeting,
    states,
    stop,
  };
}

test("observes remote and self publishing without mutating SDK membership or allow-bits", () => {
  const sdk = observerFixture();
  assert.deepEqual(
    sdk.states.at(-1).map((p) => p.id),
    ["a", "self"],
  );
  sdk.joined.get("a").screenShareEnabled = false;
  sdk.joined.get("a").emit("screenShareUpdate");
  assert.deepEqual(
    sdk.states.at(-1).map((p) => p.id),
    ["self"],
  );
  sdk.self.screenShareEnabled = false;
  sdk.self.emit("screenShareUpdate");
  assert.deepEqual(sdk.states.at(-1), []);
  sdk.stop();
  assert.equal(sdk.videoSubscribed.size, 0);
  assert.deepEqual(sdk.joined.get("a").manualProducerConfig, {
    video: true,
    screenshareVideo: true,
  });
});

test("rebinds a replaced participant with the same id and releases every listener", () => {
  const sdk = observerFixture();
  const previous = sdk.joined.get("a");
  const replacement = sdk.peer("a");
  sdk.joined.set("a", replacement);
  sdk.joinedEvents.emit("participantsUpdate");
  assert.equal(previous.listenerCount("screenShareUpdate"), 0);
  replacement.screenShareEnabled = false;
  replacement.emit("screenShareUpdate");
  assert.deepEqual(
    sdk.states.at(-1).map((p) => p.id),
    ["self"],
  );
  sdk.joined.clear();
  sdk.joinedEvents.emit("participantsCleared");
  assert.equal(replacement.listenerCount("screenShareUpdate"), 0);
  sdk.stop();
  assert.equal(sdk.joinedEvents.eventNames().length, 0);
  assert.equal(sdk.self.eventNames().length, 0);
});

test("reconnect and manual mode preserve externally managed subscriptions", () => {
  const sdk = observerFixture();
  const peer = sdk.joined.get("a");
  sdk.videoSubscribed.set("a", peer);
  sdk.self.emit("roomLeft", { state: "disconnected" });
  const replacement = sdk.peer("a");
  sdk.joined.set("a", replacement);
  sdk.self.emit("roomJoined", { reconnected: true });
  assert.equal(peer.listenerCount("screenShareUpdate"), 0);
  assert.equal(replacement.listenerCount("screenShareUpdate"), 1);
  sdk.meeting.participants.viewMode = "MANUAL";
  replacement.emit("screenShareUpdate");
  sdk.stop();
  assert.equal(sdk.videoSubscribed.get("a"), peer);
  assert.equal(replacement.manualProducerConfig.screenshareVideo, true);
});
