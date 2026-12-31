# OIDC — Free2Z as an identity provider

**Status:** v1 contract · **Part of:** [f2z-sdk v1](../README.md) ·
**Refs:** [#1047](https://github.com/free2z/zuu/issues/1047),
[#1048](https://github.com/free2z/zuu/issues/1048)

This document specifies how an app signs a user in to Free2Z and obtains
tokens for the account API and the AI gateway. It is written so that three
different implementers can build against it without talking to each other:
the identity provider (IdP), a resource server (the gateway or the account
API), and a client (the SDK). Where a standard already says it, this document
cites the standard and only records the choices the standard leaves open.

## 1. Profile in one table

| Item | Value |
|---|---|
| Issuer (`iss`) | `https://free2z.cash` |
| Discovery | `https://free2z.cash/.well-known/openid-configuration` ([OpenID Connect Discovery 1.0](https://openid.net/specs/openid-connect-discovery-1_0.html)) |
| Flow | Authorization Code ([RFC 6749](https://www.rfc-editor.org/rfc/rfc6749) §4.1) with PKCE ([RFC 7636](https://www.rfc-editor.org/rfc/rfc7636)); `response_type=code` only |
| PKCE | `S256` is **required for every client**, public and confidential ([RFC 9700](https://www.rfc-editor.org/rfc/rfc9700) §2.1.1). `plain` is rejected; an authorization request without `code_challenge` is `invalid_request` |
| Native-app redirects | [RFC 8252](https://www.rfc-editor.org/rfc/rfc8252): loopback on any port, claimed `https` URI, or reverse-DNS private scheme (§3) |
| Scopes | `openid profile email offline_access balance:read purchase:create ai:invoke` (§4) |
| Access token | JWT, `ES256`, `typ: at+jwt` ([RFC 9068](https://www.rfc-editor.org/rfc/rfc9068)), **5 minutes**, `aud`, `aep`, `agen` (§6) |
| ID token | JWT, `RS256` (§7) |
| Refresh token | Opaque, rotating, in families with reuse detection (§8) |
| Authorization response | Carries `iss` ([RFC 9207](https://www.rfc-editor.org/rfc/rfc9207)) |
| Revocation | [RFC 7009](https://www.rfc-editor.org/rfc/rfc7009) at `revocation_endpoint` |
| Introspection | [RFC 7662](https://www.rfc-editor.org/rfc/rfc7662) at `introspection_endpoint`, confidential clients only |
| Step-up | `acr_values`, `max_age`, `prompt=login`; resource servers signal with [RFC 9470](https://www.rfc-editor.org/rfc/rfc9470) (§10) |
| Sender constraint | None in v1 (bearer tokens). DPoP ([RFC 9449](https://www.rfc-editor.org/rfc/rfc9449)) is planned; clients MUST tolerate `dpop_signing_alg_values_supported` appearing in discovery |
| Not in v1 | Implicit and hybrid flows, `response_mode=fragment`, pushed authorization requests, dynamic client registration, `client_credentials`, device authorization grant |

## 2. Registering an app

Apps are registered by a developer in the console at
`https://free2z.cash/developers/apps`. There is no privileged path: the
platform's own apps register the same way. Registration fixes:

| Field | Meaning |
|---|---|
| `client_id` | Assigned by the platform. Opaque, stable |
| `client_type` | `public` (native or browser app; **no secret is issued**) or `confidential` (server-side; a `client_secret` is issued and MUST be sent with `client_secret_basic`, or `client_secret_post` if the client cannot set headers) |
| `redirect_uris` | The exact set of allowed redirect URIs (§3). Matching is exact, except the port of a loopback URI |
| `allowed_scopes` | The subset of §4 the app may request. Requesting a scope outside it fails with `invalid_scope` |
| `markup_bps` | The developer markup in basis points the developer *asks* for on every AI call made through this app. `0` to the platform cap (v1: **5000**, i.e. 50 %). What is actually applied is the **effective markup** below; changing it re-prompts consent when the effective markup rises (§5) |
| `approved_markup_bps` | Set by the platform, manually: the largest markup it has approved for this app (`0` until any approval). **Effective markup = `min(markup_bps, approved_markup_bps)`.** Raising `markup_bps` above the approved value changes nothing until re-approval — the excess is `pending` — and the platform can lower or withdraw the approval at any time, which takes effect on the next hold for every user ([metering.md](./metering.md) §2.2). Approval is what makes markup allocations — recorded per (user, developer) — administrable ([purchase.md](./purchase.md) §3.1) |
| `markup_approval` | Derived, for the console and the consent screen: `none` (`markup_bps = 0`), `pending` (`markup_bps > approved_markup_bps`, so some or all of the requested markup is not yet in effect) or `approved` (`markup_bps ≤ approved_markup_bps`). The consent screen shows the *effective* markup, and no line at all when it is `0` |
| `default_spend_cap_2z`, `default_cap_period` | An optional per-user suggestion for AI consent: a nullable whole number of 2Z and a period (§5). This is not a shared application quota |
| `allow_zcash_assertion` | Whether the app may use the Zcash sign-in grant (§9.4). Off by default |
| `rails` | Legacy: which purchase rails the purchase API accepts from the app. Apps don't sell 2Z (SDK 0.4.0): a user pays with Zcash or by card on their Free2Z billing page, and the purchase API refuses `zcash` from an app (`rail_unavailable`), so only `card` matters, and only to SDK 0.3.0 clients. The in-app-purchase rails exist only in Free2Z's own apps in v1 ([purchase.md](./purchase.md) §4) and are not a registration option |
| Name, logo, privacy URL, terms URL | Shown at consent |

A registration has a **developer account** — an ordinary Free2Z account —
and the developer allocation from its markup is recorded against it.
Compensation for that allocation is governed by the Free2Z Creator
Compensation Agreement ([metering.md](./metering.md) §2.3).

## 3. Redirect URIs

The IdP accepts three shapes for a public client, following RFC 8252 §7, and
one for a confidential client.

| Shape | Form | Notes |
|---|---|---|
| **Loopback** | `http://127.0.0.1:{port}/{path}` or `http://[::1]:{port}/{path}` | Register with any port (for example `http://127.0.0.1:0/callback`); the IdP ignores the port when matching (RFC 8252 §7.3). SDK registrations do not accept the name `localhost`. Desktop apps use this |
| **Claimed `https`** (mobile) | `https://tutor.example.com/oauth/callback` | A universal link (iOS) or App Link (Android) the app has proven it controls. The IdP verifies the domain association file at registration time and again daily; a URI whose association is missing is refused at authorization time with `invalid_request` |
| **Private-use scheme** | `com.example.tutor:/oauth/callback` | The scheme MUST be a reverse-DNS name the developer controls (RFC 8252 §7.1). One slash after the colon, as the RFC recommends. This is the **fallback** on iOS and Android when a claimed link is not available |
| **`https` web origin** (browser app) | `https://app.example.com/oauth/callback` | A public client running as a page. No domain association is needed; the origin is also registered as an allowed CORS origin (§3.1). `http` is accepted only for loopback |
| **`https` (confidential)** | `https://api.example.com/oauth/callback` | Server-side apps only |

Public clients registered through `/api/oauth/register` exclusively for MCP
permissions may use `http://localhost:<port>/callback` with an explicit port
from 1 to 65535. This native-client compatibility exception requires exact
matching of the entire registered callback, including the port, and PKCE
S256. Other localhost spellings, subdomains and arbitrary HTTP hosts are
not accepted. It does not apply to ordinary SDK registrations or clients
with permissions outside the MCP scopes and `offline_access`.

Dynamic MCP client names that contain the reserved Free2Z brand receive the
neutral display name **MCP client**. This accommodates clients that include
the user's server alias in their name without implying a verified or
first-party application. Names containing controls or invisible characters
are rejected.

The consent step marks a client that registered itself and has no owning
account with `application.self_registered: true`. Every consent answer also
carries `redirect_kind` (`https`, `loopback` or `private_scheme`) and
`redirect_host`: the host, with any non-default port, that the authorization
code goes to, or the scheme for `private_scheme`. The consent page shows the
destination for every app Free2Z did not make, and the marker for clients that
registered themselves. Those clients' redirect hosts must be
plain ASCII, written as a browser writes them, so that what is shown is where
the browser goes.

Mobile guidance, both platforms equal:

- **iOS:** `ASWebAuthenticationSession` with the claimed universal link as
  the callback — an `https` callback (`.https(host:path:)`) needs
  **iOS 17.4 or later**; on earlier versions the session only accepts a
  custom scheme, so the SDK selects the private-use scheme there and the
  app registers both shapes.
- **Android:** Custom Tabs with the App Link as the callback; the private-use
  scheme as fallback.
- Neither platform embeds a web view for sign-in. An embedded web view is
  refused by policy (RFC 8252 §8.12) and by the IdP where it can detect one.

A redirect URI never carries a query string of its own, so the IdP appends
`?code=…&state=…&iss=…` unambiguously.

### 3.1 Browser clients and CORS

A browser page is a public client and cannot proxy through a server it
does not have. So that a page can complete the flow with `fetch` alone:

- The token, revocation and userinfo endpoints, `https://free2z.cash/api/sdk/v1/*`
  and `https://ai.free2z.cash/v1/*` answer CORS preflights for every
  origin registered on a public web client (`Access-Control-Allow-Origin`
  echoing that origin, `Access-Control-Allow-Headers: Authorization,
  Content-Type, Idempotency-Key, If-None-Match`, no credentials) and
  expose `X-F2Z-Call-Id`, `Retry-After`, `ETag`, `WWW-Authenticate` (the
  step-up challenge of §10 must be readable by the page) and the
  `X-F2Z-RateLimit-*` headers to scripts.
- The authorization endpoint is navigated to, never fetched; the callback
  page reads `code`, `state` and `iss` from its own URL.
- Tokens live in page memory only ([§8](#8-refresh-tokens)).

## 4. Scopes

| Scope | Grants | Token audience |
|---|---|---|
| `openid` | An ID token; the `sub` claim; access to `userinfo_endpoint` | `f2z-id` |
| `profile` | `preferred_username`, `name`, `picture` in the ID token and at `userinfo_endpoint` | `f2z-id` |
| `email` | `email`, `email_verified` | `f2z-id` |
| `offline_access` | A refresh token (§8). Without it, the session ends when the access token expires | — |
| `balance:read` | `GET /api/sdk/v1/balance` | `f2z-api` |
| `purchase:create` | `POST /api/sdk/v1/purchases`, the receipt endpoint, reading the intents this app created, and the packs list ([purchase.md](./purchase.md)). **Legacy for apps:** apps don't sell 2Z, so the SDK's default scopes no longer request it (0.4.0); a user gets 2Z on their Free2Z billing page ([INTEGRATION.md](../INTEGRATION.md#get-2z--the-billing-url-contract)). The IdP keeps issuing it to existing clients that ask | `f2z-api` |
| `ai:invoke` | Every `ai.free2z.cash/v1/*` endpoint ([chat-api.md](./chat-api.md)). Requesting it makes the spend cap part of consent (§5) | `f2z-ai` |

The SDK's default request (0.4.0) is
`openid profile offline_access balance:read ai:invoke` — the request in §9.2.

Scopes are space-separated in the `scope` parameter. The IdP returns the
granted set in the token response's `scope` field; a client MUST read it and
not assume it equals the request, because the user may decline scopes at
consent. `openid` is required to receive an ID token; the other scopes work
without it.

## 5. Consent and the grant

The consent screen shows the app's name and developer, the requested scopes
in plain language, the developer markup as a percentage ("this app adds 20 %
to AI prices"), and — when `ai:invoke` is requested — a **spend-cap** control:
an amount and a period.

| Field | Values |
|---|---|
| `spend_cap_2z` | A whole number of 2Z, or `null` for no extra application budget. The user chooses. A new grant starts with the developer's optional `default_spend_cap_2z` suggestion, without a forced platform amount or clamp; an unset suggestion means prepaid balance with no extra application budget (`null`, period `month`). The user may change or remove the suggestion. When the user has a previous grant for the app, **live or revoked** (revoking does not reset the ledger's spend window), and it made an AI spending decision (it carries `ai:invoke` or a cap), the pre-selection is that grant's amount and period. A grant that never did (identity-only, no cap) is not a baseline, and the app's default is pre-selected instead. A request's `f2z_spend_cap` hint (§5.1) may replace the pre-selection only by a **lower amount at the same period** as a capped registration default and a capped baseline grant; otherwise it is ignored. Changing the pre-selected cap in a way that is a raise over the baseline grant (below) requires step-up (§10) |
| `cap_period` | `day`, `week`, `month` or `total`. Periods are calendar-aligned in UTC (`day` resets at 00:00Z; `week` on Monday 00:00Z; `month` on the 1st). `total` is non-resetting for the current grant policy |

A first authorization of `ai:invoke` requires an explicit integer-or-null
spending decision, including an upgrade of an identity-only grant or a new
authorization after revocation. Omitting that decision must not silently grant
uncapped AI access. `null` does not waive prepaid balance, debt checks, holds,
settlement or service capacity limits. Developer suggestions are per user;
changing a suggestion never rewrites existing grants.

### 5.1 A sign-in's suggested cap (`f2z_spend_cap`)

An authorization request may carry `f2z_spend_cap` / `f2z_spend_period`
(§9.2). It only changes what the consent screen **pre-selects**, and only
its **amount** is ever clamped. Two ceilings apply:

1. The registration's `default_spend_cap_2z` / `default_cap_period`. A
   capped default fixes the period and bounds the amount. No registered
   default (`null`) bounds nothing, since any cap is lower.
2. The user's last grant for the app, live or revoked, when it made an AI
   spending decision (it carries `ai:invoke` or a cap). A capped grant fixes
   the period and bounds the amount; an uncapped one bounds nothing.

A hint whose period differs from a capped ceiling's is **ignored**, never
rewritten: any period change on a capped grant is a raise (§10), because a
new period starts a new spend window in the ledger, so "100 a month" → "100
in total" would refill an allowance already spent this month. An applied hint
is therefore never a raise over the grant, never needs step-up, and never
exceeds or re-periods the registration's default.
Absent a period, the hint keeps the period the screen would otherwise have
pre-selected. Nothing is recorded from the URL: the grant is what the user
confirms in the consent POST, and the user may change or remove it. A silent
authorization (no consent screen) ignores the hint; send `prompt=consent` to
ask again. Loopback and private-use-scheme clients requesting `ai:invoke`
always see the screen. The consent step reports `spend_cap_source`
(`grant`, `app`, `platform` or `request`) and `current_spend_cap`, and
offers the user's current budget beside an applied suggestion. An app
that requires a particular policy must read it back from the grant endpoint,
never assume the hint was applied.

For a **loopback or private-use-scheme client** (§3) the consent screen is
never skipped when the grant would carry `ai:invoke`, `purchase:create` or
`offline_access`: `prompt=none` answers `interaction_required` for those
scopes, and an existing IdP session does not grant them silently. Such a
client's redirect can be claimed by any process on the device, so the
user's explicit act is the only proof that this app is the one they mean.

The result is a **grant**: (user, app, scopes, cap, **consented markup**,
**consented capture flag**, generation). One grant exists per (user, app).
Re-authorizing replaces its scopes, cap, markup and capture flag in place
and never resets its spending history ([metering.md](./metering.md) §4).
The consented markup is the **ceiling** on what the ledger prices this
user's calls with — the applied markup is
`min(consented, the app's current effective markup)`
([metering.md](./metering.md) §2.2) — so raising the markup earns nothing
from a user until they re-consent, and a withdrawn approval lowers it for
everyone without any re-consent. The same applies to debug
capture: the gateway captures a user's prompts only under a grant whose
capture flag the user saw and accepted. The user can inspect, edit or
revoke every grant at `https://free2z.cash/account/apps`:

- **Lowering** a cap or **reducing** scopes takes effect immediately: the cap
  is enforced inside the ledger's hold ([metering.md](./metering.md) §3) and
  scope reduction increments the grant's **generation** (`agen`, §6.3).
- **Raising** a cap — at `/account/apps` or on a re-consent, judged
  against the user's last grant for the app, live or revoked — requires a
  recent authentication (step-up, §10). A change is a raise whenever it
  can increase what the app may spend in *any* window, the current one
  included. The ledger counts spend per period window, and a new period
  starts an empty one. So on a capped grant:
  - **any period change is a raise**, whichever way the periods rank and
    even when the amount goes down (100 2Z per month → 50 2Z in total makes
    50 spendable at once, even if this month's 100 is already spent);
  - the same period with a higher amount is a raise, and so is removing
    the cap;
  - the same period with an equal or lower amount is a lowering;
  - a cap of `0` is never a raise, since it admits no spend in any window.
    Going from `0` to any positive amount is a raise.

  From an **uncapped** grant, adding any cap, at any period, is a lowering:
  there is no window to reset. A raise takes effect immediately and does
  not change `agen`.
- **Revoking** increments `agen` and deletes every refresh token of the
  grant. The next request with any older access token fails with
  `401 token_revoked`.

The markup a grant records is the app's **effective** markup at consent:
`min(markup_bps, approved_markup_bps)` (§2). A user who consented while
the requested markup was not yet approved therefore holds a grant with
the then-effective (possibly `0`) markup, and **approval changes nothing
for existing grants**: they stay where they are until the user
re-consents and sees the new markup line. The consented markup is a
**ceiling**, not the price: what a call is actually priced with is
`min(consented, the app's effective markup at hold time)`
([metering.md](./metering.md) §2.2), so a withdrawn or lowered approval
reaches every user on their next call, and a user is never charged more
than they consented to. The IdP re-prompts consent (`prompt=consent`
behaviour, even when the client did not ask for it) when the app's
*effective* markup has risen above the grant's consented markup — which
includes approval being granted — when the app has since enabled debug
capture, or when requested scopes are not all already granted. Until the
user re-consents, the existing grant continues on its old terms; nothing
about a registration
change invalidates tokens.

### 5.2 Account deletion: `https://free2z.cash/account/delete`

Apple (App Review Guideline 5.1.1(v)) and Google Play require an app in
which people can create an account to let them delete it. Free2Z sign-in can
create a Free2Z account inside your app's flow, so **every SDK app that
offers Free2Z sign-in must offer account deletion**, and Free2Z provides it.
The contract is one fixed URL:

```text
https://free2z.cash/account/delete
```

- **Link it from your app** — a settings or account screen entry such as
  "Delete Free2Z account" — and open it in the **system browser**, never an
  embedded web view (§11). Both stores accept a link to a web deletion page
  as the in-app path. No parameters are needed and none change what happens.
  The SDK builds and opens it: `deleteAccountUrl()` / `openDeleteAccount()`
  ([INTEGRATION.md](../INTEGRATION.md#manage-and-delete-the-free2z-account)).
- **List it in Google Play Console** as the app's account-deletion URL. It
  works signed out: the page says what deletion does and offers sign-in, so a
  reviewer without an account can read it.
- **No email is required.** The holder proves it is them with a fresh sign-in
  (any method their account uses: password, provider or Zcash wallet) and by
  typing their username. Burner accounts with no email delete like any other.
- **What it does to your app:** deletion revokes every grant of the account
  (`agen` moves, §6.3) and moves the account epoch (`aep`, §6.2). Every
  access and refresh token your app holds for that user stops working at
  once; the next call answers `401 token_revoked` or `invalid_grant`.
  Handle it as any revocation: clear the session and show sign-in. Do not
  keep the user's `sub` as a live account afterwards; any data you keep for
  that user is yours to delete under your own privacy policy.
- **What Free2Z keeps:** payment, 2Z ledger and tax records stay, attached
  to a pseudonymous account, as law and accounting require. Remaining 2Z
  credits can no longer be used. The page and
  [the user guide](https://free2z.cash/docs/privacy-and-security/delete-account)
  state the details; link either, and do not restate them as your own terms.
- The URL is stable. `https://free2z.com/account/delete` redirects to it.

## 6. Access tokens

### 6.1 Format

An access token is a JWS ([RFC 7515](https://www.rfc-editor.org/rfc/rfc7515))
signed with **ES256** (P-256), profiled by RFC 9068.

```
header:  {"alg":"ES256","typ":"at+jwt","kid":"2026-09-a"}
payload: {
  "iss":       "https://free2z.cash",
  "sub":       "3f0c9b7e-6a2d-4b1f-8e5c-2d9a7c4e1b60",
  "aud":       ["f2z-id", "f2z-ai", "f2z-api"],
  "client_id": "app_7f3c2e",
  "app_id":    "22222222-2222-4222-8222-222222222222",
  "scope":     "openid profile balance:read ai:invoke",
  "iat":       1790000000,
  "exp":       1790000300,
  "jti":       "019a2f1c-9c7b-7e21-8a3d-4b5e6f7a8b9c",
  "aep":       4,
  "agen":      2,
  "auth_time": 1789999870,
  "acr":       "urn:f2z:acr:mfa",
  "amr":       ["pwd","otp"]
}
```

| Claim | Meaning | Who checks it |
|---|---|---|
| `iss` | Always `https://free2z.cash` | Every resource server, exact string match |
| `sub` | The user's stable, opaque **per-account UUID** — not a username or email (those change) and not the platform's sequential internal id (that would enumerate). It is the same for every app (`subject_types_supported: ["public"]`), which is the deliberate trade-off: two apps that both hold a user's `sub` can correlate that user, and in exchange a user's identity is one thing across the ecosystem. Pairwise subjects per app are a possible v2 and would be announced by `pairwise` appearing in discovery | — |
| `aud` | **Always a JSON array, and `f2z-id` is always in it.** `f2z-id` is the IdP's own `userinfo_endpoint`; `f2z-ai` (the gateway) is added when `ai:invoke` was granted and `f2z-api` (the account API) when `balance:read`, `purchase:create` or `ai:invoke` was (§4). A resource server MUST refuse a token whose `aud` does not contain its own identifier | Every resource server |
| `client_id` | The opaque OAuth client identifier; never parsed as a UUID | Resource servers, for revocation and rate limits |
| `app_id` | The stable application UUID assigned by the issuer, distinct from `client_id` | The AI gateway, for ledger admission |
| `scope` | Space-separated granted scopes (RFC 9068 §2.2.3) | Resource servers, per endpoint |
| `exp` | `iat + 300`. **Five minutes**, not configurable per app | Every resource server, with at most 30 s of leeway |
| `jti` | Unique per token | Optional replay detection |
| `aep` | **Account epoch** (§6.2) | Every resource server |
| `agen` | **Grant generation** (§6.3) | Every resource server |
| `auth_time`, `acr`, `amr` | When and how the user last authenticated (§10) | Endpoints that require recent or strong authentication |
| `child_directed` | `true` when the app is registered as child-directed ([CHILD-DIRECTED.md](../CHILD-DIRECTED.md)). Present only when `true`; absent means `false`; any non-boolean value is `401 invalid_token` | An audience classification. The AI gateway verifies it but, since zuu#1225, applies the same privacy baseline to every app whatever it says: OpenAI models only, no `metadata`, keyed fingerprints ([chat-api.md](./chat-api.md) §2.1) |

The gateway requires a canonical lowercase UUID `app_id` in the verified access
token. It never derives an application UUID from `client_id` or a request header.
Tokens issued before this claim was added must be refreshed; a missing or malformed
claim is `401 invalid_token`, with no provider call or ledger admission.

Resource servers fetch keys from `jwks_uri` and select by `kid`. Keys are
rotated: the JWKS carries the current key and its predecessor for at least 24
hours after a rotation, and a resource server MUST refresh its JWKS cache on
an unknown `kid` (at most once per minute) before refusing the token.

### 6.2 `aep` — the account epoch

Every account has an integer epoch that starts at `1` and **increments on a
security event**: password reset or change, email change, disabling MFA,
removing a passkey, unlinking an identity, merging accounts, deleting the
account (§5.2). It does **not**
change when a method is *added*. Every token carries the epoch at issue time.

A resource server compares the token's `aep` with the account's current
epoch — the platform publishes the current value to resource servers on every
change — and refuses a token whose epoch is behind with `401 token_revoked`.
**If the current epoch cannot be determined, the resource server fails
closed** with `503 unavailable` rather than accepting the
token; a client treats that as retryable.

A stale epoch also invalidates every refresh token of the account; the
token endpoint answers `invalid_grant` and the client must sign the user in
again.

### 6.3 `agen` — the grant generation

Every grant (§5) has an integer generation that starts at `1` and increments
when the grant is revoked or its scopes are reduced. Tokens carry it; a
resource server refuses a token whose `agen` is behind with
`401 token_revoked`, exactly as for `aep`, with the same fail-closed rule.

Between `aep` and `agen`, revocation is effective within the propagation
delay of the epoch publication (target: under one second) rather than the
five-minute token lifetime, and **the ledger re-checks the grant, the epoch
and the cap inside every hold regardless** (ADR 0002), so a race in
propagation can cost latency but never 2Z.

## 7. ID tokens

Issued when `openid` was granted. Signed **RS256**, keyed by `kid` from the
same `jwks_uri` (the JWKS carries both an EC and an RSA key; select by `kid`,
then verify `alg` matches the key type). Claims per OpenID Connect Core §2:
`iss`, `sub`, `aud` (the `client_id`, a string), `exp` (1 hour), `iat`,
`auth_time`, `nonce` (echoed from the request; **`nonce` is required** in
every authorization request that includes `openid`), `acr`, `amr`,
`at_hash`, plus the profile and email claims the granted scopes allow.

The ID token is for the client. It is not accepted by any resource server.

## 8. Refresh tokens

Issued only when `offline_access` was granted.

- **Opaque.** A client MUST NOT parse it.
- **Rotating.** Every use at the token endpoint returns a new refresh token
  and invalidates the one presented. The new access token and the new
  refresh token arrive in the same response.
- **Families.** All tokens descended from one authorization form a family.
  Presenting a refresh token that was already rotated is **reuse**, and
  reuse revokes the whole family: every later refresh in the family fails
  with `invalid_grant`, and the user must sign in again. This is how a stolen
  refresh token is detected — either the thief or the legitimate client will
  eventually present a token the other already used.
- **Lifetime.** A refresh token expires 30 days after it was issued; each
  rotation issues a fresh 30-day token, so an app used at least monthly stays
  signed in. A family has no separate maximum age in v1.
- **Grace for lost responses.** A rotation whose response the client never
  received would otherwise strand it. The IdP therefore accepts the
  *immediately previous* token of a family for **60 seconds** after rotation
  and returns the *same* successor it already issued; a presentation of any
  older token, or of the previous token after the window, is reuse.
- **Single-flight in the client.** An SDK MUST serialise refreshes: one
  refresh in flight per family, with concurrent callers waiting on it. Two
  parallel refreshes are indistinguishable from reuse.
- **Where they live.** In the Rust SDK core, in the OS keychain where one
  exists (macOS Keychain, Windows Credential Manager, the iOS Keychain,
  Android Keystore-backed storage, Secret Service on Linux) with an in-memory
  fallback that the SDK reports. In a Tauri app the refresh token is never
  handed to JavaScript. On the web, refresh tokens are kept in memory only;
  a page reload signs the user in again through the authorization endpoint,
  which is silent when the IdP session is still valid.

Revoking a refresh token at `revocation_endpoint` revokes its family.

## 9. Endpoints and messages

All endpoint URLs come from discovery. The values shown are the current
ones and exist so that the examples are concrete.

### 9.1 Discovery

```http
GET /.well-known/openid-configuration HTTP/1.1
Host: free2z.cash
```

```json
{
  "issuer": "https://free2z.cash",
  "authorization_endpoint": "https://free2z.cash/oauth/authorize",
  "token_endpoint": "https://free2z.cash/api/oauth/token",
  "userinfo_endpoint": "https://free2z.cash/api/oauth/userinfo",
  "jwks_uri": "https://free2z.cash/api/oauth/jwks",
  "revocation_endpoint": "https://free2z.cash/api/oauth/revoke",
  "introspection_endpoint": "https://free2z.cash/api/oauth/introspect",
  "end_session_endpoint": "https://free2z.cash/oauth/logout",
  "response_types_supported": ["code"],
  "response_modes_supported": ["query"],
  "grant_types_supported": ["authorization_code", "refresh_token"],
  "subject_types_supported": ["public"],
  "id_token_signing_alg_values_supported": ["RS256"],
  "token_endpoint_auth_methods_supported": ["none", "client_secret_basic", "client_secret_post"],
  "code_challenge_methods_supported": ["S256"],
  "scopes_supported": ["openid", "profile", "email", "offline_access",
                       "balance:read", "purchase:create", "ai:invoke"],
  "claims_supported": ["sub", "iss", "aud", "exp", "iat", "auth_time", "nonce",
                       "acr", "amr", "preferred_username", "name", "picture",
                       "email", "email_verified"],
  "acr_values_supported": ["urn:f2z:acr:1fa", "urn:f2z:acr:mfa"],
  "authorization_response_iss_parameter_supported": true,
  "revocation_endpoint_auth_methods_supported": ["none", "client_secret_basic"],
  "introspection_endpoint_auth_methods_supported": ["client_secret_basic"]
}
```

### 9.2 Authorization request

```
https://free2z.cash/oauth/authorize
  ?response_type=code
  &client_id=app_7f3c2e
  &redirect_uri=http%3A%2F%2F127.0.0.1%3A49152%2Fcallback
  &scope=openid%20profile%20offline_access%20balance%3Aread%20ai%3Ainvoke
  &state=af0ifjsldkj
  &nonce=n-0S6_WzA2Mj
  &code_challenge=E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM
  &code_challenge_method=S256
```

Rules:

- `state` is required and MUST be at least 128 bits of entropy; the client
  MUST verify it on return.
- `nonce` is required when `scope` contains `openid`.
- `code_verifier` MUST be 43–128 characters (RFC 7636 §4.1), generated fresh
  per request, and never leave the client until the token request.
- Optional: `prompt` (`none`, `login`, `consent`), `max_age` (seconds),
  `acr_values`, `login_hint`, `ui_locales`. `prompt=none` cannot obtain
  `ai:invoke`, `purchase:create` or `offline_access` for a loopback or
  private-use-scheme client (§5).
- Optional, Free2Z-specific: `f2z_spend_cap` (a whole number of 2Z, 1 to
  2147483647) and `f2z_spend_period` (`day`, `week`, `month` or `total`; only
  with `f2z_spend_cap`) — a **suggested** spend cap for the consent screen
  (§5.1). An unusable value is ignored as if it had not been sent, never an
  error.
- The authorization code is single-use and expires after **60 seconds**.

### 9.3 Authorization response

Success:

```
http://127.0.0.1:49152/callback?code=SplxlOBeZQQYbYS6WxSbIA&state=af0ifjsldkj&iss=https%3A%2F%2Ffree2z.cash
```

The client MUST verify `iss` equals `https://free2z.cash` (RFC 9207) and
`state` equals what it sent, before using `code`.

Error (RFC 6749 §4.1.2.1): `error`, `error_description`, `state`, `iss`.
The errors a client should expect to handle: `access_denied` (the user
declined), `invalid_scope`, `login_required` and `consent_required` (with
`prompt=none`), `interaction_required`, and `invalid_request` for a redirect
URI whose claim could not be verified.

### 9.4 Token request

Authorization code, public client:

```http
POST /api/oauth/token HTTP/1.1
Host: free2z.cash
Content-Type: application/x-www-form-urlencoded

grant_type=authorization_code
&code=SplxlOBeZQQYbYS6WxSbIA
&redirect_uri=http%3A%2F%2F127.0.0.1%3A49152%2Fcallback
&client_id=app_7f3c2e
&code_verifier=dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk
```

Refresh:

```http
POST /api/oauth/token HTTP/1.1
Host: free2z.cash
Content-Type: application/x-www-form-urlencoded

grant_type=refresh_token
&refresh_token=8xLOxBtZp8
&client_id=app_7f3c2e
```

A refresh MAY carry a `scope` that is a subset of the granted scopes to
receive a narrower access token; it can never widen.

Zcash sign-in, `grant_type=urn:f2z:grant-type:zcash-signature`: an extension
grant in which the client proves control of a Zcash address by signing an
IdP-issued challenge. It will be available only to apps registered with
`allow_zcash_assertion`. **Its parameters are reserved in v1 and specified in
a later revision of this document.** Until then the IdP does **not** list it
in `grant_types_supported` and answers it with `unsupported_grant_type`;
a client detects support by its presence in discovery once that revision
lands, and not before.

Success (RFC 6749 §5.1):

```json
{
  "token_type": "Bearer",
  "access_token": "eyJhbGciOiJFUzI1NiIsInR5cCI6ImF0K2p3dCIsImtpZCI6IjIwMjYtMDktYSJ9...",
  "expires_in": 300,
  "refresh_token": "3qkdY3m9v2c...",
  "scope": "openid profile offline_access balance:read ai:invoke",
  "id_token": "eyJhbGciOiJSUzI1NiIsImtpZCI6IjIwMjYtMDktciJ9..."
}
```

Errors (RFC 6749 §5.2): `invalid_request`, `invalid_client`,
`invalid_grant` (bad or used code, bad verifier, redirect mismatch, refresh
reuse, stale epoch, revoked grant), `unauthorized_client`,
`unsupported_grant_type`, `invalid_scope`. Every `invalid_grant` on a refresh
means "sign in again"; the client SHOULD NOT retry it.

### 9.5 Revocation

```http
POST /api/oauth/revoke HTTP/1.1
Host: free2z.cash
Content-Type: application/x-www-form-urlencoded

token=3qkdY3m9v2c...&token_type_hint=refresh_token&client_id=app_7f3c2e
```

`200` for a refresh token, whether or not it was still valid (RFC 7009
§2.2), and revoking it revokes its family. **Access tokens cannot be
revoked individually** — they are stateless JWTs — so presenting one is
answered with `400 unsupported_token_type` (RFC 7009 §2.2.1) rather than a
`200` that would let a client believe a compromised token is dead. A
compromised access token is handled by revoking the grant (the account's
app list, or `end_session_endpoint`), which bumps `agen` and stops it
within the propagation delay of §6.3; its remaining life is at most five
minutes in any case.

### 9.6 Userinfo

`GET userinfo_endpoint` with `Authorization: Bearer <access_token>`. Returns
`sub` and the claims the granted scopes allow. Requires `openid`.

### 9.7 Introspection

RFC 7662, confidential clients only. Returns `active`, `scope`, `client_id`,
`sub`, `exp`, `iat`, `aud`, `aep`, `agen`. Native clients never need it: a
resource server validates the JWT locally.

## 10. Step-up authentication

Some operations require that the user authenticated **recently**, or with
**more than one factor**, regardless of the token's validity. In the SDK's
scope that is: raising a spend cap, and any account-security change made
through an app. The rule is the same everywhere:

1. The resource server answers **`401`** with an RFC 9470 challenge:

   ```http
   HTTP/1.1 401 Unauthorized
   WWW-Authenticate: Bearer error="insufficient_user_authentication",
     error_description="Raising a spend cap requires authentication within the last 5 minutes",
     max_age="300"
   ```

   or, when a second factor is required rather than recency,
   `acr_values="urn:f2z:acr:mfa"`. Both may appear. The body is the standard
   error envelope with `code: insufficient_user_authentication`
   ([errors.md](./errors.md)).

2. The client runs a **new authorization request** (§9.2) carrying the
   challenged `max_age` and/or `acr_values`, plus `prompt=login` when
   `max_age` is present. Because the IdP session usually still exists, the
   user sees only the factor prompt.

3. The new access token carries a fresh `auth_time` and the achieved `acr`;
   the client repeats the original request with it.

`acr` values: `urn:f2z:acr:1fa` (one factor) and `urn:f2z:acr:mfa` (a
second factor was used, or a passkey with user verification, which counts as
MFA). `amr` values follow [RFC 8176](https://www.rfc-editor.org/rfc/rfc8176)
where one exists — `pwd`, `otp`, `mfa`, and `user` when a passkey verified
the user — plus `urn:f2z:amr:passkey` for a WebAuthn credential (the IdP
does not claim `hwk`, which asserts hardware-bound key possession that
attestation is not checked for), `urn:f2z:amr:federated` for a linked
provider sign-in and `urn:f2z:amr:zcash-signature`.

The IdP **fails closed**: an operation that requires recent authentication
refuses when `auth_time` is absent from the session rather than assuming it
is recent.

The consent step itself uses the rule: granting `mcp:transfer`, `mcp:spend`,
`mcp:renew` or `mcp:delete` needs a sign-in within the last five minutes. The
consent page asks for it before it shows the permissions, so a client does
nothing for this. `prompt=none` never reaches it, because these scopes always
show the screen (`interaction_required`).

Changing the password, or turning two-factor authentication on or off, ends the
account's app grants:
refresh tokens and access tokens are refused, and the app asks for consent
again.

## 11. Client checklist

An SDK is conformant when every line here holds. The IdP's conformance
suite exercises the same list from the other side.

- Reads discovery; hard-codes only the issuer.
- Uses `S256`; generates a fresh verifier, `state` and `nonce` per request.
- Verifies `iss` and `state` on the authorization response before
  exchanging the code.
- Verifies the ID token's signature, `iss`, `aud`, `exp` and `nonce`.
- Treats the access token as opaque. (It is a JWT for the *resource
  server's* benefit; a client that reads `exp` to schedule a refresh MAY do
  so, and MUST still handle `401 invalid_token` when the clock was wrong.)
- Stores the refresh token where §8 says; never exposes it to app code in a
  Tauri app; never persists it on the web.
- Refreshes single-flight; on `invalid_grant`, clears the session and
  reports "signed out" rather than retrying.
- On `401 token_revoked`, clears the session — the grant or the account
  changed underneath it.
- On `401 insufficient_user_authentication`, runs the step-up flow of §10 and
  retries once.
- On `503 unavailable`, retries with backoff; does not sign
  the user out.
- Opens the system browser or the platform's authentication session for
  sign-in; never an embedded web view.
- Links `https://free2z.cash/account/delete` from the app, opened in the
  system browser (§5.2).
- Reports why a sign-in ended without a callback — the user cancelled, no
  browser could be shown, or the deadline passed — distinctly from any other
  browser failure ([errors.md](./errors.md) §5.1).

## 12. What the IdP guarantees to a resource server

- Every access token it issues is verifiable from `jwks_uri` alone.
- `aep` and `agen` are monotonic per account and per grant, and the current
  values are published to resource servers on every change.
- A token's `scope` never exceeds the grant's scopes at issue time; a token's
  `aud` never includes `f2z-ai` or `f2z-api` unless a granted scope
  requires it (`f2z-id` is always present, §6.1).
- `auth_time` is the real time of the last interactive authentication, not
  the time of token issue.

### Developer app ownership transfer

A developer who owns an app with grants or purchase history can offer it to
another active account at `/developers/apps`. The recipient signs in to their
own account and explicitly accepts within seven days; either party may cancel.
A recovery or scheduled deletion of either account invalidates the offer, and
an expired offer cannot be accepted. The sender remains responsible until
acceptance. Transfer every app with grants or purchases before requesting
account deletion; the `app_has_users` blocker remains until then. App deletion
with notice is not provided by this lifecycle.

Transfer keeps the app ID, historical grants, purchases, and settings. A
confidential client's prior owner may still know its secret, so the recipient
should rotate it and update their server. First-party apps cannot be transferred
through this console. Offers and their resolutions are retained as an audit
record using account IDs and the app ID.

The ownership projection and registry change in one transaction. If grant or
purchase admission is holding the app, the offer operation returns `app_busy`;
retry once the operation finishes. Acceptance waits for hold admission and refuses while any app hold remains open; release,
settlement, or expiry must complete first. Settled split records retain their
original developer. The hold-insertion database trigger is installed before
transfer is enabled, including for older application pods during rollout; the
migration installs a five-second lock timeout and a 30-second statement timeout
before creating the transfer table or installing any triggers. Its atomic
transaction rolls back all of those changes if a busy shipping table blocks a
trigger installation. The recipient can retry acceptance once usage has
finished. Offers are listed in bounded pages; continue through history to find
older pending offers. Hosted MCP does not delegate this account-security operation.
