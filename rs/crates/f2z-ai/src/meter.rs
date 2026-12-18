//! Durable per-attempt admission, settlement, and public receipt projection.
//! Provider work is authorized only by a new durable claim and a confirmed hold.

use crate::{
    admission::CallHandle,
    auth::Principal,
    call::Upstream,
    catalog::VerifiedCatalog,
    chat::ChatBackend,
    error::ApiFailure,
    idempotency::{self, Form, FormStore, Outcome},
    ledger::{self, Identity, Ledger, Operation},
    provider::{Phase, ProviderBackend, ProviderOutcome, UsageReport},
    settle::{CallRecord, Settler},
};
use async_trait::async_trait;
use f2z_ai_proto::{ErrorCode, Event, Milli2z, Whole2z};
use f2z_ai_proto::{
    catalog::CatalogModel,
    chat::{
        ChatRequest, ContentPart, EstimateResponse, FinishReason, ToolCall, Usage, UsageSource,
    },
    event::{Done, ErrorEvent, Meta, UsageEvent},
    pricing::{Bps, apply_safety_factor, metered_cost_nusd, price_nusd},
};
use serde::Deserialize;
use serde_json::{Value, json};
use std::{
    collections::{BTreeMap, VecDeque},
    future::Future,
    pin::Pin,
    sync::{Arc, Mutex},
    time::Duration,
};
use uuid::Uuid;

const SAFE_INTEGER: u64 = 9_007_199_254_740_991;
fn unavailable() -> ApiFailure {
    ApiFailure::new(
        ErrorCode::Unavailable,
        "ledger operation remains unconfirmed",
    )
    .retry_after(1)
}
/// The **plain-form** idempotency fingerprint: SHA-256, lowercase hex, of the
/// request serialized with every caller-supplied JSON object's members
/// **sorted by name** ([`canonical_request`]). Since zuu#1225 no claim is
/// made in this form — every claim carries [`ClaimKey::fingerprint`], an
/// HMAC of the same bytes — but a retry of a call the previous image claimed
/// in it must present it again, so the ledger's comparison matches
/// ([`crate::idempotency`]). It goes with the plain-form record path in the
/// release after the transition window (zuu#1225 step 3).
///
/// Sorted, not as sent, on purpose (zuu#1132). Before #1132 tool `parameters`
/// and the `response_format` schema were `serde_json::Value`s, which sort
/// their members, so these were the bytes hashed; hashing the caller's order
/// instead would change the fingerprint of every request whose schema was not
/// already sorted, and a same-key retry that spanned the deploy would then be
/// refused as `idempotency_conflict`. Sorting keeps every fingerprint
/// byte-identical to the previous gateway's (pinned in this module's tests),
/// so nothing needs versioning. The cost: two requests that differ ONLY in a
/// schema's member order share a fingerprint, so a retry that reordered its
/// schema replays the first call rather than conflicting. JSON object member
/// order is not data (RFC 8259 §4); the replay is the call the key named.
fn request_fingerprint(request: &ChatRequest) -> Result<String, ApiFailure> {
    Ok(hex(ring::digest::digest(
        &ring::digest::SHA256,
        &canonical_request(request)?,
    )
    .as_ref()))
}

fn hex(bytes: &[u8]) -> String {
    bytes.iter().map(|b| format!("{b:02x}")).collect()
}

/// The smallest claim key accepted: the HMAC-SHA256 output size.
pub const MIN_CLAIM_KEY_BYTES: usize = 32;

/// What every call's ledger claim carries instead of the caller's text
/// (zuu#1225; first for child-directed apps only, CHILD-DIRECTED.md): an
/// HMAC-SHA256 under a server secret of the canonical request — so a short,
/// guessable prompt cannot be confirmed against the stored fingerprint
/// without the key — and of the `Idempotency-Key`, so the caller's key text
/// is not stored either. Both are 64 lowercase hex characters, the shapes
/// `ledger.call_claim` checks. Configured as `child_directed_key_file` /
/// `F2Z_AI_CHILD_DIRECTED_KEY`, a name kept from when only child-directed
/// apps used it (renaming an `F2Z_AI_*` variable is its own two-release
/// change); a metered gateway does not start without it
/// ([`crate::config::Config::metered`]).
///
/// Rotating the key changes both values, and the ledger column has no room
/// for a key id, so which key (if any) a call was claimed under is kept in
/// the form record instead ([`crate::idempotency`]): a keyed retry that
/// spans a rotation, or a call the previous image claimed in the plain form,
/// replays the call it names.
///
/// The current key also derives every form record's Redis key, so the
/// `Idempotency-Key` text never reaches Redis either.
pub struct ClaimKey {
    key: ring::hmac::Key,
    id: String,
}

impl ClaimKey {
    /// # Errors
    ///
    /// A key shorter than [`MIN_CLAIM_KEY_BYTES`].
    pub fn new(secret: &[u8]) -> Result<Self, String> {
        if secret.len() < MIN_CLAIM_KEY_BYTES {
            return Err(format!(
                "the claim HMAC key must be at least {MIN_CLAIM_KEY_BYTES} bytes"
            ));
        }
        let key = ring::hmac::Key::new(ring::hmac::HMAC_SHA256, secret);
        let mut ctx = ring::hmac::Context::with_key(&key);
        ctx.update(b"f2z-ai key id v1\0");
        let id = hex(ctx.sign().as_ref()).chars().take(16).collect();
        Ok(Self { key, id })
    }
    /// A public, stable id for this key: 16 hex characters of an HMAC of a
    /// fixed label under it. It names the key in a form record without
    /// revealing it.
    #[must_use]
    pub fn id(&self) -> &str {
        &self.id
    }
    fn mac(&self, domain: &[u8], data: &[u8]) -> String {
        let mut ctx = ring::hmac::Context::with_key(&self.key);
        ctx.update(domain);
        ctx.update(data);
        hex(ctx.sign().as_ref())
    }
    /// The HMAC of an `Idempotency-Key` that names its form record in Redis.
    /// A different domain from [`Self::idempotency_key`], so the Redis key
    /// never equals a value stored in the ledger.
    fn form_record(&self, key: &str) -> String {
        self.mac(b"f2z-ai idempotency-form v1\0", key.as_bytes())
    }
    fn fingerprint(&self, request: &ChatRequest) -> Result<String, ApiFailure> {
        Ok(self.mac(b"f2z-ai fingerprint v1\0", &canonical_request(request)?))
    }
    fn compat_fingerprint(
        &self,
        request: &ChatRequest,
        include_usage: bool,
    ) -> Result<String, ApiFailure> {
        let domain = if include_usage {
            b"f2z-ai fingerprint chat_completions usage v1\0".as_slice()
        } else {
            b"f2z-ai fingerprint chat_completions v1\0".as_slice()
        };
        Ok(self.mac(domain, &canonical_request(request)?))
    }
    fn idempotency_key(&self, key: &str) -> String {
        self.mac(b"f2z-ai idempotency-key v1\0", key.as_bytes())
    }
}

fn canonical_request(request: &ChatRequest) -> Result<Vec<u8>, ApiFailure> {
    let mut canonical = request.clone();
    for tool in &mut canonical.tools {
        tool.parameters = tool.parameters.with_sorted_keys();
    }
    if let Some(f2z_ai_proto::ResponseFormat::JsonSchema { json_schema }) =
        &mut canonical.response_format
    {
        json_schema.schema = json_schema.schema.with_sorted_keys();
    }
    serde_json::to_vec(&canonical).map_err(|_| invalid())
}

fn invalid() -> ApiFailure {
    ApiFailure::new(ErrorCode::Internal, "ledger or pricing contract refused")
}
fn lock<T>(m: &Mutex<T>) -> std::sync::MutexGuard<'_, T> {
    m.lock().unwrap_or_else(std::sync::PoisonError::into_inner)
}
fn status(v: &Value) -> Result<&str, ApiFailure> {
    v.get("status").and_then(Value::as_str).ok_or_else(invalid)
}
fn money(v: &Value, key: &str) -> Result<u64, ApiFailure> {
    v.get(key)
        .and_then(Value::as_u64)
        .filter(|n| *n <= SAFE_INTEGER)
        .ok_or_else(invalid)
}
fn whole(milli: u64) -> Result<Whole2z, ApiFailure> {
    Milli2z::new(milli).to_whole_exact().ok_or_else(invalid)
}

/// Read the post-settlement cap reported by the ledger. Keep `null` distinct
/// from an omitted field: `Some(None)` is an uncapped grant, while `None`
/// means this ledger response did not report the value.
fn cap_value(value: &Value) -> Option<Option<Milli2z>> {
    if value.is_null() {
        Some(None)
    } else {
        let milli = value.as_u64()?;
        (milli <= SAFE_INTEGER).then_some(Some(Milli2z::new(milli)))
    }
}

fn settled_cap(result: &Value) -> Option<Option<Milli2z>> {
    result.get("cap_remaining").and_then(cap_value)
}

async fn context_cap(ledger: &dyn Ledger, identity: Identity) -> Option<Option<Milli2z>> {
    let value = ledger::recover(ledger, &Operation::Context(identity))
        .await
        .ok()?;
    let context = Context::parse(value).ok()?;
    Some(context.cap_remaining_milli_2z.map(Milli2z::new))
}

fn attach_cap(record: &mut Value, cap: Option<Option<Milli2z>>) -> Result<(), ApiFailure> {
    if let Some(cap) = cap {
        record.as_object_mut().ok_or_else(invalid)?.insert(
            "cap_remaining_milli_2z".into(),
            cap.map_or(Value::Null, |milli| json!(milli)),
        );
    }
    Ok(())
}

async fn settled_cap_with_context(
    ledger: &dyn Ledger,
    identity: Identity,
    result: &Value,
) -> Option<Option<Milli2z>> {
    match settled_cap(result) {
        // A numeric raw settle result is authoritative at settlement time.
        Some(Some(milli)) => Some(Some(milli)),
        // Raw NULL is ambiguous: uncapped settlement and idempotent settle
        // replay both return it. gateway_context distinguishes them.
        Some(None) | None => context_cap(ledger, identity).await,
    }
}
fn refusal(s: &str) -> ApiFailure {
    let code = match s {
        "revoked" => ErrorCode::TokenRevoked,
        "frozen" => ErrorCode::AccountFrozen,
        "in_debt" => ErrorCode::AccountInDebt,
        "cap_exceeded" => ErrorCode::CapExceeded,
        "insufficient_balance" => ErrorCode::InsufficientBalance,
        "too_many_holds" => ErrorCode::TooManyHolds,
        "unknown_rate_card" | "markup_mismatch" => ErrorCode::CatalogUnavailable,
        _ => return invalid(),
    };
    ApiFailure::new(code, "ledger refused admission")
}

#[derive(Clone, Deserialize)]
struct Context {
    available_milli_2z: u64,
    cap_remaining_milli_2z: Option<u64>,
    debt_milli_2z: u64,
    open_holds: u32,
    frozen: bool,
    consented_markup_bps: u32,
    effective_markup_bps: u32,
}
impl Context {
    fn parse(v: Value) -> Result<Self, ApiFailure> {
        if status(&v)? != "ok" {
            return Err(refusal(status(&v)?));
        }
        if v.get("cap_remaining_milli_2z").is_none() {
            return Err(invalid());
        }
        let c: Self = serde_json::from_value(v).map_err(|_| invalid())?;
        if c.available_milli_2z > SAFE_INTEGER
            || c.cap_remaining_milli_2z.is_some_and(|n| n > SAFE_INTEGER)
            || c.debt_milli_2z > SAFE_INTEGER
            || c.consented_markup_bps > 10_000
            || c.effective_markup_bps > 10_000
            || c.open_holds > i32::MAX as u32
        {
            return Err(invalid());
        }
        Ok(c)
    }
    fn markup(&self) -> Bps {
        Bps(self.consented_markup_bps.min(self.effective_markup_bps))
    }
    fn spendable(&self) -> Result<u64, ApiFailure> {
        if self.frozen {
            return Err(refusal("frozen"));
        }
        if self.debt_milli_2z != 0 {
            return Err(refusal("in_debt"));
        }
        Ok(self
            .cap_remaining_milli_2z
            .map_or(self.available_milli_2z, |cap| {
                cap.min(self.available_milli_2z)
            }))
    }
}

#[derive(Clone)]
struct Plan {
    model: CatalogModel,
    input: u64,
    /// Whether `input` came from the model's tokeniser (`true`) or from the
    /// UTF-8 byte bound (`false`, a provider without one).
    input_exact: bool,
    output: u64,
    /// Reasoning is not visible in streamed output. If the provider loses
    /// its usage frame, its billed output can only be bounded by this
    /// provider-sent output ceiling.
    reasoning_output: bool,
    hold: Whole2z,
    markup: Bps,
    margin: Bps,
}
impl Plan {
    fn worst(&self, output: u64) -> Result<Whole2z, ApiFailure> {
        let mut prices = self.model.prices;
        prices.input_nusd_per_mtok = prices
            .input_nusd_per_mtok
            .max(prices.cached_input_nusd_per_mtok)
            .max(prices.cache_write_nusd_per_mtok)
            .max(prices.cache_write_1h_nusd_per_mtok.unwrap_or(0));
        let usage = Usage {
            input_tokens: self.input,
            output_tokens: output,
            tool_calls: if prices.tool_call_nusd > 0 { 8 } else { 0 },
            ..Usage::default()
        };
        let cost = metered_cost_nusd(&usage, &prices).map_err(|_| invalid())?;
        price_nusd(cost, self.margin, self.markup, self.model.min_charge_2z)
            .map(|c| c.total_2z())
            .map_err(|_| invalid())
    }
    fn estimate(&self, c: &Context, version: u64) -> EstimateResponse {
        EstimateResponse {
            model: self.model.id.clone(),
            input_tokens: self.input,
            max_output_tokens: self.output,
            hold_2z: self.hold,
            min_charge_2z: Some(self.model.min_charge_2z),
            available_milli_2z: Some(Milli2z::new(c.available_milli_2z)),
            cap_remaining_milli_2z: Some(c.cap_remaining_milli_2z.map(Milli2z::new)),
            catalog_version: Some(version),
        }
    }
}
/// Above this many bytes of tokenised input — message text, prior tool
/// calls, tool definitions, the response_format schema — an estimate takes
/// one of the tokeniser slots (`estimate_off_runtime`).
const LARGE_PROMPT_BYTES: usize = 64 * 1024;

/// The input estimate computed off the async runtime: the tokeniser's work
/// grows with the prompt (tens of ms per MiB), and a request body can be
/// large. Returns the request with its estimate; `None` when the model is
/// not callable, which `plan` then refuses.
async fn estimate_off_runtime(
    request: ChatRequest,
    catalog: &VerifiedCatalog,
) -> Result<(ChatRequest, Option<crate::estimate::InputEstimate>), ApiFailure> {
    let Some(model) = catalog.catalog().callable_model(&request.model).cloned() else {
        return Ok((request, None));
    };
    // Large prompts a few at a time: a 4 MiB prompt is ~1 s of tokeniser
    // CPU, and the blocking pool is shared with everything else that
    // blocks. A small prompt (the common case, milliseconds) never queues
    // behind a large one.
    static SLOTS: tokio::sync::Semaphore = tokio::sync::Semaphore::const_new(4);
    // Everything the estimate tokenises: message parts, prior tool calls,
    // tool definitions and the response_format schema.
    let text_bytes: usize = request
        .messages
        .iter()
        .flat_map(|m| {
            m.content
                .iter()
                .map(|p| match p {
                    ContentPart::Text { text } => text.len(),
                    ContentPart::Image { data, .. } => data.len(),
                    ContentPart::Reasoning { .. } => {
                        serde_json::to_vec(p).map_or(usize::MAX, |b| b.len())
                    }
                })
                .chain(
                    m.tool_calls
                        .iter()
                        .map(|c| c.arguments.len().saturating_add(c.name.len())),
                )
        })
        .chain(
            request
                .tools
                .iter()
                .map(|t| serde_json::to_vec(t).map_or(usize::MAX, |b| b.len())),
        )
        .chain(
            request
                .response_format
                .iter()
                .map(|f| serde_json::to_vec(f).map_or(usize::MAX, |b| b.len())),
        )
        .fold(0usize, usize::saturating_add);
    let slot = if text_bytes > LARGE_PROMPT_BYTES {
        Some(SLOTS.acquire().await.map_err(|_| invalid())?)
    } else {
        None
    };
    tokio::task::spawn_blocking(move || {
        // The permit lives with the work, not with the awaiting future: a
        // cancelled request (client gone) must not free a slot while its
        // tokeniser job is still running.
        let _slot = slot;
        let estimate = crate::estimate::input_tokens(&request, &model);
        (request, estimate)
    })
    .await
    .map_err(|_| invalid())
}

#[cfg(test)]
fn plan(request: &ChatRequest, catalog: &VerifiedCatalog, c: &Context) -> Result<Plan, ApiFailure> {
    plan_with(request, catalog, c, None)
}

