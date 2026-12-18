//! OpenAI Responses (`POST /v1/responses`, `stream: true`).
//!
//! # Usage
//!
//! Reported once, on the terminal event's `response.usage`, and the terminal
//! event is one of **three**: `response.completed`, `response.incomplete`
//! (the output limit, or a content filter — `incomplete_details.reason`) and
//! `response.failed`. All three carry usage, and an adapter that treated only
//! `response.completed` as the end would lose the usage of every call that
//! reached its `out_cap` — the common case, since the gateway always sends
//! one.
//!
//! OpenAI's conventions, normalised to `f2z_ai_proto::Usage`'s disjoint
//! buckets:
//!
//! * `input_tokens` includes disjoint `input_tokens_details.cached_tokens`
//!   and `cache_write_tokens` subsets; ordinary input excludes both. Missing
//!   cache fields on legacy responses mean zero. See [prompt caching usage](https://developers.openai.com/api/docs/guides/prompt-caching#monitor-cache-performance).
//! * `output_tokens` **includes** `output_tokens_details.reasoning_tokens`,
//!   which is therefore the informational subset.
//! * A `null` usage is [`UsageReport::Missing`], never zero.
//!
//! Server-side tool calls billed per call (`web_search_call`,
//! `file_search_call` — zuu#1066) are billed per call and are not in `usage`; they are counted from the
//! response's output items into `usage.tool_calls`. v1 never enables one
//! (chat-api.md §2.1), so this count is `0` unless a provider starts calling
//! hosted tools unasked — in which case the call is billed, not hidden.
//!
//! # Content
//!
//! `response.output_text.delta` (and `response.refusal.delta`) → `delta`. A
//! `function_call` output item emits argument `tool_call_delta` fragments as
//! `response.function_call_arguments.delta` arrives, then one complete
//! `tool_call` from its `response.output_item.done`. A reasoning summary
//! (requested with `reasoning.summary: "auto"`) and raw reasoning text stream
//! as `reasoning_delta`; `encrypted_content` is not round-tripped yet.

use std::collections::BTreeMap;

use f2z_ai_proto::catalog::{ApiStyle, CatalogModel};
use f2z_ai_proto::chat::{
    ChatRequest, ContentPart, FinishReason, ReasoningSummary, Role, ToolCall, Usage,
};
use f2z_ai_proto::event::ToolCallDelta;
use f2z_ai_proto::{ErrorCode, OrderedJson};
use reqwest::header::{HeaderMap, HeaderValue};
use secrecy::{ExposeSecret as _, SecretString};
use serde_json::{Map, Value, json};

use super::sse::SseEvent;
use super::{
    Content, Ending, Malformed, Phase, Provider, ProviderFailure, Step, StreamParser, UsageReport,
    count, data_url, retryable_error_type,
};
use crate::error::ApiFailure;

/// Output item types that are provider-hosted tool invocations, billed per
/// call. `function_call` (and `custom_tool_call`) are the client's own tools.
///
/// Only the tools OpenAI bills **per call** (zuu#1066): web search and file
/// search. Code interpreter is billed per container session, image
/// generation in tokens, and MCP calls not at all by OpenAI — none of them
/// is a per-call `usage.tool_calls`.
const HOSTED_TOOL_ITEMS: [&str; 2] = ["web_search_call", "file_search_call"];

/// The OpenAI Responses adapter.
#[derive(Clone, Copy, Debug, Default)]
pub struct OpenAiResponses;

fn text_of(content: &[ContentPart]) -> String {
    let mut text = String::new();
    for part in content {
        if let ContentPart::Text { text: piece } = part {
            text.push_str(piece);
        }
    }
    text
}

