// Compatibility for the classic site's pinned CRA build consumers only.
// Matching delegates entirely to patched glob; no legacy matcher is retained.
const modern = require('modern-glob');

function finish(matches, pattern, options) {
  if (matches.length === 0 && options.nonull) return [pattern];
  return options.nosort ? matches : matches.sort((a, b) => a.localeCompare(b, 'en'));
}

function glob(pattern, options, callback) {
  if (typeof options === 'function') {
    callback = options;
    options = {};
  }
  options ||= {};
  const result = modern.glob(pattern, options).then((matches) => finish(matches, pattern, options));
  if (typeof callback === 'function') {
    result.then((matches) => callback(null, matches), (error) => callback(error));
    return;
  }
  return result;
}

Object.assign(glob, modern, {
  glob,
  sync: (pattern, options = {}) => finish(modern.globSync(pattern, options), pattern, options),
  hasMagic: (pattern, options = {}) => modern.hasMagic(pattern, { ...options, magicalBraces: true }),
});
module.exports = glob;