/// `plan` with the input estimate already computed (`estimate_off_runtime`);
/// `None` computes it inline.
fn plan_with(
    request: &ChatRequest,
    catalog: &VerifiedCatalog,
    c: &Context,
    precomputed: Option<crate::estimate::InputEstimate>,
) -> Result<Plan, ApiFailure> {
    if request.messages.iter().any(|m| {
        m.content
            .iter()
            .any(|p| !matches!(p, ContentPart::Text { .. } | ContentPart::Reasoning { .. }))
    }) {
        return Err(ApiFailure::new(
            ErrorCode::InvalidRequest,
            "this gateway release supports text input",
        ));
    }
    let catalog = catalog.catalog();
    let model = catalog
        .callable_model(&request.model)
        .ok_or_else(|| ApiFailure::new(ErrorCode::ModelNotFound, "model is not callable"))?
        .clone();
    // Refused before any hold: tools on a model without the capability, a
    // strict tool it cannot enforce, a tool control its adapter cannot
    // express, or a combination it cannot (Anthropic: response_format beside
    // tools) never reach the provider without them.
    crate::provider::check_tools(request, &model)?;
    // Refused before any hold: a model or adapter that cannot honour a
    // response_format never receives the call without it.
    crate::provider::sampling::check(request, &model)?;
    crate::provider::check_response_format(request, &model)?;
    // And a reasoning control (effort, budget, summary) the model or its
    // adapter cannot honour. Effort changes no bound below: reasoning tokens
    // are output tokens, and the hold already reserves the worst case of the
    // whole output cap. A thinking budget must fit below that cap, checked
    // once the cap is clamped (`budget_fits`).
    crate::provider::check_reasoning(request, &model)?;
    let budget = crate::provider::reasoning_budget(request, &model);
    // The input estimate (crate::estimate): the provider's own tokeniser
    // over messages, tool definitions and the response_format schema with
    // the measured per-message / per-tool / per-schema framing, for a model
    // this build has a tokeniser for; the conservative UTF-8 byte bound for
    // every other provider. Final billing uses provider usage, never this
    // estimate — except metering.md §5.4, where a stream that lost its usage
    // frame settles on `input` as its input count.
    let estimate = match precomputed {
        Some(estimate) => estimate,
        None => crate::estimate::input_tokens(request, &model).ok_or_else(invalid)?,
    };
    // Input the provider adds that the tokeniser cannot see (Anthropic's
    // tool-use system prompt). Zero for every other request.
    let overhead = crate::provider::reserved_overhead_tokens(request, &model);
    let input = apply_safety_factor(
        estimate.tokens.saturating_add(overhead),
        model.safety_factor_bps,
    )
    .map_err(|_| invalid())?;
    crate::provider::strict_model_ceiling(request, &model)?;
    // `strict`: the output the caller asked for, which nothing below may
    // lower. `chat::validate` guarantees `max_output_tokens` is present.
    let strict = request
        .max_output_tokens
        .filter(|_| request.max_output_tokens_strict);
    // With `strict`, every window refusal says why and with what numbers.
    let window_refusal = |message: &'static str| {
        let failure = ApiFailure::new(ErrorCode::ContextLengthExceeded, message);
        match strict {
            Some(asked) => failure
                .detail("reason", crate::provider::STRICT_OUTPUT_REASON)
                .detail("input_tokens_estimate", input)
                .detail("context_window", model.context_window)
                .detail("max_output_tokens", asked),
            None => failure,
        }
    };
    let window = model
        .context_window
        .checked_sub(input)
        .ok_or_else(|| window_refusal("input exceeds context window"))?;
    let ceiling = window
        .min(model.max_output_tokens)
        .min(request.max_output_tokens.unwrap_or(model.max_output_tokens));
    if ceiling == 0 {
        return Err(window_refusal("no output fits context window"));
    }
    if let Some(asked) = strict
        && ceiling < asked
    {
        // The model ceiling was refused above, so only the window is left.
        return Err(window_refusal(
            "the input leaves less than max_output_tokens of the context window, and max_output_tokens_strict forbids lowering it",
        ));
    }
    let consented = Bps(c.consented_markup_bps);
    let reasoning_output = model.capabilities.reasoning
        || model.capabilities.reasoning_effort
        || model.controls.effort_levels.is_some()
        || request.reasoning_effort.is_some()
        || request.reasoning.is_some();
    // design §3.5.4: a thinking budget must be strictly below the output cap
    // after clamping, or the call is refused with the clamping bound's code
    // — never silently lowered. `output` is the cap the provider would be
    // given; `affordable` says whether affordability lowered it below the
    // `ceiling` of the window, the model and the request.
    let model_max_output = model.max_output_tokens;
    let budget_fits = |output: u64, affordable: bool| -> Result<(), ApiFailure> {
        let Some(budget) = budget.filter(|b| *b >= output) else {
            return Ok(());
        };
        let (code, message) = if affordable {
            if c.cap_remaining_milli_2z
                .is_some_and(|cap| cap < c.available_milli_2z)
            {
                (
                    ErrorCode::CapExceeded,
                    "the app's remaining budget cannot cover output above the reasoning budget",
                )
            } else {
                (
                    ErrorCode::InsufficientBalance,
                    "the balance cannot cover output above the reasoning budget",
                )
            }
        } else if output == window
            && window < model_max_output
            && request.max_output_tokens.is_none_or(|asked| window < asked)
        {
            (
                ErrorCode::ContextLengthExceeded,
                "the input leaves no more of the context window than the reasoning budget",
            )
        } else {
            (
                ErrorCode::InvalidRequest,
                "the reasoning budget must be below max_output_tokens",
            )
        };
        Err(crate::provider::reasoning_budget_refusal(
            code, message, budget, output,
        ))
    };
    let mut p = Plan {
        model,
        input,
        input_exact: estimate.exact,
        output: ceiling,
        reasoning_output,
        hold: Whole2z::ZERO,
        markup: c.markup(),
        margin: catalog.platform_margin_bps,
    };
    let available = c.spendable()? / 1000;
    let short = || {
        if c.cap_remaining_milli_2z
            .is_some_and(|cap| cap < c.available_milli_2z)
        {
            "cap_exceeded"
        } else {
            "insufficient_balance"
        }
    };
    if let Some(asked) = strict {
        // No clamp: the worst case of the full requested output must fit, or
        // the call is refused here — before the hold, so nothing is reserved,
        // charged or sent to a provider.
        //
        // Affordability is judged at the grant's **consented** markup, the
        // most the ledger can apply (`b = min(consented, effective)`,
        // metering.md §3 `hold`). Judging at the effective markup alone would
        // let an approval landing between the context read and the hold raise
        // the price after the hold exists, and the post-hold `extend` would
        // then refuse a call that had already reserved money. The hold is
        // taken at that same bound, so no extension is ever needed — not even
        // when a concurrent call drains the balance between hold and extend.
        // The excess over the applied-markup worst case is released at
        // settlement like any other unused hold.
        let mut bound = p.clone();
        bound.markup = consented;
        let required = bound.worst(asked)?;
        if required.get() > available {
            let (code, message) = if short() == "cap_exceeded" {
                (
                    ErrorCode::CapExceeded,
                    "the app's remaining budget cannot cover max_output_tokens, and max_output_tokens_strict forbids lowering it",
                )
            } else {
                (
                    ErrorCode::InsufficientBalance,
                    "the balance cannot cover max_output_tokens, and max_output_tokens_strict forbids lowering it",
                )
            };
            let mut failure = ApiFailure::new(code, message)
                .detail("reason", crate::provider::STRICT_OUTPUT_REASON)
                .detail("max_output_tokens", asked)
                .detail("required_2z", required.get())
                .detail("available_milli_2z", c.available_milli_2z)
                .detail("min_charge_2z", p.model.min_charge_2z.get());
            if let Some(cap) = c.cap_remaining_milli_2z {
                failure = failure.detail("cap_remaining_milli_2z", cap);
            }
            return Err(failure);
        }
        budget_fits(asked, false)?;
        p.output = asked;
        p.hold = required;
        return Ok(p);
    }
    let minimum_hold = p.worst(1)?;
    if minimum_hold.get() > available {
        // A non-strict request may be clamped only after its minimum
        // one-output-token call is affordable. Keep this pre-hold refusal
        // useful to clients in exactly the same units as the strict refusal:
        // the price is the real worst-case one-token price at the current
        // applied markup, not a guess based on the published rate card.
        // These are all caller-scoped values from the context read above.
        if input > SAFE_INTEGER
            || minimum_hold.get() > SAFE_INTEGER
            || p.model.min_charge_2z.get() > SAFE_INTEGER
        {
            return Err(invalid());
        }
        let failure = ApiFailure::new(
            match short() {
                "cap_exceeded" => ErrorCode::CapExceeded,
                _ => ErrorCode::InsufficientBalance,
            },
            "the available balance or app cap cannot cover the minimum charge for one output token",
        )
        .detail("input_tokens_estimate", input)
        .detail("required_2z", minimum_hold.get())
        .detail("available_milli_2z", c.available_milli_2z)
        .detail("min_charge_2z", p.model.min_charge_2z.get())
        .detail("cap_remaining_milli_2z", json!(c.cap_remaining_milli_2z));
        // Keep the context field explicitly nullable: null means this grant
        // has no app spend cap, while a number is the caller's remaining cap.
        // (The detail is always from this request's authorized context.)
        return Err(failure);
    }
    let (mut low, mut high) = (1, ceiling);
    while low < high {
        let mid = low
            .checked_add(high.saturating_sub(low).div_ceil(2))
            .ok_or_else(invalid)?;
        if p.worst(mid)?.get() <= available {
            low = mid;
        } else {
            high = mid.saturating_sub(1);
        }
    }
    budget_fits(low, low < ceiling)?;
    p.output = low;
    p.hold = p.worst(low)?;
    Ok(p)
}

struct Active {
    identity: Identity,
    id: Uuid,
    plan: Mutex<Option<Plan>>,
    request_meta: Value,
    hold: Mutex<Option<Operation>>,
    hold_id: Mutex<Option<Uuid>>,
    prior_attempts: Mutex<bool>,
    completion: Mutex<Option<Value>>,
    provider_started: Mutex<bool>,
    output_bytes: Mutex<u64>,
    /// The provider answered the request's head with a 2xx: it bills the
    /// call whatever happens next (`Upstream::accepted`). Observed on every
    /// poll so a call cut by a drain, which never yields an outcome, still
    /// knows whether the provider is owed.
    accepted: Mutex<bool>,
    /// Everything the provider produced, delivered or not, for metering.md
    /// §5.4's output estimate when its usage frame never arrives. Bounded
    /// by the output cap the hold was sized for.
    produced: Mutex<Produced>,
    final_record: Mutex<Option<Value>>,
}

/// The generated text, the complete tool calls, and each tool call's
/// relayed fragments (name, then arguments, by call index) of one call.
#[derive(Default)]
struct Produced {
    /// The generated text, counted incrementally in bounded chunks
    /// (`estimate::OutputCounter`): retention per call is a chunk, not the
    /// whole answer.
    text: crate::estimate::OutputCounter,
    tool_calls: Vec<ToolCall>,
    /// By call index: the name as last reported (a later fragment's name
    /// is the accumulated one and replaces it) and the arguments so far.
    fragments: BTreeMap<u32, (String, String)>,
    /// The upstream's own record of the fragments, read when the stream
    /// ends or is dropped: complete in every mode, including `stream:
    /// false`, where nothing is relayed.
    upstream_fragments: Vec<String>,
}

/// How a keyed request was admitted across forms ([`Metered::admit_form`]).
enum Admitted {
    /// This request reserved the form record for its canonical form and its
    /// fresh call id: it claims that id.
    Reserved,
    /// Claim in the canonical form with a fresh id: no store or no key, or
    /// a degraded lookup.
    Canonical,
    /// The record names a call in this same form: claim **that** id, in the
    /// canonical form. Never a fresh one — if the reserving request's claim
    /// never landed, or has not landed yet, this claim inserts the call
    /// under the id every key name records, so a later retry in any form
    /// finds it.
    Recorded(Uuid),
    /// The record names a call claimed in another form: claim that call id
    /// with this request's fingerprint in that form.
    Straddle(Uuid, String, Form),
}

/// Production backend and settler share a bounded map: one entry per admitted
/// call, removed only by the existing detached settlement owner.
pub struct Metered {
    ledger: Arc<dyn Ledger>,
    provider: Arc<dyn ChatBackend>,
    active: Mutex<BTreeMap<u64, Arc<Active>>>,
    configured: Option<std::collections::BTreeSet<String>>,
    allowed_models: Option<std::collections::BTreeSet<String>>,
    features_meta: bool,
    /// Keys every claim ([`ClaimKey`]). Required: there is no unkeyed
    /// claim path.
    key: Arc<ClaimKey>,
    key_previous: Option<Arc<ClaimKey>>,
    forms: Option<(Arc<dyn FormStore>, String)>,
}
impl Metered {
    /// Share this same instance between gateway backend and detached settler.
    /// Every call it claims is keyed under `key` ([`ClaimKey`]), whatever
    /// the app's audience (zuu#1225).
    pub fn new(ledger: Arc<dyn Ledger>, provider: ProviderBackend, key: ClaimKey) -> Self {
        crate::estimate::warm();
        let configured = provider.configured_providers();
        let mut backend = Self::with_provider(ledger, Arc::new(provider), key);
        backend.configured = Some(configured);
        backend
    }
    /// Injectable provider seam for bounded fault tests.
    pub fn with_provider(
        ledger: Arc<dyn Ledger>,
        provider: Arc<dyn ChatBackend>,
        key: ClaimKey,
    ) -> Self {
        Self {
            ledger,
            provider,
            active: Mutex::new(BTreeMap::new()),
            configured: None,
            allowed_models: None,
            features_meta: false,
            key: Arc::new(key),
            key_previous: None,
            forms: None,
        }
    }
    /// The key [`Self::new`]'s replaced, for the 24 hours after a rotation:
    /// a call claimed under it is still found and replayed.
    #[must_use]
    pub fn with_key_previous(mut self, key: Option<ClaimKey>) -> Self {
        self.key_previous = key.map(Arc::new);
        self
    }
    /// Where form records live ([`crate::idempotency`]), under the Redis
    /// `namespace` the limits use. Without a store every keyed claim takes
    /// its canonical form, and a retry of a call claimed in another form
    /// (the previous image's plain form, or under a rotated key) is a new
    /// call.
    #[must_use]
    pub fn with_form_store(mut self, store: Arc<dyn FormStore>, namespace: String) -> Self {
        self.forms = Some((store, namespace));
        self
    }
    fn keys(&self) -> impl Iterator<Item = &ClaimKey> {
        std::iter::once(&self.key)
            .chain(self.key_previous.iter())
            .map(AsRef::as_ref)
    }
    /// Admit a keyed request across forms (zuu#1225): atomically reserve a
    /// form record naming `canonical` and `id` under every key this gateway
    /// holds, or read the record another request already holds
    /// ([`FormStore::reserve`]). Counts its outcome; never fails the request.
    async fn admit_form(
        &self,
        call: &CallHandle,
        identity: Identity,
        request: &ChatRequest,
        canonical: &Form,
        id: Uuid,
    ) -> Result<Admitted, ApiFailure> {
        let (Some((store, namespace)), Some(raw)) = (&self.forms, call.idempotency_key()) else {
            return Ok(Admitted::Canonical);
        };
        let names: Vec<String> = self
            .keys()
            .map(|k| {
                idempotency::record_key(
                    namespace,
                    identity.subject,
                    identity.app,
                    &k.form_record(raw),
                )
            })
            .collect();
        let outcome = |o: Outcome| call.inflight().metrics().record_idempotency_form(o);
        let proposed = idempotency::Record {
            form: canonical.clone(),
            call: id,
        }
        .encode();
        let text = match store
            .reserve(&names, &proposed, idempotency::RECORD_TTL)
            .await
        {
            Ok(None) => {
                outcome(Outcome::Miss);
                return Ok(Admitted::Reserved);
            }
            Ok(Some(text)) => text,
            Err(_) => {
                tracing::error!(
                    outcome = Outcome::Unavailable.label(),
                    "idempotency form reservation failed; claiming in the canonical form, so a \
                     retry of a plain-form call or across a key rotation may be charged twice"
                );
                outcome(Outcome::Unavailable);
                return Ok(Admitted::Canonical);
            }
        };
        let unknown = || {
            tracing::error!(
                outcome = Outcome::UnknownRecord.label(),
                "idempotency form record names no configured key; claiming in the canonical form"
            );
            outcome(Outcome::UnknownRecord);
            Ok(Admitted::Canonical)
        };
        let Some(record) = idempotency::Record::parse(&text) else {
            return unknown();
        };
        if &record.form == canonical {
            outcome(Outcome::Same);
            return Ok(Admitted::Recorded(record.call));
        }
        let fingerprint = match &record.form {
            Form::Plain => {
                // The previous image wrote a plain record only after its
                // claim inserted the call, so the call exists. Confirm it
                // first: a claim by its id that inserted afresh would store
                // the unkeyed fingerprint, which no new row may hold.
                let found = ledger::recover(
                    self.ledger.as_ref(),
                    &Operation::Read {
                        identity,
                        call: record.call,
                    },
                )
                .await
                .map_err(|_| unavailable())?;
                if status(&found)? != "found" {
                    tracing::error!(
                        outcome = Outcome::Orphaned.label(),
                        "a plain form record names a call the ledger does not hold; claiming in \
                         the canonical form"
                    );
                    outcome(Outcome::Orphaned);
                    return Ok(Admitted::Canonical);
                }
                if call.is_compat() {
                    return Err(ApiFailure::new(
                        ErrorCode::IdempotencyConflict,
                        "idempotency key belongs to an existing call",
                    ));
                }
                request_fingerprint(request)?
            }
            Form::Keyed(kid) => match self.keys().find(|k| k.id() == kid) {
                Some(key) => {
                    if call.is_compat() {
                        key.compat_fingerprint(request, call.compat_include_usage())?
                    } else {
                        key.fingerprint(request)?
                    }
                }
                None => return unknown(),
            },
        };
        tracing::info!(
            outcome = Outcome::Straddle.label(),
            "idempotency key claimed in another form; claiming by its recorded call id"
        );
        outcome(Outcome::Straddle);
        Ok(Admitted::Straddle(record.call, fingerprint, record.form))
    }
    /// Point the form record at `id`, the call this request's canonical
    /// claim resolved to, under every key name the reservation writes, so
    /// the names never disagree. Never fails it.
    async fn record_form(&self, call: &CallHandle, identity: Identity, form: Form, id: Uuid) {
        let (Some((store, namespace)), Some(raw)) = (&self.forms, call.idempotency_key()) else {
            return;
        };
        let record = idempotency::Record { form, call: id }.encode();
        let mut failed = false;
        for key in self.keys() {
            let name = idempotency::record_key(
                namespace,
                identity.subject,
                identity.app,
                &key.form_record(raw),
            );
            failed |= store
                .put(&name, &record, idempotency::RECORD_TTL)
                .await
                .is_err();
        }
        if failed {
            tracing::error!(
                outcome = Outcome::WriteFailed.label(),
                "idempotency form record not written; a retry of this call across a key \
                 rotation or a rollback may be charged twice"
            );
            call.inflight()
                .metrics()
                .record_idempotency_form(Outcome::WriteFailed);
        }
    }
    /// Store the content-free request `features` on the ledger call claim
    /// (`Config::ledger_features_meta`). Off by default: a ledger without
    /// `ledger.0006_call_features` refuses the key and every claim with it.
    #[must_use]
    pub const fn with_features_meta(mut self, enabled: bool) -> Self {
        self.features_meta = enabled;
        self
    }
    /// Restrict new paid work to reviewed model IDs while preserving old receipts.
    #[must_use]
    pub fn with_allowed_models(
        mut self,
        models: Option<std::collections::BTreeSet<String>>,
    ) -> Self {
        self.allowed_models = models;
        self
    }
    fn model_allowed(&self, model: &str) -> bool {
        self.allowed_models
            .as_ref()
            .is_none_or(|models| models.contains(model))
    }
    fn require_model(&self, model: &str) -> Result<(), ApiFailure> {
        if self.model_allowed(model) {
            return Ok(());
        }
        Err(ApiFailure::new(
            ErrorCode::ModelDisabled,
            "model is not enabled for new calls",
        )
        .detail("model", model))
    }
    async fn context(&self, p: &Principal) -> Result<(Identity, Context), ApiFailure> {
        let identity = Identity::try_from(p).map_err(|_| invalid())?;
        let c = ledger::recover(self.ledger.as_ref(), &Operation::Context(identity))
            .await
            .map_err(|_| unavailable())?;
        Ok((identity, Context::parse(c)?))
    }
}

