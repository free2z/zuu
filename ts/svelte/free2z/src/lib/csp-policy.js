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

// These are the player origins that may serve an actual iframe. The broader
// list of links eligible for a reader's consent includes provider web pages.
export const EMBED_FRAME_ORIGINS = /** @type {const} */ ([
  "https://www.youtube.com",
  "https://www.youtube-nocookie.com",
  "https://player.vimeo.com",
  "https://w.soundcloud.com",
  "https://open.spotify.com",
  "https://platform.twitter.com",
  "https://player.twitch.tv",
  "https://player.kick.com",
  "https://iframe.ly",
  "https://cdn.iframe.ly",
  "https://iframely.net",
  "https://cdn.iframely.net",
]);

// Payment and verification frames belong to the application. They are
// deliberately outside the provider HTML allowed by the embed sanitizer.
export const FRAME_SRC = /** @type {const} */ ([
  ...EMBED_FRAME_ORIGINS,
  "https://www.google.com",
  "https://google.com",
  "https://recaptcha.google.com",
  "https://www.recaptcha.net",
  "https://recaptcha.net",
  "https://js.stripe.com",
  "https://hooks.stripe.com",
  "https://checkout.stripe.com",
]);
