import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("../platform", () => ({
  useMock: () => false,
}));

vi.mock("../oauth/transport", async (importOriginal) => {
  const original = await importOriginal<typeof import("../oauth/transport")>();
  return { ...original, oauthCallbackTransport: vi.fn() };
});

vi.mock("./http", async (importOriginal) => {
  const original = await importOriginal<typeof import("./http")>();
  return { ...original, request: vi.fn() };
});

import { auth } from "./free2z";
import { request } from "./http";
import { oauthCallbackTransport } from "../oauth/transport";
import {
  configuredSocialProviders,
  parseSocialProvidersStatus,
  SocialProvidersContractError,
} from "./social-providers";

const productionResponse = {
  providers: [
    { provider: "x", configured: true },
    { provider: "google", configured: false },
    { provider: "github", configured: false },
  ],
};

describe("social-provider discovery contract", () => {
  it("normalizes reordered discovery with optional backend reauthentication metadata", () => {
    const status = parseSocialProvidersStatus({ providers: [
      { provider: "github", configured: false, web_reauthentication: true },
      { provider: "google", configured: false },
      { provider: "x", configured: true, web_reauthentication: false },
    ] });
    expect(status).toEqual({ x: true, google: false, github: false });
    expect(configuredSocialProviders(status)).toEqual(["x"]);
  });

  it.each([null, "true", 1, {}, []])("rejects malformed optional metadata %j", (metadata) => {
    expect(() => parseSocialProvidersStatus({ providers: productionResponse.providers.map(
      (entry) => ({ ...entry, web_reauthentication: metadata }),
    ) })).toThrow(SocialProvidersContractError);
  });

  it("never enables providers from truthy internal values", () => {
    expect(configuredSocialProviders({ x: "true", google: 1, github: {} } as never)).toEqual([]);
  });

  beforeEach(() => {
    vi.mocked(request).mockReset();
    vi.mocked(oauthCallbackTransport).mockReset();
    vi.mocked(oauthCallbackTransport).mockResolvedValue("web");
  });

  it("parses the production array and exposes configured X", () => {
    const status = parseSocialProvidersStatus(productionResponse);
    expect(status).toEqual({ x: true, google: false, github: false });
    expect(configuredSocialProviders(status)).toEqual(["x"]);
  });

  it("keeps a valid all-unconfigured response distinct from failure", () => {
    const status = parseSocialProvidersStatus({
      providers: [
        { provider: "x", configured: false },
        { provider: "google", configured: false },
        { provider: "github", configured: false },
      ],
    });
    expect(status).toEqual({ x: false, google: false, github: false });
    expect(configuredSocialProviders(status)).toEqual([]);
  });

  it("rejects omitted providers instead of fabricating an unconfigured value", () => {
    expect(() =>
      parseSocialProvidersStatus({
        providers: [{ provider: "x", configured: true }],
      }),
    ).toThrow(SocialProvidersContractError);
  });

  it("rejects a whole response containing an unknown provider", () => {
    expect(() =>
      parseSocialProvidersStatus({
        providers: [
          { provider: "x", configured: true },
          { provider: "facebook", configured: true },
        ],
      }),
    ).toThrow(SocialProvidersContractError);
  });

  it.each([
    ["null", null],
    ["missing providers", {}],
    ["non-array providers", { providers: {} }],
    ["legacy object map", { x: true, google: false, github: false }],
    ["extra top-level field", { providers: [], configured: true }],
    ["null entry", { providers: [null] }],
    ["missing configured", { providers: [{ provider: "x" }] }],
    [
      "non-boolean configured",
      { providers: [{ provider: "x", configured: "true" }] },
    ],
    [
      "extra entry field",
      {
        providers: [{ provider: "x", configured: true, url: "https://x.com" }],
      },
    ],
    [
      "duplicate provider",
      {
        providers: [
          { provider: "x", configured: true },
          { provider: "x", configured: false },
        ],
      },
    ],
  ])("fails closed for %s", (_name, response) => {
    expect(() => parseSocialProvidersStatus(response)).toThrow(
      SocialProvidersContractError,
    );
  });

  it.each([
    { provider: "future-provider", configured: false },
    { provider: "x", configured: true },
    { provider: "x", configured: 1 },
    { provider: "x", configured: null },
  ])("rejects ambiguous records alongside a complete valid response: %j", (entry) => {
    expect(() => parseSocialProvidersStatus({ providers: [
      ...productionResponse.providers, entry,
    ] })).toThrow(SocialProvidersContractError);
  });

  it("parses at the HTTP boundary instead of returning trusted JSON", async () => {
    vi.mocked(request).mockResolvedValue(productionResponse);

    await expect(auth.socialProviders()).resolves.toEqual({
      x: true,
      google: false,
      github: false,
    });
    expect(request).toHaveBeenCalledWith("/api/auth/social/providers/", {
      anonymous: true,
    });
  });

  it("uses anonymous generic discovery for the web popup transport", async () => {
    vi.mocked(oauthCallbackTransport).mockResolvedValue("web");
    vi.mocked(request).mockResolvedValue(productionResponse);

    await expect(auth.socialProviders()).resolves.toEqual({
      x: true,
      google: false,
      github: false,
    });
    expect(request).toHaveBeenCalledWith("/api/auth/social/providers/", {
      anonymous: true,
    });
  });

  // The bug this replaces (#918): a packaged shell resolved its transport from
  // a native command that does not exist here, so discovery REJECTED and the
  // login screen showed "Couldn't check sign-in options" with a retry that
  // could never succeed. There is no native transport on this surface at all,
  // so the honest answer is that no provider is available — and it must not be
  // reached by asking the backend, which would advertise a provider whose
  // callback could never come back to `tauri://localhost`.
  it("offers no provider, and asks the backend nothing, without a transport", async () => {
    vi.mocked(oauthCallbackTransport).mockResolvedValue("unavailable");
    vi.mocked(request).mockResolvedValue(productionResponse);

    await expect(auth.socialProviders()).resolves.toEqual({
      x: false,
      google: false,
      github: false,
    });
    expect(request).not.toHaveBeenCalled();
  });

  it("rejects malformed HTTP success responses", async () => {
    vi.mocked(request).mockResolvedValue({ x: true });
    await expect(auth.socialProviders()).rejects.toBeInstanceOf(
      SocialProvidersContractError,
    );
  });
});

describe("web-only Apple discovery compatibility", () => {
  it("accepts real optional web metadata while retaining native providers", () => {
    const response = {
      providers: [
        { provider: "x", configured: true, web_reauthentication: false },
        { provider: "google", configured: false, web_reauthentication: false },
        { provider: "github", configured: false, web_reauthentication: false },
        {
          provider: "apple",
          configured: true,
          web_only: true,
          web_reauthentication: true,
        },
      ],
    };
    expect(
      configuredSocialProviders(parseSocialProvidersStatus(response)),
    ).toEqual(["x"]);
  });
  it.each(
    [
      [{ provider: "apple", configured: true }],
      [{ provider: "apple", configured: "true", web_only: true }],
      [
        { provider: "apple", configured: true, web_only: true },
        { provider: "apple", configured: false },
      ],
      [{ provider: "apple", configured: false, web_reauthentication: "false" }],
    ].map((appleRows) => ({ appleRows })),
  )("rejects ambiguous Apple metadata", ({ appleRows }) => {
    expect(() =>
      parseSocialProvidersStatus({
        providers: [...productionResponse.providers, ...appleRows],
      }),
    ).toThrow(SocialProvidersContractError);
  });
});