#[async_trait]
impl ChatBackend for Metered {
    async fn models(
        &self,
        catalog: Arc<VerifiedCatalog>,
        principal: &Principal,
    ) -> Result<Value, ApiFailure> {
        let (_, c) = self.context(principal).await?;
        let cat = catalog.catalog();
        // Every app is shown the same models: the configured providers are
        // the privacy standard's (config::Config::validate), whatever the
        // app's audience (zuu#1225).
        let models=cat.models.iter().filter(|m| self.model_allowed(&m.id) && cat.callable_model(&m.id).is_some() && self.configured.as_ref().is_none_or(|providers|providers.contains(&m.provider))).map(|m| {
            let mut prices=serde_json::Map::new();
            for (name, rate) in [("input_milli_2z_per_mtok",m.prices.input_nusd_per_mtok),("cached_input_milli_2z_per_mtok",m.prices.cached_input_nusd_per_mtok),("cache_write_milli_2z_per_mtok",m.prices.cache_write_nusd_per_mtok),("output_milli_2z_per_mtok",m.prices.output_nusd_per_mtok),("image_milli_2z",m.prices.image_nusd),("tool_call_milli_2z",m.prices.tool_call_nusd)] {
                let numerator=u128::from(rate).checked_mul(u128::from(cat.platform_margin_bps.0)+10_000).and_then(|n| n.checked_mul(u128::from(c.markup().0)+10_000)).ok_or_else(invalid)?;
                let n=u64::try_from(numerator.div_ceil(1_000_000_000_000)).map_err(|_| invalid())?;
                if n > SAFE_INTEGER { return Err(invalid()); } prices.insert(name.into(),json!(n));
            }
            Ok(json!({"id":m.id,"provider":m.provider,"display_name":m.id,"context_window":m.context_window,"max_output_tokens":m.max_output_tokens,"capabilities":{"vision":false,"tools":m.capabilities.tools,"reasoning":m.capabilities.reasoning,"structured_output":crate::provider::structured_output_supported(m),"strict_tools":m.capabilities.tools && crate::provider::strict_tools_supported(m),"forced_tool_choice":crate::provider::forced_tool_choice_supported(m),"top_k":m.api_style == f2z_ai_proto::catalog::ApiStyle::AnthropicMessages || (m.api_style == f2z_ai_proto::catalog::ApiStyle::OpenaiChat && m.capabilities.top_k),"seed":m.api_style == f2z_ai_proto::catalog::ApiStyle::OpenaiChat && m.capabilities.seed,"logprobs":m.api_style != f2z_ai_proto::catalog::ApiStyle::AnthropicMessages && m.capabilities.logprobs,"penalties":m.api_style == f2z_ai_proto::catalog::ApiStyle::OpenaiChat && m.capabilities.penalties,"reasoning_effort":crate::provider::reasoning_effort_supported(m),"reasoning_budget":crate::provider::reasoning_budget_supported(m),"reasoning_summary":crate::provider::reasoning_summary_supported(m)},"controls":models_controls(m),"prices":prices,"min_charge_2z":m.min_charge_2z,"ttfb_timeout_ms":m.ttfb_timeout_ms}))
        }).collect::<Result<Vec<_>, ApiFailure>>()?;
        Ok(
            json!({"catalog_version":cat.version,"includes_markup_bps":c.markup().0,"models":models}),
        )
    }
    async fn estimate(
        &self,
        request: ChatRequest,
        catalog: Arc<VerifiedCatalog>,
        principal: &Principal,
    ) -> Result<Value, ApiFailure> {
        self.require_model(&request.model)?;
        let (_, c) = self.context(principal).await?;
        let (request, estimate) = estimate_off_runtime(request, &catalog).await?;
        serde_json::to_value(
            plan_with(&request, &catalog, &c, estimate)?.estimate(&c, catalog.catalog().version),
        )
        .map_err(|_| invalid())
    }
    async fn receipt(&self, id: &str, principal: &Principal) -> Result<Value, ApiFailure> {
        let identity = Identity::try_from(principal).map_err(|_| invalid())?;
        let call = id
            .parse()
            .map_err(|_| ApiFailure::new(ErrorCode::CallNotFound, "call not found"))?;
        let row = ledger::recover(self.ledger.as_ref(), &Operation::Read { identity, call })
            .await
            .map_err(|_| unavailable())?;
        match status(&row)? {
            "found" => project(row.get("record").ok_or_else(invalid)?, false),
            "not_found" => Err(ApiFailure::new(ErrorCode::CallNotFound, "call not found")),
            "revoked" => Err(refusal("revoked")),
            _ => Err(invalid()),
        }
    }
    async fn start(
        &self,
        request: ChatRequest,
        catalog: Arc<VerifiedCatalog>,
        call: &CallHandle,
    ) -> Result<Box<dyn Upstream>, ApiFailure> {
        let principal = call.principal().ok_or_else(invalid)?;
        let identity = Identity::try_from(principal).map_err(|_| invalid())?;
        // The canonical form, the same for every app whatever its audience
        // (zuu#1225): HMACs under the current key. The `key` the claim
        // carries is always canonical — never the caller's text, even when
        // it replays a call the previous image claimed in the plain form.
        let form = Form::Keyed(self.key.id().to_owned());
        let fingerprint = if call.is_compat() {
            self.key
                .compat_fingerprint(&request, call.compat_include_usage())?
        } else {
            self.key.fingerprint(&request)?
        };
        let key = call.idempotency_key().map(|k| self.key.idempotency_key(k));
        // A request whose key is already held in another form — a call the
        // image before zuu#1225 claimed in the plain form, one under a
        // rotated key, or a concurrent request on a pod either side of a
        // rotation — names that call, with the fingerprint in its form;
        // `call_claim` resolves an existing call by id before it looks at
        // the key (tuzi#2639). The reservation makes that choice atomic.
        let fresh = Uuid::now_v7();
        let admitted = self
            .admit_form(call, identity, &request, &form, fresh)
            .await?;
        let (id, fingerprint) = match &admitted {
            Admitted::Straddle(recorded, fingerprint, _) => (*recorded, fingerprint.clone()),
            Admitted::Recorded(recorded) => (*recorded, fingerprint),
            Admitted::Reserved | Admitted::Canonical => (fresh, fingerprint),
        };
        let provider = catalog
            .catalog()
            .models
            .iter()
            .find(|m| m.id == request.model)
            .map_or("unavailable", |m| m.provider.as_str());
        // `metadata` is refused before this point (chat::validate_retained)
        // and recorded as `{}`, the shape the ledger requires: no caller text
        // in any call record. The model id is a catalogue id (chat.rs checks
        // it before the claim).
        let mut request_meta = json!({"model":request.model,"requested_model":request.model,"provider":provider,"catalog_version":catalog.catalog().version,"metadata":{}});
        if self.features_meta
            && let Some(meta) = request_meta.as_object_mut()
        {
            // Content-free (crate::features). Gated: an older ledger refuses
            // the key, and a refused claim fails the paid call.
            let mut features = crate::features::RequestFeatures::of(&request);
            // The schema name is caller-chosen text, like `metadata`: no call
            // record keeps it (zuu#1225).
            features.response_format_schema_name = None;
            meta.insert("features".into(), features.to_json());
        }
        let claim = Operation::Claim {
            identity,
            call: id,
            key,
            fingerprint,
            request: request_meta.clone(),
        };
        let active = Arc::new(Active {
            identity,
            id,
            plan: Mutex::new(None),
            request_meta,
            hold: Mutex::new(None),
            hold_id: Mutex::new(None),
            prior_attempts: Mutex::new(false),
            completion: Mutex::new(None),
            provider_started: Mutex::new(false),
            output_bytes: Mutex::new(0),
            accepted: Mutex::new(false),
            produced: Mutex::new(Produced::default()),
            final_record: Mutex::new(None),
        });
        // Settlement authority (the `active` entry, which this request's
        // settlement guard finalizes however the request ends) goes only to
        // the request whose claim inserted the call, and only once the
        // ledger says so (zuu#1226 review, B2–B4). No id can be assumed
        // unseen before then: a reserved or adopted id is in Redis by
        // design, and even a `Canonical` one may be — a reservation whose
        // reply was lost after Redis ran it. So a claim that fails, times
        // out, or is dropped by a drain holds no authority: its no-hold
        // completion can never release another request's live call, and the
        // ledger's hold-less expiry owns any row it inserted unseen.
        let row = ledger::recover(self.ledger.as_ref(), &claim)
            .await
            .map_err(|_| unavailable().detail("call_id", id.to_string()))?;
        let existing = row.get("call_id").and_then(Value::as_str);
        if status(&row)? != "claimed" {
            // This request did not win admission, and registered nothing:
            // its settlement guard cannot complete or release the call that
            // another request owns.
            // It reserved a record naming a call it did not insert (the
            // record had been lost while the key row lived): point the
            // record at the call the ledger resolved, so a retry in another
            // form finds that one.
            if let (Admitted::Reserved | Admitted::Recorded(_), Some(found)) = (
                &admitted,
                existing.and_then(|text| text.parse::<Uuid>().ok()),
            ) && found != id
            {
                self.record_form(call, identity, form.clone(), found).await;
            }
            return match status(&row)? {
                "replayed" => Ok(Box::new(Replay(project(
                    row.get("record").ok_or_else(invalid)?,
                    true,
                )?))),
                "pending" | "conflict" => Err(ApiFailure::new(
                    ErrorCode::IdempotencyConflict,
                    "idempotency key belongs to an existing call",
                )
                .detail("call_id", existing)),
                "revoked" => Err(refusal("revoked")),
                "not_found" => Err(ApiFailure::new(
                    ErrorCode::CallNotFound,
                    "call record expired",
                )),
                _ => Err(invalid()),
            };
        }
        if existing != Some(id.to_string().as_str()) {
            return Err(invalid());
        }
        // Inserted by this claim: now, and with no await since the status
        // was read, this request owns the call.
        lock(&self.active).insert(call.id(), Arc::clone(&active));
        match admitted {
            Admitted::Straddle(_, _, recorded) => {
                // The ledger did not hold the recorded call, so this claim
                // inserted it under that id. Either the ledger lost it, or
                // the request that reserved the record (in another form, on
                // another pod) has not claimed yet — it will find this call
                // by id and be refused as pending. One call either way.
                tracing::error!(
                    outcome = Outcome::Orphaned.label(),
                    "a recorded call id was not found by the ledger; claimed under that id"
                );
                call.inflight()
                    .metrics()
                    .record_idempotency_form(Outcome::Orphaned);
                // The record may be older than this insert (a reservation
                // whose own claim failed): renew it, unchanged, under every
                // key name, so it outlives this call's key row by the full
                // margin (zuu#1226 review, B1).
                self.record_form(call, identity, recorded, id).await;
            }
            // Likewise for a recorded id in this request's own form.
            Admitted::Recorded(_) => self.record_form(call, identity, form, id).await,
            // The reservation was written just now, for this claim.
            Admitted::Reserved => {}
            Admitted::Canonical => self.record_form(call, identity, form, id).await,
        }
        call.set_durable_call_id(id);
        // Replay precedes spendability: a completed call remains readable even
        // after its charge exhausted the current balance/cap.
        if let Err(refusal) = self.require_model(&request.model) {
            // Persist a terminal zero-charge refusal before returning. Otherwise
            // a disabled model would burn its key as an unfinished claim. Replay
            // above remains available even when deployment policy changes.
            *lock(&active.completion) = Some(json!({
                "model": request.model, "provider": provider, "finish_reason": "stop",
                "partial": false, "error": {"code": "model_disabled", "message": "model is not enabled for new calls"}
            }));
            finalize(self.ledger.as_ref(), &active)
                .await
                .map_err(|_| unavailable().detail("call_id", id.to_string()))?;
            return Err(refusal);
        }
        let admitted_context = Context::parse(row.get("context").ok_or_else(invalid)?.clone())?;
        let (request, estimate) = estimate_off_runtime(request, &catalog).await?;
        let p = match plan_with(&request, &catalog, &admitted_context, estimate) {
            Ok(p) => p,
            Err(refused) if is_terminal_refusal(&refused) => {
                // The key is already claimed. Persist the strict (or
                // unsupported response_format) refusal as the
                // call's terminal zero-charge completion (as for model_disabled
                // above), so replaying the key — e.g. after a top-up — answers
                // with this refusal's code, not an abandoned-claim
                // `unavailable`. The ledger stores only `code` and `message`
                // (each 1–256 characters); `details` are not persisted.
                *lock(&active.completion) = Some(json!({
                    "model": request.model, "provider": provider, "finish_reason": "stop",
                    "partial": false,
                    "error": {"code": refused.code(), "message": bounded(refused.message())}
                }));
                finalize(self.ledger.as_ref(), &active)
                    .await
                    .map_err(|_| unavailable().detail("call_id", id.to_string()))?;
                return Err(refused);
            }
            Err(refused) => return Err(refused),
        };
        let actual =
            reserve_attempt(&self.ledger, &active, &catalog, &admitted_context, p, 1).await?;
        // Fingerprinting and feature capture above see the complete request.
        // Providers and per-model planners need only the materialized queue,
        // never another copy of its caller-supplied fallback vector.
        let (original, attempts) = attempt_requests(request);
        let mut request = original.clone();
        request.max_output_tokens = Some(actual.output);
        let catalog_version = catalog.catalog().version;
        let upstream = self
            .provider
            .start(request, Arc::clone(&catalog), call)
            .await?;
        *lock(&active.provider_started) = true;
        let mut meta = Meta::new(id.to_string(), actual.model.id.clone(), actual.hold);
        meta.requested_model = Some(original.model.clone());
        meta.provider = Some(actual.model.provider.clone());
        meta.max_output_tokens = Some(actual.output);
        meta.input_tokens_estimate = Some(actual.input);
        Ok(Box::new(MeterStream {
            upstream,
            attempts,
            attempt: 1,
            original: Some(original),
            catalog,
            call: call.clone(),
            provider: Arc::clone(&self.provider),
            allowed_models: self.allowed_models.clone(),
            switching: None,
            upload: None,
            active,
            ledger: Arc::clone(&self.ledger),
            meta: Some(meta),
            queued: VecDeque::new(),
            terminal: None,
            ended: false,
            outcome: None,
            catalog_version,
            heartbeat: Box::pin(tokio::time::sleep(Duration::from_secs(60))),
            extending: None,
        }))
    }
}