/// `Authorization: Bearer <key>`, marked sensitive. Shared with Chat
/// Completions.
pub(crate) fn bearer(key: &SecretString) -> Result<HeaderMap, ApiFailure> {
    let mut value =
        HeaderValue::from_str(&format!("Bearer {}", key.expose_secret())).map_err(|_| {
            ApiFailure::new(ErrorCode::Internal, "a provider key is not a valid header")
                .detail("reason", "provider_key")
        })?;
    value.set_sensitive(true);
    let mut headers = HeaderMap::new();
    headers.insert(reqwest::header::AUTHORIZATION, value);
    Ok(headers)
}

impl Provider for OpenAiResponses {
    fn style(&self) -> ApiStyle {
        ApiStyle::OpenaiResponses
    }

    fn path(&self) -> &'static str {
        "/v1/responses"
    }

    fn headers(&self, key: &SecretString) -> Result<HeaderMap, ApiFailure> {
        bearer(key)
    }

    fn body(
        &self,
        request: &ChatRequest,
        model: &CatalogModel,
        max_output_tokens: u64,
    ) -> Result<OrderedJson, ApiFailure> {
        // `function_call_output` is text here, and an assistant turn carries
        // no image.
        // System/developer content is emitted through the text-only
        // `instructions` field below. Refuse images instead of dropping them.
        super::images_only_on(request, &[Role::User])?;
        // No `response_format` translation for this API yet: refused, never
        // dropped (an unconstrained answer billed as a structured one).
        super::no_response_format(request)?;
        // No tool_choice / parallel_tool_calls translation here yet: refused,
        // never dropped.
        super::check_tool_translation(request, model)?;
        // Effort and summary where the catalogue declares them; a budget has
        // no Responses member and is refused (zuu#1151).
        super::check_reasoning(request, model)?;
        let mut input = Vec::new();
        let mut instructions = Vec::new();
        for message in &request.messages {
            match message.role {
                Role::System | Role::Developer => {
                    instructions.push(text_of(&message.content));
                }
                Role::User => {
                    let content: Vec<Value> = message
                        .content
                        .iter()
                        .filter_map(|part| match part {
                            ContentPart::Text { text } => {
                                Some(json!({"type": "input_text", "text": text}))
                            }
                            ContentPart::Image { media_type, data } => Some(json!({
                                "type": "input_image", "image_url": data_url(media_type, data),
                            })),
                            // Only on an assistant turn (`chat::validate`).
                            ContentPart::Reasoning { .. } => None,
                        })
                        .collect();
                    input.push(json!({"role": "user", "content": content}));
                }
                Role::Assistant => {
                    let content: Vec<Value> = message
                        .content
                        .iter()
                        .filter_map(|part| match part {
                            ContentPart::Text { text } => {
                                Some(json!({"type": "output_text", "text": text}))
                            }
                            // An assistant turn carries no image.
                            ContentPart::Image { .. } => None,
                            // No OpenAI provider state is round-tripped in
                            // this build (`encrypted_content` is a follow-up,
                            // zuu#1151): an earlier turn's reasoning is not
                            // sent back, as before reasoning parts existed.
                            ContentPart::Reasoning { .. } => None,
                        })
                        .collect();
                    if !content.is_empty() {
                        input.push(json!({"role": "assistant", "content": content}));
                    }
                    for call in &message.tool_calls {
                        input.push(json!({
                            "type": "function_call", "call_id": call.id,
                            "name": call.name, "arguments": call.arguments,
                        }));
                    }
                }
                Role::Tool => {
                    let mut output = String::new();
                    for part in &message.content {
                        if let ContentPart::Text { text } = part {
                            output.push_str(text);
                        }
                    }
                    input.push(json!({
                        "type": "function_call_output",
                        "call_id": message.tool_call_id, "output": output,
                    }));
                }
            }
        }
        let mut body = Map::new();
        body.insert("model".into(), json!(model.provider_model_id));
        // Signed prices describe standard processing; omission would select
        // the OpenAI project's mutable default (including premium tiers).
        if model.provider == "openai" {
            body.insert("service_tier".into(), json!("default"));
        }
        body.insert("input".into(), Value::Array(input));
        if !instructions.is_empty() {
            body.insert("instructions".into(), json!(instructions.join("\n\n")));
        }
        body.insert("max_output_tokens".into(), json!(max_output_tokens));
        body.insert("stream".into(), json!(true));
        // The gateway keeps no completions (chat-api.md §7); neither should
        // the provider on its behalf.
        body.insert("store".into(), json!(false));
        // Responses nests it: `reasoning: {"effort": …, "summary": "auto"}`.
        // Each member only when set; `summary: "none"` is the provider's
        // default (no summary) and sends nothing.
        let mut reasoning = Map::new();
        if let Some(effort) = request.effort() {
            reasoning.insert("effort".into(), json!(effort.as_str()));
        }
        if request.reasoning.and_then(|r| r.summary) == Some(ReasoningSummary::Auto) {
            reasoning.insert("summary".into(), json!("auto"));
        }
        if !reasoning.is_empty() {
            body.insert("reasoning".into(), Value::Object(reasoning));
        }
        let mut caller = Vec::new();
        if !request.tools.is_empty() {
            caller.push((
                "tools",
                OrderedJson::array(request.tools.iter().map(|tool| {
                    let mut t = vec![("type", OrderedJson::from("function"))];
                    t.extend(super::tool_members(tool, "parameters"));
                    // Responses normalises schemas to strict mode unless told
                    // not to; Chat Completions and Anthropic do not. The
                    // unified API has no strict option, so the schema means
                    // the same thing on every provider.
                    t.push(("strict", OrderedJson::from(false)));
                    OrderedJson::object(t)
                })),
            ));
        }
        super::sampling::insert(&mut body, request, model)?;
        Ok(super::ordered_body(body, caller))
    }

    fn parser(&self) -> Box<dyn StreamParser> {
        Box::new(Parser::default())
    }
}

