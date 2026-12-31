import { error } from "@sveltejs/kit";
import { ApiPathSegmentError, apiPathSegment } from "$lib/api/path-segment.js";

/**
 * A route parameter as one encoded API path segment, for a loader that builds
 * the path itself. SvelteKit hands parameters over already decoded.
 *
 * A value that is not one segment names nothing the API has, so the loader
 * answers its own 404 without a backend request.
 */
export function routeApiSegment(
  value: string | null | undefined,
  notFoundMessage: string,
): string {
  try {
    return apiPathSegment(value);
  } catch (cause) {
    if (cause instanceof ApiPathSegmentError) {
      error(404, notFoundMessage, { code: 404 });
    }
    throw cause;
  }
}
