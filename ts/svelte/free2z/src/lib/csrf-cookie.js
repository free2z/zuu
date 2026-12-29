/** @param {string} hostname */
export function isLoopbackHost(hostname) {
  return ["localhost", "127.0.0.1", "[::1]"].includes(hostname);
}

/** Select one name by browser host, including when the backend uses loopback.
 * @param {string} hostname
 */
export function csrfCookieName(hostname) {
  return isLoopbackHost(hostname) ? "csrftoken" : "__Host-csrftoken";
}

const CSRF_SECRET_LENGTH = 32;
const CSRF_ALLOWED_CHARS =
  "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789";

export function createCSRFToken() {
  const bytes = new Uint8Array(CSRF_SECRET_LENGTH);
  const maxUnbiasedValue =
    Math.floor(256 / CSRF_ALLOWED_CHARS.length) * CSRF_ALLOWED_CHARS.length;
  let token = "";

  while (token.length < CSRF_SECRET_LENGTH) {
    crypto.getRandomValues(bytes);
    for (const byte of bytes) {
      if (byte < maxUnbiasedValue) {
        token += CSRF_ALLOWED_CHARS[byte % CSRF_ALLOWED_CHARS.length];
        if (token.length === CSRF_SECRET_LENGTH) break;
      }
    }
  }

  return token;
}

/** @param {Document} doc */
export function readCsrfCookie(doc) {
  const prefix = csrfCookieName(doc.location.hostname) + "=";
  const cookie = doc.cookie
    .split(/;\s*/)
    .find((part) => part.startsWith(prefix));
  return cookie ? decodeURIComponent(cookie.slice(prefix.length)) : null;
}

/** @param {Document} doc */
export function ensureCsrfCookie(doc) {
  const token = readCsrfCookie(doc);
  if (token) return token;

  // Django accepts an unmasked 32-character CSRF secret when the cookie and
  // X-CSRFToken header match. A write can prepare it without an extra GET.
  const name = csrfCookieName(doc.location.hostname);
  const secure =
    name.startsWith("__Host-") || doc.location.protocol === "https:"
      ? "; Secure"
      : "";
  doc.cookie = `${name}=${createCSRFToken()}; Path=/; SameSite=Lax${secure}`;
  return readCsrfCookie(doc);
}
