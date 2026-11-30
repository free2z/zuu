/** Noise the signed-out landing page always produces. Other failures stay visible. */
export function ignoredBrowserNoise(kind, value) {
  if (kind === "http") {
    const status = value.status;
    let pathname = "";
    try {
      pathname = new URL(value.url).pathname;
    } catch {
      pathname = "";
    }
    return status === 401 && pathname === "/api/auth/user/";
  }
  if (kind === "console") {
    return (
      value ===
        "Failed to load resource: the server responded with a status of 401 (Unauthorized)" ||
      (value.includes("/api/auth/user/") && value.includes("401"))
    );
  }
  return false;
}