/// Confirm the attempt's immutable hold intent before provider I/O. A lost
/// response keeps its identity for read-only completion recovery.
async fn reserve_attempt(
    ledger: &Arc<dyn Ledger>,
    active: &Active,
    catalog: &VerifiedCatalog,
    admitted_context: &Context,
    p: Plan,
    attempt: i32,
) -> Result<Plan, ApiFailure> {
    *lock(&active.plan) = Some(p.clone());
    let hold = Operation::Hold {
        identity: active.identity,
        call: active.id,
        attempt,
        amount_milli: i64::try_from(p.hold.to_milli().ok_or_else(invalid)?.get())
            .map_err(|_| invalid())?,
        model: p.model.id.clone(),
        rate_card: i64::try_from(catalog.catalog().rate_card_version).map_err(|_| invalid())?,
        catalog: catalog.catalog().version.to_string(),
        consented_markup: i32::try_from(admitted_context.consented_markup_bps)
            .map_err(|_| invalid())?,
        provider: p.model.provider.clone(),
    };
    // Store intent BEFORE awaiting: a lost hold response still has a recovery owner.
    *lock(&active.hold) = Some(hold.clone());
    let (held, ambiguous) = match ledger.execute(&hold).await {
        Ok(row) => (row, false),
        Err(_) => (
            ledger
                .execute(&hold)
                .await
                .map_err(|_| unavailable().detail("call_id", active.id.to_string()))?,
            true,
        ),
    };
    if !matches!(status(&held)?, "held" | "replayed") {
        // Refusal after a lost response cannot prove that the first hold did
        // not commit. Keep its intent for captured-identity completion recovery.
        if !ambiguous
            && matches!(
                status(&held)?,
                "revoked"
                    | "frozen"
                    | "unknown_rate_card"
                    | "markup_mismatch"
                    | "in_debt"
                    | "too_many_holds"
                    | "cap_exceeded"
                    | "insufficient_balance"
            )
        {
            *lock(&active.hold) = None;
        }
        return Err(refusal(status(&held)?));
    }
    if held.get("state").and_then(Value::as_str) != Some("open") {
        return Err(unavailable().detail("call_id", active.id.to_string()));
    }
    // Success rows are nullable in the SQL ABI only for other statuses.
    // Validate every required success field before any provider request.
    let hold_id: Uuid = held
        .get("hold_id")
        .and_then(Value::as_str)
        .ok_or_else(invalid)?
        .parse()
        .map_err(|_| invalid())?;
    let reserved = money(&held, "amount")?;
    if reserved == 0 {
        return Err(invalid());
    }
    money(&held, "available")?;
    match held.get("cap_remaining") {
        Some(Value::Null) => {}
        Some(_) => {
            money(&held, "cap_remaining")?;
        }
        None => return Err(invalid()),
    }
    if held
        .get("expires_at")
        .and_then(Value::as_str)
        .is_none_or(str::is_empty)
    {
        return Err(invalid());
    }
    *lock(&active.hold_id) = Some(hold_id);
    let applied = held
        .get("applied_markup_bps")
        .and_then(Value::as_u64)
        .filter(|n| *n <= 10_000)
        .ok_or_else(invalid)?;
    let mut actual = p;
    actual.markup = Bps(u32::try_from(applied).map_err(|_| invalid())?);
    actual.hold = actual.worst(actual.output)?;
    if actual.hold.to_milli().ok_or_else(invalid)?.get() > reserved {
        let extended = ledger::recover(
            ledger.as_ref(),
            &Operation::Extend {
                identity: active.identity,
                hold: hold_id,
                amount_milli: Some(
                    i64::try_from(actual.hold.to_milli().ok_or_else(invalid)?.get())
                        .map_err(|_| invalid())?,
                ),
            },
        )
        .await
        .map_err(|_| unavailable())?;
        if status(&extended)? != "held" {
            return Err(refusal(status(&extended)?));
        }
        if extended.get("state").and_then(Value::as_str) != Some("open")
            || money(&extended, "amount")? < actual.hold.to_milli().ok_or_else(invalid)?.get()
        {
            return Err(invalid());
        }
        money(&extended, "available")?;
        if extended.get("cap_remaining").is_none()
            || extended
                .get("expires_at")
                .and_then(Value::as_str)
                .is_none_or(str::is_empty)
        {
            return Err(invalid());
        }
    } else {
        actual.hold = whole(reserved)?;
    }
    *lock(&active.plan) = Some(actual.clone());
    Ok(actual)
}

/// A refusal `plan` makes after the idempotency claim that must be
/// persisted as the key's terminal answer: `max_output_tokens_strict`
/// forbade a clamp, or the model cannot honour `response_format`, a tool
/// feature (`tools_unsupported`) or `reasoning_effort`. Either way
/// a same-key replay must name it, not an abandoned-claim `unavailable`.
fn is_terminal_refusal(failure: &ApiFailure) -> bool {
    // Persist pre-hold balance refusals so the ledger can enqueue a notice
    // under the account lock, using the already admitted call identity.
    if failure.code() == ErrorCode::InsufficientBalance.as_str() {
        return true;
    }
    if failure.code() == ErrorCode::InvalidRequest.as_str()
        && failure
            .detail_of("field")
            .and_then(Value::as_str)
            .is_some_and(|field| {
                field == "controls" || crate::provider::sampling::FIELDS.contains(&field)
            })
        && failure
            .detail_of("reason")
            .and_then(Value::as_str)
            .is_some_and(|reason| {
                [
                    "null",
                    "range",
                    "unsupported",
                    "n_unsupported",
                    "requires_logprobs",
                    "conflict",
                ]
                .contains(&reason)
            })
    {
        return true;
    }

    matches!(
        failure.detail_of("reason").and_then(Value::as_str),
        Some(reason) if reason == crate::provider::STRICT_OUTPUT_REASON
            || reason == crate::provider::RESPONSE_FORMAT_UNSUPPORTED
            || reason == crate::provider::TOOLS_UNSUPPORTED
            || reason == crate::provider::REASONING_EFFORT_UNSUPPORTED
            || reason == crate::provider::REASONING_UNSUPPORTED
            || reason == crate::provider::REASONING_BUDGET
    )
}

/// `/v1/models`' `controls` for `m`: the signed narrowing of what a capability
/// admits, only where that capability is advertised. Always an object, so a
/// client reads a missing member as "not narrowed".
fn models_controls(m: &CatalogModel) -> Value {
    let mut controls = serde_json::Map::new();
    if let Some(system_role) = &m.controls.system_role {
        controls.insert("system_role".into(), json!(system_role));
    }
    if crate::provider::reasoning_effort_supported(m)
        && let Some(levels) = &m.controls.effort_levels
    {
        controls.insert("effort_levels".into(), json!(levels));
    }
    if crate::provider::reasoning_effort_supported(m)
        && m.api_style == f2z_ai_proto::catalog::ApiStyle::AnthropicMessages
        && let Some(budgets) = &m.controls.effort_budgets
    {
        controls.insert("effort_budgets".into(), json!(budgets));
    }
    if crate::provider::reasoning_effort_supported(m) && m.controls.tools_require_effort_none {
        controls.insert("tools_require_effort_none".into(), json!(true));
    }
    if let Some(value) = m.controls.temperature {
        controls.insert("temperature".into(), json!(value));
    }
    if let Some(value) = m.controls.top_p {
        controls.insert("top_p".into(), json!(value));
    }
    if m.controls.temperature_top_p_exclusive {
        controls.insert("temperature_top_p_exclusive".into(), json!(true));
    }
    Value::Object(controls)
}

/// A persisted error message: the ledger accepts 1–256 characters.
fn bounded(message: &str) -> String {
    let text: String = message.chars().take(256).collect();
    if text.is_empty() {
        "refused".into()
    } else {
        text
    }
}

/// Project only public, checked fields; never forward internal settlement usage
/// metadata, transfer IDs, raw SQL errors, or the ledger envelope wholesale.
#[allow(clippy::indexing_slicing)] // Every indexed write targets the object constructed by json! below.
fn project(record: &Value, replayed: bool) -> Result<Value, ApiFailure> {
    let state = status(record)?;
    if !matches!(
        state,
        "streaming" | "settling" | "settled" | "settled_partial" | "released"
    ) {
        return Err(invalid());
    }
    let id = record
        .get("call_id")
        .and_then(Value::as_str)
        .ok_or_else(invalid)?;
    let _: Uuid = id.parse().map_err(|_| invalid())?;
    let request = record
        .get("request")
        .and_then(Value::as_object)
        .ok_or_else(invalid)?;
    let mut out = json!({"call_id":id,"status":state,"replayed":replayed});
    for key in [
        "model",
        "requested_model",
        "provider",
        "catalog_version",
        "metadata",
    ] {
        out[key] = request.get(key).ok_or_else(invalid)?.clone();
    }
    // Optional and additive: only calls claimed with `features` carry it,
    // and only the exact content-free shape is projected (never the stored
    // value wholesale).
    if let Some(features) = request
        .get("features")
        .and_then(crate::features::RequestFeatures::from_json)
    {
        out["features"] = features.to_json();
    }
    for key in ["created_at", "settled_at"] {
        out[key] = record.get(key).ok_or_else(invalid)?.clone();
    }
    if let Some(completion) = record.get("completion").filter(|v| !v.is_null()) {
        for key in ["model", "provider", "finish_reason", "usage_source"] {
            if let Some(v) = completion.get(key) {
                out[key] = v.clone();
            }
        }
        if let Some(usage) = completion.get("usage") {
            let usage: Usage = serde_json::from_value(usage.clone()).map_err(|_| invalid())?;
            out["usage"] = serde_json::to_value(usage).map_err(|_| invalid())?;
        }
        if let Some(error) = completion.get("error") {
            out["error"] = error.clone();
        }
    }
    if let Some(error) = record.get("error").filter(|v| !v.is_null()) {
        out["error"] = json!({"code":error.get("code").and_then(Value::as_str).ok_or_else(invalid)?,"message":error.get("message").and_then(Value::as_str).ok_or_else(invalid)?});
    }
    // A call, not an individual hold, determines terminality.
    if state == "released" {
        out["charged_2z"] = json!(0);
    }
    if let Some(s) = record.get("settlement").filter(|v| !v.is_null()) {
        let held = whole(money(s, "hold_milli_2z")?)?;
        out["hold_2z"] = json!(held);
        if matches!(state, "settled" | "settled_partial") {
            if s.get("outcome").and_then(Value::as_str) != Some("settled") {
                return Err(invalid());
            }
            let priced = money(s, "priced_milli_2z")?;
            let charged = whole(priced)?;
            let collected = money(s, "collected_milli_2z")?;
            let shortfall = money(s, "shortfall_milli_2z")?;
            if charged == Whole2z::ZERO
                || shortfall > priced.saturating_sub(held.to_milli().ok_or_else(invalid)?.get())
                || collected.checked_add(shortfall) != Some(priced)
            {
                return Err(invalid());
            }
            let hold: Uuid = s
                .get("hold_id")
                .and_then(Value::as_str)
                .ok_or_else(invalid)?
                .parse()
                .map_err(|_| invalid())?;
            out["charged_2z"] = json!(charged);
            out["receipt_id"] = json!(format!("rcpt_{hold}"));
            out["collected_milli_2z"] = json!(collected);
            out["shortfall_milli_2z"] = json!(shortfall);
            out["released_2z"] = json!(held.saturating_sub(charged));
            out["markup_bps"] = s.get("applied_markup_bps").ok_or_else(invalid)?.clone();
        } else if state == "released" {
            out["released_2z"] = json!(held);
        }
    } else if matches!(state, "settled" | "settled_partial") {
        return Err(invalid());
    }
    Ok(out)
}

#[allow(clippy::indexing_slicing)] // Writes target the locally constructed JSON object, never an array.
fn completion(active: &Active, outcome: Option<&ProviderOutcome>) -> Value {
    let bytes = *lock(&active.output_bytes);
    let reported = outcome.and_then(|o| o.usage.reported());
    let error = if let Some(f) = outcome.and_then(|o| o.failure.as_ref()) {
        json!({"code":f.code,"message":"provider call failed"})
    } else if outcome.is_none() {
        json!({"code":"unavailable","message":"gateway stopped before provider completion"})
    } else {
        Value::Null
    };
    let mut value = json!({"model":active.request_meta.get("model"),"provider":active.request_meta.get("provider"),"finish_reason":outcome.and_then(|o|o.finish_reason).unwrap_or(FinishReason::Stop),"partial":bytes>0 && !error.is_null(),"error":error});
    if let Some(p) = lock(&active.plan).as_ref() {
        value["model"] = json!(p.model.id);
        value["provider"] = json!(p.model.provider);
    }
    // The provider accepted the request (a 2xx head), so it bills the call
    // whether or not its usage frame arrived. A request it refused — never
    // sent, a non-2xx head, or its own `error` event before any content
    // (the in-stream form of a refusal, metering.md §5.2) — has no usage
    // here, and `finalize` releases the hold.
    let accepted = *lock(&active.provider_started)
        && outcome.map_or_else(|| *lock(&active.accepted), |o| o.accepted);
    let refused_in_stream = outcome
        .and_then(|o| o.failure.as_ref())
        .is_some_and(|f| f.phase == Phase::BeforeContent && f.declared_by_provider());
    if let Some(usage) = reported {
        value["usage"] = json!(usage);
        value["usage_source"] = json!("provider");
        // The provider's numbers settle this call: what was retained for
        // the estimate is not needed and is released now rather than at
        // settlement, which a ledger outage can hold open for minutes.
        // Retention is bounded in any case by `max_concurrent_calls` ×
        // the output cap the provider was given.
        *lock(&active.produced) = Produced::default();
    } else if accepted
        && !refused_in_stream
        && let Some(usage) = estimated_usage(active, outcome)
    {
        // metering.md §5.4: preserve fitting partial input counts; estimate
        // visible output for ordinary models and use the held output ceiling
        // when reasoning may be hidden. Never invent a reasoning-token count.
        value["usage"] = json!(usage);
        value["usage_source"] = json!("estimated");
    }
    value
}

/// metering.md §5.4's usage vector for a call whose provider usage never
/// arrived: the input buckets are the counts the provider did report before
/// the stream ended (Anthropic's `message_start`) when they fit under the
/// hold's input estimate, else the estimate itself in the uncached bucket;
/// `output_tokens` is everything the provider produced — delivered or not —
/// tokenised and scaled by 11,000 bps, capped at the output ceiling the
/// provider was given. For a reasoning-capable model or a request carrying
/// `reasoning_effort`, visible output cannot bound the hidden reasoning
/// tokens, so the output estimate is the full provider-sent ceiling. Every
/// bucket is bounded by the two numbers the hold was priced from at the
/// dearest input rate, so the price can never exceed the hold. `None` before
/// admission.
fn estimated_usage(active: &Active, outcome: Option<&ProviderOutcome>) -> Option<Usage> {
    let plan = lock(&active.plan).clone()?;
    let partial = match outcome.map(|o| &o.usage) {
        Some(UsageReport::Missing { partial: Some(p) }) => Some(*p),
        _ => None,
    };
    let input = partial
        .filter(|p| {
            let total = p
                .input_tokens
                .checked_add(p.cached_input_tokens)
                .and_then(|n| n.checked_add(p.cache_write_tokens));
            p.cache_write_1h_tokens <= p.cache_write_tokens
                && total.is_some_and(|n| n > 0 && n <= plan.input)
        })
        .map_or((plan.input, 0, 0, 0), |p| {
            (
                p.input_tokens,
                p.cached_input_tokens,
                p.cache_write_tokens,
                p.cache_write_1h_tokens,
            )
        });
    if !plan.input_exact && partial.is_none() {
        // metering.md §5.4: a provider without a tokeniser settles its
        // interrupted calls at the byte bound (4–5× the billed input).
        // Loud, so that it cannot go live unnoticed when such a provider
        // is first sold through the gateway.
        tracing::warn!(
            call_id = %active.id,
            model = plan.model.id.as_str(),
            provider = plan.model.provider.as_str(),
            input_tokens = plan.input,
            "estimated_input_byte_bound: interrupted call settled at the byte bound, no tokeniser and no partial usage"
        );
    }
    let output = {
        let produced = lock(&active.produced);
        // The fragments the adapter saw (every mode) or, on a drain that
        // left no outcome, the ones this stream relayed.
        let relayed: Vec<String> = produced
            .fragments
            .values()
            .map(|(name, arguments)| format!("{name}{arguments}"))
            .collect();
        let fragments = outcome
            .map(|o| o.tool_fragments.as_slice())
            .filter(|f| !f.is_empty())
            .or_else(|| Some(produced.upstream_fragments.as_slice()).filter(|f| !f.is_empty()))
            .unwrap_or(&relayed);
        crate::estimate::output_tokens_counted(
            &plan.model,
            &produced.text,
            &produced.tool_calls,
            fragments,
        )
    };
    let output = if plan.reasoning_output {
        plan.output
    } else {
        output.min(plan.output)
    };
    Some(Usage {
        input_tokens: input.0,
        cached_input_tokens: input.1,
        cache_write_tokens: input.2,
        cache_write_1h_tokens: input.3,
        output_tokens: output,
        ..Usage::default()
    })
}

