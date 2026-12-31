const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

/** A route segment that names a UUID, in either letter case. */
export function match(segment: string): boolean {
  return UUID.test(segment);
}
