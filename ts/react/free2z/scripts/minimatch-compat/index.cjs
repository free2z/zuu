// Legacy CRA consumers call the export; modern consumers use named properties.
// Both routes use the same patched matcher and options implementation.
const modern = require('modern-minimatch');
module.exports = Object.assign((...args) => modern.minimatch(...args), modern);