#[derive(Debug, Default)]
struct Parser {
    /// An `error` event arrived. OpenAI may still send `response.failed`
    /// (with usage) after it, so the stream is read on to its end.
    error: Option<ProviderFailure>,
    hosted_tool_calls: u64,
    function_calls: u64,
    pending_functions: BTreeMap<u64, PendingFunction>,
    pending_bytes: usize,
    terminal: Option<Terminal>,
}

#[derive(Debug, Default)]
struct PendingFunction {
    id: String,
    name: String,
    arguments: String,
}

#[derive(Debug)]
struct Terminal {
    finish_reason: Option<FinishReason>,
    usage: Option<Usage>,
    hosted_tool_calls: Option<u64>,
    failure: Option<ProviderFailure>,
}

fn usage_of(response: &Value) -> Result<Option<Usage>, Malformed> {
    let Some(usage) = response.get("usage").filter(|u| !u.is_null()) else {
        return Ok(None);
    };
    let input = count(usage.get("input_tokens"), "usage.input_tokens")?
        .ok_or(Malformed("usage without input_tokens"))?;
    let output = count(usage.get("output_tokens"), "usage.output_tokens")?
        .ok_or(Malformed("usage without output_tokens"))?;
    let cached = count(
        usage
            .get("input_tokens_details")
            .and_then(|d| d.get("cached_tokens")),
        "usage.input_tokens_details.cached_tokens",
    )?
    .unwrap_or(0);
    let written = count(
        usage
            .get("input_tokens_details")
            .and_then(|d| d.get("cache_write_tokens")),
        "usage.input_tokens_details.cache_write_tokens",
    )?
    .unwrap_or(0);
    // Both cache counts are disjoint subsets of the provider's total input.
    // Chained subtraction also rejects a sum that would overflow u64.
    let ordinary = input
        .checked_sub(cached)
        .and_then(|rest| rest.checked_sub(written))
        .ok_or(Malformed("cache token subsets exceed input total"))?;
    let reasoning = count(
        usage
            .get("output_tokens_details")
            .and_then(|d| d.get("reasoning_tokens")),
        "usage.output_tokens_details.reasoning_tokens",
    )?
    .unwrap_or(0);
    if cached > input || reasoning > output {
        // A subset larger than its whole: the arithmetic below would invent
        // or lose tokens.
        return Err(Malformed("usage subset exceeds its total"));
    }
    Ok(Some(Usage {
        cache_write_1h_tokens: 0,
        input_tokens: ordinary,
        cached_input_tokens: cached,
        cache_write_tokens: written,
        output_tokens: output,
        reasoning_tokens: reasoning,
        images: 0,
        tool_calls: 0,
    }))
}

