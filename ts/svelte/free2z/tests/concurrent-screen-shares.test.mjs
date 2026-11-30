import test from "node:test";
import assert from "node:assert/strict";
import {
  collectScreenShares,
  diffScreenShareSubscriptions,
  limitScreenShares,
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

test("stop and participant leave remove their screenshare subscription", () => {
  assert.deepEqual(diffScreenShareSubscriptions(["a", "b"], ["b"]), {
    subscribe: [],
    unsubscribe: ["a"],
  });
  assert.deepEqual(diffScreenShareSubscriptions(["b"], []), {
    subscribe: [],
    unsubscribe: ["b"],
  });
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
