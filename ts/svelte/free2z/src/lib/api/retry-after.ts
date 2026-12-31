/**
 * The wait a `Retry-After` header asks for, in whole seconds, or `null` when
 * there is none. Accepts both forms: delta-seconds and an HTTP date.
 *
 * Plain TypeScript with no `$lib` imports, so the node suite can load it.
 */
export function retryAfterSeconds(
  value: string | null | undefined,
): number | null {
  if (!value) return null;
  const seconds = Number(value.trim());
  if (Number.isFinite(seconds) && seconds > 0) return Math.ceil(seconds);
  const at = Date.parse(value);
  if (Number.isNaN(at)) return null;
  const delta = Math.ceil((at - Date.now()) / 1000);
  return delta > 0 ? delta : null;
}
