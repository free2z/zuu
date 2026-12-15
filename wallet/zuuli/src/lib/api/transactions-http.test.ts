import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("./http", async (importOriginal) => {
  const original = await importOriginal<typeof import("./http")>();
  return { ...original, request: vi.fn() };
});
vi.mock("../platform", () => ({ useMock: () => false }));

import { tuzi } from "./free2z";
import { request } from "./http";
const requestMock = vi.mocked(request);

describe("tuzi.transactions purchase contract", () => {
  beforeEach(() => requestMock.mockReset());
  it("preserves known non-buy and unknown payload kinds and defaults missing kind to buy", async () => {
    requestMock.mockResolvedValue({
      count: 4,
      next: null,
      previous: null,
      results: [
        {
          id: 1,
          amount: 200,
          tuzis_credited: 200,
          timestamp: "2026-01-01",
          kind: "buy",
        },
        {
          id: 2,
          amount: 100,
          tuzis_credited: 100,
          timestamp: "2026-01-02",
          kind: "donate",
        },
        {
          id: 3,
          amount: 75,
          tuzis_credited: 75,
          timestamp: "2026-01-03",
          kind: "future-kind",
        },
        { id: 4, amount: 50, tuzis_credited: 50, timestamp: "2026-01-04" },
      ],
    });
    const { results: transactions } = await tuzi.transactions();
    expect(requestMock).toHaveBeenCalledWith("/api/stripe/transactions/");
    expect(transactions.map((transaction) => transaction.kind)).toEqual([
      "buy",
      "donate",
      "future-kind",
      "buy",
    ]);
  });

  it("passes issuance proof through and reports the account's purchase count", async () => {
    const proven = {
      id: 9,
      amount: 1100,
      tuzis_credited: 1000,
      timestamp: "2026-02-01",
      status: "credited",
      credited: true,
      credited_m2z: "1000000",
    };
    const unproven = {
      id: 8,
      amount: 500,
      tuzis_credited: 500,
      timestamp: "2026-01-01",
      status: "unavailable",
      credited: false,
      credited_m2z: null,
    };
    requestMock.mockResolvedValue({
      count: 30,
      next: "https://example.test/api/stripe/transactions/?page=2",
      previous: null,
      results: [proven, unproven],
    });
    const page = await tuzi.transactions();
    expect(page.count).toBe(30);
    expect(page.results).toEqual([
      { ...proven, kind: "buy" },
      { ...unproven, kind: "buy" },
    ]);
  });

  it("never reports fewer purchases than it returned", async () => {
    requestMock.mockResolvedValue({
      count: "bogus",
      next: null,
      previous: null,
      results: [
        { id: 1, amount: 1, tuzis_credited: 1, timestamp: "2026-01-01" },
      ],
    });
    expect((await tuzi.transactions()).count).toBe(1);
  });
});
