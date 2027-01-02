// Both page and API links contain /private/<uuid>. Match the original bytes
// so a percent escape elsewhere in a log line stays escaped.
const segment = Array.from("/private/", (letter) =>
  letter === "/"
    ? "(?:/|%2f)"
    : `(?:${letter}|%${letter.charCodeAt(0).toString(16)}|%${letter.toUpperCase().charCodeAt(0).toString(16)})`,
).join("");
const uuid = [8, 4, 4, 4, 12]
  .map((length) => `(?:[0-9a-f]|%[0-9a-f]{2}){${length}}`)
  .join("(?:-|%2d)");
// Match only a media root, never a nested segment named "uploadz".
const mediaRoot = /(?:^|[\s"'])(?:https?:\/\/[^/\s"']+)?\/uploadz\/private\//;
const roomLink = new RegExp(`${mediaRoot.source}|(${segment})${uuid}`, "gi");

export function redactRoomLinks(text: string): string {
  return text.replace(roomLink, (match, prefix) =>
    prefix ? `${prefix}[REDACTED]` : match,
  );
}
