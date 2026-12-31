/**
 * SvelteKit adds a fresh nonce to each document and its hydration scripts.
 * Keep the hand-written bootstrap scripts in app.html on the same nonce.
 * Script and worker sources are separate so blob workers can run without
 * granting page scripts the same permission. The video processor and local
 * proof generator compile WebAssembly.
 */
export const CSP_REPORT_PATH = "/csp-report";

/** @type {("self" | "strict-dynamic" | "wasm-unsafe-eval" | `https://${string}.${string}`)[]} */
export const SCRIPT_SRC = [
  // Modern browsers trust the nonced bootstrap and its imports. Keep the
  // direct script origins for browsers without strict-dynamic support.
  "self",
  "strict-dynamic",
  "wasm-unsafe-eval",
  "https://www.google.com",
  "https://www.gstatic.com",
  "https://www.recaptcha.net",
  "https://js.stripe.com",
];

/**
 * Every origin that may serve a reader's embed. This one table decides which
 * frames the sanitizer keeps (embed-sanitize.ts), which of them get
 * `allow-same-origin`, and the document's `frame-src`. The broader list of links
 * eligible for a reader's consent includes provider web pages.
 *
 * Iframely answers with a frame on its own origin, and that frame moves on to
 * the provider's player. The policy applies to that move too, so a player that
 * is reached only through Iframely needs its own line here.
 *
 * `ownOrigin`: the player does not run in an opaque origin. Each was loaded in
 * one and did not play: they read cookies, local storage or Cache Storage at
 * startup, or call their own API with a CORS check. An Iframely frame keeps its
 * sandbox when it moves to the player. Load a new player in an opaque origin
 * before setting this.
 */
export const EMBED_PLAYERS = /** @type {const} */ ([
  { origin: "https://www.youtube.com", ownOrigin: true },
  { origin: "https://www.youtube-nocookie.com", ownOrigin: true },
  { origin: "https://player.vimeo.com", ownOrigin: true },
  { origin: "https://w.soundcloud.com", ownOrigin: true },
  { origin: "https://open.spotify.com", ownOrigin: true },
  { origin: "https://platform.twitter.com", ownOrigin: true },
  { origin: "https://player.twitch.tv", ownOrigin: true },
  { origin: "https://player.kick.com", ownOrigin: true },
  { origin: "https://iframe.ly", ownOrigin: true },
  { origin: "https://cdn.iframe.ly", ownOrigin: true },
  { origin: "https://iframely.net", ownOrigin: true },
  { origin: "https://cdn.iframely.net", ownOrigin: false },
]);

export const EMBED_FRAME_ORIGINS = EMBED_PLAYERS.map(({ origin }) => origin);

// Payment and verification frames belong to the application. They are
// deliberately outside the provider HTML allowed by the embed sanitizer.
export const APPLICATION_FRAME_ORIGINS = /** @type {const} */ ([
  "https://www.google.com",
  "https://google.com",
  "https://recaptcha.google.com",
  "https://www.recaptcha.net",
  "https://recaptcha.net",
  "https://js.stripe.com",
  "https://hooks.stripe.com",
  "https://checkout.stripe.com",
]);

export const FRAME_SRC = [...EMBED_FRAME_ORIGINS, ...APPLICATION_FRAME_ORIGINS];
