import test from "node:test";
import assert from "node:assert/strict";
import {
  canPublishScreenShare,
  collectScreenShares,
  diffScreenShareSubscriptions,
  deviceCanScreenShare,
  limitScreenShares,
  performScreenShare,
  pickVisibleScreenShares,
  publishesOneScreenPerParticipant,
  screenShareControl,
  screenShareJoined,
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

const allowed = {
  intent: "start",
  joined: true,
  permission: "ALLOWED",
  stageStatus: "ON_STAGE",
  stageKnown: true,
  deviceCanShare: true,
  selfSharing: false,
  activeShares: 1,
  maxShares: -1,
  screenShareTracks: { audio: null, video: null },
};

test("a second participant can start while another share is up", () => {
  assert.deepEqual(screenShareControl(allowed), { action: "start" });
  assert.deepEqual(
    screenShareControl({ ...allowed, maxShares: 0, activeShares: 3 }),
    { action: "start" },
  );
});

test("one screen per participant stays up and is not sent to the provider again", () => {
  assert.equal(
    publishesOneScreenPerParticipant({ audio: null, video: { id: "v" } }),
    true,
  );
  assert.equal(publishesOneScreenPerParticipant([{ id: "v" }]), false);
  assert.deepEqual(
    screenShareControl({ ...allowed, selfSharing: true, activeShares: 1 }),
    { action: "blocked", reason: "oneScreen" },
  );
  assert.deepEqual(
    screenShareControl({
      ...allowed,
      selfSharing: true,
      activeShares: 1,
      screenShareTracks: [{ video: { id: "a" } }],
    }),
    { action: "share-another" },
  );
});

test("a full room and the stage hold block a new share without a stop", () => {
  assert.deepEqual(
    screenShareControl({ ...allowed, maxShares: 1, activeShares: 1 }),
    { action: "blocked", reason: "roomLimit" },
  );
  assert.deepEqual(
    screenShareControl({
      ...allowed,
      permission: "CAN_REQUEST",
      stageStatus: "OFF_STAGE",
    }),
    { action: "blocked", reason: "offStage" },
  );
  assert.deepEqual(
    screenShareControl({
      ...allowed,
      permission: "CAN_REQUEST",
      stageStatus: "ON_STAGE",
    }),
    { action: "start" },
  );
  assert.deepEqual(
    screenShareControl({ ...allowed, stageStatus: "OFF_STAGE" }),
    { action: "blocked", reason: "offStage" },
  );
  assert.equal(
    canPublishScreenShare({
      permission: "CAN_REQUEST",
      stageKnown: false,
    }),
    false,
  );
  assert.equal(screenShareJoined("init"), false);
  assert.equal(screenShareJoined(undefined), true);
  assert.deepEqual(
    screenShareControl({ ...allowed, selfSharing: true, intent: "stop" }),
    { action: "stop" },
  );
});

test("a refused or cancelled start never stops the share that is up", async () => {
  const calls = [];
  const sdk = {
    enableScreenShare: async () => {
      calls.push("enable");
      throw new Error("provider rejected");
    },
    disableScreenShare: async () => {
      calls.push("disable");
    },
  };
  assert.equal(
    await performScreenShare({ action: "start" }, sdk, () => true),
    "rejected",
  );
  const silent = {
    enableScreenShare: async () => {
      calls.push("enable-silent");
    },
    disableScreenShare: async () => {
      calls.push("disable");
    },
  };
  assert.equal(
    await performScreenShare({ action: "start" }, silent, () => false),
    "rejected",
  );
  const cancel = {
    enableScreenShare: async () => {
      calls.push("enable-cancel");
      const error = new Error("picker dismissed");
      error.name = "NotAllowedError";
      throw error;
    },
    disableScreenShare: async () => {
      calls.push("disable");
    },
  };
  assert.equal(
    await performScreenShare({ action: "start" }, cancel, () => true),
    "cancelled",
  );
  assert.equal(
    await performScreenShare(
      { action: "blocked", reason: "oneScreen" },
      sdk,
      () => true,
    ),
    "blocked",
  );
  assert.deepEqual(calls, ["enable", "enable-silent", "enable-cancel"]);
});

test("stopping a share only disables that participant", async () => {
  const calls = [];
  let sharing = true;
  const sdk = {
    enableScreenShare: async () => {
      calls.push("enable");
    },
    disableScreenShare: async () => {
      calls.push("disable");
      sharing = false;
    },
  };
  assert.equal(
    await performScreenShare({ action: "stop" }, sdk, () => sharing),
    "ok",
  );
  assert.deepEqual(calls, ["disable"]);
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