async fn finalize(ledger: &dyn Ledger, active: &Active) -> Result<Value, ApiFailure> {
    if let Some(record) = lock(&active.final_record).clone() {
        return Ok(record);
    }
    let intent = lock(&active.completion).clone().ok_or_else(invalid)?;
    // Completion is authorized by CAPTURED admission epochs, not today's grant.
    // Persist intent first; this also recovers a committed hold whose reply was
    // lost, without re-running authorization or ever creating a new reservation.
    let complete = Operation::Complete {
        identity: active.identity,
        call: active.id,
        completion: intent.clone(),
        no_hold: lock(&active.hold).is_none() && !*lock(&active.prior_attempts),
    };
    let first = ledger::recover(ledger, &complete)
        .await
        .map_err(|_| unavailable())?;
    if status(&first)? == "not_found" && !*lock(&active.provider_started) {
        return Ok(Value::Null);
    }
    if !matches!(status(&first)?, "recorded" | "replayed") {
        return Err(invalid());
    }
    let record = first.get("record").ok_or_else(invalid)?;
    let late_cost = status(record)? == "released"
        && *lock(&active.provider_started)
        && intent.get("usage").is_some();
    if matches!(status(record)?, "settled" | "settled_partial" | "released") && !late_cost {
        let mut public = project(record, false)?;
        if matches!(status(record)?, "settled" | "settled_partial") {
            // call_envelope does not persist cap context. During recovery,
            // take a fresh read-only snapshot; failure leaves the optional
            // field absent and never changes the completed billing result.
            let cap = context_cap(ledger, active.identity).await;
            attach_cap(&mut public, cap)?;
        }
        *lock(&active.final_record) = Some(public.clone());
        return Ok(public);
    }
    let attempts = record
        .get("attempts")
        .and_then(Value::as_array)
        .ok_or_else(invalid)?;
    let known = *lock(&active.hold_id);
    // Snapshots are ordered by hold id, not attempt number. In particular,
    // a released earlier attempt remains in the envelope after a retry.
    // Recover only the attempt whose immutable hold intent we captured.
    let attempt = match lock(&active.hold).as_ref() {
        Some(Operation::Hold { attempt, .. }) => *attempt,
        _ => return Err(invalid()),
    };
    let mut matching = attempts
        .iter()
        .filter(|a| a.get("attempt").and_then(Value::as_i64) == Some(i64::from(attempt)));
    let recovered = matching
        .next()
        .map(|a| {
            a.get("hold_id")
                .and_then(Value::as_str)
                .ok_or_else(invalid)?
                .parse::<Uuid>()
                .map_err(|_| invalid())
        })
        .transpose()?;
    if matching.next().is_some() {
        return Err(invalid());
    }
    if known.is_some() && recovered.is_some() && known != recovered {
        return Err(invalid());
    }
    let Some(hold) = known.or(recovered) else {
        return Err(unavailable());
    };
    *lock(&active.hold_id) = Some(hold);
    // Release only when the provider is owed nothing: the request was never
    // sent, or `completion` found no usage to settle on — reported or
    // estimated — because the provider refused the request (a non-2xx head,
    // no first byte, no connection). An accepted request without reported
    // usage gets the §5.4 estimate: input plus the held output ceiling when
    // reasoning may be hidden, or input plus visible output for other rows.
    let usage = intent
        .get("usage")
        .map(|v| serde_json::from_value::<Usage>(v.clone()).map_err(|_| invalid()))
        .transpose()?;
    let operation = if !late_cost && (!*lock(&active.provider_started) || usage.is_none()) {
        Operation::Release {
            hold,
            usage: json!({}),
        }
    } else {
        let usage = usage.ok_or_else(invalid)?;
        let p = lock(&active.plan).clone().ok_or_else(invalid)?;
        let cost = metered_cost_nusd(&usage, &p.model.prices).map_err(|_| invalid())?;
        Operation::Settle {
            hold,
            cost_nusd: i64::try_from(cost.get()).map_err(|_| invalid())?,
            usage: serde_json::to_value(usage).map_err(|_| invalid())?,
        }
    };
    let result = ledger::recover(ledger, &operation)
        .await
        .map_err(|_| unavailable())?;
    let result_status = status(&result)?;
    if !matches!(
        result_status,
        "settled" | "released" | "expired" | "not_open"
    ) {
        return Err(invalid());
    }
    // The raw settle ABI calls this field `cap_remaining`; a numeric value is
    // exact as of settlement time. NULL is ambiguous with the removed-hold
    // idempotent replay, so resolve it with a best-effort read-only context.
    // Failure must never turn a completed charge into an HTTP failure.
    let cap_remaining = if result_status == "settled" {
        settled_cap_with_context(ledger, active.identity, &result).await
    } else {
        None
    };
    // A terminal winner (including an expired/released hold) is authoritative;
    // never derive amounts from the operation we hoped would commit.
    let done = ledger::recover(ledger, &complete)
        .await
        .map_err(|_| unavailable())?;
    if !matches!(status(&done)?, "recorded" | "replayed") {
        return Err(invalid());
    }
    let mut public = project(done.get("record").ok_or_else(invalid)?, false)?;
    if matches!(status(&public)?, "streaming" | "settling") {
        return Err(unavailable());
    }
    attach_cap(&mut public, cap_remaining)?;
    *lock(&active.final_record) = Some(public.clone());
    Ok(public)
}

fn terminal_unchecked(active: &Active, record: Option<&Value>) -> Event {
    let Some(p) = lock(&active.plan).clone() else {
        return Event::Error(ErrorEvent::uncharged(
            ErrorCode::Internal,
            "missing admission plan",
        ));
    };
    let intent = lock(&active.completion).clone().unwrap_or(Value::Null);
    let finish = intent
        .get("finish_reason")
        .and_then(|v| serde_json::from_value(v.clone()).ok())
        .unwrap_or(FinishReason::Stop);
    let source = if intent.get("usage_source").and_then(Value::as_str) == Some("provider") {
        UsageSource::Provider
    } else {
        UsageSource::Estimated
    };
    let mut done = Done::pending(p.hold, finish);
    done.usage_source = source;
    if let Some(r) = record {
        if r.get("status").and_then(Value::as_str) == Some("released") {
            done = Done::released(p.hold, finish);
        } else if let (Some(charge), Some(receipt)) = (
            r.get("charged_2z").and_then(Value::as_u64),
            r.get("receipt_id").and_then(Value::as_str),
        ) {
            done = Done::settled(Whole2z::new(charge), receipt, finish);
            done.hold_2z = Some(p.hold);
            done.released_2z = r
                .get("released_2z")
                .and_then(Value::as_u64)
                .map(Whole2z::new);
            done.collected_milli_2z = r
                .get("collected_milli_2z")
                .and_then(Value::as_u64)
                .map(Milli2z::new);
            done.shortfall_milli_2z = r
                .get("shortfall_milli_2z")
                .and_then(Value::as_u64)
                .map(Milli2z::new);
            done.cap_remaining_milli_2z = r.get("cap_remaining_milli_2z").and_then(cap_value);
        }
    }
    done.usage_source = source;
    if let Some(error) = intent.get("error").filter(|v| !v.is_null()) {
        Event::Error(ErrorEvent {
            code: error
                .get("code")
                .and_then(|v| serde_json::from_value(v.clone()).ok())
                .unwrap_or(ErrorCode::Unavailable),
            message: "provider call failed".into(),
            settlement: done.settlement,
            charged_2z: done.charged_2z,
            receipt_id: done.receipt_id,
            collected_milli_2z: done.collected_milli_2z,
            shortfall_milli_2z: done.shortfall_milli_2z,
            partial: *lock(&active.output_bytes) > 0,
        })
    } else {
        Event::Done(done)
    }
}

fn terminal(active: &Active, record: Option<&Value>) -> Event {
    let event = terminal_unchecked(active, record);
    let valid = match &event {
        Event::Done(done) => done.check().is_ok(),
        Event::Error(error) => error.check().is_ok(),
        _ => false,
    };
    if valid {
        event
    } else {
        // A malformed final response never becomes a final charge on the wire.
        Event::Error(ErrorEvent {
            code: ErrorCode::Internal,
            message: "settlement result could not be validated".into(),
            settlement: f2z_ai_proto::settlement::Settlement::Pending,
            charged_2z: None,
            receipt_id: None,
            collected_milli_2z: None,
            shortfall_milli_2z: None,
            partial: *lock(&active.output_bytes) > 0,
        })
    }
}

type TerminalFuture = Pin<Box<dyn Future<Output = Option<Value>> + Send>>;
type ExtendFuture = Pin<Box<dyn Future<Output = ()> + Send>>;
/// Split the routing list off once. Every later per-attempt request clone has
/// constant routing storage, regardless of the original list's size.
fn attempt_requests(mut request: ChatRequest) -> (ChatRequest, VecDeque<String>) {
    let attempts = request.attempts().skip(1).map(str::to_owned).collect();
    request.fallback = Vec::new();
    (request, attempts)
}

type SwitchFuture =
    Pin<Box<dyn Future<Output = Result<(Box<dyn Upstream>, Meta), ApiFailure>> + Send>>;

/// A switching release never records call completion. Confirm it before a new
/// reservation; lost responses can be resolved by the durable read envelope.
async fn release_attempt(ledger: &dyn Ledger, active: &Active) -> Result<(), ApiFailure> {
    let hold = lock(&active.hold_id).ok_or_else(invalid)?;
    if let Ok(row) = ledger::recover(
        ledger,
        &Operation::Release {
            hold,
            usage: json!({}),
        },
    )
    .await
        && status(&row)? == "released"
    {
        return Ok(());
    }
    let row = ledger::recover(
        ledger,
        &Operation::Read {
            identity: active.identity,
            call: active.id,
        },
    )
    .await
    .map_err(|_| unavailable())?;
    let settlement = row
        .get("record")
        .and_then(|r| r.get("settlement"))
        .ok_or_else(invalid)?;
    if status(&row)? == "found"
        && settlement.get("hold_id").and_then(Value::as_str) == Some(hold.to_string().as_str())
        && settlement.get("outcome").and_then(Value::as_str) == Some("released")
    {
        Ok(())
    } else {
        Err(unavailable())
    }
}

struct MeterStream {
    original: Option<ChatRequest>,
    attempts: VecDeque<String>,
    attempt: i32,
    catalog: Arc<VerifiedCatalog>,
    call: CallHandle,
    provider: Arc<dyn ChatBackend>,
    allowed_models: Option<std::collections::BTreeSet<String>>,
    // Retained across call::run's cancelled next() futures (250 ms ticks).
    switching: Option<SwitchFuture>,
    upload: Option<tokio::sync::OwnedSemaphorePermit>,
    upstream: Box<dyn Upstream>,
    active: Arc<Active>,
    ledger: Arc<dyn Ledger>,
    meta: Option<Meta>,
    queued: VecDeque<Event>,
    terminal: Option<TerminalFuture>,
    ended: bool,
    outcome: Option<ProviderOutcome>,
    catalog_version: u64,
    heartbeat: Pin<Box<tokio::time::Sleep>>,
    extending: Option<ExtendFuture>,
}
#[async_trait]
impl Upstream for MeterStream {
    fn hold_headers(&self) -> Option<(u64, u64)> {
        self.meta
            .as_ref()
            .map(|meta| (meta.hold_2z.get(), self.catalog_version))
    }
    fn call_id(&self) -> Option<String> {
        Some(self.active.id.to_string())
    }
    async fn next(&mut self) -> Option<Event> {
        loop {
            if let Some(event) = self.queued.pop_front() {
                return Some(event);
            }
            if self.ended {
                return None;
            }
            if let Some(future) = self.terminal.as_mut() {
                let record = future.await;
                self.terminal = None;
                self.ended = true;
                return Some(terminal(&self.active, record.as_ref()));
            }
            if let Some(future) = self.switching.as_mut() {
                let result = future.await;
                self.switching = None;
                match result {
                    Ok((upstream, meta)) => {
                        self.upstream = upstream;
                        self.meta = Some(meta);
                        self.outcome = None;
                        self.heartbeat.as_mut().reset(
                            tokio::time::Instant::now()
                                .checked_add(Duration::from_secs(60))
                                .unwrap_or_else(tokio::time::Instant::now),
                        );
                        continue;
                    }
                    Err(failure) => {
                        let mut intent = completion(&self.active, None);
                        if let Some(object) = intent.as_object_mut() {
                            object.insert(
                                "error".into(),
                                json!({"code":failure.code(),"message":bounded(failure.message())}),
                            );
                        }
                        *lock(&self.active.completion) = Some(intent);
                        self.begin_terminal();
                        continue;
                    }
                }
            }
            let event = tokio::select! {
                event=self.upstream.next()=>event,
                ()=&mut self.heartbeat=>{
                    let id=*lock(&self.active.hold_id);
                    if let Some(hold)=id {
                        let ledger=Arc::clone(&self.ledger); let identity=self.active.identity;
                        self.extending=Some(Box::pin(async move { let _=ledger::recover(ledger.as_ref(),&Operation::Extend {identity,hold,amount_milli:None}).await; }));
                    }
                    self.heartbeat.as_mut().reset(tokio::time::Instant::now().checked_add(Duration::from_secs(60)).unwrap_or_else(tokio::time::Instant::now));
                    continue;
                },
                ()=async { if let Some(future)=self.extending.as_mut() {future.await;} else {std::future::pending::<()>().await;} }=>{self.extending=None;continue;},
            };
            if self.upstream.accepted() {
                *lock(&self.active.accepted) = true;
            }
            if let Some(event) = event {
                match &event {
                    Event::Delta(delta) => {
                        let mut n = lock(&self.active.output_bytes);
                        *n = n.saturating_add(u64::try_from(delta.text.len()).unwrap_or(u64::MAX));
                        let encoding = lock(&self.active.plan)
                            .as_ref()
                            .map(|p| crate::estimate::output_encoding(&p.model));
                        if let Some(encoding) = encoding {
                            lock(&self.active.produced).text.push(encoding, &delta.text);
                        }
                    }
                    // Reasoning is output the provider bills (zuu#1151):
                    // it commits the call like text, and its text — when
                    // the provider shows it — enters the interrupted-stream
                    // output estimate. State alone (a signature) still
                    // marks output as produced. On a reasoning request the
                    // estimate is the full output cap anyway
                    // (`estimated_usage`), so nothing here can lower it.
                    Event::ReasoningDelta(delta) => {
                        let mut n = lock(&self.active.output_bytes);
                        *n = n.saturating_add(
                            u64::try_from(delta.text.len().max(1)).unwrap_or(u64::MAX),
                        );
                        drop(n);
                        let encoding = lock(&self.active.plan)
                            .as_ref()
                            .map(|p| crate::estimate::output_encoding(&p.model));
                        if let Some(encoding) = encoding {
                            lock(&self.active.produced).text.push(encoding, &delta.text);
                        }
                    }
                    // `output_bytes` only says whether any output was
                    // produced (the completion's `partial`); the fragments
                    // themselves are kept, by call index, for metering.md
                    // §5.4's output estimate when the stream is cut before
                    // the complete call (the larger of fragments and
                    // complete calls is counted, never both).
                    Event::ToolCallDelta(fragment) => {
                        let mut n = lock(&self.active.output_bytes);
                        *n = n.saturating_add(
                            u64::try_from(fragment.arguments.len().max(1)).unwrap_or(u64::MAX),
                        );
                        drop(n);
                        let mut produced = lock(&self.active.produced);
                        let entry = produced.fragments.entry(fragment.index).or_default();
                        if let Some(name) = &fragment.name {
                            entry.0.clone_from(name);
                        }
                        entry.1.push_str(&fragment.arguments);
                    }
                    Event::ToolCall(tool) => {
                        let mut n = lock(&self.active.output_bytes);
                        *n = n.saturating_add(
                            u64::try_from(tool.arguments.len()).unwrap_or(u64::MAX),
                        );
                        // The complete call only: its `tool_call_delta`
                        // fragments repeat the same arguments.
                        lock(&self.active.produced).tool_calls.push(tool.clone());
                    }
                    Event::Usage(_) => continue,
                    _ => {}
                }
                if let Some(meta) = self.meta.take() {
                    self.upload = None;
                    self.original = None;
                    self.queued.push_back(event);
                    return Some(Event::Meta(meta));
                }
                return Some(event);
            }
            self.outcome = self.upstream.outcome();
            let intent = completion(&self.active, self.outcome.as_ref());
            if self.meta.is_some()
                && !self.call.delivery_ended()
                && intent.get("usage").is_none()
                && !*lock(&self.active.accepted)
                && self.outcome.as_ref().and_then(|o| o.failure.as_ref())
                    .is_some_and(|f| {
                        f.phase == Phase::BeforeContent && f.code.falls_back()
                            // A lost head or an intermediary error may hide a
                            // committed provider request. Never send a second
                            // model in that ambiguous case, even without meta.
                            && !matches!(f.reason, "transport" | "first_byte" | "hard_limit" | "drained")
                            && !matches!(f.status, Some(408 | 502 | 504))
                    })
                && let Some(model) = self.attempts.pop_front()
            {
                self.attempt = self.attempt.saturating_add(1);
                self.switch_to(model);
                continue;
            }
            *lock(&self.active.completion) = Some(intent);
            let success = self.outcome.as_ref().is_some_and(|o| o.failure.is_none());
            let intent = lock(&self.active.completion).clone().unwrap_or(Value::Null);
            // `meta` precedes every terminal that carries a charge: a call
            // that failed before any output but settles on the estimate
            // (chat-api.md §2.3) is not a lone `error` with `charged_2z: 0`.
            let charged = intent.get("usage").is_some();
            if success || charged || *lock(&self.active.output_bytes) > 0 {
                if let Some(meta) = self.meta.take() {
                    self.queued.push_back(Event::Meta(meta));
                }
                if let Some(usage) = intent
                    .get("usage")
                    .and_then(|v| serde_json::from_value(v.clone()).ok())
                {
                    self.queued.push_back(Event::Usage(UsageEvent {
                        usage,
                        source: if self
                            .outcome
                            .as_ref()
                            .is_some_and(|o| matches!(o.usage, UsageReport::Reported(_)))
                        {
                            UsageSource::Provider
                        } else {
                            UsageSource::Estimated
                        },
                    }));
                }
            }
            self.begin_terminal();
        }
    }
    fn outcome(&mut self) -> Option<ProviderOutcome> {
        // Read on every path that ends the stream, the drain included
        // (`call::run` asks for the outcome before it drops the upstream):
        // a provider that accepted a request and was still silent when the
        // drain cut it is owed the call, and `completion` must know.
        self.note_accepted();
        self.outcome.clone().or_else(|| self.upstream.outcome())
    }
    fn accepted(&self) -> bool {
        *lock(&self.active.accepted) || self.upstream.accepted()
    }
    fn keep_upload_reservation(&mut self, reservation: tokio::sync::OwnedSemaphorePermit) {
        self.upload = Some(reservation);
    }
}

