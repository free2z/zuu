import test from "node:test";
import assert from "node:assert/strict";
import {
  collectScreenShares,
  diffScreenShareSubscriptions,
  deviceCanScreenShare,
  limitScreenShares,
  pickVisibleScreenShares,
  screenShareNotices,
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

const five = ["a", "b", "c", "d", "e"].map((id) => ({ id, label: id }));

test("a selected share past the grid limit takes the last tile", () => {
  const ids = (items) => items.map((item) => item.id);
  assert.deepEqual(ids(pickVisibleScreenShares(five, "a", 4)), [
    "a",
    "b",
    "c",
    "d",
  ]);
  assert.deepEqual(ids(pickVisibleScreenShares(five, "e", 4)), [
    "a",
    "b",
    "c",
    "e",
  ]);
  assert.deepEqual(ids(pickVisibleScreenShares(five, "gone", 4)), [
    "a",
    "b",
    "c",
    "d",
  ]);
});

test("a single share is laid out exactly as before", () => {
  const one = [{ id: "a", label: "Ada" }];
  assert.deepEqual(pickVisibleScreenShares(one, "a", 4), one);
  assert.deepEqual(
    screenShareNotices({
      total: 1,
      visible: 1,
      canShare: false,
      deviceCanShare: true,
      selfSharing: false,
      maxShares: -1,
    }),
    [],
  );
  // The host who is sharing sees no limit notice about their own share.
  assert.deepEqual(
    screenShareNotices({
      total: 1,
      visible: 1,
      canShare: true,
      deviceCanShare: true,
      selfSharing: true,
      maxShares: 1,
    }),
    [],
  );
});

test("limit notices cover overflow, the preset cap and unsupported browsers", () => {
  const base = {
    total: 5,
    visible: 4,
    canShare: true,
    deviceCanShare: true,
    selfSharing: false,
    maxShares: 5,
  };
  assert.deepEqual(screenShareNotices(base), [
    { kind: "overflow", visible: 4, total: 5 },
    { kind: "limitReached", max: 5 },
  ]);
  // No preset cap (RealtimeKit uses -1) means no limit notice.
  assert.deepEqual(screenShareNotices({ ...base, maxShares: -1 }), [
    { kind: "overflow", visible: 4, total: 5 },
  ]);
  assert.deepEqual(
    screenShareNotices({
      ...base,
      total: 0,
      visible: 0,
      deviceCanShare: false,
    }),
    [{ kind: "unsupported" }],
  );
  // Viewers without the preset permission are not told about sharing limits.
  assert.deepEqual(
    screenShareNotices({ ...base, total: 2, visible: 2, canShare: false }),
    [],
  );
});

test("device support mirrors the RealtimeKit toggle check", () => {
  assert.equal(deviceCanScreenShare(undefined), false);
  assert.equal(deviceCanScreenShare({}), false);
  assert.equal(deviceCanScreenShare({ mediaDevices: {} }), false);
  assert.equal(
    deviceCanScreenShare({ mediaDevices: { getDisplayMedia() {} } }),
    true,
  );
});
