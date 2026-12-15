import { describe, expect, it } from "vitest";
import {
  kindMeta,
  m2zToTuzis,
  provenIssuedM2z,
  zatoshisFromQuote,
} from "./lib";

describe("zatoshisFromQuote", () => {
  it("preserves the backend's exact quoted zatoshi amount", () => {
    expect(zatoshisFromQuote({ zec_amount: "1.00000001" })).toBe(100_000_001);
  });

  it.each(["1.000000001", "1e3", "NaN", "90071992.54740992"])(
    "rejects unusable quote amount %s",
    (zec_amount) => {
      expect(zatoshisFromQuote({ zec_amount })).toBeNull();
    },
  );
});

describe("kindMeta", () => {
  it.each(["__proto__", "constructor", "toString", "future-kind"])(
    "uses safe fallback metadata for unknown kind %s",
    (kind) => {
      expect(kindMeta(kind)).toMatchObject({
        label: "Activity",
        badge: "secondary",
      });
      expect(kindMeta(kind).icon).toBe(kindMeta("future-kind").icon);
    },
  );
  it("preserves known non-buy kinds", () => {
    expect(kindMeta("donate").label).toBe("Tip");
  });
});

describe("provenIssuedM2z", () => {
  it("returns the exact issued m2Z only for proven credited purchases", () => {
    expect(
      provenIssuedM2z({
        status: "credited",
        credited: true,
        credited_m2z: "2000500",
      }),
    ).toBe(2_000_500n);
  });

  it.each([
    { status: "unavailable", credited: false, credited_m2z: null },
    { status: "credited", credited: false, credited_m2z: "1000" },
    { status: "credited", credited: true, credited_m2z: null },
    { status: "credited", credited: true, credited_m2z: "-1000" },
    { status: "credited", credited: true, credited_m2z: "1e3" },
    { status: "credited", credited: true, credited_m2z: "" },
    { status: "pending", credited: true, credited_m2z: "1000" },
    {},
  ])("treats unproven issuance %j as unavailable, never zero", (row) => {
    expect(provenIssuedM2z(row)).toBeNull();
  });

  it("converts m2Z to 2Z exactly to three decimals", () => {
    expect(m2zToTuzis(2_000_500n)).toBe(2000.5);
    expect(m2zToTuzis(1n)).toBe(0.001);
    expect(m2zToTuzis(0n)).toBe(0);
  });
});
