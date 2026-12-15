# The chat API — `ai.free2z.cash/v1`

**Status:** v1 contract · **Part of:** [f2z-sdk v1](../README.md) ·
**Refs:** [#1047](https://github.com/free2z/zuu/issues/1047),
[#1048](https://github.com/free2z/zuu/issues/1048),
[#1049](https://github.com/free2z/zuu/issues/1049) (`f2z-ai-proto`, the
types)

The gateway exposes **one** chat API across several providers. A client
never chooses a provider's native format, never sends a provider key, and
never sees a provider's own error shape. The wire types in this document
are those of `f2z-ai-proto` (`chat`, `event`, `error`); the OpenAPI
document generated from that crate (D3) is the field-level reference and
MUST agree with this text. Two rules from the crate hold everywhere:
**requests are strict** — an unknown field is `400 invalid_request`, never
ignored — and **responses and events are tolerant** — a client MUST ignore
fields and event names it does not know, so the gateway can add to them
without breaking a deployed SDK. Every response field, enum value and
error code shown here is defined by the crate
([free2z/zuu#1052](https://github.com/free2z/zuu/issues/1052)); its test
suite decodes every example in this document. Fields beyond each type's
core are optional on decode, so a client never discards a stream over a
missing informational field; the per-`settlement` rules of §3.6–§3.7 are
checked by each terminal type's `check()`.

## 1. Common rules

| Item | Rule |
|---|---|
| Base URL | `https://ai.free2z.cash/v1` |
| Authentication | `Authorization: Bearer <access_token>` — an access token from [oidc.md](./oidc.md) whose `aud` contains `f2z-ai` and whose `scope` contains `ai:invoke`. Nothing else is accepted |
| Content type | Requests are `application/json`, UTF-8. Responses are `application/json` or `text/event-stream` |
| Request body limit | 4 MiB for a request without image parts; 20 MiB with. Larger is `413 payload_too_large` |
| Errors | Every non-2xx response is the envelope in [errors.md](./errors.md); whether a code is retryable, and which status it arrives with, are properties of the code (`f2z-ai-proto::ErrorCode`) |
| Ids | `call_id` is a UUIDv7 assigned by the gateway and returned in the `X-F2Z-Call-Id` response header on every `/v1/chat` response, streamed or not, including errors after a call was created |
| Idempotency | `Idempotency-Key` header, 1–128 ASCII characters, scoped to (app, user). Recommended on every `/v1/chat` (§2.5) |
| Rate limits | Per (app, user): a token bucket on requests and a concurrency limit of **4 open streams per user**. A call counts as open from its hold until that hold is settled, released or expired — a call whose client has disconnected but whose upstream is still being read (§2.4) **still counts**, because it is still consuming provider capacity, and a call whose gateway died stops counting when its hold expires; the 16-open-hold limit bounds it too. Exceeding either is `429` with `Retry-After` (§8). No aggregate application request bucket is enabled by default; an operator may explicitly configure one as a service admission policy, independently of each user's spending consent. A configured shared admission store that cannot confirm a new call yields retryable `503 unavailable`, never extra per-pod capacity |
| Timeouts | The first-byte limit is per model and published in `/v1/models` (`ttfb_timeout_ms`); the provider connect timeout is a fixed 5 s; a stream that produces nothing for the model's idle limit — **60 s** unless the catalogue's `idle_timeout_ms` sets another (longer for models that reason without sending anything) — ends with `error provider_timeout`; no call runs longer than **300 s** |

## 2. `POST /v1/chat`

### 2.1 Request

```json
{
  "model": "example-model-small",
  "messages": [
    { "role": "system", "content": [ { "type": "text", "text": "You are a patient maths tutor." } ] },
    { "role": "user", "content": [
        { "type": "text", "text": "What is wrong with my working?" },
        { "type": "image", "media_type": "image/png", "data": "iVBORw0KGgo..." }
    ] },
    { "role": "assistant", "content": [ { "type": "text", "text": "Let me look at line 3." } ] },
    { "role": "tool", "tool_call_id": "call_9a1", "content": [ { "type": "text", "text": "{\"answer\": 42}" } ] }
  ],
  "tools": [
    { "name": "lookup_formula",
      "description": "Find a formula by name",
      "parameters": { "type": "object", "properties": { "name": { "type": "string" } }, "required": ["name"] } }
  ],
  "max_output_tokens": 800,
  "stream": true,
  "fallback": ["example-model-tiny"]
}
```

| Field | Type | Rules |
|---|---|---|
| `model` | string | An `id` from `/v1/models`. Unknown → `404 model_not_found`; present but not callable → `403 model_disabled` |
| `messages` | array | At least one. Roles: `system` and `developer` (either or both, any number, before the first `user`); both accept text parts only, and an image part is refused (`400 invalid_request`, `reason: "image_not_supported_for_role"`, field `messages[i].content[j]`). `developer` is a synonym and is sent as `developer` only when signed `/v1/models` `controls.system_role` is `developer`, otherwise as `system`. A system/developer message after the first user is refused (`400 invalid_request`, `reason: "position"`). `user`, `assistant`, `tool`. Responses combines these instructions in order with a blank line; Anthropic receives one top-level system text block per message. `content` is **always an array of parts** — there is no string shorthand, so a message has one shape |
| `messages[].content[]` | part | `{"type":"text","text":…}` or `{"type":"image","media_type":…,"data":<standard base64>}`, and on an `assistant` message only, `{"type":"reasoning","text"?:…,"provider_state"?:{"provider":…,"signature"?:…,"redacted_data"?:…}}` — a reasoning part a previous reply returned, sent back unmodified (§3.3.1). Reasoning on any other role → `400 invalid_request`, `reason: "reasoning_not_supported_for_role"`. Its `provider_state` is forwarded only to the provider that produced it (Anthropic: a `thinking` block with its `signature`, or `redacted_thinking`, first in the assistant turn); state from another provider, or a part without state, is dropped, never sent. Reasoning history counts toward the input reservation by its serialized size. Image `media_type` ∈ `image/png`, `image/jpeg`, `image/webp`, `image/gif`; at most 20 images per request. **URLs are not accepted**: there is no URL part type, because the gateway never fetches a client-supplied URL. Image parts on a model without `capabilities.vision` → `400 invalid_request` |
| `messages[].tool_calls` | array | On an `assistant` message: the tool calls the assistant previously made, each `{id, name, arguments}` with `arguments` a JSON string |
| `messages[].tool_call_id` | string | Required on a `tool` message |
| `tools` | array | Function tools, each `{name, description?, parameters, strict?}`: `name` 1–64 characters of `A-Z a-z 0-9 _ -`, unique in the request; `parameters` a JSON Schema **object** of at most 32 768 bytes serialized (members reach the provider in the order sent); at most 128 tools. The gateway adds the provider's own wrapper (OpenAI's `{"type":"function","function":{…}}`). Tools or tool-result history on a model without `capabilities.tools` → `400 invalid_request`, `field: "tools"`, `reason: "tools_unsupported"`, before any hold. A limit broken → `400 invalid_request` naming the field (`tools[2].name`, `reason` one of `empty`, `too_long`, `invalid_characters`, `duplicate`, `not_object`, `too_large`, `too_many`). The gateway **never executes a tool**: it relays the model's call to the client and the client's result back on the next request. Provider-hosted tools (web search, code execution, file search) are not available on this endpoint in v1 ([ADR 0003](../../ai-gateway/adr/0003-unified-api-before-passthrough.md)) |
| `tools[].strict` | boolean | Optional. `true` asks the provider to make the arguments match `parameters` exactly (OpenAI strict function calling, which also wants `additionalProperties: false` and every property `required`). On a model without `capabilities.strict_tools` → `400 invalid_request`, `field: "tools[i].strict"`, `reason: "tools_unsupported"`, before any hold — never sent without it. Absent or `false` is the providers' default; `null` is refused |
| `tool_choice` | string or object | Optional, OpenAI's shape: `"auto"` (the default when `tools` is set), `"none"`, `"required"` (call at least one), or `{"type":"function","function":{"name":"…"}}` (call that one, which must be in `tools`, else `field: "tool_choice.function.name"`, `reason: "unknown_tool"`). Requires `tools` (`reason: "requires_tools"`). Any other shape, including Anthropic's `"any"` → `400 invalid_request`, `field: "tool_choice"`, `reason: "unsupported"`; `null` → `reason: "null"`. Required/named choice with signed `capabilities.forced_tool_choice: false`, or any choice on an adapter that cannot express it → `400 invalid_request`, `field: "tool_choice"`, `reason: "tools_unsupported"`, before any hold |
| `parallel_tool_calls` | boolean | Optional. `false`: at most one tool call per turn; `true` (the providers' default) allows several. Requires `tools`. Refused like `tool_choice` where the adapter cannot express it; Anthropic Messages sends `disable_parallel_tool_use: true` on its `tool_choice`. OpenAI notes strict schemas are not guaranteed on parallel calls; set `false` beside `strict: true` when that matters |
| `max_output_tokens` | integer | 1 … the model's `max_output_tokens`, which is also the default when omitted. It bounds **total** generated tokens, reasoning included. The gateway may **clamp** it lower for affordability (§2.2) and never raises it; the effective value is reported in `meta` |
| `max_output_tokens_strict` | boolean | Default `false` (and omitted). `true` makes `max_output_tokens` a requirement: wherever §2.2 would lower it — the model's ceiling, the context window, the balance or the grant's cap — the request is refused before any hold, charge or provider request (`400 invalid_request`, `400 context_length_exceeded`, `402 insufficient_balance`, `403 cap_exceeded`, each with `details.reason: "max_output_tokens_strict"`). Requires `max_output_tokens` (`400 invalid_request`, `reason: "required"`). For an app that discards a length-truncated answer ([INTEGRATION.md](../INTEGRATION.md)) |
| `stream` | boolean | Default `true`. `false` returns one JSON document (§4) |
| `fallback` | array of model ids | Opt-in, **ordered**: tried in order, at most once each. If the current model fails with a provider-side error **before the gateway has committed to it** — that is, before its first content event, which is also when `meta` is sent (§3.2) — the gateway releases that attempt's hold, takes a new hold at the next model's price, and tries it; a hold it cannot take ends the call with that code ([metering.md](./metering.md) §5.7). Never after `meta`. The model actually used is in `meta` |
| `metadata` | object | **Refused for every app** (zuu#1225): a non-empty object is `400 invalid_request`, `field: "metadata"`, `reason: "privacy_baseline"`, on `/v1/chat` and `/v1/chat/estimate`, before any hold or provider request; `{}` or absent is accepted. Call records keep no caller-chosen text, so there is nothing to store it in. Records of calls made before then may still return what was sent then (§7). The same baseline applies to every call whatever the app's audience: `model` and every `fallback` must be catalogue ids (`404 model_not_found` before anything is recorded); the gateway routes only to providers it sends `store: false` to — OpenAI; and the request fingerprint and `Idempotency-Key` are stored only as keyed HMACs. The `child_directed` access-token claim ([CHILD-DIRECTED.md](../CHILD-DIRECTED.md)) changes none of this; it is an audience classification |
| `response_format` | object | Optional, opt-in structured output; omitted when absent. `{"type":"json_schema","json_schema":{"name":…,"schema":{…},"strict":true}}` constrains the reply to JSON matching `schema`; `{"type":"json_object"}` to any JSON object (OpenAI also requires the word "JSON" in the messages). `name`: 1–64 characters of `A-Z a-z 0-9 _ -`; `schema`: a JSON Schema **object** of at most 32 768 bytes serialized; `strict`: optional boolean (absent = the provider's default; `null` refused); no other members. The schema's object members reach the provider in the order sent (as do a tool's `parameters`, and on Anthropic the forced tool's `input_schema`), so a provider that emits keys in schema order (OpenAI) replies in the declared order; a repeated member name keeps its first position and its last value. A present `"response_format": null` is refused (`field: "response_format"`, `reason: "null"`), never read as absent. Any other `type` (including `text`, the default — omit the field instead) → `400 invalid_request`, `field: "response_format.type"`, `reason: "unsupported"`; a limit broken → `400 invalid_request` naming the field. On a model without `capabilities.structured_output` → `400 invalid_request`, `field: "response_format"`, `reason: "response_format_unsupported"`, before any hold, charge or provider request — never sent without the constraint. On Anthropic Messages the model must be declared (absence is not support) and the format is sent as a forced single tool whose `input_schema` is the schema (`strict` carried onto the tool), unwrapped back into `delta` text with `finish_reason: "stop"`; there it cannot be combined with `tools`, `tool_choice` or `parallel_tool_calls` (`reason: "response_format_unsupported"`, `details.conflict` naming the field), since the forced tool would leave the caller's tools uncallable. The reply is ordinary `delta` text (a provider refusal arrives as text too); `finish_reason: "length"` means truncated JSON. Pricing is unchanged: the schema is input the provider reads, so it enters the input reservation like a tool definition, and the charge is provider-reported usage |
| `temperature` | number | Optional 0–2; Anthropic 0–1 (above 1 is `range`, never clamped). Signed `controls.temperature: false` refuses it |
| `top_p` | number | Optional 0–1. Signed `controls.top_p: false` refuses it. If `controls.temperature_top_p_exclusive: true`, setting both temperature and top_p refuses with `field: controls`, `reason: conflict` |
| `top_k` | integer | Positive. Anthropic translates directly; Chat Completions requires signed `capabilities.top_k`; Responses refuses |
| `stop` | string array | At most four strings. Chat Completions forwards it, Anthropic translates to `stop_sequences`; Responses refuses. A matched stop finishes with `finish_reason: stop` |
| `seed` | signed 64-bit integer | Best effort reproducibility; Chat Completions only, requiring signed `capabilities.seed`. SDK uses bigint; native IPC uses a canonical signed decimal string |
| `logprobs` | boolean | Requires signed `capabilities.logprobs`. Chat Completions forwards; Responses uses `include: ["message.output_text.logprobs"]` when true. Anthropic refuses. Requested probability chunks are additive `delta.logprobs`; nonstreaming returns `message.logprobs` in chunk order. Usage is unchanged |
| `top_logprobs` | integer | 0–20, requires `logprobs: true`; same capability and style restrictions |
| `frequency_penalty`, `presence_penalty` | number | −2 to 2, Chat Completions only, requiring signed `capabilities.penalties` |
| `n` | integer | Only 1. Other values refuse with `n_unsupported`; no extra completion or hold is created |
| `logit_bias` | any | Always refused (`unsupported`); tokeniser-specific |
| `reasoning_effort` | string | Optional, OpenAI's `reasoning_effort`; omitted when absent (the provider's default). Exactly `"minimal"`, `"low"`, `"medium"` or `"high"`; any other value (including provider extensions such as `"none"` or `"xhigh"`) → `400 invalid_request`, `field: "reasoning_effort"`, `reason: "unsupported"`; a present `null` → `reason: "null"`. On a model without `capabilities.reasoning_effort`, or at a level outside its `controls.effort_levels` when the catalogue lists them, → `400 invalid_request`, `field: "reasoning_effort"`, `reason: "reasoning_effort_unsupported"` (with `details.effort_levels` for a level outside the list), before any hold, charge or provider request — never sent without it. Translated by Chat Completions as `reasoning_effort` (OpenAI and xAI) and by Responses as `reasoning.effort`. Anthropic Messages has no effort member on this path (its `thinking` takes a budget): there an effort is admitted only through the signed `controls.effort_budgets` table, which maps the level to a thinking budget (the gateway holds no effort→budget constant); without the table it is refused, and a level not in it is refused with `details.effort_levels` the table's keys. OpenAI documents that from GPT-5.4 on, Chat Completions does not combine function tools with a `reasoning_effort` other than `none`; the signed `controls.tools_require_effort_none: true` on affected tool-enabled rows rejects such a call locally with `400 invalid_request`, `reason: "reasoning_effort_unsupported"`, `field: "reasoning_effort"`, `conflict: "tools"`, before any hold or provider call. Omitted effort retains the provider default (`none` on those rows). Pricing and the hold are unchanged: reasoning tokens are billed as output tokens and the hold already reserves the whole output cap. On OpenAI that cap (`max_completion_tokens` / `max_output_tokens`) **includes** reasoning, so a small `max_output_tokens` can be spent thinking before any text (`finish_reason: "length"`); leave room. On xAI it does **not** (docs.x.ai: `max_completion_tokens` "only applies to visible output tokens"), so an xAI reasoning model's charge can exceed its hold — a pre-existing property of every xAI reasoning model, effort or not (xAI's default effort is already `high`); the shortfall is written off, never debt (metering.md) |

Sampling fields are additive and omitted when absent: requests without them keep
exact pre-sampling bytes and idempotency fingerprints. A present null is refused
with its field and `reason: null`. Other sampling refusals use `range`,
`unsupported`, `requires_logprobs`, `conflict`, or `n_unsupported`, with
`400 invalid_request`. Model support comes only from the signed catalogue and
adapter style, never the model name. Missing new capability flags mean false.
All plan-time refusals happen before hold or provider I/O and persist as the
idempotency key's terminal answer. As for response-format refusals, replay
retains code/message; field/reason details appear on the initial refusal.
Pricing and usage semantics do not change.

`reasoning` (zuu#1151) is an optional object, omitted when absent, with any of
three members; `{}`, a `null`, or an unknown member is refused
(`400 invalid_request`, `field: "reasoning"` or `reasoning.<member>`, `reason`
`empty` / `null` / `unknown_member`). Every refusal below happens before any
hold, charge or provider request and persists as the idempotency key's answer.

| Member | Rules |
|---|---|
| `reasoning.effort` | As `reasoning_effort` (the same four values, the same capability, `effort_levels` and Anthropic `effort_budgets` rules, `field: "reasoning.effort"`). Sending both with different values → `reason: "conflict"`; the same value is accepted |
| `reasoning.budget_tokens` | A thinking budget in tokens, ≥ 1. Requires signed `capabilities.reasoning_budget` on a thinking-budget adapter (Anthropic Messages, sent as `thinking: {"type":"enabled","budget_tokens":…}`); elsewhere → `reason: "reasoning_unsupported"`. Not with an effort (`reason: "reasoning_unsupported"`, `conflict: "reasoning.effort"`). The budget (or an effort's table budget) must be **below** the call's output cap *after* clamping: otherwise the call is refused, never lowered, with the clamping bound's code (`insufficient_balance` / `cap_exceeded` for affordability, `context_length_exceeded` for the window, else `invalid_request`), `field: "reasoning.budget_tokens"`, `reason: "reasoning_budget"`, `details.budget_tokens` and `details.max_output_tokens`. Thinking is billed inside `output_tokens` (Anthropic counts it there) and the hold already reserves the whole output cap. Anthropic's own minimum (1024) is left to the provider: a request it refuses fails before output, uncharged |
| `reasoning.summary` | `"auto"` or `"none"`. Requires signed `capabilities.reasoning_summary`: OpenAI Responses sends it as `reasoning.summary`; on Anthropic `"auto"` is the default (thinking is returned summarized) and `"none"` is refused, because the thinking text and the signature that continues it travel together. Elsewhere → `reason: "reasoning_unsupported"` |

A model that reasons silently can be quiet for longer than the idle limit; its
catalogue row sets a longer `idle_timeout_ms` (§1). A streamed `reasoning_delta`
is output: it resets the idle timer like a `delta`.


Anything not listed is rejected with `400 invalid_request` naming the field;
the gateway does not pass unknown fields through. **Not in v1**, and
therefore refused rather than ignored: audio and file parts.
Each arrives, if it does, as a priced, documented addition.

### 2.2 What happens before the first byte

In order. Steps 1–6 fail as HTTP error responses, before any stream
begins; step 7 fails inside the stream (below). A client that has
received `meta` knows every step passed.

1. **Token.** Signature, `iss`, `aud`, `exp`, `aep`, `agen`
   ([oidc.md](./oidc.md) §6). Failure → `401 invalid_token` /
   `401 token_revoked`. A valid token without `ai:invoke` →
   `403 insufficient_scope`. Revocation state unknown → `503 unavailable`.
2. **Rate limits and concurrency.** → `429`.
3. **Catalogue.** The model exists, is enabled, and the app may use it. →
   `404 model_not_found` / `403 model_disabled`.
4. **Input estimate.** The gateway tokenises the input (exactly for models
   whose tokeniser it has; with a per-model safety factor otherwise) and
   refuses input that cannot fit the context window with at least one output
   token: `400 context_length_exceeded`.
5. **Output clamp.** The gateway reads the account (`inquire`,
   [metering.md](./metering.md) §3). An account in debt is refused first:
   `403 account_in_debt`, before any affordability arithmetic, so a user
   who owes 2Z never sees an ordinary "insufficient" message. Then
   `out_cap = min(max_output_tokens, context_window − input_estimate,
   affordable)`, where `affordable` is the largest output length whose
   worst-case price fits the user's available balance *and* the grant's
   remaining cap ([metering.md](./metering.md) §4). If even the model's
   minimum charge is unaffordable → `402 insufficient_balance` or
   `403 cap_exceeded`. With `max_output_tokens_strict`, there is no clamp:
   `out_cap` must equal `max_output_tokens`, or the request is refused here
   with the code of whichever bound was short (§2.1) and
   `details.reason: "max_output_tokens_strict"`. Affordability is judged
   at the grant's consented markup — the most step 6 can apply — and the
   hold is taken at that bound, so it never needs an extension the balance
   cannot cover.
6. **Hold.** The ledger reserves the worst-case price for `out_cap`. The
   ledger's own answer decides: `402`, `403 cap_exceeded`,
   `403 account_frozen`, `403 account_in_debt`, `409 too_many_holds`.
7. **Provider request.** A provider **refusal** here — no connection, a
   non-2xx head, no response head in time, or the provider's own `error`
   event before any output — on the primary and any `fallback`, releases
   the hold and ends the (already open) stream with a lone `error` event
   carrying `provider_error`, `unavailable` or `provider_timeout` and
   `charged_2z: 0`. Nothing was charged. In non-streamed mode the same
   failure is the HTTP `502`, `503` or `504`. A request the provider
   **accepted** (a 2xx head) that then went silent or was cut is billed by
   the provider and settled on the estimate: `meta`, then the `error`
   with its settlement ([metering.md](./metering.md) §5.2).

The HTTP response headers (§2.3) are sent as soon as the hold exists —
step 6 — so that the client's connection is established and `: ping`
comments can flow while the provider is contacted. **The commitment
point is `meta`**, sent when the provider's first content event arrives
(or its completion, for an empty answer). Until `meta`, a provider failure
is handled as step 7: `fallback` may switch models, and because no `meta`
has been sent the switch is invisible except through `meta.requested_model`.
A provider failure that cannot be recovered before `meta` is delivered as
an `error` event (§3.7) — the stream has already begun at the HTTP level,
so an HTTP status can no longer carry it. When the provider **refused** the
request (no 2xx head, or its own `error` event before any output) that is
a lone `error` with `charged_2z: 0`. When the provider **accepted** the
request and the stream then went silent or was cut before any output, the
provider bills the call: the gateway sends `meta` and then the `error`
with the settlement ([metering.md](./metering.md) §5.2, §5.4).

### 2.3 Streamed response

```http
HTTP/1.1 200 OK
Content-Type: text/event-stream
Cache-Control: no-store
X-F2Z-Call-Id: 019a2f1c-9c7b-7e21-8a3d-4b5e6f7a8b9c
```

followed by the events of §3.

### 2.4 Cancellation

The client cancels by **closing the connection** (an `AbortSignal` in the
TypeScript SDK; dropping the cancel handle in Rust). Cancelling stops
**delivery**, not **generation**: once the gateway has sent the upstream
request it reads the provider to completion — bounded by the `out_cap`
already held and the 300 s hard limit — and settles on the usage the
provider reports, with `finish_reason: cancelled`
([metering.md](./metering.md) §5.3). The charge is therefore for the
whole generation up to `out_cap`, not for the part the client read; an
app that wants a cheap cancel sets a small `max_output_tokens`. A
disconnect before the upstream request was sent releases the hold and
charges nothing. Cancellation is a property of the **call**, not of one
attempt: after a disconnect no new provider attempt is started — if the
in-flight attempt fails before content, its hold is released and no
`fallback` model is tried, because there is nobody to deliver to.

**A slow client never slows the provider.** The gateway reads the
upstream at provider speed regardless of how fast the client reads, and
buffers undelivered events per stream, up to **256 KiB** of payload. A
client that is connected but reading slowly simply receives the buffer
as it drains. Two things end **delivery** early while the upstream read
and the settlement continue unchanged — the buffer filling, and **30 s
without any delivery progress** to a connected client — and both have
the **same** outcome: the gateway makes a best-effort attempt to send
`error` with `delivery_aborted` and
`settlement: "pending"`, then closes the connection. A client that
receives it knows the call is still running and billable; a client that
does not (the socket was too stalled even for that) sees a close without
a terminal event, treats it as `stream_interrupted`, and learns the same
thing from `GET /v1/calls/{id}`. In every case the call settles on the
provider's usage, and the record has the outcome once its `status` is
terminal. A drained call still counts toward the 4-stream limit until its
hold is settled, released or expired (§1) — one removal per counted
call, so a call that expires into `released` leaves the count too. There
is no cancel endpoint: a closed connection is
unambiguous and cannot be forged.

### 2.5 Idempotency

A request that carries `Idempotency-Key` is replayed safely: a second
`POST /v1/chat` with the same key from the same (app, user) within **24
hours** returns the *same* call — the same `call_id`, and:

- if the original's **call record** is not yet terminal (`status` is
  `streaming` or `settling` — which includes a call whose delivery ended
  with `delivery_aborted` or whose `done` said `settlement: "pending"`
  while the provider or the ledger is still at work), the replay is
  refused with `409 idempotency_conflict` (`details.call_id` names it) —
  two consumers of one stream is not a thing the gateway does, and the
  charge is not known yet;
- if the original's record is terminal (`settled`, `settled_partial`,
  `released`) — however its stream ended — the replay answers
  `200` with the **call record** of §7 (`replayed: true`) as
  `application/json`, **even when the request said `stream: true`** — an
  SDK branches on the response `Content-Type`, not on what it asked for —
  and charges nothing. The record has no message content: the gateway
  does not retain completions (§7), so idempotency protects the charge,
  not the delivery. A client that lost the stream re-asks with a new key,
  and that is a new call;
- if the body differs from the original, `409 idempotency_conflict`. "Differs" is judged on the decoded request with every `parameters` and `response_format` schema object's members sorted by name: a retry that only reorders a schema's members is the same call, and is replayed.

The window's edge is soft by up to 10 minutes: a key reused between 24 h
and 24 h 10 m after its call may still be resolved to that call — replayed,
or `409` if the body differs — rather than start a new one (the gateway's
retry record outlives the 24-hour key by that margin, zuu#1225). From
24 h 10 m on it is always a new call. Reuse a key for a new call never;
generate a new one.

Without a key, every request is a new call. SDKs generate a key per logical
call so that a retried request after a network failure never double-charges.
The two uses are distinct and an SDK keeps them so: **re-sending with the
same key** is receipt recovery — "did my call happen, and what did it
cost?" — and can never do new work; **retrying a failed call** that the
user wants attempted again is a new key. In particular a call that failed
before `meta` with a retryable code is recorded as failed, and re-sending
its key returns that record for the whole 24-hour window (after which the
key is simply new); the SDK's retry uses a fresh key rather than waiting.

## 3. The SSE event grammar

The stream is [Server-Sent Events](https://html.spec.whatwg.org/multipage/server-sent-events.html):
UTF-8, each event a block of `event:`, `id:` and `data:` lines terminated by a
blank line. `data` is always one JSON object on one line. `id` is the
event's sequence number, from `1`, for logging; the gateway does not support
`Last-Event-ID` resumption in v1 — a dropped connection is a cancellation
(§2.4). Comment lines (`: ping`) are sent every **15 seconds** while
waiting on the provider and MUST be ignored.

### 3.1 Grammar

```
stream   := meta (delta | reasoning_delta | tool_call_delta | tool_call)* usage? (done | error)
          | error
```

- Exactly one `meta`, always first — except that a stream whose provider
  attempt (and any `fallback`) was refused before the gateway could commit
  consists of a single `error` event with `charged_2z: 0` (§2.2); an
  accepted attempt that failed before any output is `meta` then `error`
  with its settlement, never a lone `error`. That
  lone `error` may carry any code the pre-stream steps can produce —
  `provider_error`, `provider_timeout`, `unavailable`, `internal`, and,
  when a `fallback` hold could not be taken, `insufficient_balance`,
  `cap_exceeded` or `token_revoked` — because the HTTP status is already
  `200` by then.
- Zero or more `delta`, `reasoning_delta`, `tool_call_delta` and
  `tool_call`, in the order the model produced them; every `tool_call_delta` of a call precedes its
  `tool_call`.
- At most one `usage`, and if present it comes after the last `delta` /
  `tool_call_delta` / `tool_call` and before the terminal event.
- Exactly one terminal event, `done` or `error`, after which the gateway
  closes the connection. A stream that ends without a terminal event was
  cut by the network; the client treats it as `error stream_interrupted`
  locally and consults `GET /v1/calls/{id}` for the outcome.

Clients MUST ignore event names they do not know (future events are added as
new names, never as new shapes of existing ones), MUST ignore unknown
fields in known events, and MUST tolerate an unknown value of an
enumerated field such as `source`, `finish_reason` or `code` by treating
it as "unknown" rather than failing the stream. A client parsing SSE by
hand MUST strip one trailing CR from an `event:` name before matching it,
so that a `\r\n`-framed stream still names its events; `f2z-ai-proto`'s
parser does this. The same tolerance applies to the IPC form of the events
(`{"type": …}`): an unknown `type` is skipped.

### 3.2 `meta`

Sent when the gateway **commits** to a model: on the provider's first
content event (§2.2). Before it, only `: ping` comments flow. It is the
receipt that the call is now billable on the model it names, and after it
no `fallback` can occur.

```
event: meta
id: 1
data: {"call_id":"019a2f1c-9c7b-7e21-8a3d-4b5e6f7a8b9c","model":"example-model-small","requested_model":"example-model-small","provider":"example-provider","hold_2z":2,"max_output_tokens":800,"input_tokens_estimate":1200,"created_at":"2026-09-26T21:04:11Z"}
```

| Field | Meaning |
|---|---|
| `call_id` | The call. Same as the `X-F2Z-Call-Id` header |
| `model` | The model actually serving the call (differs from `requested_model` only after `fallback`) |
| `hold_2z` | The 2Z reserved for this call: the ceiling on its charge, except in the write-off case of [metering.md](./metering.md) §5.5 and except that an extension for usage outside the initial estimate can raise it (`done.hold_2z` is the final value; [metering.md](./metering.md) §3) |
| `requested_model`, `provider` | Informational: what was asked for, and `openai`, `anthropic`, `xai`, … |
| `max_output_tokens` | The effective output cap after clamping (§2.2 step 5). A client SHOULD show the user when this is lower than asked |
| `input_tokens_estimate` | What the hold was computed from |

`call_id`, `model` and `hold_2z` are required in the crate's `Meta`; the
rest are optional on decode.

### 3.3 `delta`

A piece of the assistant's text.

```
event: delta
id: 2
data: {"text":"Line 3 divides both sides by "}
```

```
event: delta
id: 3
data: {"text":"x, which is zero when x = 0."}
```

Concatenating every `delta.text` in order yields the assistant message.
Deltas may split anywhere, including inside a multi-byte character's
grapheme cluster but never inside a UTF-8 code point. Reasoning tokens are
billed ([metering.md](./metering.md) §2); the reasoning a provider shows is
streamed as its own event, §3.3.1, never inside `delta`.

#### 3.3.1 `reasoning_delta`

The model's reasoning, where the provider shows it (zuu#1151): Anthropic
`thinking` (summarized), OpenAI Responses reasoning summaries when
`reasoning.summary` is `"auto"`, xAI / Chat Completions `reasoning_content`.

```
event: reasoning_delta
data: {"text":"x = 0 makes "}
```

```
event: reasoning_delta
data: {"text":"","provider_state":{"provider":"anthropic","signature":"EqQB…"}}
```

`text` is a piece of reasoning text (possibly empty). A frame carrying
`provider_state` closes the current reasoning part: its opaque state
(`signature`, or `redacted_data` for a redacted block, which has no text) is
what a following request must send back, unmodified, as the assistant turn's
`{"type":"reasoning",…}` part for the provider to continue — Anthropic
requires it during a tool loop with thinking. The non-streamed reply carries
the same parts in `message.content`, before the text. Reasoning is display
and continuation only: it is billed as output whether shown or not, never
twice. A client that does not know `reasoning_delta` skips it (§3.1) and
loses nothing but the display. The Chat Completions encoding carries the same
parts and state (§9).

### 3.4 `tool_call`

One **complete** tool call. The gateway assembles a provider's argument
fragments and emits the call once the provider has finished producing
them; whether the finished text is valid JSON is the model's doing, not the
gateway's promise. This is the event to **run** a tool from. (Where the
adapter streams them, the fragments are also relayed first as
`tool_call_delta`, §3.4.1, for display.)

```
event: tool_call
id: 4
data: {"id":"call_9a1","name":"lookup_formula","arguments":"{\"name\":\"quadratic\"}"}
```

| Field | Meaning |
|---|---|
| `id` | The provider's call id; echo it as `tool_call_id` on the `tool` message of the next request |
| `name` | One of the request's `tools[].name` |
| `arguments` | A JSON **string** (the model's output, verbatim, complete). The gateway waits for the provider to finish the arguments before emitting the event; it does not validate them against `parameters`, and a model can produce text that is not valid JSON — the client parses and decides |

Tool calls arrive in the order the model produced them; a client that
needs a position counts.

A response with tool calls normally ends with `done.finish_reason =
"tool_calls"` (OpenAI may end a call forced by a named `tool_choice` with
`"stop"`). A turn that ended at `"length"` — the output cap, possibly lowered
for affordability — may carry a `tool_call` whose `arguments` were cut off:
do not run calls from a turn that did not finish normally. The client executes the tools, appends an `assistant` message
carrying `tool_calls` and one `tool` message per result, and makes a **new**
`/v1/chat` call — which is a new hold and a new charge.

#### 3.4.1 `tool_call_delta`

A fragment of a tool call still being generated, relayed as the provider
streamed it — for a client that wants to show a call taking shape. Sent on
streamed calls only (never in a §4 response), by the Chat Completions
adapter today (OpenAI and xAI; xAI sends each call whole, so one fragment per
call). A client that ignores this event loses nothing: the complete
`tool_call` follows and is authoritative.

```
event: tool_call_delta
data: {"index":0,"id":"call_9a1","name":"lookup_formula","arguments":""}

event: tool_call_delta
data: {"index":0,"arguments":"{\"name\":\"quadratic\"}"}

```

| Field | Meaning |
|---|---|
| `index` | The call's position among this turn's calls, from `0`; fragments with one `index` are one call |
| `id`, `name` | On the fragment that first carries them (normally the first); a later value replaces an earlier one |
| `arguments` | JSON text to **append**; possibly empty. Concatenated, a call's fragments equal its `tool_call.arguments` — unless some were dropped (below) |

A stream that fails mid-call leaves fragments with no `tool_call`: that call
never completed and must not be run. Fragments are best effort: when a client
reads too slowly and the gateway's delivery buffer is half full, further
fragments are dropped (never the `tool_call`), so a display built from them
can be incomplete; the `tool_call` is always the whole call. A fragment counts as output: after one,
the call is committed to its model (no `fallback`) and an `error` carries
`partial: true`.

### 3.5 `usage`

The provider-reported usage, once known — normally just before `done`.

```
event: usage
id: 5
data: {"usage":{"input_tokens":1187,"cached_input_tokens":0,"cache_write_tokens":0,"output_tokens":342,"reasoning_tokens":0,"images":1,"tool_calls":0},"source":"provider"}
```

| Field | Meaning |
|---|---|
| `usage.input_tokens` | Uncached input tokens billed. The three input buckets are **disjoint** |
| `usage.cached_input_tokens` | Input served from the provider's prompt cache (cheaper) |
| `usage.cache_write_tokens` | Total input written to the provider's cache across TTLs |
| `usage.cache_write_1h_tokens` | Hourly subset of cache writes; absent means zero for legacy records. Never add to total writes. |
| `usage.output_tokens` | Output tokens **including** reasoning |
| `usage.reasoning_tokens` | The part of `output_tokens` that was reasoning; informational, never priced a second time |
| `usage.images` | Input images billed per image, where the model prices them so |
| `usage.tool_calls` | Provider-billed **server-side** tool invocations that the catalogue prices per call (for example, web search). Client function calls returned as `tool_call` events are not included: their generated names and arguments are part of `output_tokens`, with no additional per-call charge. The public `Usage` wire type has no separate `function_tool_calls` field |
| `source` | `provider` — the numbers are the provider's; or `estimated` — the provider reported no usage and the gateway estimated from generated text and function-call names/arguments it observed ([metering.md](./metering.md) §5.4) |

A missing `usage` field reads as `0`.

### 3.6 `done`

The terminal event of a successful call. The charge is final when this
event is sent with `settlement: "settled"`: settlement happened before it,
not after.

```
event: done
id: 6
data: {"charged_2z":1,"receipt_id":"rcpt_019a2f1d-2b0e-7c4a-9f11-6d0e2a8b3c44","finish_reason":"stop","balance_hint_milli_2z":41500,"settlement":"settled","hold_2z":2,"released_2z":1,"collected_milli_2z":1000,"shortfall_milli_2z":0,"cap_remaining_milli_2z":199000,"usage_source":"provider"}
```

| Field | Meaning |
|---|---|
| `charged_2z` | The final charge, in whole 2Z. **`settlement` means final**: once it is `settled` or `released`, this number never changes — nothing settles a call twice, and a settle that arrives after the hold expired charges nothing ([metering.md](./metering.md) §5.6) |
| `receipt_id` | The ledger's id for this settlement — what a statement line points at. Distinct from `call_id`; absent while `settlement` is `pending` and when nothing was charged |
| `finish_reason` | `stop`, `length` (hit `max_output_tokens` — check `meta` for whether that was clamped), `tool_calls`, `content_filter`, `cancelled` |
| `balance_hint_milli_2z` | The user's **available** balance after this settlement, as of settlement. A hint: other calls may have moved it. `GET /api/sdk/v1/balance` is authoritative |
| `settlement` | `settled` (the default when absent); `pending` when the ledger had not confirmed the charge within 10 s of the provider finishing ([metering.md](./metering.md) §5.11) — every 2Z field except `hold_2z` is then **absent** and the client reads `GET /v1/calls/{id}` until `status` is terminal (`settled`, `settled_partial` or `released`) — not merely until it leaves `settling`, because after a `delivery_aborted` the record can still be `streaming` while the provider finishes; or `released` when the settler found the hold already expired ([metering.md](./metering.md) §5.6) — `charged_2z` is `0` and no `receipt_id` exists. In the crate `charged_2z` and `receipt_id` are optional, and `Done::check()` enforces which state requires which |
| `hold_2z`, `released_2z` | The **final** reservation (it can exceed `meta.hold_2z` after an extension) and what was given back. `charged + released = hold` except in the write-off case |
| `collected_milli_2z`, `shortfall_milli_2z` | What was actually taken, and what could not be ([metering.md](./metering.md) §5.5). `collected = charged × 1000 − shortfall`; a receipt shows `collected` when `shortfall` is non-zero |
| `cap_remaining_milli_2z` | Remaining spend under the grant's cap, in milli-2Z. A fresh settlement result reports the ledger's current period at settlement time ([metering.md](./metering.md) §4), which can differ from the hold period across rollover. If recovery sees an idempotent settle replay, whose raw cap is `NULL` even for capped grants, the gateway uses a read-only `gateway_context` snapshot at recovery time; a later rollover can change the reported period again. `null` means confirmed uncapped; absent means the gateway could not determine the value |
| `usage_source` | The `source` of the `usage` event, repeated here (one value set — `provider` / `estimated` — two field names: `source` inside the `usage` event, `usage_source` beside a `usage` object everywhere else, as the crate spells them) |

All are the crate's `Done` (`Settlement` for `settlement`;
`cap_remaining_milli_2z` keeps absent and `null` apart).

### 3.7 `error`

The terminal event of a failed call. An error before the HTTP response
began (§2.2 steps 1–6) is an HTTP error response; from the moment the
headers are sent, every failure is this event.

```
event: error
id: 4
data: {"code":"provider_error","message":"The provider closed the stream before completion.","settlement":"settled","charged_2z":1,"receipt_id":"rcpt_019a2f1d-2b0e-7c4a-9f11-6d0e2a8b3c44","collected_milli_2z":1000,"shortfall_milli_2z":0,"partial":true}
```

| Field | Meaning |
|---|---|
| `code` | From [errors.md](./errors.md). After `meta`: `provider_error`, `provider_timeout`, `internal`, or `delivery_aborted` (the per-stream buffer filled — the call goes on upstream and settles; `settlement` is `pending` and the record has the outcome; not retryable, since retrying would be a second call). Before `meta`: any pre-stream code (§3.1). Whether a retry can succeed is a property of the code, not a field |
| `message` | For a log, not for the user; SDKs map `code` to user-facing copy. Never contains prompt or completion text |
| `settlement` | As in `done`, and **`settlement` means final**: `settled` (default) or `released` is the ledger's last word on this call, and only `pending` leaves anything to read from the record. `settled` with `charged_2z: 0` and no `receipt_id` is an **uncharged** call — the provider failed before producing anything ([metering.md](./metering.md) §5.2) — not a pending one. `released` is the settler finding the hold expired ([metering.md](./metering.md) §5.6): `charged_2z: 0`, a platform write-off. An error after output is settled for what was produced, and the ledger can be unreachable or the hold expired then too |
| `charged_2z`, `receipt_id`, `collected_milli_2z`, `shortfall_milli_2z` | What this failed call still cost, as in `done`. `charged_2z: 0` and no `receipt_id` when the provider failed before producing anything ([metering.md](./metering.md) §5.2); absent when `settlement` is `pending` |
| `partial` | `true` when the client received at least one `delta`, `tool_call_delta` or `tool_call` before the error |

The payload is the crate's `ErrorEvent`; `ErrorEvent::check()` also
enforces that `delivery_aborted` is `pending` and that a `partial` settled
failure charged at least 1 2Z. The HTTP envelope's
`{code, message, details}` is `ApiError`; the §4 `502`'s settlement
`details` decode as `ApiError::failed_call()`. A consumer reads each
payload's `outcome()` rather than `charged_2z`, and an SDK decides a retry
with `ErrorEvent::retryable()` / `ApiError::retryable()`, which refuse to
retry a charged, partial or not-yet-final failure.

### 3.8 A complete stream

The example the rest of this document set refers to: 1,187 input tokens,
342 output tokens, on a model priced (after the 20 % margin, no markup) at
300,000 m2Z per million input tokens and 1,200,000 m2Z per million output
tokens. The hold was computed for 800 output tokens; the settled charge is
1 2Z.

```
event: meta
id: 1
data: {"call_id":"019a2f1c-9c7b-7e21-8a3d-4b5e6f7a8b9c","model":"example-model-small","requested_model":"example-model-small","provider":"example-provider","hold_2z":2,"max_output_tokens":800,"input_tokens_estimate":1200,"created_at":"2026-09-26T21:04:11Z"}

event: delta
id: 2
data: {"text":"Line 3 divides both sides by "}

: ping

event: delta
id: 3
data: {"text":"x, which is zero when x = 0."}

event: usage
id: 4
data: {"usage":{"input_tokens":1187,"cached_input_tokens":0,"cache_write_tokens":0,"output_tokens":342,"reasoning_tokens":0,"images":0,"tool_calls":0},"source":"provider"}

event: done
id: 5
data: {"charged_2z":1,"receipt_id":"rcpt_019a2f1d-2b0e-7c4a-9f11-6d0e2a8b3c44","finish_reason":"stop","balance_hint_milli_2z":41500,"settlement":"settled","hold_2z":2,"released_2z":1,"collected_milli_2z":1000,"shortfall_milli_2z":0,"cap_remaining_milli_2z":199000,"usage_source":"provider"}

```

Over an IPC channel (the Tauri plugin), the same events travel as tagged
JSON objects — `{"type":"delta","text":"…"}` — with identical payloads;
the `type` is the SSE event name.

## 4. Non-streamed response

With `"stream": false` the same call returns one document after completion.
Its fields are the union of the events, so a client that handles both modes
maps them to one type:

```json
{
  "call_id": "019a2f1c-9c7b-7e21-8a3d-4b5e6f7a8b9c",
  "model": "example-model-small",
  "message": {
    "content": [ { "type": "text", "text": "Line 3 divides both sides by x, which is zero when x = 0." } ],
    "tool_calls": []
  },
  "finish_reason": "stop",
  "usage": { "input_tokens": 1187, "cached_input_tokens": 0, "cache_write_tokens": 0,
             "output_tokens": 342, "reasoning_tokens": 0, "images": 0, "tool_calls": 0 },
  "usage_source": "provider",
  "charged_2z": 1,
  "receipt_id": "rcpt_019a2f1d-2b0e-7c4a-9f11-6d0e2a8b3c44",
  "balance_hint_milli_2z": 41500,
  "requested_model": "example-model-small",
  "provider": "example-provider",
  "settlement": "settled",
  "hold_2z": 2,
  "released_2z": 1,
  "collected_milli_2z": 1000,
  "shortfall_milli_2z": 0,
  "cap_remaining_milli_2z": 199000,
  "created_at": "2026-09-26T21:04:11Z",
  "settled_at": "2026-09-26T21:04:14Z"
}
```

`message.content` is an array of output parts (text in v1; a part type a
client does not know is skipped, and dropped when the reply is sent back
as history). All are the crate's `ChatResponse`, with the same
per-`settlement` rules as `done`.

A failure **after output began** in non-streamed mode is an HTTP **`502`**
whatever the stream-level code would have been — `provider_error`,
`provider_timeout`, `internal` — with that code preserved in the
envelope's `code`, and `details` carrying exactly the `error` event's
fields (§3.7): `call_id`, `settlement`, `charged_2z`, `receipt_id`,
`collected_milli_2z`, `shortfall_milli_2z`, `partial: true`, plus the
partial `message`. The client is charged for what was produced exactly as
in a stream, and this is why streaming is the default. A content-filter
stop is never a failure in this mode: it is `200` with
`finish_reason: "content_filter"`. On a **successful** completion,
`settlement: "pending"` or `"released"` is `200` with the 2Z fields
absent or zero, as in `done`; on a failure it stays inside the `502`'s
`details`.

The gateway bounds nonstreaming aggregation to the smaller of its configured
per-call delivery buffer and 1 MiB of cumulative event bytes (256 KiB by
default). It reserves aggregation and serialization memory before starting the
provider. If shared memory is unavailable, it refuses with `503 unavailable`
and `details.reason: "response_budget"` before creating a billable call. If
output exceeds the bound or delivery is interrupted, it returns `502` with
`internal`, `details.reason: "response_limit"` or `"delivery_interrupted"`,
any retained partial message, and `settlement: "pending"`;
it continues reading and settling the provider independently. A nonstreamed
response deadline also uses `delivery_interrupted`, before the outer HTTP
timeout can discard the call ID. The stream-only `delivery_aborted` event is
translated to this nonstreaming error. Reconcile using
the call ID or the original idempotency key. A completed identical-key replay
is always the JSON call receipt with `X-F2Z-Replayed: true`, including when the
original request selected nonstreaming.

## 5. `GET /v1/models`

The catalogue as the calling app's users will pay for it. Prices **include**
the platform margin and the calling app's markup; a client shows them
without arithmetic. Requires `ai:invoke`.

```json
{
  "catalog_version": 7,
  "includes_markup_bps": 0,
  "models": [
    {
      "id": "example-model-small",
      "provider": "example-provider",
      "display_name": "Example model (small)",
      "context_window": 400000,
      "max_output_tokens": 128000,
      "capabilities": { "vision": true, "tools": true, "reasoning": true, "structured_output": true, "strict_tools": true, "forced_tool_choice": true, "reasoning_effort": true },
      "controls": { "effort_levels": ["low", "medium", "high"] },
      "prices": {
        "input_milli_2z_per_mtok": 300000,
        "cached_input_milli_2z_per_mtok": 30000,
        "cache_write_milli_2z_per_mtok": 0,
        "output_milli_2z_per_mtok": 1200000,
        "image_milli_2z": 0,
        "tool_call_milli_2z": 0
      },
      "min_charge_2z": 1,
      "ttfb_timeout_ms": 30000
    }
  ]
}
```

This is the **public projection** of the signed catalogue the gateway
runs on ([`docs/free2z/ai-gateway`](../../ai-gateway/README.md#the-catalogue-contract)):
the same models, with provider prices replaced by marked-up 2Z rates, and
only callable models listed. The catalogue's internal fields (provider
model ids, API styles, safety factors) are not projected.

For a **child-directed** app (access-token claim `child_directed`,
[CHILD-DIRECTED.md](../CHILD-DIRECTED.md)) the list holds only the models
that token may call: those whose `provider` is sent `store: false` — OpenAI
today. Every other model is absent rather than listed and then refused, so
the list is exactly what `/v1/chat` and `/v1/chat/estimate` will accept from
it (anything else answers `403 model_disabled`, `reason: "child_directed"`).
`catalog_version` is the same for both audiences; the list is not.

| Field | Meaning |
|---|---|
| `catalog_version` | The signed catalogue's `version`: an integer that only increases. A `meta` event does not carry it; `GET /v1/calls/{id}` does |
| `includes_markup_bps` | The markup a hold would apply right now for the calling grant — `min(consented, the app's effective markup)` ([metering.md](./metering.md) §2.2) — already inside every price below. `0` for an app without an approved markup |
| `prices.*_milli_2z_per_mtok` | Milli-2Z per **million** tokens (`mtok`), rounded **up** to an integer from the exact rate ([metering.md](./metering.md) §2.4) — a client's own estimate from these is within one 2Z of the ledger's charge, not a bound. `0` means the model has no such price (no cache pricing; no per-image price, so images are billed as tokens) |
| `image_milli_2z`, `tool_call_milli_2z` | Per-unit prices where the provider bills per unit; `0` otherwise |
| `min_charge_2z` | The floor for a call on this model, in whole 2Z. Never below `1`: the catalogue refuses a model priced at zero minimum |
| `ttfb_timeout_ms` | How long the gateway waits for the provider's first byte before `504 provider_timeout` |
| `capabilities` | What the gateway will accept for this model. `tools` and `reasoning` come from the signed catalogue's `capabilities`. `structured_output` (`response_format`) requires an adapter that can express it (Chat Completions and Anthropic Messages today) and the catalogue's `capabilities.structured_output`; while the catalogue does not carry that member, the gateway treats an OpenAI Chat Completions model as supporting it and every other model as not. Absent in an older gateway's answer: read as `false`. `strict_tools` (`tools[].strict: true`) likewise requires the Chat Completions adapter and the catalogue's `capabilities.strict_tools`, with the same interim rule (OpenAI: yes; xAI and every other provider: no — docs.x.ai documents no `strict` on a function), and is `false` whenever `tools` is. `tool_choice` and `parallel_tool_calls` require `tools` on a Chat Completions or Anthropic Messages model. Required/named function choice additionally requires effective `forced_tool_choice` support. The signed tri-state member `capabilities.forced_tool_choice` overrides legacy admission: explicit `false` refuses forcing, `true` permits it only on those adapters with tools enabled, and absence preserves the existing tools/adapter policy. This legacy exception does not grant tools or adapter support. `auto`, `none` and parallel controls are unaffected. `/v1/models` publishes the effective boolean; clients reading an older listing should treat absence as unsupported. `reasoning_effort` (`ChatRequest.reasoning_effort`) is the catalogue's `capabilities.reasoning_effort` on an adapter that translates it (Chat Completions, Responses); it is not implied by `reasoning`, which says only that the model reasons; on Anthropic Messages it is `true` only where `controls.effort_budgets` maps levels to budgets. `reasoning_budget` (`reasoning.budget_tokens`) is the catalogue's `capabilities.reasoning_budget` on Anthropic Messages; `reasoning_summary` (`reasoning.summary`) is the catalogue's `capabilities.reasoning_summary` on Responses or Anthropic Messages (zuu#1151). Each member is a JSON boolean (the SDKs refuse another type as an invalid response); a member a client does not know is ignored, never an error |
| `controls` | Signed narrowing of what a capability admits; always an object, `{}` when nothing is narrowed (absent in an older gateway's answer: read as `{}`). `system_role: "developer"` says the model's system/developer instructions are sent with the `developer` role; absent or any other value uses `system`. `effort_levels`: the `reasoning_effort` levels the model takes, as strings, present only where `capabilities.reasoning_effort` is `true` and the catalogue lists them; absent means any level is forwarded and one the provider rejects fails before any output, uncharged. A level string a client does not know is ignored. `tools_require_effort_none: true`: tools require non-reasoning effort; an explicit non-none effort with non-empty `tools` is refused before reservation (`reasoning_effort_unsupported`, `conflict: "tools"`). Absent/false adds no restriction; omitted effort keeps the provider default. This control grants neither tools nor reasoning effort. `effort_budgets` (Anthropic, zuu#1151): the signed thinking budget, in tokens, each effort level sends, e.g. `{"low":1024,"high":8192}`; the levels the model takes are its keys |

Responses carry `ETag`; `If-None-Match` → `304`. Clients SHOULD cache for
the `Cache-Control: max-age` given (60 s). The `ETag` is a hash of the body
served to that caller, so it revalidates only an identical list: an `ETag`
read by a child-directed app never earns a `304` for a list that differs
from the one it was read from, nor the reverse. The
response is `Cache-Control: private` with `Vary: Authorization`: a cache
keys it by the token, never by `catalog_version` alone.

Signed forced-choice rollout (schema 1): the signature covers the raw JSON tree;
older readers ignore unknown capability members and cannot enforce this denial.
Deploy enforcing gateways before publishing explicit false for tool-enabled models
that reject forcing. The signer migration leaves existing rows NULL (member
omitted), preserving signed bodies, versions and ETags. New rows default false;
reviewed operator saves publish true/false and advance `updated_at`/catalogue
revision. NULL remains the explicit legacy compatibility state. No model name
implies support. Existing signed fixtures remain unchanged. These request gates
do not change request encoding or idempotency fingerprints. `structured_output`
remains independently gated; do not enable its forced-tool translation on a model
that cannot execute it.

## 6. `POST /v1/chat/estimate`

The same request body as `/v1/chat` (`stream` ignored). Runs steps 1–5 of
§2.2 and stops: **no hold, no charge, no provider call.** Requires
`ai:invoke`.

```json
{
  "model": "example-model-small",
  "input_tokens": 1200,
  "max_output_tokens": 800,
  "hold_2z": 2,
  "min_charge_2z": 1,
  "available_milli_2z": 42500,
  "cap_remaining_milli_2z": 200000,
  "catalog_version": 7
}
```

`model`, `input_tokens` (safety factor applied), `max_output_tokens` (the
cap the call would run with, after clamping) and `hold_2z` (what
`/v1/chat` would reserve *now*) are required in the crate's
`EstimateResponse`; the rest are optional on decode. Every step fails **exactly as `/v1/chat`
would** — `401`, `403 insufficient_scope`, `429`, `404`,
`400 context_length_exceeded`, and for an unaffordable request
`402 insufficient_balance` or `403 cap_exceeded`. A **non-strict
minimum-affordability refusal** includes `input_tokens_estimate`,
`required_2z`, `available_milli_2z`, `min_charge_2z`, and
`cap_remaining_milli_2z` (explicitly `null` when uncapped), so an app can
show "you need N more 2Z" from `details`. With
`max_output_tokens_strict`, the estimate answers exactly as the strict call
would; its existing details omit `input_tokens_estimate` and include
`cap_remaining_milli_2z` only when capped (see [errors.md](./errors.md)).
Strict affordability is judged at the consented markup; a non-strict estimate
uses the current applied markup and can disagree. It sends the call itself with the
flag too, so that a balance change between the two cannot shorten it either. An estimate is not
a quotation: the price is the catalogue's at call time.

## 7. `GET /v1/calls/{id}`

The record of one call, for receipts and for recovering from a lost
connection. Only the user who made the call, through the app that made it,
can read it. Requires `ai:invoke`.

```json
{
  "call_id": "019a2f1c-9c7b-7e21-8a3d-4b5e6f7a8b9c",
  "status": "settled",
  "model": "example-model-small",
  "requested_model": "example-model-small",
  "provider": "example-provider",
  "finish_reason": "stop",
  "usage": { "input_tokens": 1187, "cached_input_tokens": 0, "cache_write_tokens": 0,
             "output_tokens": 342, "reasoning_tokens": 0, "images": 0, "tool_calls": 0 },
  "usage_source": "provider",
  "hold_2z": 2,
  "charged_2z": 1,
  "receipt_id": "rcpt_019a2f1d-2b0e-7c4a-9f11-6d0e2a8b3c44",
  "collected_milli_2z": 1000,
  "released_2z": 1,
  "shortfall_milli_2z": 0,
  "catalog_version": 7,
  "markup_bps": 0,
  "metadata": {},
  "error": null,
  "replayed": false,
  "created_at": "2026-09-26T21:04:11Z",
  "settled_at": "2026-09-26T21:04:14Z"
}
```

`status` ∈ `streaming` (hold exists, call in progress), `settling`
(provider finished, ledger not yet confirmed — [metering.md](./metering.md)
§5.11), `settled` (charged; `charged_2z` ≥ `min_charge_2z`), `released`
(nothing charged — the provider refused the request, or the hold expired
unsettled; an accepted request that went silent before output is
`settled` on the estimate, [metering.md](./metering.md) §5.2),
`settled_partial` (an error after output; charged for what
was produced — a client disconnect is **not** this: the upstream is read
to completion and the call is `settled` with `finish_reason: cancelled`,
unless the provider then fails, which is `settled_partial` like any
error after output). `error` is `null`, or `{code, message}`
for a call that ended in an `error` event or whose hold expired unsettled
(then `unavailable`, written by the sweeper — [metering.md](./metering.md)
§5.6). `collected_milli_2z` is what was
actually taken (`charged_2z × 1000 − shortfall_milli_2z`). `replayed` is
`true` when the record was returned by an idempotent replay (§2.5).
Records are readable for 90 days. Prompts and completions are **not** in
the record. The gateway keeps no copy of either except under a grant whose
user consented to debug capture ([oidc.md](./oidc.md) §5), and that copy
is never served by this endpoint. Debug capture is never available to a child-directed
app ([CHILD-DIRECTED.md](../CHILD-DIRECTED.md)). `metadata` is `{}` on every
call made since zuu#1225 (§2.1); older records may carry what was sent then.

**`features`** (optional, additive). A record may carry a content-free
description of which request features the call asked for — never what they
contained, not even the schema name (`null` on every call since zuu#1225):

```json
"features": {
  "response_format": "json_schema",
  "response_format_strict": true,
  "response_format_schema_name": null,
  "response_format_schema_bytes": 1834,
  "tools": 0,
  "max_output_tokens_strict": true,
  "stream": false,
  "fallback": 0
}
```

| Field | Meaning |
|---|---|
| `sampling` | Optional array of sampling field names explicitly set (including `n`); never values, stop strings, seeds or prompt content. Absent when none were set |
| `response_format` | `"json_schema"`, `"json_object"`, or `null` when the request sent none |
| `response_format_strict` | `json_schema.strict` as sent; `null` when absent |
| `response_format_schema_name` | Always `null` since zuu#1225 (the name is caller-chosen text). Records of earlier calls may carry `json_schema.name` (`[A-Za-z0-9_-]{1,64}`) |
| `response_format_schema_bytes` | compact serialized size of `json_schema.schema`; `0` when absent |
| `tools`, `fallback` | how many tool definitions and fallback models the request named |
| `max_output_tokens_strict`, `stream` | as sent |

It exists so that "did my request ask for structured output?" has an answer
after the fact. It holds no schema body, prompt or tool definition. It is
**absent** on records of calls made before a gateway recorded it, or while a
deployment has it switched off — a client must treat absence as "not
recorded", never as "not requested", and must ignore members it does not
know.

Deployment order: `ledger.0007_sampling_features` MUST be live before updated
gateways send `features.sampling` with `ledger_features_meta = true`.
`ledger.0006_call_features` alone is insufficient, including when the flag was
already enabled for an older gateway. Until 0007 is deployed, operators MUST
hold sampling traffic or disable that flag on updated gateways; disabling it
omits claim features without changing sampling validation or billing. Before
reversing 0007, apply the same restriction. Its reverse rejects sampling metadata
but continues accepting the original feature shape and omitted features. Existing
call records are not rewritten in either direction; older clients remain valid.

`404 call_not_found` for an id that does not exist or belongs to another
(user, app).

### 7.1 Reporting a call's output — `POST free2z.cash/api/sdk/v1/calls/{id}/report`

The user flags what one call produced as wrong or harmful, **from inside the
app**. Google Play's AI-Generated Content policy requires in-app reporting or
flagging of AI output that does not make the user leave the app, and App Store
Review Guideline 4.7 expects the same. SDK apps run no backend, so the report
goes to Free2Z: the app's developer sees it, Free2Z moderation sees it, and an
`unsafe` report alerts Free2Z staff.

Served by the **account API** (`https://free2z.cash/api/sdk/v1`), not the
gateway. Accepts an OAuth access token with audience `f2z-api` and scope
`ai:invoke`, the session the call was made with; the standard error envelope;
`Cache-Control: no-store`. `{id}` is the gateway's `call_id` (§3.2, the
`X-F2Z-Call-Id` header, or §7's record) in its lowercase hyphenated UUID form;
the SDKs lowercase it. Nothing else about the call is sent —
never the prompt or the output.

```json
{ "reason": "incorrect", "detail": "wrong_grade" }
```

| Field | Rule |
|---|---|
| `reason` | Required. `incorrect` (a wrong answer or grade, nonsense), `inappropriate` (not suitable for the audience), `unsafe` (harmful or dangerous; alerts Free2Z staff), or `other` |
| `detail` | Optional. 1–200 Unicode characters on one line: no C0 or C1 control characters (so no newline or tab), no U+2028/U+2029 separators, no bidi controls (U+202A–U+202E, U+2066–U+2069); ZWJ/ZWNJ are fine. Omit it rather than send `""`. A child-directed app should always omit it |

**Prefer presets to free text.** Show the report as one tap on the output with
the four reasons as choices. For more precision pass an app-defined code in
`detail` (`wrong_grade`, `off_topic`), not text the user types. Apps that
children may use should not offer a free-text box at all: Free2Z stores
`detail` as sent. A child-directed app must omit `detail`: the server refuses
it there with `400 invalid_request` (`details.field: "detail"`). Declare the
app child-directed to the SDK — Rust `Config::with_child_directed(true)` (which
the Tauri plugin inherits), web `FetchConfig.childDirected: true`, matching the
app's Free2Z registration — and the SDK refuses a `detail` locally, before any
network call (`invalid_request` with `details.field: "detail"`; Rust
`Error::Config`).

`201 Created` for a new report; `200 OK` when this user already reported this
call. There is **one report per call and user**: a repeat replaces `reason` and
`detail` with the latest and returns the same `report_id`, so a retry after a
lost response is safe. Both carry the receipt; ignore members you do not know:

```json
{
  "report_id": "0199c0de-4b1f-7e21-8a3d-4b5e6f7a8b9c",
  "call_id": "019a2f1c-9c7b-7e21-8a3d-4b5e6f7a8b9c",
  "reason": "incorrect",
  "created_at": "2026-10-14T12:00:00Z"
}
```

| Status | `code` | When |
|---|---|---|
| 400 | `invalid_request` | An unknown `reason`, or `detail` outside the rule above; also any non-empty `detail` sent by a child-directed app (`details.field: "detail"`) |
| 401 | `invalid_token`, `token_revoked` | As in [errors.md](./errors.md) §2 |
| 403 | `insufficient_scope` | The token lacks `ai:invoke` |
| 404 | `not_found` | No such call for this user and app: unknown, another user's or app's, or past the call record's 90-day retention. This endpoint answers the account API's generic `not_found`, not §7's `call_not_found`; treat the two alike |
| 429 | `rate_limited` | Too many reports; honour `Retry-After`. Two rolling-hour caps per account: 30 reports (new reports plus the first escalation of an existing report to `unsafe`) and, separately, 5 `unsafe` reports (new `unsafe` reports plus first escalations to `unsafe`). Any other repeat is never capped |

The SDKs check `reason` and `detail` before sending, so a value the server would
refuse never leaves the device: Rust `Error::Config`; TypeScript and the Tauri
plugin `invalid_request` with `details.field`.

**What Free2Z keeps, and who sees it.** The reference — call id, app, user —
plus `reason`, `detail` and the time; never the AI content. The app's developer
reads their app's reports via
`GET https://free2z.cash/api/oauth/apps/{app_id}/reports/` — the call, reason,
`detail` and time, never who reported it. Free2Z moderation sees every report in
its review queue, and `unsafe` alerts Free2Z staff.

| SDK | Call |
|---|---|
| Rust `f2z-sdk` | `client.ai().report_call(call_id, ReportReason::Incorrect, Some("wrong_grade")).await?` → `CallReport` (wire types: `f2z_ai_proto::report`) |
| Tauri plugin guest-js | `nativeBridge.reportCall(callId, 'incorrect', 'wrong_grade')` → `CallReport`; the window needs `f2z:allow-report-call` |
| TypeScript `@free2z/sdk` | `client.reportCall(callId, "incorrect", "wrong_grade")` → `CallReport` |

## 8. Rate-limit and concurrency responses

```http
HTTP/1.1 429 Too Many Requests
Retry-After: 2
X-F2Z-RateLimit-Limit: 60
X-F2Z-RateLimit-Remaining: 0
X-F2Z-RateLimit-Reset: 1790000302
```

`code` is `rate_limited` (requests per minute) or `concurrency_limit`
(a fifth simultaneous stream). Both are retryable after `Retry-After`. A
request refused here created no call and no hold.

## 9. Compatibility encodings

The OpenAI Chat Completions encoding uses this same admission, hold, provider,
and settlement path. Its field matrix and response grammar are specified in
[the AI API design](../ai-api-design.md#31-layer-a--drop-in-compatibility-encodings).

**Reasoning on Chat Completions (zuu#1151, zuu#1792).** The `reasoning` object
(§2.1) is sent as `f2z.reasoning`. Reasoning text streams as
`choices[0].delta.reasoning_content`, the member xAI uses; OpenAI clients
ignore it. The `provider_state` that closes a reasoning part (§3.3.1) streams
in its own chunk as `choices[0].delta.f2z.provider_state`:

```
data: {"id":"…","object":"chat.completion.chunk",…,"choices":[{"index":0,"delta":{"reasoning_content":"Halving means "},"finish_reason":null}]}
data: {"id":"…","object":"chat.completion.chunk",…,"choices":[{"index":0,"delta":{"f2z":{"provider_state":{"provider":"anthropic","signature":"EqQB…"}}},"finish_reason":null}]}
```

The non-streamed response has the joined text as `message.reasoning_content`.
It has each part, with its state, in `f2z.message.content` as
`{"type":"reasoning","text":…,"provider_state":…}`.

A request sends a part back in that same shape, as an element of an
`assistant` message's `content` array, beside that message's `tool_calls`.
A streamed client builds each part from the `reasoning_content` text since the
last state, closed by `delta.f2z.provider_state`. A redacted block has state
and no text. The part takes only `type`, `text` (a string) and
`provider_state`. `provider_state` takes `provider` (required), `signature`
and `redacted_data`, all strings. Any other member is refused with
`400 invalid_request`, and `param` is the member's JSON pointer
(`reason: "unknown"`, `"required"` or `"invalid_field"`). The rules of §2.1
then apply as on `/v1/chat`:

- reasoning is valid on `assistant` only;
- the state goes only to the provider that produced it, as Anthropic's
  `thinking` or `redacted_thinking` block, first in the turn;
- state from another provider, and a part without state, are dropped and
  never sent;
- the part counts toward the input reservation.

This is how an Anthropic tool loop with `f2z.reasoning.budget_tokens`
continues on this endpoint: Anthropic refuses a tool result whose assistant
turn lost its thinking block. A `reasoning_content` member on a request
message is still refused (`param: "/messages/<i>/reasoning_content"`,
`reason: "unsupported"`), because text without state cannot continue
thinking. Billing does not change: reasoning is output when produced, and
input when sent back.

## 10. What is deliberately not here

- **Provider passthrough** (`/v1/native/…`): later, allowlisted, and priced
  only for what the catalogue prices ([ADR 0003](../../ai-gateway/adr/0003-unified-api-before-passthrough.md)).
- **Server-side tools**, **file uploads**, **embeddings**, **audio**,
  **image generation**: not in v1. Each arrives as a new endpoint with its
  own price fields, not as a mode of `/v1/chat`.
- **Streaming resumption** (`Last-Event-ID`): not in v1.
- **Batch or async calls**: not in v1.
