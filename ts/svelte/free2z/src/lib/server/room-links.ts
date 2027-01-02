// Both page and API links contain /private/<uuid>. Match the original bytes
// so a percent escape elsewhere in a log line stays escaped.
// Login return URLs can re-encode an escaped character as %25 followed
// by its original code. Keep those layers distinct from UUID characters.
const escapePrefix = "%(?:25)*";
const slash = `(?:/|${escapePrefix}2f)`;
const marker = Array.from("private", (letter) => {
  const lower = letter.charCodeAt(0).toString(16);
  const upper = letter.toUpperCase().charCodeAt(0).toString(16);
  return `(?:${letter}|${escapePrefix}(?:${lower}|${upper}))`;
}).join("");
const hex = `(?:[0-9a-f]|${escapePrefix}(?:3[0-9]|[46][1-6]))`;
const uuid = [8, 4, 4, 4, 12]
  .map((length) => `${hex}{${length}}`)
  .join(`(?:-|${escapePrefix}2d)`);
// Match only a media root, never a nested segment named "uploadz".
const mediaRoot = /(?:^|[\s"'])(?:https?:\/\/[^/\s"']+)?\/uploadz\/private\//;
const roomLink = new RegExp(
  `${mediaRoot.source}|(${slash}${marker}${slash}+)${uuid}`,
  "gi",
);

export function redactRoomLinks(text: string): string {
  return text.replace(roomLink, (match, prefix) =>
    prefix ? `${prefix}[REDACTED]` : match,
  );
}
