import test from "node:test";
import assert from "node:assert/strict";
import { EventEmitter } from "node:events";
import {
  collectScreenShares,
  diffScreenShareSubscriptions,
  limitScreenShares,
  manageScreenShareSubscriptions,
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

function sdkFixture(preSubscribed = false) {
  const calls = [];
  const pending = [];
  const self = new EventEmitter();
  const participants = Object.assign(new EventEmitter(), {
    viewMode: "MANUAL",
    joined: new Map(
      ["a", "b"].map((id) => [
        id,
        {
          manualProducerConfig: { screenshareVideo: preSubscribed },
        },
      ]),
    ),
    subscribe(ids) {
      assert.equal(this.viewMode, "MANUAL", "SDK error1206 outside MANUAL");
      calls.push(`subscribe:${ids}`);
      for (const id of ids)
        this.joined.get(id).manualProducerConfig.screenshareVideo = true;
      // RealtimeKit2.1 writes flags synchronously before returning its promise.
      return new Promise((resolve) => pending.push(resolve));
    },
    unsubscribe(ids) {
      assert.equal(this.viewMode, "MANUAL", "SDK error1206 outside MANUAL");
      calls.push(`unsubscribe:${ids}`);
      for (const id of ids)
        this.joined.get(id).manualProducerConfig.screenshareVideo = false;
      return Promise.resolve();
    },
  });
  return {
    meeting: { participants, self },
    calls,
    mode(viewMode) {
      participants.viewMode = viewMode;
      participants.emit("viewModeChanged", {
        viewMode,
        currentPage: 1,
        pageCount: 1,
      });
    },
    async resolve() {
      pending.splice(0).forEach((resolve) => resolve());
      await Promise.resolve();
    },
  };
}

const noFailure = (error) => assert.equal(error, null);

test("SDK default subscriptions are never adopted or released", () => {
  const sdk = sdkFixture(true);
  const control = manageScreenShareSubscriptions(sdk.meeting, noFailure);
  control.update(["a", "b"]);
  sdk.mode("ACTIVE_GRID");
  sdk.mode("MANUAL");
  control.dispose();
  assert.deepEqual(sdk.calls, []);
  assert.equal(sdk.meeting.participants.listenerCount("viewModeChanged"), 0);
});

test("owned manual flags survive automatic mode and release on stop or disposal", async () => {
  const sdk = sdkFixture();
  const control = manageScreenShareSubscriptions(sdk.meeting, noFailure);
  control.update(["a", "b"]);
  assert.equal(
    sdk.meeting.participants.joined.get("a").manualProducerConfig
      .screenshareVideo,
    true,
  );
  sdk.mode("ACTIVE_GRID");
  await sdk.resolve();
  sdk.mode("MANUAL");
  assert.deepEqual(sdk.calls, ["subscribe:a", "subscribe:b"]);
  control.update(["a"]);
  control.dispose();
  assert.deepEqual(sdk.calls, [
    "subscribe:a",
    "subscribe:b",
    "unsubscribe:b",
    "unsubscribe:a",
  ]);
  assert.equal(sdk.meeting.participants.listenerCount("viewModeChanged"), 0);
});

test("unmount in automatic mode defers manual cleanup until SDK permits it", async () => {
  const sdk = sdkFixture();
  const control = manageScreenShareSubscriptions(sdk.meeting, noFailure);
  control.update(["a"]);
  sdk.mode("ACTIVE_GRID");
  control.dispose();
  await sdk.resolve();
  assert.deepEqual(sdk.calls, ["subscribe:a"]);
  sdk.mode("MANUAL");
  assert.deepEqual(sdk.calls, ["subscribe:a", "unsubscribe:a"]);
  assert.equal(sdk.meeting.participants.listenerCount("viewModeChanged"), 0);
  assert.equal(sdk.meeting.self.listenerCount("roomLeft"), 0);
});

test("leaving the room removes deferred cleanup and ignores a late completion", async () => {
  const sdk = sdkFixture();
  const control = manageScreenShareSubscriptions(sdk.meeting, noFailure);
  control.update(["a"]);
  sdk.mode("ACTIVE_GRID");
  control.dispose();
  sdk.meeting.self.emit("roomLeft", { state: "left" });
  await sdk.resolve();
  sdk.mode("MANUAL");
  assert.deepEqual(sdk.calls, ["subscribe:a"]);
  assert.equal(sdk.meeting.participants.listenerCount("viewModeChanged"), 0);
  assert.equal(sdk.meeting.self.listenerCount("roomLeft"), 0);
});

test("stop and rejoin during an outstanding subscription never duplicate ownership", async () => {
  const sdk = sdkFixture();
  const control = manageScreenShareSubscriptions(sdk.meeting, noFailure);
  control.update(["a"]);
  control.update([]);
  control.update(["a"]);
  await sdk.resolve();
  control.dispose();
  assert.deepEqual(sdk.calls, ["subscribe:a", "unsubscribe:a"]);
});
