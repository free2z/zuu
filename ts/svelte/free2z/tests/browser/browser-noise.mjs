/**
 * Noise the signed-out landing page always produces. Other failures stay visible.
 * @param {"http" | "console"} kind
 * @param {string | { status?: number, url?: string }} value
 */
export function ignoredBrowserNoise(kind, value) {
  if (kind === "http") {
    if (typeof value !== "object" || value === null) return false;
    const status = value.status;
    let pathname = "";
    try {
      pathname = new URL(value.url ?? "").pathname;
    } catch {
      pathname = "";
    }
    return status === 401 && pathname === "/api/auth/user/";
  }
  if (kind === "console") {
    if (typeof value !== "string") return false;
    return (
      value ===
        "Failed to load resource: the server responded with a status of 401 (Unauthorized)" ||
      (value.includes("/api/auth/user/") && value.includes("401"))
    );
  }
  return false;
}
