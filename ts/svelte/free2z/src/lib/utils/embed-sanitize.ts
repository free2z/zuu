import DOMPurify from "isomorphic-dompurify";
import { EMBED_FRAME_ORIGINS } from "../csp-policy.js";
import { getSafeHttpUrl } from "./safe-url";

/**
 * Sanitizer for third-party embed HTML — today, whatever `cdn.iframe.ly`
 * returns for an AUTHOR-CHOSEN url (`::embed[https://attacker.example/page]`).
 *
 * The trust model is the point. Iframely is a proxy, not an authority: the page
 * being embedded controls its own oEmbed / `og:video:iframe` metadata, so an
 * author who controls the target page controls the HTML that comes back here.
 * DOMPurify alone is not enough for that, because the dangerous result is not
 * malformed markup — it is a perfectly well-formed `<iframe>` doing exactly
 * what iframes do .
 *
 * `style` stays allowed here — Iframely's responsive wrapper is built from
 * `position:relative` + `padding-bottom:56.25%` and a `position:absolute`
 * child, so a CSS property allowlist tight enough to stop a full-viewport
 * overlay would also flatten every embed's aspect ratio. The overlay is
 * contained geometrically instead: `.iframely-embed-shell` in
 * ExternalEmbed.svelte carries `contain: paint`, which makes the shell the
 * containing block for `absolute` AND `fixed` descendants and clips them to it.
 * Keep that rule and this comment together.
 */

/**
 * Attributes an embed may keep. `sandbox` is in the list because Iframely
 * sometimes sends its own; ours overwrites it unconditionally below.
 */
const EMBED_ALLOWED_ATTRIBUTES = [
  "allow",
  "allowfullscreen",
  "frameborder",
  "height",
  "loading",
  "referrerpolicy",
  "sandbox",
  "scrolling",
  "src",
  "style",
  "width",
];

/**
 * The sandbox forced onto EVERY embedded iframe.
 *
 * Chosen tokens and why each earns its place:
 *   allow-scripts                    every player is a JS app
 *   allow-popups                     "watch on YouTube", "open in Spotify"
 *   allow-popups-to-escape-sandbox   or the popup inherits this sandbox and
 *                                    breaks the destination site
 *   allow-forms                      polls, comment and search widgets
 *   allow-modals                     doc/PDF viewers that call print()/alert()
 *   allow-presentation               casting a video to a second screen
 *
 * Deliberately absent — these are the escape hatches, not features:
 *   allow-top-navigation(-by-user-activation)  a consented embed must never be
 *                                    able to navigate free2z.cash away
 *   allow-downloads                  no drive-by file prompts from an embed
 *   allow-pointer-lock, allow-orientation-lock, allow-storage-access-by-user-
 *   activation                       nothing we host needs them
 *
 * `allow-same-origin` is decided per frame by `embedSandbox`, never here.
 */
export const EMBED_SANDBOX_TOKENS = [
  "allow-scripts",
  "allow-popups",
  "allow-popups-to-escape-sandbox",
  "allow-forms",
  "allow-modals",
  "allow-presentation",
].join(" ");

/**
 * Players that need their own origin to run. Each was loaded in an opaque
 * origin and did not play: they read cookies, local storage or Cache Storage at
 * startup, or call their own API with a CORS check. An Iframely frame replaces
 * itself with the provider's player, which keeps the sandbox of the frame.
 *
 * A provider missing from this list runs in an opaque origin. Load it that way
 * before adding it.
 */
const OWN_ORIGIN_PLAYERS: ReadonlySet<string> = new Set<
  (typeof EMBED_FRAME_ORIGINS)[number]
>([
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
]);

/**
 * The sandbox for one frame: `tokens`, plus `allow-same-origin` when `src` is a
 * player that needs it.
 *
 * A frame with the grant stays on another origin than the page. The grant covers
 * only the third-party players listed above and never `pageOrigin`. The document
 * policy's `frame-src` (FRAME_SRC in csp-policy.js), which also applies to
 * redirects and later navigation, does not list the site. Keep it out of both.
 */
export function embedSandbox(
  src: string,
  pageOrigin: string,
  tokens: string = EMBED_SANDBOX_TOKENS,
): string {
  const url = getSafeHttpUrl(src);
  const origin = url && new URL(url).origin;
  return origin && origin !== pageOrigin && OWN_ORIGIN_PLAYERS.has(origin)
    ? `${tokens} allow-same-origin`
    : tokens;
}

