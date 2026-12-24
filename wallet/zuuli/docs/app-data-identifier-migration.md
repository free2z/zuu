# ZUULI application-data identifier migration

ZUULI's canonical identifier is `cash.free2z.zuuli`. Development builds before
the mobile scaffold used the unreleased identifier `com.2zinc.zuuli`.

The Zcash plugin prepares the canonical data directory before it constructs
wallet state, reads `wallets.json`, accesses seed custody, or opens SQLite. On
platforms where Tauri includes the identifier in `app_data_dir`, it moves the
entire legacy directory to the canonical sibling in one atomic rename. This
keeps each manifest, wallet database, `-wal`/`-shm` sidecar, and legacy `.seeds`
input on the same side of the cutover.

## Platform paths and boundaries

| Platform | Tauri application-data layout | Cutover behavior |
| --- | --- | --- |
| macOS | `~/Library/Application Support/<identifier>` | Atomic sibling migration. |
| Linux | `${XDG_DATA_HOME:-~/.local/share}/<identifier>` | Atomic sibling migration. |
| Windows | Wallets: `%APPDATA%\<identifier>`; WebView/session state: `%LOCALAPPDATA%\<identifier>` | Each identifier sibling is migrated atomically before the WebView is created. Wallet identity is never merged with an existing destination. |
| iOS | `$HOME/Library/Application Support/<identifier>` inside the app sandbox | Atomic sibling migration when the legacy directory is reachable in the same sandbox. The canonical wallet directory is excluded from device/iCloud backup before a database opens. |
| Android | The package-private `dataDir` (Tauri does not append the identifier) | No path move is needed inside one package sandbox. Android backup and device transfer remain disabled by the native manifest/rules. |

iOS and Android isolate different bundle/application IDs in different private
sandboxes. A new app installed as `cash.free2z.zuuli` cannot enumerate or read a
separately installed `com.2zinc.zuuli` app's data. The old identifier was never
released, so there is no App Store or Play Store upgrade population to bridge.
Development users whose old and new apps are separate installs must restore
from their recovery phrase; code in the canonical app must never weaken mobile
sandboxing to scrape the old install. A future shipped bridge would require an
explicit export from an updated legacy-ID app, not a filesystem guess in the
new app.

The Free2Z Knox token is held in WebView `localStorage`, not the wallet
manifest. Linux/Windows WebView data lives under Tauri's identifier-scoped local
data tree and moves with that complete tree when reachable. It is intentionally
not treated as wallet identity or copied across isolated mobile apps; mobile
users sign in again. On Windows, failure to migrate the distinct local-data tree
preserves both copies and continues with a signed-out WebView; it never blocks a
successfully prepared wallet. Wallet recovery never depends on that session.

## Transaction protocol

1. Create a missing platform data parent, then validate the exact
   source/destination sibling names and reject symlinks,
   hard-linked payload files, Windows reparse points, or special files anywhere
   in the source tree.
2. Persist and sync a prepared journal in the common parent directory.
3. Rename the complete legacy directory to the absent canonical path.
4. Sync the parent directory (where the platform exposes directory `fsync`).
5. Validate the resulting tree, remove the journal, and sync again.

The rename is the only wallet-identity transition. If both directories exist,
only a canonical directory proven empty, unchanged, and atomically removable
may be removed before the legacy tree takes its path. The prepared journal is
durable before removal, so a crash after removing that empty shell resumes the
no-replace legacy rename on restart. Any entry at all, including WebView/session
or hidden state, refuses automatic migration.

When the canonical tree contains data and is itself safe to open, startup uses
only that canonical state, preserves the complete legacy tree byte-for-byte,
and reports a structured `importPending` diagnostic to both wallet frontends.
It never deletes, quarantines, merges, or silently chooses data from the legacy
tree. Explicit legacy-wallet import, including per-directory encrypted-seed
salt and UFVK validation, is a separate user-confirmed recovery operation. A
corrupt journal, a changed empty-directory identity, neither directory after a
prepared journal, a link, reparse point, or special file still fails closed.

Legacy `.seeds` files are moved byte-for-byte and remain read-only migration
input for the native custody upgrade. This protocol never writes a new legacy
seed backup.

If the moved tree predates `wallets.json` and contains the original
`wallet.sqlite`, startup atomically commits a manifest that refers to that same
basename. It does not rename the database, so `wallet.sqlite`,
`wallet.sqlite-wal`, and `wallet.sqlite-shm` always remain a matched triplet. A
present but invalid manifest or a failed manifest commit aborts startup without
changing any of those files.

The recursive tree scan runs on migration/recovery and when deciding whether a
populated canonical tree is safe to open. Windows junctions and other reparse
points are rejected by attribute before traversal, and regular files with
multiple hard links are rejected on every supported desktop platform. Unix
empty-directory removal is parent-file-descriptor-relative, revalidates the
device/inode and type, and uses the kernel's atomic `AT_REMOVEDIR` emptiness
check. Windows pins the exact no-follow directory handle without delete sharing,
revalidates its volume/file identity and attributes, and marks that handle for
non-recursive deletion. Unix trees that cross onto a different filesystem
device are also rejected. A same-filesystem bind mount is not distinguishable
from an ordinary directory through portable file metadata; creating one
requires OS mount authority and is outside this app-private-state boundary.

## Read-only legacy import preview

The native `preview_legacy_wallet_import` command is the first, deliberately
non-importing slice of the explicit import flow. It accepts no path or wallet
argument and inventories only the fixed `com.2zinc.zuuli` sibling of the
running `cash.free2z.zuuli` application-data directory. Other plugin consumers
and Android's separately scoped package sandbox return `unsupported`; a missing
sibling returns `absent`; unsafe, corrupt, changing, or unknown layouts return
`blocked`; and only validated single- or multi-wallet layouts return `ready`.

The preview never opens source SQLite. It hashes and records the identity of
each database, WAL, and SHM, copies the triplet into a uniquely named private
temporary directory, proves the copied bytes match, then proves the source
identity and hashes still match before querying the private snapshot. It
accepts WAL and SHM as the only SQLite sidecars; a rollback, super-journal, or
other transient sidecar blocks preview until the legacy application is closed.
It validates SQLite integrity, the accounts table, and every mainnet UFVK. Results
contain exact database filenames, sidecar and encrypted-custody presence,
account counts, and domain-separated SHA-256 UFVK fingerprints. Wallet IDs,
wallet names, account names, raw UFVKs, source paths, custody filenames, salts,
and encrypted custody bytes are never returned.

Encrypted `.seeds` input is inspected as filesystem metadata only. The preview
does not read custody files, call `SeedStore`, create a manifest, write an import
journal, mutate either application-data tree, or publish wallets to runtime
state. A pre-manifest single-wallet layout has no durable wallet ID, so custody
presence is reported only when its directory has one encrypted entry plus its
salt; the preview never guesses an identity.

`confirm_legacy_wallet_import` is the separate operator decision. It copies
nothing until `confirm` is true and `walletSelector` is the exact legacy
manifest wallet id (`wallet.sqlite` for the one pre-manifest database). A
refusal leaves both trees unchanged. The import stages a new canonical
database without replacing an existing file, precommits a generation-bound
journal, publishes the canonical manifest, and only then stores native custody
after the legacy directory's own salt decrypts a seed that matches every
database UFVK. A crash before that journal is marked committed is rolled back
on startup, so the half-written identity does not become the current wallet.
The legacy tree is never deleted or rewritten. A duplicate wallet id or UFVK
is left untouched unless the operator sets `keepSeparate`.
