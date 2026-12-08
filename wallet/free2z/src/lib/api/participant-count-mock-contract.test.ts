import { afterEach, describe, expect, it, vi } from "vitest";

vi.mock("../platform", () => ({ useMock: () => true }));

import { live } from "./free2z";

describe("mock participant count hydration", () => {
  it("keeps a missing creator unavailable instead of coercing it to zero", async () => {
    await expect(live.status("missing-creator")).resolves.toEqual({
      live: false,
      participants: null,
    });
  });
});

describe("mock public room identity", () => {
  afterEach(() => vi.useRealTimers());

  it("uses the same distinct identity for discovery, detail and join tickets", async () => {
    vi.useFakeTimers();
    const listing = live.listPublic();
    await vi.runAllTimersAsync();
    const streams = (await listing).filter((stream) => stream.live);
    expect(streams.length).toBeGreaterThan(1);
    expect(new Set(streams.map((stream) => stream.meetingId)).size).toBe(
      streams.length,
    );
    for (const stream of streams) {
      expect(stream.meetingId).toBeTruthy();
      const joining = live.join(stream.username, stream.kind);
      await vi.runAllTimersAsync();
      expect((await joining).meetingId).toBe(stream.meetingId);
      const detail = live.getPublic(stream.meetingId!);
      await vi.runAllTimersAsync();
      expect(await detail).toEqual(stream);
    }
  });
});