fn hosted_calls_in(response: &Value) -> Option<u64> {
    let output = response.get("output")?.as_array()?;
    Some(
        output
            .iter()
            .filter(|item| {
                item.get("type")
                    .and_then(Value::as_str)
                    .is_some_and(|t| HOSTED_TOOL_ITEMS.contains(&t))
            })
            .fold(0u64, |n, _| n.saturating_add(1)),
    )
}

impl StreamParser for Parser {
    fn feed(&mut self, event: &SseEvent, out: &mut Vec<Content>) -> Result<Step, Malformed> {
        if event.data.is_empty() {
            return Ok(Step::Continue);
        }
        let data: Value =
            serde_json::from_str(&event.data).map_err(|_| Malformed("event data is not JSON"))?;
        let kind = data
            .get("type")
            .and_then(Value::as_str)
            .unwrap_or(event.event.as_str());
        match kind {
            // A refusal is the model's answer, shown like any other text;
            // the turn still ends in one of the three terminal events.
            "response.output_text.delta" | "response.refusal.delta" => {
                if let Some(probs) = data.get("logprobs").filter(|v| !v.is_null()) {
                    out.push(Content::Logprobs(probs.clone()));
                }
                let text = data
                    .get("delta")
                    .and_then(Value::as_str)
                    .ok_or(Malformed("delta"))?;
                if !text.is_empty() {
                    out.push(Content::Text(text.to_owned()));
                }
            }
            // The reasoning summary a request asked for, and the raw
            // reasoning text of a model that streams it: `reasoning_delta`
            // (zuu#1151). Billed inside `output_tokens` either way.
            "response.reasoning_summary_text.delta" | "response.reasoning_text.delta" => {
                let text = data
                    .get("delta")
                    .and_then(Value::as_str)
                    .ok_or(Malformed("reasoning delta"))?;
                if !text.is_empty() {
                    out.push(Content::Reasoning {
                        text: text.to_owned(),
                        state: None,
                    });
                }
            }
            "response.output_item.added" => {
                let output_index = data
                    .get("output_index")
                    .and_then(Value::as_u64)
                    .ok_or(Malformed("output_item.added output_index"))?;
                let item = data
                    .get("item")
                    .ok_or(Malformed("output_item.added item"))?;
                if item.get("type").and_then(Value::as_str) == Some("function_call") {
                    if !self.pending_functions.contains_key(&output_index)
                        && self.pending_functions.len() >= super::MAX_PENDING_TOOLS
                    {
                        return Err(Malformed("too many pending tool calls"));
                    }
                    let field = |key: &str| item.get(key).and_then(Value::as_str);
                    let function = self.pending_functions.entry(output_index).or_default();
                    function.id = field("call_id")
                        .ok_or(Malformed("function_call call_id"))?
                        .to_owned();
                    function.name = field("name")
                        .ok_or(Malformed("function_call name"))?
                        .to_owned();
                    out.push(Content::ToolCallDelta(ToolCallDelta {
                        index: u32::try_from(output_index)
                            .map_err(|_| Malformed("tool call index out of range"))?,
                        id: Some(function.id.clone()),
                        name: Some(function.name.clone()),
                        arguments: String::new(),
                    }));
                }
            }
            "response.function_call_arguments.delta" => {
                let output_index = data
                    .get("output_index")
                    .and_then(Value::as_u64)
                    .ok_or(Malformed("function_call_arguments.delta output_index"))?;
                let part = data
                    .get("delta")
                    .and_then(Value::as_str)
                    .ok_or(Malformed("function_call_arguments.delta delta"))?;
                if !self.pending_functions.contains_key(&output_index)
                    && self.pending_functions.len() >= super::MAX_PENDING_TOOLS
                {
                    return Err(Malformed("too many pending tool calls"));
                }
                let function = self.pending_functions.entry(output_index).or_default();
                self.pending_bytes = self.pending_bytes.saturating_add(part.len());
                if self.pending_bytes > super::MAX_PENDING_TOOL_BYTES {
                    return Err(Malformed("tool call arguments too large"));
                }
                function.arguments.push_str(part);
                if !part.is_empty() {
                    out.push(Content::ToolCallDelta(ToolCallDelta {
                        index: u32::try_from(output_index)
                            .map_err(|_| Malformed("tool call index out of range"))?,
                        id: None,
                        name: None,
                        arguments: part.to_owned(),
                    }));
                }
            }
            "response.output_item.done" => {
                let item = data.get("item").ok_or(Malformed("output_item.done item"))?;
                match item.get("type").and_then(Value::as_str) {
                    Some("function_call") => {
                        self.function_calls = self.function_calls.saturating_add(1);
                        if let Some(output_index) = data.get("output_index").and_then(Value::as_u64)
                            && let Some(function) = self.pending_functions.remove(&output_index)
                        {
                            self.pending_bytes =
                                self.pending_bytes.saturating_sub(function.arguments.len());
                        }
                        let field =
                            |k: &str| item.get(k).and_then(Value::as_str).map(str::to_owned);
                        out.push(Content::ToolCall(ToolCall {
                            id: field("call_id").ok_or(Malformed("function_call call_id"))?,
                            name: field("name").ok_or(Malformed("function_call name"))?,
                            arguments: field("arguments").unwrap_or_default(),
                        }));
                    }
                    Some(t) if HOSTED_TOOL_ITEMS.contains(&t) => {
                        self.hosted_tool_calls = self.hosted_tool_calls.saturating_add(1);
                    }
                    _ => {}
                }
            }
            "response.completed" | "response.incomplete" | "response.failed" => {
                let response = data
                    .get("response")
                    .ok_or(Malformed("terminal without response"))?;
                let (finish_reason, failure) = match kind {
                    // Responses has no separate stop reason for a turn that
                    // ended in function calls; the output items say so.
                    "response.completed" if self.function_calls > 0 => {
                        (Some(FinishReason::ToolCalls), None)
                    }
                    "response.completed" => (Some(FinishReason::Stop), None),
                    "response.incomplete" => {
                        let reason = response
                            .get("incomplete_details")
                            .and_then(|d| d.get("reason"))
                            .and_then(Value::as_str);
                        let finish = if reason == Some("content_filter") {
                            FinishReason::ContentFilter
                        } else {
                            // `max_output_tokens`, and any reason newer than
                            // this adapter: the output was cut short.
                            FinishReason::Length
                        };
                        (Some(finish), None)
                    }
                    _ => {
                        let code = response
                            .get("error")
                            .and_then(|e| e.get("code"))
                            .and_then(Value::as_str)
                            .unwrap_or_default();
                        (
                            None,
                            Some(ProviderFailure {
                                code: ErrorCode::ProviderError,
                                reason: "stream_error",
                                status: None,
                                retryable: retryable_error_type(code),
                                retry_after: None,
                                phase: Phase::BeforeContent,
                            }),
                        )
                    }
                };
                self.terminal = Some(Terminal {
                    finish_reason,
                    usage: usage_of(response)?,
                    hosted_tool_calls: hosted_calls_in(response),
                    failure,
                });
                return Ok(Step::Terminal);
            }
            "error" => {
                let code = data.get("code").and_then(Value::as_str).unwrap_or_default();
                self.error = Some(ProviderFailure::new(
                    ErrorCode::ProviderError,
                    "stream_error",
                    retryable_error_type(code),
                ));
                // Not terminal: a `response.failed` carrying the usage may
                // follow, and the body's end is the end.
            }
            _ => {}
        }
        Ok(Step::Continue)
    }

