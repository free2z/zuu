import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("./http", async (importOriginal) => {
  const original = await importOriginal<typeof import("./http")>();
  return { ...original, request: vi.fn() };
});

import { live } from "./free2z";
import { request } from "./http";

const requestMock = vi.mocked(request);

describe("broadcast usage", () => {
  beforeEach(() => requestMock.mockReset());

  it("keeps a recorded fee partial and never treats history as complete", async () => {
    requestMock.mockResolvedValueOnce({
      amount_2z: 40,
      complete: false,
      as_of: "2026-11-29T23:00:00Z",
      status: "available",
    });

    await expect(live.broadcastUsage("alice")).resolves.toEqual({
      amount2z: "40",
      complete: false,
      asOf: "2026-11-29T23:00:00Z",
      status: "available",
    });
    expect(requestMock).toHaveBeenCalledWith(
      "/api/dyte/alice/broadcast-usage",
      { cache: "no-store" },
    );
  });

  it.each([
    ["0.750", "0.750"],
    ["0.001", "0.001"],
    ["0.999", "0.999"],
    ["1.000", "1.000"],
    ["40.125", "40.125"],
    [null, null],
  ])(
    "keeps a settled %j as the exact decimal string %j (#1743)",
    async (wire, exact) => {
      requestMock.mockResolvedValueOnce({
        amount_2z: wire,
        complete: false,
        as_of: "2026-11-29T23:00:00Z",
        status: wire === null ? "unavailable" : "available",
      });

      await expect(live.broadcastUsage("alice")).resolves.toMatchObject({
        amount2z: exact,
      });
    },
  );

  it.each([0.75, -1, "-0.750", "0.7500", "1e3", "", true])(
    "rejects a malformed amount %j instead of guessing",
    async (wire) => {
      requestMock.mockResolvedValueOnce({
        amount_2z: wire,
        complete: false,
        as_of: "2026-11-29T23:00:00Z",
        status: "available",
      });

      await expect(live.broadcastUsage("alice")).rejects.toThrow(
        "Malformed broadcast usage response.",
      );
    },
  );

  it("rejects a response that claims the fee history is complete", async () => {
    requestMock.mockResolvedValueOnce({
      amount_2z: 40,
      complete: true,
      as_of: "2026-11-29T23:00:00Z",
      status: "available",
    });

    await expect(live.broadcastUsage("alice")).rejects.toThrow(
      "Malformed broadcast usage response.",
    );
  });
});
