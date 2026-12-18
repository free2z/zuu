# Free2Z MCP: your accounts, your assistant

Free2Z MCP lets an assistant work with the accounts you authorize: find pages, prepare drafts, edit your public profile, upload media and publish content when you ask. MCP is the Model Context Protocol, the interface assistants use to discover and call tools.

On a Free2Z deployment with hosted MCP enabled, add its `/api/mcp` address to your client and authorize access in your browser. Free2Z hosts the server. The [setup guide](https://github.com/free2z/zuu/blob/main/docs/free2z/mcp/README.md) covers deployment availability, client configuration and the capabilities verified with Codex, Claude Code and Grok Build. It also explains the required transport and authorization support for OpenClaw and other interfaces.

One connection can use several accounts. Connect as `foobar`, ask to add `baz`, then sign in as `baz` in the browser and approve that specific delegation. Every action selects its account explicitly; switching the browser's login does not switch the assistant's account. You can grant fewer permissions to a linked account and remove its access independently. In Connected apps, a connection owner can also choose Add account to start the same browser consent flow.

Try a draft:

> Using Free2Z account baz, turn these project notes into a zPage draft. Keep it unpublished, read it back and give me the link.

Uploads use the same authorized connection. A client with file and HTTP tools can transfer an image and attach its media ID to a page; an interface without those tools can use existing media. Choose the audience explicitly: a featured image must be public, even when its page is private.

Draft creation leaves the page unpublished. Publishing is a separate action, and editing public content requires publication permission. Review your client's tool approvals and check [Connected apps](https://free2z.cash/account/apps) to see delegated accounts, recent activity or remove access.

Free2Z's normal balance requirements and upload limits apply to the selected account. The hosted tools support publishing, social activity, account collections and media; metered text AI requires its own permission and an explicit spending ceiling. They do not hold wallet keys, transfer money or change account credentials. Browse the [source](https://github.com/free2z/zuu/tree/main/py/free2z) and [connection guide](https://github.com/free2z/zuu/blob/main/docs/free2z/mcp/README.md), or try it with an unpublished draft.

## Event-kind controls

The existing `zpage_first_published` and `comment_created` producers each have
an independent enable switch and hourly, daily, and per-creator hourly limits.
The worker checks the switch again immediately before moving a row to `posting`;
turning a kind off suppresses queued work of that kind. The existing global
hourly, daily, and per-creator caps remain an additional ceiling. Per-kind cap
environment variables default to the corresponding resolved global cap, so
existing deployments retain their configured capacity unless they set a
per-kind override. A zero cap disables posting for that kind at that limit.

| Kind | Enable | Hourly | Daily | Per-creator hourly |
|---|---|---|---|---|
| First zPage publication | `F2ZP2P_ZPAGE_FIRST_PUBLISHED_ENABLED` | `F2ZP2P_ZPAGE_FIRST_PUBLISHED_HOURLY_CAP` | `F2ZP2P_ZPAGE_FIRST_PUBLISHED_DAILY_CAP` | `F2ZP2P_ZPAGE_FIRST_PUBLISHED_AUTHOR_HOURLY_CAP` |
| New comment | `F2ZP2P_COMMENT_CREATED_ENABLED` | `F2ZP2P_COMMENT_CREATED_HOURLY_CAP` | `F2ZP2P_COMMENT_CREATED_DAILY_CAP` | `F2ZP2P_COMMENT_CREATED_AUTHOR_HOURLY_CAP` |
| Original AI art | `F2ZP2P_AI_ART_ENABLED` (default off) | `F2ZP2P_AI_ART_HOURLY_CAP` (1) | `F2ZP2P_AI_ART_DAILY_CAP` (2) | `F2ZP2P_AI_ART_AUTHOR_HOURLY_CAP` (1) |

The owner diagnostic canary (`force_live`) intentionally bypasses both kind
switches and rate caps; it remains an explicitly privileged operator path.
No account-welcome producer exists yet.

### Original AI art (`ai_art`)

Off unless `F2ZP2P_AI_ART_ENABLED` is set. The announcement sweep records at
most one `ai-art:{interval}h:{slot}` row for the current slot
(`F2ZP2P_AI_ART_INTERVAL_HOURS`, default 24, shifted by
`F2ZP2P_AI_ART_OFFSET_HOURS`, default 15 UTC); a slot no sweep saw is never
backfilled. A piece is themed on the newest public zPage whose own
announcement was posted with model-written copy that quotes the page's
current title, in the last `F2ZP2P_AI_ART_SOURCE_DAYS` days, and that has not
been used for art before; otherwise it uses a Free2Z/Zcash motif. A page
renamed after that post is no longer eligible, and a row already themed on it
is suppressed (`title_unreviewed`). The style changes every slot and the
motif every full round of styles. The copy is a fixed template, so no
language model is called. An art post always carries its generated image:
when no image can be produced it is retried and then suppressed (`no_image`),
never posted as text alone. It links to the themed page (or the home page)
only when `F2ZP2P_AI_ART_LINKS` is set; the default is a plain post. A themed
row is suppressed if its page stops being public before posting.