impl MeterStream {
    fn begin_terminal(&mut self) {
        self.upload = None;
        self.original = None;
        let ledger = Arc::clone(&self.ledger);
        let active = Arc::clone(&self.active);
        self.terminal = Some(Box::pin(async move {
            tokio::time::timeout(Duration::from_secs(10), finalize(ledger.as_ref(), &active))
                .await
                .ok()
                .and_then(Result::ok)
        }));
    }

    fn switch_to(&mut self, model: String) {
        let ledger = Arc::clone(&self.ledger);
        let active = Arc::clone(&self.active);
        let catalog = Arc::clone(&self.catalog);
        let provider = Arc::clone(&self.provider);
        let call = self.call.clone();
        let Some(mut request) = self.original.clone() else {
            return;
        };
        request.model = model;
        let allowed = self.allowed_models.clone();
        let attempt = self.attempt;
        let last_code = self
            .outcome
            .as_ref()
            .and_then(|o| o.failure.as_ref())
            .map_or(ErrorCode::Unavailable, |f| f.code);
        self.extending = None;
        self.switching = Some(Box::pin(async move {
            release_attempt(ledger.as_ref(), &active).await?;
            // A refusal may now have no current hold, but no_hold must remain
            // false: this call already has a durable attempt snapshot.
            *lock(&active.prior_attempts) = true;
            *lock(&active.hold) = None;
            *lock(&active.hold_id) = None;
            *lock(&active.provider_started) = false;
            *lock(&active.accepted) = false;
            if call.delivery_ended() {
                return Err(ApiFailure::new(last_code, "delivery ended before fallback"));
            }
            if allowed
                .as_ref()
                .is_some_and(|ids| !ids.contains(&request.model))
            {
                return Err(ApiFailure::new(
                    ErrorCode::ModelDisabled,
                    "model is not enabled for new calls",
                ));
            }
            let row = ledger::recover(ledger.as_ref(), &Operation::Context(active.identity))
                .await
                .map_err(|_| unavailable())?;
            let context = Context::parse(row)?;
            let (mut request, estimate) = estimate_off_runtime(request, &catalog).await?;
            let p = plan_with(&request, &catalog, &context, estimate)?;
            if call.delivery_ended() {
                return Err(ApiFailure::new(last_code, "delivery ended before fallback"));
            }
            let actual = reserve_attempt(&ledger, &active, &catalog, &context, p, attempt).await?;
            if call.delivery_ended() {
                return Err(ApiFailure::new(last_code, "delivery ended before fallback"));
            }
            request.max_output_tokens = Some(actual.output);
            let upstream = provider.start(request, catalog, &call).await?;
            *lock(&active.provider_started) = true;
            let mut meta = Meta::new(active.id.to_string(), actual.model.id, actual.hold);
            meta.requested_model = active
                .request_meta
                .get("requested_model")
                .and_then(Value::as_str)
                .map(str::to_owned);
            meta.provider = Some(actual.model.provider);
            meta.max_output_tokens = Some(actual.output);
            meta.input_tokens_estimate = Some(actual.input);
            Ok((upstream, meta))
        }));
    }

    /// Copy the upstream's acceptance and its record of the tool fragments
    /// into the call's shared state, where the settler reads them after
    /// this stream is gone.
    fn note_accepted(&self) {
        if self.upstream.accepted() {
            *lock(&self.active.accepted) = true;
        }
        let fragments = self.upstream.tool_fragments();
        if !fragments.is_empty() {
            lock(&self.active.produced).upstream_fragments = fragments;
        }
    }
}
impl Drop for MeterStream {
    fn drop(&mut self) {
        self.note_accepted();
    }
}

#[async_trait]
impl Settler for Metered {
    async fn settle(&self, record: CallRecord) {
        let active = lock(&self.active).remove(&record.id);
        let Some(active) = active else {
            return;
        };
        if lock(&active.completion).is_none() {
            *lock(&active.completion) = Some(completion(&active, record.outcome.as_ref()));
        }
        // Bounded by the hold lifetime, and independently by server drain grace.
        let deadline = tokio::time::Instant::now()
            .checked_add(Duration::from_secs(300))
            .unwrap_or_else(tokio::time::Instant::now);
        loop {
            if finalize(self.ledger.as_ref(), &active).await.is_ok() {
                return;
            }
            if tokio::time::Instant::now() >= deadline {
                tracing::warn!(call_id=%active.id,"settlement unresolved; durable expiry recovery owns call");
                return;
            }
            tokio::time::sleep(Duration::from_secs(1)).await;
        }
    }
}

