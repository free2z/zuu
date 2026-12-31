import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("./http", async (importOriginal) => {
  const original = await importOriginal<typeof import("./http")>();
  return { ...original, request: vi.fn() };
});

import {
  live,
  LivestreamKindContractError,
  LivestreamPriceContractError,
} from "./free2z";
import { request, setToken } from "./http";
import { releaseHostSeat } from "./host-seat";
import type { StreamKind } from "./types";

const requestMock = vi.mocked(request);

/**
 * A minimally valid RealtimeKit-shaped auth token: three base64url segments
 * whose payload carries the claims `live-ticket.ts` requires before it will
 * bind a ticket to a meeting.
 */
function fakeAuthToken(
  claims: Record<string, unknown> = {},
  header: Record<string, unknown> = { alg: "RS256" },
): string {
  const encode = (value: unknown) =>
    btoa(JSON.stringify(value))
      .replace(/=/g, "")
      .replace(/\+/g, "-")
      .replace(/\//g, "_");
  return `${encode(header)}.${encode({
    meetingId: "authoritative-meeting",
    orgId: "production-org",
    participantId: "viewer-participant",
    exp: 2_100_000_000,
    ...claims,
  })}.signature`;
}

function meeting(
  meetingType: unknown,
  ...args: [unknown?, Record<string, unknown>?]
) {
  const [pricePerMinute, extras] = args;
  return {
    id: 814,
    creator: { username: "alice", full_name: "Alice" },
    meeting_id: "authoritative-meeting",
    meeting_type: meetingType,
    live_now: true,
    price_per_minute: arguments.length > 1 ? pricePerMinute : "2.00",
    admission_minimum_tuzis:
      extras &&
      Object.prototype.hasOwnProperty.call(extras, "admission_minimum_tuzis")
        ? extras.admission_minimum_tuzis
        : 75,
  };
}

describe("PPV livestream HTTP contract", () => {
  beforeEach(() => requestMock.mockReset());

  it("round-trips the authoritative ppv kind through listing, status, and participant join", async () => {
    const participantToken = fakeAuthToken({
      participantId: "participant-ticket",
    });
    requestMock
      .mockResolvedValueOnce({ results: [meeting("ppv")] })
      .mockResolvedValueOnce({
        ppv: { meeting_type: "ppv", participants: 3 },
      })
      .mockResolvedValueOnce({
        meeting_id: "authoritative-meeting",
        auth_token: participantToken,
      });

    const [stream] = await live.listPublic({ force: true });
    expect(stream).toMatchObject({
      id: "814",
      username: "alice",
      kind: "ppv",
      price_tuzis: 75,
      admission_minimum_tuzis: 75,
      price_per_minute: "2.00",
    });
    await expect(live.status("alice", stream!.kind)).resolves.toEqual({
      live: true,
      participants: 3,
    });

    await expect(
      live.join("alice", stream!.kind, undefined, "participant", {
        expectedActorId: 31,
        approvedPrice: stream!.price_per_minute!,
        admissionIdempotencyKey: "admission-attempt-1",
      }),
    ).resolves.toMatchObject({
      authToken: participantToken,
      meetingId: "authoritative-meeting",
      as: "participant",
    });
    expect(requestMock.mock.calls.map(([path]) => path)).toEqual([
      "/api/dyte/public/",
      "/api/dyte/alice/live-status",
      "/api/dyte/alice/ppv",
    ]);
    expect(requestMock.mock.calls[2]?.[1]).toMatchObject({
      method: "POST",
      body: {
        expected_actor_id: 31,
        price_per_minute: "2.00",
        admission_idempotency_key: "admission-attempt-1",
      },
    });
  });

  it("uses the ppv wire enum for the existing host-start endpoint", async () => {
    const hostToken = fakeAuthToken({ participantId: "host-ticket" });
    setToken("synthetic-owner");
    requestMock
      .mockResolvedValueOnce({ id: 81, username: "alice", tuzis: "500" })
      .mockImplementationOnce(async (_path, options) => ({
        host_session: (options?.body as { host_session: string }).host_session,
        meeting_id: "authoritative-meeting",
        auth_token: hostToken,
      }));

    const result = await live.start("ppv", {
      title: "A title",
      pricePerMinute: 100,
    });
    expect(result).toMatchObject({
      ticket: {
        authToken: hostToken,
        meetingId: "authoritative-meeting",
        as: "host",
      },
    });
    expect(requestMock.mock.calls.map(([path]) => path)).toEqual([
      "/api/auth/user/",
      "/api/dyte/alice/ppv",
    ]);
    expect(requestMock.mock.calls[1][1]?.body).toEqual({
      role: "host",
      host_session: result.ticket.hostSeat!.session,
      expected_actor_id: 81,
      price_per_minute: "100.00",
      title: "A title",
    });
    releaseHostSeat(result.ticket.hostSeat!, false);
    setToken(null);
  });

  it.each([
    ["0.01", 16],
    ["2.00", 75],
    ["8.30", 264],
    ["9999.99", 300_015],
  ])(
    "computes the exact backend PPV entry price for %s",
    async (rate, price) => {
      requestMock.mockResolvedValueOnce({
        results: [meeting("ppv", rate, { admission_minimum_tuzis: price })],
      });

      const [stream] = await live.listPublic({ force: true });

      expect(stream?.price_tuzis).toBe(price);
    },
  );

  it.each([undefined, null, 0, -1, "75", 75.5])(
    "rejects a missing or invalid backend admission minimum %j",
    async (minimum) => {
      requestMock.mockResolvedValueOnce({
        results: [meeting("ppv", "2.00", { admission_minimum_tuzis: minimum })],
      });
      await expect(live.listPublic({ force: true })).rejects.toBeInstanceOf(
        LivestreamPriceContractError,
      );
    },
  );

  it.each([undefined, null, 2, "", "0", "0.00", "-1", "1e2", "1.234", "nope"])(
    "rejects the invalid PPV rate %j",
    async (rate) => {
      requestMock.mockResolvedValueOnce({ results: [meeting("ppv", rate)] });

      await expect(live.listPublic({ force: true })).rejects.toBeInstanceOf(
        LivestreamPriceContractError,
      );
    },
  );

  it.each(["pay-per-view", "subscriber", "unknown", null])(
    "rejects the non-contract listing kind %j instead of classifying it as free or paid",
    async (meetingType) => {
      requestMock.mockResolvedValueOnce({ results: [meeting(meetingType)] });

      await expect(live.listPublic({ force: true })).rejects.toBeInstanceOf(
        LivestreamKindContractError,
      );
    },
  );

  it("rejects the invented pay-per-view alias before join or host requests", async () => {
    const invalidAlias = "pay-per-view" as StreamKind;

    await expect(live.join("alice", invalidAlias)).rejects.toBeInstanceOf(
      LivestreamKindContractError,
    );
    await expect(live.start(invalidAlias)).rejects.toBeInstanceOf(
      LivestreamKindContractError,
    );
    expect(requestMock).not.toHaveBeenCalled();
  });

  it("rejects an invalid status kind before making a request", async () => {
    const invalidAlias = "pay-per-view" as StreamKind;

    await expect(live.status("alice", invalidAlias)).rejects.toBeInstanceOf(
      LivestreamKindContractError,
    );
    expect(requestMock).not.toHaveBeenCalled();
  });

  it.each([
    ["unknown key", { legacy: { meeting_type: "ppv", participants: 3 } }],
    [
      "unknown entry kind",
      { ppv: { meeting_type: "legacy", participants: 3 } },
    ],
    ["missing entry kind", { ppv: { participants: 3 } }],
    [
      "mismatched key and entry",
      { ppv: { meeting_type: "broadcast", participants: 3 } },
    ],
  ])("rejects a status response with %s", async (_description, response) => {
    requestMock.mockResolvedValueOnce(response);

    await expect(live.status("alice", "ppv")).rejects.toBeInstanceOf(
      LivestreamKindContractError,
    );
  });
});
