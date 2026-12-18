import { renderToStaticMarkup } from "react-dom/server";
import { MemoryRouter } from "react-router";
import { describe, expect, it, vi } from "vitest";

const state = vi.hoisted(() => ({
  user: { username: "alice" },
  loading: false,
}));
const asyncState = vi.hoisted(() => ({
  data: null as { results: any[]; count: number } | null,
  loading: false,
  error: null as Error | null,
  reload: vi.fn(),
}));
vi.mock("@/store/session", () => ({
  useSession: (selector: (value: typeof state) => unknown) => selector(state),
}));
vi.mock("@/hooks/useAsync", () => ({ useAsync: () => asyncState }));
vi.mock("@/lib/api/free2z", () => ({ tuzi: { transactions: vi.fn() } }));

import { ActivityTab } from "./ActivityTab";

function renderTab() {
  return renderToStaticMarkup(
    <MemoryRouter>
      <ActivityTab />
    </MemoryRouter>,
  );
}

describe("ActivityTab purchase scope", () => {
  it("shows purchase-only empty state without broader activity claims", () => {
    asyncState.data = { results: [], count: 0 };
    const markup = renderTab();
    expect(markup).toContain("No card purchases yet");
    expect(markup).toContain("available card purchase history");
    expect(markup).not.toMatch(/tips|charges|total spent|full history/i);
  });

  it("labels only the displayed purchase page and renders unknown kinds safely", () => {
    asyncState.data = {
      count: 2,
      results: [
        {
          id: 1,
          amount: 100,
          tuzis_credited: 100,
          timestamp: "2026-01-01",
          status: "credited",
          credited: true,
          credited_m2z: "100000",
          kind: "donate",
        },
        {
          id: 2,
          amount: 200,
          tuzis_credited: 200,
          timestamp: "2026-01-02",
          status: "credited",
          credited: true,
          credited_m2z: "200000",
          kind: "future-kind",
        },
      ],
    };
    const markup = renderTab();
    expect(markup).toContain("Purchases shown");
    expect(markup).toContain("Tip");
    expect(markup).toContain("Activity");
    expect(markup).not.toMatch(/total spent|all purchases|full history/i);
    expect((markup.match(/<svg/g) ?? []).length).toBeGreaterThan(0);
  });

  it("shows unproven issuance as unavailable and excludes it from the total", () => {
    asyncState.data = {
      count: 2,
      results: [
        {
          id: 2,
          amount: 1100,
          tuzis_credited: 1000,
          timestamp: "2026-02-01",
          status: "credited",
          credited: true,
          credited_m2z: "1000500",
          kind: "buy",
        },
        {
          id: 1,
          amount: 99_999,
          tuzis_credited: 77_777,
          timestamp: "2026-01-01",
          status: "unavailable",
          credited: false,
          credited_m2z: null,
          kind: "buy",
        },
      ],
    };
    const markup = renderTab();
    expect(markup).toContain("+1,000.5 2Z");
    expect(markup).toContain("Credit unconfirmed");
    expect(markup).toContain(
      "Excludes 1 purchase whose credit could not be confirmed.",
    );
    // The nominal amount of the unproven row is neither shown nor totalled.
    expect(markup).not.toMatch(/77,777/);
    expect(markup).not.toMatch(/78,777/);
    expect(markup).not.toContain("Showing the latest");
  });

  it("says when more card purchases exist than the page shows", () => {
    asyncState.data = {
      count: 30,
      results: [
        {
          id: 3,
          amount: 600,
          tuzis_credited: 500,
          timestamp: "2026-03-01",
          status: "credited",
          credited: true,
          credited_m2z: "500000",
          kind: "buy",
        },
      ],
    };
    const markup = renderTab();
    expect(markup).toContain("Showing the latest 1 of 30 card purchases.");
    expect(markup).not.toContain("Excludes");
  });
});
