/**
 * Calls `failed` when the image cannot be shown. An image can fail before its
 * listener exists, while the page is not interactive yet, so look once at mount.
 */
export function imageFailure(node: HTMLImageElement, failed: () => void) {
  if (node.src && node.complete && node.naturalWidth === 0) failed();
  node.addEventListener("error", failed);
  return {
    destroy() {
      node.removeEventListener("error", failed);
    },
  };
}
