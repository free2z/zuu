import type { Page } from "@playwright/test";

/**
 * A deployment's nginx sends this policy beside the application's own, and the
 * browser enforces both. The development server sends only the application's.
 */
const PROXY_POLICY = [
  "base-uri 'none'",
  "form-action 'self'",
  "connect-src 'self' https://*.gstatic.com https://*.amazonaws.com https://*.flagsmith.com https://*.dyte.io https://*.dyte.in https://realtime.cloudflare.com https://*.realtime.cloudflare.com https://*.cloudflare.com https://*.iframe.ly https://*.iframely.net https://cdn.jsdelivr.net wss: https://www.google.com",
  "font-src 'self' data: https://*.gstatic.com",
  "style-src 'self' 'unsafe-inline' https://*.iframe.ly https://*.iframely.net https://cdn.jsdelivr.net https://fonts.googleapis.com",
  "img-src 'self' https: data: blob:",
  "media-src 'self' https: data: blob:",
  "manifest-src 'self'",
  "object-src 'none'",
  "worker-src 'self' blob:",
  "frame-ancestors 'self'",
].join("; ");

/**
 * Serve the site's documents with the policies of a deployment. Returns the
 * list of everything the browser refuses, which stays empty on a working page.
 */
export async function enforceDeployedPolicy(page: Page): Promise<string[]> {
  const refused: string[] = [];
  await page.exposeBinding("__policyRefusal", (_source, refusal: string) => {
    refused.push(refusal);
  });
  await page.addInitScript(() => {
    document.addEventListener("securitypolicyviolation", (event) => {
      const { __policyRefusal } = window as unknown as {
        __policyRefusal: (refusal: string) => void;
      };
      __policyRefusal(
        `${event.effectiveDirective} ${event.blockedURI} ${event.sample}`.trim(),
      );
    });
  });
  await page.route("**/*", async (route) => {
    const request = route.request();
    if (
      request.resourceType() !== "document" ||
      new URL(request.url()).hostname !== "127.0.0.1"
    ) {
      return route.fallback();
    }
    const response = await route.fetch({ maxRedirects: 0 });
    const own = response.headers()["content-security-policy"];
    if (!own) throw new Error(`no document policy on ${request.url()}`);
    return route.fulfill({
      response,
      headers: {
        ...response.headers(),
        "content-security-policy": `${own}, ${PROXY_POLICY}`,
      },
    });
  });
  return refused;
}