struct Replay(Value);
#[async_trait]
impl Upstream for Replay {
    fn replay_record(&self) -> Option<Value> {
        Some(self.0.clone())
    }
    async fn next(&mut self) -> Option<Event> {
        None
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn large_fallback_list_is_materialized_once_and_not_retained_in_attempt_clones() {
        let mut request = ask(100, false);
        let expected: Vec<String> = (0..10_000).map(|n| format!("fallback-{n}")).collect();
        request.fallback = expected
            .iter()
            .cloned()
            .chain(expected.iter().cloned())
            .chain(std::iter::once(request.model.clone()))
            .collect();
        let original_fingerprint = request_fingerprint(&request).unwrap();
        let features = crate::features::RequestFeatures::of(&request).to_json();
        assert_eq!(features["fallback"], 20_001);
        let original_model = request.model.clone();
        let (retained, attempts) = attempt_requests(request);
        assert_eq!(retained.model, original_model);
        assert_eq!(attempts.into_iter().collect::<Vec<_>>(), expected);
        // Structural bound, not a timing threshold: no full routing vector
        // (nor even its old allocation) survives in ANY per-attempt clone.
        for model in [&original_model, "fallback-0", "fallback-9999"] {
            let mut attempt = retained.clone();
            attempt.model = model.to_owned();
            assert!(attempt.fallback.is_empty());
            assert_eq!(attempt.fallback.capacity(), 0);
        }
        assert_ne!(
            request_fingerprint(&retained).unwrap(),
            original_fingerprint,
            "claim fingerprint must be captured before splitting routing data"
        );
        assert_eq!(
            features["fallback"], 20_001,
            "captured feature count stays original"
        );
    }

    #[test]
    fn claims_are_keyed_deterministic_and_change_with_the_key() {
        let request: ChatRequest = serde_json::from_value(serde_json::json!({
            "model": "m", "messages": [{"role": "user", "content": [{"type": "text", "text": "2+2?"}]}]
        }))
        .unwrap();
        let a = ClaimKey::new(&[1; 32]).unwrap();
        let b = ClaimKey::new(&[2; 32]).unwrap();
        let plain = request_fingerprint(&request).unwrap();
        let keyed = a.fingerprint(&request).unwrap();
        // The ledger's shape: 64 lowercase hex characters.
        for value in [&keyed, &a.idempotency_key("lesson-alice")] {
            assert_eq!(value.len(), 64);
            assert!(
                value
                    .bytes()
                    .all(|c| c.is_ascii_digit() || (b'a'..=b'f').contains(&c))
            );
        }
        assert_ne!(
            keyed, plain,
            "not the unkeyed SHA-256 a guess could confirm"
        );
        assert_eq!(keyed, a.fingerprint(&request).unwrap(), "a retry matches");
        assert_eq!(a.idempotency_key("k"), a.idempotency_key("k"));
        // Rotation: a different key derives different values — which is why
        // the form record names the key by id (crate::idempotency).
        assert_ne!(keyed, b.fingerprint(&request).unwrap());
        assert_ne!(a.idempotency_key("k"), b.idempotency_key("k"));
        assert_eq!(a.id().len(), 16);
        assert_eq!(a.id(), ClaimKey::new(&[1; 32]).unwrap().id());
        assert_ne!(a.id(), b.id());
        // The record's Redis key is its own domain: never a ledger value.
        assert_ne!(a.form_record("k"), a.idempotency_key("k"));
        assert_ne!(a.form_record("k"), b.form_record("k"));
        // Domain separation: a key equal to the request bytes does not
        // collide with the fingerprint.
        let body = String::from_utf8(canonical_request(&request).unwrap()).unwrap();
        assert_ne!(a.idempotency_key(&body), keyed);
        assert!(ClaimKey::new(&[0; 31]).is_err());
    }

    /// zuu#1225: the derivations are pinned to the values the deployed
    /// image computes (HMAC-SHA256, checked independently of this crate).
    /// The previous image writes the form record a keyed retry of its
    /// plain-form calls must find; a changed record key derivation would
    /// miss every one of them, and a changed key id would orphan every keyed
    /// record across the deploy — both silent double charges.
    #[test]
    fn claim_key_derivations_match_the_deployed_image() {
        let key = ClaimKey::new(&[7; 32]).unwrap();
        assert_eq!(
            key.form_record("lesson-for-alice"),
            "572c42adaf8e6a3ee439ae54b157aaa0de5306229468c63f8b3ca05dd394f7b0"
        );
        assert_eq!(
            key.idempotency_key("lesson-for-alice"),
            "a6eb1c5da24f66a4e5d1b5e2631a2ffc8833c0adbab9c84694ba4962339361d5"
        );
        assert_eq!(key.id(), "c3c7b9e3e45cf64d");
    }

    /// zuu#1132: the idempotency fingerprint is byte-identical to the
    /// pre-#1132 gateway's for the same request bytes, so a same-key retry
    /// spanning the deploy still matches. The hex digests below were computed
    /// by the gateway at 42acc57f (before #1132, when these fields were
    /// `serde_json::Value`s), as `sha256(serde_json::to_vec(&request))`.
    const PRE_1132_FINGERPRINTS: [(&str, &str); 4] = [
        (
            "27da765094dc01f3ce5ead06c8e368fdafc2c2151dcdc1dc331e3cd77f8aed6c",
            r#"{"model":"gpt-4.1-mini","messages":[{"role":"user","content":[{"type":"text","text":"hi"}]}],"max_output_tokens":64,"metadata":{"b":"2","a":"1"}}"#,
        ),
        (
            "5651c210b1ecc9febf3fbb8c7326dbcb35f32f8b4eb81119b732379c1fb20cf4",
            r#"{"model":"gpt-4.1-mini","messages":[{"role":"user","content":[{"type":"text","text":"hi"}]}],"tools":[{"name":"lookup","description":"d","parameters":{"type":"object","properties":{"zeta":{"type":"string","description":"z\u00e9 \"q\""},"alpha":{"type":"integer","minimum":-3,"maximum":18446744073709551615}},"required":["zeta","alpha"],"additionalProperties":false}}]}"#,
        ),
        (
            "985cc558408ea99d65536a56a1168f40f699d33c6816a2181b3c7967c54222e9",
            r#"{"model":"gpt-4.1-mini","stream":false,"messages":[{"role":"user","content":[{"type":"text","text":"JSON please"}]}],"response_format":{"type":"json_schema","json_schema":{"name":"activity_spec","strict":true,"schema":{"type":"object","properties":{"reasoning":{"type":"string"},"answer":{"type":"number","multipleOf":0.5},"Émoji🙂":{"enum":[null,true,1.25e3]}},"required":["reasoning","answer"],"additionalProperties":false,"x":1,"x":2}}}}"#,
        ),
        (
            "57d9dbeb5eb02691887dfc3de3b8d962b328982e12f61af3435fdd1b210c89ce",
            r#"{"model":"gpt-4.1-mini","messages":[{"role":"user","content":[{"type":"text","text":"JSON"}]}],"tools":[{"name":"b","parameters":{"type":"object","properties":{"q":{},"p":{"type":"array","items":{"z":1,"a":[{"y":0,"b":0}]}}}}},{"name":"a","parameters":{}}],"response_format":{"type":"json_object"}}"#,
        ),
    ];

    #[test]
    fn settlement_cap_parser_matches_the_raw_ledger_abi() {
        assert_eq!(
            settled_cap(&json!({"cap_remaining": 12_345})),
            Some(Some(Milli2z::new(12_345)))
        );
        // Raw NULL is intentionally ambiguous; only context resolution can
        // distinguish an uncapped first settle from a capped settle replay.
        assert_eq!(settled_cap(&json!({"cap_remaining": null})), Some(None));
        assert_eq!(
            settled_cap(&json!({"cap_remaining_milli_2z": 12_345})),
            None,
            "the gateway_context spelling is not the raw settle ABI"
        );
        assert_eq!(
            settled_cap(&json!({"cap_remaining": 9_007_199_254_740_992_u64})),
            None,
            "wire amounts above JavaScript's safe integer limit are not projected"
        );
        assert_eq!(settled_cap(&json!({})), None);
    }

    #[test]
    fn idempotency_fingerprints_are_unchanged_by_1132() {
        for (expected, body) in PRE_1132_FINGERPRINTS {
            let request: ChatRequest = serde_json::from_str(body).unwrap();
            assert_eq!(request_fingerprint(&request).unwrap(), expected, "{body}");
        }
        // Negative control: hashing the request as it is now serialized —
        // the caller's member order — changes every fingerprint whose
        // schemas were not already sorted, which is the deploy-spanning
        // `idempotency_conflict` the sort exists to prevent.
        for (index, (expected, body)) in PRE_1132_FINGERPRINTS.into_iter().enumerate() {
            let request: ChatRequest = serde_json::from_str(body).unwrap();
            let as_sent = serde_json::to_vec(&request).unwrap();
            let hex: String = ring::digest::digest(&ring::digest::SHA256, &as_sent)
                .as_ref()
                .iter()
                .map(|b| format!("{b:02x}"))
                .collect();
            // Only the first body carries no schema to reorder.
            assert_eq!(hex == expected, index == 0, "{body}");
        }
        // And a reordered schema is the same call for idempotency.
        let a: ChatRequest = serde_json::from_str(PRE_1132_FINGERPRINTS[2].1).unwrap();
        let mut b = a.clone();
        if let Some(f2z_ai_proto::ResponseFormat::JsonSchema { json_schema }) =
            &mut b.response_format
        {
            json_schema.schema = json_schema.schema.with_sorted_keys();
        }
        assert_ne!(a, b);
        assert_eq!(
            request_fingerprint(&a).unwrap(),
            request_fingerprint(&b).unwrap()
        );
    }

    /// The gateway links serde_json with `raw_value` (sqlx), under which a
    /// `Value` decodes serde_json's private raw-value member as the JSON text
    /// it holds. A schema carrying one must keep its pre-#1132 bytes, and so
    /// its fingerprint, too.
    #[test]
    fn a_raw_value_member_keeps_its_pre_1132_bytes() {
        let schema = r#"{"type":"object","default":{"$serde_json::private::RawValue":"{\"b\":1,\"a\":[2]}"}}"#;
        let ordered: f2z_ai_proto::OrderedJson = schema.parse().unwrap();
        let value: Value = serde_json::from_str(schema).unwrap();
        assert_eq!(
            value["default"],
            json!({"a": [2], "b": 1}),
            "raw_value is on"
        );
        assert_eq!(
            serde_json::to_vec(&ordered.with_sorted_keys()).unwrap(),
            serde_json::to_vec(&value).unwrap()
        );
    }
    #[test]
    fn malformed_final_amounts_never_become_a_public_charge() {
        let mut record = json!({"call_id":Uuid::now_v7(),"status":"settled","request":{"model":"m","requested_model":"m","provider":"p","catalog_version":1,"metadata":{}},"created_at":"2026-09-27T00:00:00Z","settled_at":"2026-09-27T00:00:01Z","settlement":{"hold_id":Uuid::now_v7(),"outcome":"settled","hold_milli_2z":1000,"priced_milli_2z":1000,"collected_milli_2z":1000,"shortfall_milli_2z":0,"applied_markup_bps":0}});
        assert!(project(&record, false).is_ok());
        record["settlement"]["priced_milli_2z"] = json!(0);
        record["settlement"]["collected_milli_2z"] = json!(0);
        assert!(project(&record, false).is_err());
        record["settlement"]["priced_milli_2z"] = json!(1000);
        record["settlement"]["collected_milli_2z"] = json!(900);
        record["settlement"]["shortfall_milli_2z"] = json!(100);
        assert!(project(&record, false).is_err());
    }

    #[test]
    fn stored_features_are_projected_only_in_their_exact_shape() {
        let features = json!({"response_format":"json_schema","response_format_strict":true,
            "response_format_schema_name":"activity_spec","response_format_schema_bytes":120,
            "tools":0,"max_output_tokens_strict":true,"stream":false,"fallback":0});
        let mut record = json!({"call_id":Uuid::now_v7(),"status":"streaming","request":{"model":"m","requested_model":"m","provider":"p","catalog_version":1,"metadata":{},"features":features},"created_at":"2026-10-05T00:00:00Z","settled_at":null});
        assert_eq!(project(&record, false).unwrap()["features"], features);
        // A record claimed without features (flag off, or an older call) has none.
        record["request"]
            .as_object_mut()
            .unwrap()
            .remove("features");
        assert!(project(&record, false).unwrap().get("features").is_none());
        // Anything else stored there is never forwarded.
        record["request"]["features"] = json!({"prompt":"leak"});
        assert!(project(&record, false).unwrap().get("features").is_none());
    }

    /// A `tracing` layer that keeps every event's message, for asserting
    /// that an operator-facing log line fires.
    #[derive(Clone, Default)]
    struct Captured(Arc<Mutex<Vec<String>>>);
    impl<S: tracing::Subscriber> tracing_subscriber::Layer<S> for Captured {
        fn on_event(
            &self,
            event: &tracing::Event<'_>,
            _ctx: tracing_subscriber::layer::Context<'_, S>,
        ) {
            struct Message(String);
            impl tracing::field::Visit for Message {
                fn record_debug(
                    &mut self,
                    field: &tracing::field::Field,
                    value: &dyn std::fmt::Debug,
                ) {
                    if field.name() == "message" {
                        self.0 = format!("{value:?}");
                    }
                }
            }
            let mut message = Message(String::new());
            event.record(&mut message);
            lock(&self.0).push(message.0);
        }
    }

    fn active_with(plan: Plan) -> Active {
        Active {
            identity: Identity::try_from(&Principal {
                sub: "11111111-1111-4111-8111-111111111111".into(),
                client_id: "c".into(),
                app_id: "22222222-2222-4222-8222-222222222222".into(),
                scope: "ai:invoke".into(),
                aep: 1,
                agen: 1,
                exp: u64::MAX,
                jti: "t".into(),
                child_directed: false,
            })
            .unwrap(),
            id: Uuid::now_v7(),
            plan: Mutex::new(Some(plan)),
            request_meta: json!({}),
            hold: Mutex::new(None),
            hold_id: Mutex::new(None),
            prior_attempts: Mutex::new(false),
            completion: Mutex::new(None),
            provider_started: Mutex::new(true),
            output_bytes: Mutex::new(0),
            accepted: Mutex::new(true),
            produced: Mutex::new(Produced::default()),
            final_record: Mutex::new(None),
        }
    }

    fn drained_outcome(partial: Option<Usage>) -> ProviderOutcome {
        ProviderOutcome {
            finish_reason: None,
            usage: UsageReport::Missing { partial },
            cache_write_1h_tokens: 0,
            failure: None,
            output_produced: false,
            accepted: true,
            tool_fragments: Vec::new(),
            function_tool_calls: 0,
            attempts: 1,
        }
    }

    #[tokio::test]
    async fn unpriced_hourly_finalize_persists_reported_and_interrupted_usage_without_settlement() {
        struct RecordingLedger {
            hold: Uuid,
            prior_hold: Uuid,
            operations: Mutex<Vec<Operation>>,
            durable_completion: Mutex<Option<Value>>,
        }
        #[async_trait]
        impl Ledger for RecordingLedger {
            async fn execute(&self, operation: &Operation) -> Result<Value, ledger::Failure> {
                lock(&self.operations).push(operation.clone());
                if let Operation::Complete {
                    completion,
                    no_hold,
                    ..
                } = operation
                {
                    assert!(!no_hold, "the admitted call has a hold");
                    *lock(&self.durable_completion) = Some(completion.clone());
                    Ok(json!({"status":"recorded","record":{
                        "status":"settling","attempts":[
                            {"hold_id":self.prior_hold,"attempt":1},
                            {"hold_id":self.hold,"attempt":2}]
                    }}))
                } else {
                    Err(ledger::Failure)
                }
            }
        }
        for reported in [true, false] {
            let catalog = priced(200_000);
            let model = catalog.catalog().models[0].clone();
            assert!(model.prices.cache_write_1h_nusd_per_mtok.is_none());
            let active = active_with(Plan {
                model,
                input: 135,
                input_exact: true,
                output: 72,
                reasoning_output: false,
                hold: Whole2z::new(1),
                markup: Bps::ZERO,
                margin: Bps(2000),
            });
            let hold = Uuid::now_v7();
            *lock(&active.hold) = Some(Operation::Hold {
                identity: active.identity,
                call: active.id,
                attempt: 2,
                amount_milli: 1000,
                model: "m".into(),
                rate_card: 1,
                catalog: "1".into(),
                consented_markup: 0,
                provider: "p".into(),
            });
            // Recover the hold from the durable Complete reply, as after a
            // lost hold response; do not seed active.hold_id.
            let usage = Usage {
                input_tokens: 40,
                cached_input_tokens: 5,
                cache_write_tokens: 3,
                cache_write_1h_tokens: 2,
                output_tokens: if reported { 7 } else { 0 },
                ..Usage::default()
            };
            let mut outcome = drained_outcome(Some(usage));
            if reported {
                outcome.usage = UsageReport::Reported(usage);
                outcome.finish_reason = Some(FinishReason::Stop);
            } else {
                // Partial input survived an interrupted stream after output.
                *lock(&active.output_bytes) = 1;
                outcome.failure = Some(crate::provider::ProviderFailure::new(
                    ErrorCode::ProviderError,
                    "truncated",
                    true,
                ));
            }
            let intent = completion(&active, Some(&outcome));
            assert_eq!(intent["usage"]["cache_write_tokens"], 3);
            assert_eq!(intent["usage"]["cache_write_1h_tokens"], 2);
            assert_eq!(
                intent["usage_source"],
                if reported { "provider" } else { "estimated" }
            );
            assert_eq!(intent["partial"], !reported);
            *lock(&active.completion) = Some(intent.clone());
            let ledger = RecordingLedger {
                hold,
                prior_hold: Uuid::now_v7(),
                operations: Mutex::new(Vec::new()),
                durable_completion: Mutex::new(None),
            };
            assert!(finalize(&ledger, &active).await.is_err());
            assert_eq!(*lock(&active.hold_id), Some(hold));
            assert_eq!(*lock(&ledger.durable_completion), Some(intent));
            let operations = lock(&ledger.operations);
            assert_eq!(
                operations.len(),
                1,
                "only durable Complete, no Settle or Release"
            );
            assert!(matches!(
                operations.first(),
                Some(Operation::Complete { .. })
            ));
            assert!(lock(&active.final_record).is_none());
        }
    }

    // metering.md §5.4's guard on the byte-bound settlement: a provider
    // without a tokeniser whose interrupted call settles at the byte bound
    // logs `estimated_input_byte_bound`; a tokenised model, or partial
    // counts from the provider, do not.
    #[test]
    fn a_byte_bound_settlement_without_partial_counts_is_logged() {
        use tracing_subscriber::layer::SubscriberExt;
        let catalog = priced(200_000);
        let model = catalog.catalog().models[0].clone();
        let plan = |exact: bool| Plan {
            model: model.clone(),
            input: 135,
            input_exact: exact,
            output: 100,
            reasoning_output: false,
            hold: Whole2z::new(1),
            markup: Bps(0),
            margin: Bps(2000),
        };
        let run = |exact: bool, partial: Option<Usage>| {
            let captured = Captured::default();
            let subscriber = tracing_subscriber::registry().with(captured.clone());
            let usage = tracing::subscriber::with_default(subscriber, || {
                estimated_usage(&active_with(plan(exact)), Some(&drained_outcome(partial)))
            })
            .unwrap();
            let fired = lock(&captured.0)
                .iter()
                .any(|m| m.contains("estimated_input_byte_bound"));
            (usage, fired)
        };
        let (usage, fired) = run(false, None);
        assert_eq!(usage.input_tokens, 135);
        assert!(fired, "the byte-bound settlement did not log");
        let (_, fired) = run(true, None);
        assert!(!fired, "a tokenised estimate logged the byte-bound line");
        let reported = Usage {
            input_tokens: 40,
            cached_input_tokens: 5,
            ..Usage::default()
        };
        let (usage, fired) = run(false, Some(reported));
        assert_eq!((usage.input_tokens, usage.cached_input_tokens), (40, 5));
        assert!(!fired, "provider counts settled it, yet it logged");
    }

    #[test]
    fn reasoning_missing_usage_uses_cap_and_keeps_partial_input_counts() {
        let catalog = priced(200_000);
        let mut model = catalog.catalog().models[0].clone();
        model.capabilities.reasoning = true;
        model.prices.cache_write_1h_nusd_per_mtok = Some(7000);
        let mut plan = Plan {
            model,
            input: 135,
            input_exact: true,
            output: 72,
            reasoning_output: true,
            hold: Whole2z::ZERO,
            markup: Bps(0),
            margin: Bps(2000),
        };
        plan.hold = plan.worst(plan.output).unwrap();
        let hold = plan.hold;
        let active = active_with(plan.clone());
        let partial = Usage {
            input_tokens: 40,
            cached_input_tokens: 5,
            cache_write_tokens: 3,
            cache_write_1h_tokens: 2,
            output_tokens: 0,
            ..Usage::default()
        };
        let usage = estimated_usage(&active, Some(&drained_outcome(Some(partial)))).unwrap();
        assert_eq!(usage.input_tokens, 40);
        assert_eq!(usage.cached_input_tokens, 5);
        assert_eq!(usage.cache_write_tokens, 3);
        assert_eq!(usage.cache_write_1h_tokens, 2);
        assert_eq!(usage.output_tokens, 72);
        assert_eq!(
            usage.reasoning_tokens, 0,
            "never fabricate an exact reasoning count"
        );
        let cost = metered_cost_nusd(&usage, &plan.model.prices).unwrap();
        let charged = price_nusd(cost, plan.margin, plan.markup, plan.model.min_charge_2z).unwrap();
        assert!(charged.total_2z().get() <= hold.get());
    }

    // free2z/zuu#1122: `max_output_tokens_strict` refuses instead of clamping.
    // ~100 output tokens per whole 2Z before margin, so a few 2Z of balance
    // is clamped well below the 1800 tokens AHA asks for.
    fn priced(context_window: u64) -> VerifiedCatalog {
        let now = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .unwrap()
            .as_secs();
        VerifiedCatalog::from_verified(
            serde_json::from_value(json!({
                "schema": 1, "version": 1, "issued_at": now - 60, "expires_at": now + 3600,
                "rate_card_version": 1, "platform_margin_bps": 2000,
                "models": [{
                    "id": "m", "provider": "p", "provider_model_id": "m-up",
                    "api_style": "openai_responses",
                    "prices": {"input_nusd_per_mtok": 1000, "cached_input_nusd_per_mtok": 100,
                               "cache_write_nusd_per_mtok": 1250,
                               "output_nusd_per_mtok": 100_000_000_000_u64,
                               "image_nusd": 0, "tool_call_nusd": 0},
                    "min_charge_2z": 1, "safety_factor_bps": 10000,
                    "context_window": context_window, "max_output_tokens": 8192,
                    "ttfb_timeout_ms": 10000, "enabled": true
                }]
            }))
            .unwrap(),
        )
        .unwrap()
    }
    fn ctx(available: u64, cap: Option<u64>) -> Context {
        ctx_markup(available, cap, 0, 0)
    }
    fn ctx_markup(available: u64, cap: Option<u64>, consented: u32, effective: u32) -> Context {
        Context::parse(json!({"status":"ok","available_milli_2z":available,
            "cap_remaining_milli_2z":cap,"debt_milli_2z":0,"open_holds":0,"frozen":false,
            "consented_markup_bps":consented,"effective_markup_bps":effective}))
        .unwrap()
    }
    fn ask(tokens: u64, strict: bool) -> ChatRequest {
        serde_json::from_value(json!({"model":"m","max_output_tokens":tokens,
            "max_output_tokens_strict":strict,
            "messages":[{"role":"user","content":[{"type":"text","text":"teach me"}]}]}))
        .unwrap()
    }
    fn strict_refusal(e: &ApiFailure, code: ErrorCode) {
        assert_eq!(e.code(), code.as_str(), "{e:?}");
        assert_eq!(
            e.detail_of("reason"),
            Some(&json!(crate::provider::STRICT_OUTPUT_REASON))
        );
    }

    #[test]
    fn strict_refuses_the_balance_clamp_that_the_default_applies() {
        let catalog = priced(200_000);
        let low = ctx(5_000, None);
        // Premise (the #1122 bug): by default the call is admitted, shorter.
        let clamped = plan(&ask(1800, false), &catalog, &low).unwrap();
        assert!(clamped.output < 1800, "{}", clamped.output);
        assert!(clamped.output > 0);
        // Strict: refused, with what it would have cost.
        let e = plan(&ask(1800, true), &catalog, &low).err().unwrap();
        strict_refusal(&e, ErrorCode::InsufficientBalance);
        assert_eq!(e.status().as_u16(), 402);
        let full = plan(&ask(1800, false), &catalog, &ctx(u64::from(u32::MAX), None)).unwrap();
        assert_eq!(e.detail_of("required_2z"), Some(&json!(full.hold.get())));
        assert_eq!(e.detail_of("max_output_tokens"), Some(&json!(1800)));
        assert_eq!(e.detail_of("available_milli_2z"), Some(&json!(5_000)));
        assert!(e.detail_of("cap_remaining_milli_2z").is_none());
    }

    #[test]
    fn strict_refuses_the_cap_clamp_as_cap_exceeded() {
        let e = plan(
            &ask(1800, true),
            &priced(200_000),
            &ctx(10_000_000, Some(5_000)),
        )
        .err()
        .unwrap();
        strict_refusal(&e, ErrorCode::CapExceeded);
        assert_eq!(e.detail_of("cap_remaining_milli_2z"), Some(&json!(5_000)));
    }

    #[test]
    fn strict_admits_exactly_the_affordable_boundary_at_the_full_limit() {
        let catalog = priced(200_000);
        let full = plan(&ask(1800, false), &catalog, &ctx(10_000_000, None)).unwrap();
        let exact = full.hold.to_milli().unwrap().get();
        let p = plan(&ask(1800, true), &catalog, &ctx(exact, None)).unwrap();
        assert_eq!((p.output, p.hold), (1800, full.hold));
        // One whole 2Z less and the same request no longer fits.
        let e = plan(&ask(1800, true), &catalog, &ctx(exact - 1000, None))
            .err()
            .unwrap();
        strict_refusal(&e, ErrorCode::InsufficientBalance);
    }

    #[test]
    fn strict_affordability_is_judged_at_the_consented_markup() {
        // The ledger applies min(consented, effective) at hold time, so an
        // approval between the context read and the hold can raise the price
        // up to the consented markup. A strict call that only fits at the
        // lower effective markup must be refused *before* the hold, never
        // held and then refused by the post-hold extension.
        let catalog = priced(200_000);
        let at_effective = plan(&ask(1800, false), &catalog, &ctx(u64::from(u32::MAX), None))
            .unwrap()
            .hold;
        let at_consented = plan(
            &ask(1800, false),
            &catalog,
            &ctx_markup(u64::from(u32::MAX), None, 5000, 5000),
        )
        .unwrap()
        .hold;
        assert!(at_consented > at_effective);
        let between = at_effective.to_milli().unwrap().get();
        let e = plan(
            &ask(1800, true),
            &catalog,
            &ctx_markup(between, None, 5000, 0),
        )
        .err()
        .unwrap();
        strict_refusal(&e, ErrorCode::InsufficientBalance);
        assert_eq!(e.detail_of("required_2z"), Some(&json!(at_consented.get())));
        // Enough for the consented worst case: admitted at the full limit and
        // held at that bound, so a raised applied markup needs no extension.
        let enough = at_consented.to_milli().unwrap().get();
        let p = plan(
            &ask(1800, true),
            &catalog,
            &ctx_markup(enough, None, 5000, 0),
        )
        .unwrap();
        assert_eq!((p.output, p.hold), (1800, at_consented));
        let mut applied = p.clone();
        applied.markup = Bps(5000);
        assert!(applied.worst(1800).unwrap() <= p.hold);
    }

    #[test]
    fn strict_refusals_carry_their_details_at_every_boundary() {
        // Not even one output token affordable.
        let e = plan(&ask(1800, true), &priced(200_000), &ctx(500, None))
            .err()
            .unwrap();
        strict_refusal(&e, ErrorCode::InsufficientBalance);
        assert!(e.detail_of("required_2z").is_some());
        // Input alone exceeds the window.
        let mut huge = ask(10, true);
        huge.messages[0].content = vec![ContentPart::Text {
            text: "x".repeat(9000),
        }];
        let e = plan(&huge, &priced(8192), &ctx(u64::from(u32::MAX), None))
            .err()
            .unwrap();
        strict_refusal(&e, ErrorCode::ContextLengthExceeded);
        assert_eq!(e.detail_of("max_output_tokens"), Some(&json!(10)));
        // Without strict, the same refusals keep their pre-#1122 shape.
        huge.max_output_tokens_strict = false;
        let e = plan(&huge, &priced(8192), &ctx(u64::from(u32::MAX), None))
            .err()
            .unwrap();
        assert!(e.detail_of("reason").is_none());
    }

    #[test]
    fn strict_refuses_the_model_and_window_clamps() {
        let catalog = priced(200_000);
        let rich = ctx(u64::from(u32::MAX), None);
        assert_eq!(
            plan(&ask(9000, false), &catalog, &rich).unwrap().output,
            8192
        );
        let e = plan(&ask(9000, true), &catalog, &rich).err().unwrap();
        strict_refusal(&e, ErrorCode::InvalidRequest);
        assert_eq!(e.detail_of("field"), Some(&json!("max_output_tokens")));
        assert_eq!(e.detail_of("model_max_output_tokens"), Some(&json!(8192)));

        // A long input leaves less than 1800 tokens of an 8192-token window.
        let narrow = priced(8192);
        let long = |tokens, strict| {
            let mut r = ask(tokens, strict);
            r.messages[0].content = vec![ContentPart::Text {
                text: "x".repeat(7000),
            }];
            r
        };
        let clamped = plan(&long(1800, false), &narrow, &rich).unwrap().output;
        assert!(clamped < 1800, "{clamped}");
        let e = plan(&long(1800, true), &narrow, &rich).err().unwrap();
        strict_refusal(&e, ErrorCode::ContextLengthExceeded);
        assert_eq!(e.detail_of("context_window"), Some(&json!(8192)));
        // The window it does leave is still usable strictly.
        assert_eq!(
            plan(&long(clamped, true), &narrow, &rich).unwrap().output,
            clamped
        );
    }

    // zuu#1151, design §3.5.4: a thinking budget must sit strictly below the
    // output cap after clamping, or the call is refused with the clamping
    // bound's code and `reason: "reasoning_budget"` — never lowered.
    fn thinking(context_window: u64) -> VerifiedCatalog {
        let mut catalog = serde_json::to_value(priced(context_window).catalog()).unwrap();
        let model = &mut catalog["models"][0];
        model["provider"] = json!("anthropic");
        model["api_style"] = json!("anthropic_messages");
        model["capabilities"] =
            json!({"reasoning": true, "reasoning_budget": true, "reasoning_effort": true});
        model["controls"] = json!({"effort_budgets": {"low": 1024, "high": 4096}});
        VerifiedCatalog::from_verified(serde_json::from_value(catalog).unwrap()).unwrap()
    }
    fn budgeted(tokens: u64, reasoning: serde_json::Value) -> ChatRequest {
        let mut request = serde_json::to_value(ask(tokens, false)).unwrap();
        request["reasoning"] = reasoning;
        serde_json::from_value(request).unwrap()
    }
    fn budget_refusal(e: &ApiFailure, code: ErrorCode, budget: u64) {
        assert_eq!(e.code(), code.as_str(), "{e:?}");
        assert_eq!(
            e.detail_of("reason"),
            Some(&json!(crate::provider::REASONING_BUDGET))
        );
        assert_eq!(
            e.detail_of("field"),
            Some(&json!("reasoning.budget_tokens"))
        );
        assert_eq!(e.detail_of("budget_tokens"), Some(&json!(budget)));
        assert!(is_terminal_refusal(e), "persisted as the key's answer");
    }

    #[test]
    fn a_thinking_budget_below_the_cap_is_admitted_and_marks_reasoning_output() {
        let rich = ctx(u64::from(u32::MAX), None);
        let p = plan(
            &budgeted(2048, json!({"budget_tokens": 1024})),
            &thinking(200_000),
            &rich,
        )
        .unwrap();
        assert_eq!(p.output, 2048);
        // An interrupted call without provider usage settles on the whole
        // output cap: hidden reasoning is never free.
        assert!(p.reasoning_output);
        // The effort table gives the same answer.
        let p = plan(
            &budgeted(2048, json!({"effort": "low"})),
            &thinking(200_000),
            &rich,
        )
        .unwrap();
        assert_eq!(p.output, 2048);
    }

    #[test]
    fn a_thinking_budget_at_or_above_the_clamped_cap_is_refused_with_its_bound() {
        let rich = ctx(u64::from(u32::MAX), None);
        // The request's own cap.
        let e = plan(
            &budgeted(2048, json!({"budget_tokens": 2048})),
            &thinking(200_000),
            &rich,
        )
        .err()
        .unwrap();
        budget_refusal(&e, ErrorCode::InvalidRequest, 2048);
        assert_eq!(e.detail_of("max_output_tokens"), Some(&json!(2048)));
        // The effort table's budget against the request's cap.
        let e = plan(
            &budgeted(4096, json!({"effort": "high"})),
            &thinking(200_000),
            &rich,
        )
        .err()
        .unwrap();
        budget_refusal(&e, ErrorCode::InvalidRequest, 4096);
        // Affordability: the default clamp would lower the cap below the
        // budget — refused as the balance, not silently shortened.
        let low = ctx(5_000, None);
        let clamped = plan(&ask(1800, false), &thinking(200_000), &low)
            .unwrap()
            .output;
        assert!(clamped < 1024, "{clamped}");
        let e = plan(
            &budgeted(1800, json!({"budget_tokens": 1024})),
            &thinking(200_000),
            &low,
        )
        .err()
        .unwrap();
        budget_refusal(&e, ErrorCode::InsufficientBalance, 1024);
        assert_eq!(e.detail_of("max_output_tokens"), Some(&json!(clamped)));
        // The app cap.
        let e = plan(
            &budgeted(1800, json!({"budget_tokens": 1024})),
            &thinking(200_000),
            &ctx(u64::from(u32::MAX), Some(5_000)),
        )
        .err()
        .unwrap();
        budget_refusal(&e, ErrorCode::CapExceeded, 1024);
        // The context window: a long input leaves less than the budget.
        let mut long = budgeted(8192, json!({"budget_tokens": 1024}));
        long.messages[0].content = vec![ContentPart::Text {
            text: "x".repeat(7500),
        }];
        let e = plan(&long, &thinking(8192), &rich).err().unwrap();
        budget_refusal(&e, ErrorCode::ContextLengthExceeded, 1024);
    }

    // Structured output (response_format): gated on the adapter and the
    // catalogue before any hold; the pricing formula does not move.
    fn styled(provider: &str, style: &str, structured: Option<bool>) -> VerifiedCatalog {
        let mut catalog = serde_json::to_value(priced(200_000).catalog()).unwrap();
        let model = &mut catalog["models"][0];
        model["provider"] = json!(provider);
        model["api_style"] = json!(style);
        if let Some(declared) = structured {
            model["capabilities"] = json!({"structured_output": declared});
        }
        VerifiedCatalog::from_verified(serde_json::from_value(catalog).unwrap()).unwrap()
    }
    fn formatted(format: Option<serde_json::Value>) -> ChatRequest {
        let mut request = json!({"model":"m","max_output_tokens":100,
            "messages":[{"role":"user","content":[{"type":"text","text":"make an activity"}]}]});
        if let Some(format) = format {
            request["response_format"] = format;
        }
        serde_json::from_value(request).unwrap()
    }
    fn activity_spec() -> serde_json::Value {
        json!({"type":"json_schema","json_schema":{"name":"activity_spec","strict":true,
            "schema":{"type":"object","properties":{"title":{"type":"string"}},
                      "required":["title"],"additionalProperties":false}}})
    }

    #[test]
    fn response_format_is_admitted_only_where_the_adapter_and_catalogue_allow() {
        let rich = ctx(u64::from(u32::MAX), None);
        for format in [activity_spec(), json!({"type":"json_object"})] {
            let request = formatted(Some(format.clone()));
            // gpt-4o tonight: an OpenAI Chat Completions model in a catalogue
            // that does not yet declare the capability.
            for (provider, style, declared, admitted) in [
                ("openai", "openai_chat", None, true),
                ("openai", "openai_chat", Some(true), true),
                ("openai", "openai_chat", Some(false), false),
                ("xai", "openai_chat", None, false),
                ("xai", "openai_chat", Some(true), true),
                ("openai", "openai_responses", Some(true), false),
                // Anthropic: a forced-tool translation, admitted only when
                // the catalogue declares the model (absence is not support).
                ("anthropic", "anthropic_messages", Some(true), true),
                ("anthropic", "anthropic_messages", None, false),
                ("anthropic", "anthropic_messages", Some(false), false),
            ] {
                let catalog = styled(provider, style, declared);
                let result = plan(&request, &catalog, &rich);
                assert_eq!(
                    result.is_ok(),
                    admitted,
                    "{provider}/{style}/{declared:?}: {format}"
                );
                if let Err(e) = result {
                    assert_eq!(e.code(), ErrorCode::InvalidRequest.as_str());
                    assert_eq!(e.status().as_u16(), 400);
                    assert_eq!(
                        e.detail_of("reason"),
                        Some(&json!(crate::provider::RESPONSE_FORMAT_UNSUPPORTED))
                    );
                    assert_eq!(e.detail_of("field"), Some(&json!("response_format")));
                }
                // Negative control: the same model takes the same call
                // without a response_format, so the refusal is the field's.
                plan(&formatted(None), &catalog, &rich).unwrap();
            }
        }
    }

    #[test]
    fn reasoning_effort_is_refused_before_any_hold_unless_signed() {
        let rich = ctx(u64::from(u32::MAX), None);
        let effort = |level: Option<&str>| -> ChatRequest {
            let mut request = json!({"model":"m","max_output_tokens":100,
                "messages":[{"role":"user","content":[{"type":"text","text":"think"}]}]});
            if let Some(level) = level {
                request["reasoning_effort"] = json!(level);
            }
            serde_json::from_value(request).unwrap()
        };
        let signed = |style: &str, declared: Option<bool>, levels: Option<serde_json::Value>| {
            let mut catalog =
                serde_json::to_value(styled("openai", style, None).catalog()).unwrap();
            if let Some(declared) = declared {
                catalog["models"][0]["capabilities"]["reasoning_effort"] = json!(declared);
            }
            if let Some(levels) = levels {
                catalog["models"][0]["controls"] = json!({"effort_levels": levels});
            }
            VerifiedCatalog::from_verified(serde_json::from_value(catalog).unwrap()).unwrap()
        };
        for (style, declared, levels, level, admitted) in [
            // gpt-4o tonight: nothing declared. Absence is never support.
            ("openai_chat", None, None, "low", false),
            ("openai_chat", Some(false), None, "low", false),
            ("openai_chat", Some(true), None, "minimal", true),
            ("openai_responses", Some(true), None, "high", true),
            ("openai_responses", None, None, "high", false),
            // Messages has no effort control, whatever is signed.
            ("anthropic_messages", Some(true), None, "low", false),
            // A signed list narrows; an unknown signed level is inert.
            (
                "openai_chat",
                Some(true),
                Some(json!(["low", "high", "xhigh"])),
                "high",
                true,
            ),
            (
                "openai_chat",
                Some(true),
                Some(json!(["low", "high", "xhigh"])),
                "medium",
                false,
            ),
            ("openai_chat", Some(true), Some(json!([])), "low", false),
            // The list only narrows a declared capability; it never grants.
            ("openai_chat", None, Some(json!(["low"])), "low", false),
        ] {
            let catalog = signed(style, declared, levels.clone());
            let result = plan(&effort(Some(level)), &catalog, &rich);
            assert_eq!(
                result.is_ok(),
                admitted,
                "{style}/{declared:?}/{levels:?}/{level}"
            );
            if let Err(e) = result {
                assert_eq!(e.code(), ErrorCode::InvalidRequest.as_str());
                assert_eq!(e.status().as_u16(), 400);
                assert_eq!(
                    e.detail_of("reason"),
                    Some(&json!(crate::provider::REASONING_EFFORT_UNSUPPORTED))
                );
                assert_eq!(e.detail_of("field"), Some(&json!("reasoning_effort")));
                // Persisted as the key's terminal answer, like the
                // response_format refusal.
                assert!(is_terminal_refusal(&e));
            }
            // Negative control: the same model takes the same call without
            // reasoning_effort, so the refusal is the field's — and effort
            // changes no bound: the admitted plan reserves exactly what the
            // plain one does.
            let plain = plan(&effort(None), &catalog, &rich).unwrap();
            if let Ok(with) = plan(&effort(Some(level)), &catalog, &rich) {
                assert_eq!(
                    (with.input, with.output, with.hold),
                    (plain.input, plain.output, plain.hold)
                );
            }
        }
    }

    #[test]
    fn tool_controls_are_refused_before_any_hold_where_they_cannot_be_expressed() {
        let rich = ctx(u64::from(u32::MAX), None);
        let tooled = |extra: serde_json::Value| -> ChatRequest {
            let mut request = json!({"model":"m","max_output_tokens":100,
                "messages":[{"role":"user","content":[{"type":"text","text":"go"}]}],
                "tools":[{"name":"lookup","parameters":{"type":"object"}}]});
            for (key, value) in extra.as_object().unwrap() {
                request[key] = value.clone();
            }
            serde_json::from_value(request).unwrap()
        };
        let with_tools = |provider: &str, style: &str| {
            let mut catalog =
                serde_json::to_value(styled(provider, style, Some(true)).catalog()).unwrap();
            catalog["models"][0]["capabilities"]["tools"] = json!(true);
            VerifiedCatalog::from_verified(serde_json::from_value(catalog).unwrap()).unwrap()
        };
        for (extra, field) in [
            (json!({"tool_choice":"required"}), "tool_choice"),
            (json!({"parallel_tool_calls":false}), "parallel_tool_calls"),
        ] {
            // No translation on the Responses adapter in this build.
            let catalog = with_tools("openai", "openai_responses");
            let e = plan(&tooled(extra.clone()), &catalog, &rich).err().unwrap();
            assert_eq!(e.status().as_u16(), 400);
            assert_eq!(
                e.detail_of("reason"),
                Some(&json!(crate::provider::TOOLS_UNSUPPORTED))
            );
            assert_eq!(e.detail_of("field"), Some(&json!(field)));
            // Persisted as the key's terminal answer, like the
            // response_format refusal.
            assert!(is_terminal_refusal(&e));
            // Negative control: the same tools, no control.
            plan(&tooled(json!({})), &catalog, &rich).unwrap();
            // Anthropic and Chat Completions (OpenAI, xAI) translate both.
            plan(
                &tooled(extra.clone()),
                &with_tools("anthropic", "anthropic_messages"),
                &rich,
            )
            .unwrap();
            for provider in ["openai", "xai"] {
                plan(
                    &tooled(extra.clone()),
                    &with_tools(provider, "openai_chat"),
                    &rich,
                )
                .unwrap();
            }
        }
        // Anthropic refuses a response_format beside tools: the forced format
        // tool would leave the caller's tools uncallable.
        let e = plan(
            &tooled(json!({"response_format":{"type":"json_object"}})),
            &with_tools("anthropic", "anthropic_messages"),
            &rich,
        )
        .err()
        .unwrap();
        assert_eq!(
            e.detail_of("reason"),
            Some(&json!(crate::provider::RESPONSE_FORMAT_UNSUPPORTED))
        );
        assert!(is_terminal_refusal(&e));
    }

    #[test]
    fn anthropic_tool_use_overhead_is_reserved_and_nothing_else_moves() {
        let rich = ctx(u64::from(u32::MAX), None);
        let anthropic = styled("anthropic", "anthropic_messages", Some(true));
        let chat = styled("openai", "openai_chat", Some(true));
        let format = formatted(Some(json!({"type":"json_object"})));
        // The same bytes: Anthropic's reservation is the overhead larger.
        let on_anthropic = plan(&format, &anthropic, &rich).unwrap();
        let on_chat = plan(&format, &chat, &rich).unwrap();
        assert_eq!(
            on_anthropic.input,
            on_chat.input + crate::provider::anthropic::TOOL_USE_OVERHEAD_TOKENS
        );
        assert!(on_anthropic.hold >= on_chat.hold);
        // Negative control: a request that sends no tools reserves exactly
        // what it did before, on Anthropic too.
        let plain = formatted(None);
        assert_eq!(
            plan(&plain, &anthropic, &rich).unwrap().input,
            plan(&plain, &chat, &rich).unwrap().input
        );
    }

    #[test]
    fn response_format_only_adds_its_own_bytes_to_the_input_reservation() {
        let catalog = styled("openai", "openai_chat", None);
        let rich = ctx(u64::from(u32::MAX), None);
        let plain_request = formatted(None);
        let plain = plan(&plain_request, &catalog, &rich).unwrap();
        // Unchanged for a request without the field: the pre-existing bound.
        let framed = serde_json::to_vec(&(&plain_request.messages, &plain_request.tools))
            .unwrap()
            .len() as u64;
        assert_eq!(plain.input, framed + 64);
        let request = formatted(Some(activity_spec()));
        let with = plan(&request, &catalog, &rich).unwrap();
        let schema_bytes = serde_json::to_vec(request.response_format.as_ref().unwrap())
            .unwrap()
            .len() as u64;
        // The safety factor is 1.0 here, so the delta is exactly the bytes.
        assert_eq!(with.input, plain.input + schema_bytes);
        assert_eq!(
            (with.output, with.markup, with.margin),
            (plain.output, plain.markup, plain.margin)
        );
        // Same price function: holding the larger input costs at least as
        // much, and the charge is still provider usage x signed prices.
        assert!(with.hold >= plain.hold);
    }
}
