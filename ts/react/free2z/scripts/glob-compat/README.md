# Classic build glob compatibility

The classic React build uses CRA 5 consumers that require glob 7's callable,
callback and synchronous entry points. This local package delegates matching to
`glob` 15.0.20, including its fix for absolute exclusions under brace-containing
roots. The npm alias keeps the upstream package name, version and integrity hash
visible in the lockfile and dependency audit.

The supported callers are Workbox, Jest, fork-ts-checker, test-exclude and rimraf
at the versions in this application's lockfile. The adapter preserves callback
error delivery, promisify, sync, default sorting, nonull and legacy brace-aware
hasMagic. Modern matching handles cwd, root, ignore, follow, dot, nodir and mark.
Callbacks do not return a legacy Glob event emitter; none of these callers uses
that API. This is not a general glob 7 replacement. Review new consumers or
options against the actual implementation before updating the graph.

Remove the adapter when these build consumers support the patched upstream API
directly. The real build-dependency tests and production build are required when
changing the adapter or its upstream version. No postinstall patch or runtime
module interception is used.

The sibling minimatch adapter exposes the existing patched 11.0.31 matcher as
both a callable CommonJS export and its modern named properties. This supports
legacy coverage and type-checker callers without downgrading their matcher.