/**
 * Permissions-Policy features an embed may be delegated through `allow=`.
 *
 * `allow` is a delegation of the READER's permissions, and the browser's
 * consent prompt names the top-level site — so an `allow="camera; microphone;
 * geolocation"` in a hostile Iframely response asks the visitor for their
 * camera on behalf of free2z.cash. Sandboxing does not restrict this, so it
 * gets its own allowlist: the media features real players ask for, and nothing
 * that reaches a sensor, a payment sheet or a device.
 *
 * `clipboard-write` is deliberately NOT here even though YouTube asks for it.
 * On a site where readers copy and paste Zcash addresses, an embed that can
 * replace the clipboard contents on a plausible "play" click is an address-swap
 * primitive that costs someone real money. The price of refusing it is a broken
 * "copy link" button inside a third-party player.
 */
const EMBED_ALLOWED_PERMISSIONS = new Set([
  "accelerometer",
  "autoplay",
  "encrypted-media",
  "fullscreen",
  "gyroscope",
  "picture-in-picture",
  "web-share",
]);

const playerOrigins = new Set<string>(EMBED_FRAME_ORIGINS);

function filterAllowAttribute(value: string): string {
  return value
    .split(";")
    .map((entry) => entry.trim())
    .filter((entry) => {
      if (!entry) return false;
      // `camera 'self' https://x.example` -> feature name is the first token.
      const feature = entry.split(/\s+/)[0].toLowerCase();
      return EMBED_ALLOWED_PERMISSIONS.has(feature);
    })
    .join("; ");
}

/**
 * Sanitize provider HTML and force our iframe policy onto what survives.
 *
 * `pageOrigin` is the origin the HTML will be inserted into — `location.origin`
 * in the browser. It is a parameter rather than a global read so this stays a
 * pure function that can be tested without a live page (and so it does not
 * touch `window`, which would break if this module is ever imported on the SSR
 * path).
 */
export function sanitizeEmbedHtml(html: string, pageOrigin: string): string {
  if (!html) {
    return "";
  }

  // RETURN_DOM gives us the sanitized tree to harden before it is serialized,
  // instead of a string we would have to re-parse (or, worse, regex).
  const body = DOMPurify.sanitize(html, {
    ADD_TAGS: ["iframe"],
    // A legitimate `iframe=1&omit_script=1` response is a wrapper div and an
    // iframe — never a form control. Allowing them lets a hostile provider
    // paint a "your Free2Z session has expired" login form in OUR chrome, with
    // no script and no iframe involved, and post the credentials wherever it
    // likes. Nothing is lost by refusing them: real form UI lives inside the
    // provider's own iframe, which this never reaches.
    //
    // `style` is here for a different reason: CSS selectors are DOCUMENT-wide.
    // A `<style>` smuggled through a provider response is not contained by
    // anything this file does — not the iframe sandbox, not `contain: paint`,
    // not the `max-height` cap — because it can target `html`, `body`, our
    // navigation or our forms directly. Production CSP allows inline styles
    // (`style-src 'unsafe-inline'`), so it applies. Nothing Iframely returns
    // needs one; the responsive wrapper is built from `style=` ATTRIBUTES,
    // which this does not touch. Same reasoning as `FORBID_TAGS: ["style"]` in
    // markdown-sanitize.ts  — a second sanitizer needs the same answer.
    FORBID_TAGS: [
      "button",
      "form",
      "input",
      "label",
      "option",
      "select",
      "style",
      "textarea",
    ],
    ADD_ATTR: EMBED_ALLOWED_ATTRIBUTES,
    ALLOWED_URI_REGEXP: /^(?:https?:|\/(?!\/)|[#?]|[^:/?#]+(?:[/?#]|$)|$)/i,
    RETURN_DOM: true,
  }) as unknown as HTMLElement;

  for (const iframe of Array.from(body.querySelectorAll("iframe"))) {
    iframe.removeAttribute("srcdoc");
    const src = getSafeHttpUrl(iframe.getAttribute("src"));
    const url = src ? new URL(src) : null;
    if (
      !url ||
      url.origin === pageOrigin ||
      !playerOrigins.has(url.origin) ||
      url.username ||
      url.password
    ) {
      iframe.remove();
      continue;
    }

    iframe.setAttribute("src", url.href);
    iframe.setAttribute("sandbox", embedSandbox(url.href, pageOrigin));
    iframe.setAttribute("referrerpolicy", "strict-origin-when-cross-origin");

    const allow = iframe.getAttribute("allow");
    if (allow) {
      const filtered = filterAllowAttribute(allow);
      if (filtered) {
        iframe.setAttribute("allow", filtered);
      } else {
        iframe.removeAttribute("allow");
      }
    }
  }

  return body.innerHTML;
}
