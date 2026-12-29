import Cookies from "js-cookie";

export function csrfCookieName(hostname: string) {
  return ["localhost", "127.0.0.1", "[::1]"].includes(hostname)
    ? "csrftoken"
    : "__Host-csrftoken";
}

export function csrfToken(prepare = true): string | undefined {
  const name = csrfCookieName(window.location.hostname);
  const existing = Cookies.get(name);
  if (existing || !prepare) return existing;

  // Prepare a Django-compatible 32-character secret for the first write.
  const secret = Array.from(crypto.getRandomValues(new Uint8Array(16)), byte =>
    byte.toString(16).padStart(2, "0"),
  ).join("");
  Cookies.set(name, secret, {
    path: "/",
    sameSite: "lax",
    secure: name.startsWith("__Host-") || window.location.protocol === "https:",
  });
  return Cookies.get(name);
}
