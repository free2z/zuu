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
// Match only a media root, never a nested segment named "uploadz".
const mediaRoot = /(?:^|[\s"'])(?:https?:\/\/[^/\s"']+)?\/uploadz\/private\//;
// Malformed links can contain a complete secret. Hide the path once it
// can hold the first eight digits of a UUID, preserving recording actions.
const tail = /[ \t]*([^\s?&#"'<>\\]{8,})/;
const roomLink = new RegExp(
  `${mediaRoot.source}|(${slash}${marker}${slash}+)${tail.source}`,
  "gi",
);
const actions = ["/recording", "/recording/stop", "/recording-visibility"];

export function redactRoomLinks(text: string): string {
  return text.replace(roomLink, (match, prefix, path) => {
    if (!prefix) return match;
    const action = actions.find((suffix) => path.endsWith(suffix)) ?? "";
    return `${prefix}[REDACTED]${action}`;
  });
}