    fn end(&mut self, _terminal: bool) -> Ending {
        let Some(mut terminal) = self.terminal.take() else {
            return Ending {
                finish_reason: None,
                usage: UsageReport::Missing { partial: None },
                cache_write_1h_tokens: 0,
                failure: Some(self.error.take().unwrap_or_else(|| {
                    ProviderFailure::new(ErrorCode::ProviderError, "truncated", true)
                })),
            };
        };
        if terminal.failure.is_none()
            && let Some(error) = self.error.take()
        {
            terminal.failure = Some(error);
            terminal.finish_reason = None;
        }
        let hosted = terminal.hosted_tool_calls.unwrap_or(self.hosted_tool_calls);
        Ending {
            finish_reason: terminal.finish_reason,
            usage: match terminal.usage {
                Some(usage) => UsageReport::Reported(Usage {
                    tool_calls: hosted,
                    ..usage
                }),
                None => UsageReport::Missing { partial: None },
            },
            cache_write_1h_tokens: 0,
            failure: terminal.failure,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn feed(p: &mut Parser, data: Value) -> Result<Step, Malformed> {
        let mut out = Vec::new();
        p.feed(
            &SseEvent {
                event: String::new(),
                data: data.to_string(),
            },
            &mut out,
        )
    }

    #[test]
    fn an_interrupted_function_call_keeps_its_name_and_argument_deltas() {
        let mut parser = Parser::default();
        let mut content = Vec::new();
        for data in [
            json!({"type":"response.output_item.added","output_index":2,
                "item":{"type":"function_call","call_id":"call_2","name":"lookup","arguments":""}}),
            json!({"type":"response.function_call_arguments.delta","output_index":2,"delta":"{\"query\":"}),
            json!({"type":"response.function_call_arguments.delta","output_index":2,"delta":"\"harbor\""}),
        ] {
            parser
                .feed(
                    &SseEvent {
                        event: String::new(),
                        data: data.to_string(),
                    },
                    &mut content,
                )
                .unwrap();
        }
        let ending = parser.end(false);
        assert_eq!(
            ending.failure.as_ref().map(|failure| failure.reason),
            Some("truncated")
        );
        let fragments: Vec<ToolCallDelta> = content
            .iter()
            .filter_map(|item| match item {
                Content::ToolCallDelta(fragment) => Some(fragment.clone()),
                _ => None,
            })
            .collect();
        assert_eq!(fragments.len(), 3);
        assert_eq!(fragments[0].index, 2);
        assert_eq!(fragments[0].id.as_deref(), Some("call_2"));
        assert_eq!(fragments[0].name.as_deref(), Some("lookup"));
        assert_eq!(
            fragments
                .iter()
                .map(|fragment| fragment.arguments.as_str())
                .collect::<String>(),
            "{\"query\":\"harbor\""
        );
        assert!(
            !content
                .iter()
                .any(|item| matches!(item, Content::ToolCall(_)))
        );
    }

    #[test]
    fn cache_writes_are_exclusive_and_charge_at_the_write_rate() {
        // Official wire fields; input is ordinary + cache reads + cache writes.
        let wire = json!({"input_tokens":100,"output_tokens":4,
            "input_tokens_details":{"cached_tokens":20,"cache_write_tokens":30}});
        let usage = usage_of(&json!({"usage": wire})).unwrap().unwrap();
        assert_eq!(
            (
                usage.input_tokens,
                usage.cached_input_tokens,
                usage.cache_write_tokens
            ),
            (50, 20, 30)
        );
        let prices = f2z_ai_proto::pricing::ModelPrices {
            input_nusd_per_mtok: 2_000_000_000,
            cached_input_nusd_per_mtok: 200_000_000,
            cache_write_nusd_per_mtok: 2_500_000_000,
            output_nusd_per_mtok: 10_000_000_000,
            ..Default::default()
        };
        assert_eq!(
            f2z_ai_proto::pricing::metered_cost_nusd(&usage, &prices)
                .unwrap()
                .get(),
            219_000
        );
    }

    #[test]
    fn impossible_or_malformed_cache_writes_are_rejected() {
        for (input, cached, written) in [
            (100_u64, 20_u64, json!(81)),
            (100, 0, json!(101)),
            (u64::MAX, u64::MAX, json!(1)),
            (100, 0, json!(-1)),
            (100, 0, json!(1.5)),
            (100, 0, json!("30")),
        ] {
            let wire = json!({"input_tokens":input,"output_tokens":4,
                "input_tokens_details":{"cached_tokens":cached,"cache_write_tokens":written}});
            assert!(
                usage_of(&json!({"usage": wire})).is_err(),
                "accepted invalid cache usage: {wire}"
            );
        }
    }

    #[test]
    fn incomplete_is_a_terminal_with_usage() {
        let mut p = Parser::default();
        let step = feed(
            &mut p,
            json!({"type":"response.incomplete","response":{
                "status":"incomplete","incomplete_details":{"reason":"max_output_tokens"},
                "output":[],
                "usage":{"input_tokens":50,"input_tokens_details":{"cached_tokens":20},
                         "output_tokens":30,"output_tokens_details":{"reasoning_tokens":12}}}}),
        )
        .unwrap();
        assert_eq!(step, Step::Terminal);
        let end = p.end(true);
        assert_eq!(end.finish_reason, Some(FinishReason::Length));
        assert_eq!(
            end.usage,
            UsageReport::Reported(Usage {
                input_tokens: 30,
                cached_input_tokens: 20,
                output_tokens: 30,
                reasoning_tokens: 12,
                ..Usage::default()
            })
        );
    }

    #[test]
    fn a_null_usage_is_missing_and_a_subset_above_its_total_is_malformed() {
        let mut p = Parser::default();
        feed(
            &mut p,
            json!({"type":"response.completed","response":{"usage":null}}),
        )
        .unwrap();
        assert_eq!(p.end(true).usage, UsageReport::Missing { partial: None });

        let mut p = Parser::default();
        let bad = feed(
            &mut p,
            json!({"type":"response.completed","response":{"usage":{
                "input_tokens":5,"input_tokens_details":{"cached_tokens":6},"output_tokens":1}}}),
        );
        assert!(bad.is_err());
    }

    #[test]
    fn an_error_event_does_not_end_the_read_and_a_later_failed_keeps_its_usage() {
        let mut p = Parser::default();
        let step = feed(
            &mut p,
            json!({"type":"error","code":"server_error","message":"x"}),
        )
        .unwrap();
        assert_eq!(step, Step::Continue);
        feed(
            &mut p,
            json!({"type":"response.failed","response":{"error":{"code":"server_error"},
                   "usage":{"input_tokens":10,"output_tokens":4}}}),
        )
        .unwrap();
        let end = p.end(true);
        assert!(end.failure.is_some());
        assert_eq!(end.usage.reported().map(|u| u.output_tokens), Some(4));

        let mut p = Parser::default();
        feed(&mut p, json!({"type":"error","code":"server_error"})).unwrap();
        let end = p.end(false);
        assert_eq!(end.failure.map(|f| f.reason), Some("stream_error"));
        assert_eq!(end.usage, UsageReport::Missing { partial: None });
    }

    #[test]
    fn hosted_tool_items_are_billed_calls() {
        let mut p = Parser::default();
        feed(
            &mut p,
            json!({"type":"response.completed","response":{
                "output":[{"type":"web_search_call"},{"type":"function_call"},{"type":"message"},
                          {"type":"file_search_call"},{"type":"mcp_call"},{"type":"image_generation_call"},
                          {"type":"code_interpreter_call"}],
                "usage":{"input_tokens":1,"output_tokens":1}}}),
        )
        .unwrap();
        assert_eq!(p.end(true).usage.reported().map(|u| u.tool_calls), Some(2));
    }
}
