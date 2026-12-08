//! Provider shadow layer (R3): the four wire protocols, normalized.

use serde_json::{json, Map, Value};
use std::collections::BTreeMap;
use std::path::Path;

fn as_int(value: Option<&Value>) -> i64 {
    match value {
        Some(Value::Number(number)) => number
            .as_i64()
            .or_else(|| number.as_f64().map(|value| value.trunc() as i64))
            .unwrap_or(0)
            .max(0),
        Some(Value::String(text)) => text
            .trim()
            .parse::<i64>()
            .map(|value| value.max(0))
            .unwrap_or(0),
        _ => 0,
    }
}

fn cost_value(raw: &Value) -> Option<f64> {
    let mut candidates: Vec<&Value> = Vec::new();
    if let Some(extra) = raw.get("opencode").and_then(Value::as_object) {
        if let Some(cost) = extra.get("list_cost") {
            candidates.push(cost);
        }
    }
    for key in ["cost", "total_cost", "cost_usd"] {
        if let Some(cost) = raw.get(key) {
            candidates.push(cost);
        }
    }
    for candidate in candidates {
        if let Some(value) = candidate.as_f64() {
            return Some(value);
        }
        if let Some(text) = candidate.as_str() {
            if let Ok(value) = text.parse::<f64>() {
                return Some(value);
            }
        }
    }
    None
}

fn merge_usage(target: &mut Map<String, Value>, raw: Option<&Value>) {
    let Some(Value::Object(source)) = raw else {
        return;
    };
    for (key, value) in source {
        match value {
            Value::Number(_) => {
                target.insert(key.clone(), value.clone());
            }
            Value::Object(_) => {
                let is_object = target.get(key).map(Value::is_object).unwrap_or(false);
                if is_object {
                    if let Some(existing) = target.get_mut(key).and_then(Value::as_object_mut) {
                        merge_usage(existing, Some(value));
                    }
                } else {
                    target.insert(key.clone(), value.clone());
                }
            }
            _ => {}
        }
    }
}

fn openai_usage_row(raw: &Value) -> Value {
    let prompt = as_int(raw.get("prompt_tokens"));
    let completion = as_int(raw.get("completion_tokens"));
    let mut total = as_int(raw.get("total_tokens"));
    if total == 0 {
        total = prompt + completion;
    }
    let mut cached = raw
        .get("prompt_tokens_details")
        .and_then(|details| details.get("cached_tokens"))
        .map(|value| as_int(Some(value)))
        .unwrap_or(0);
    if cached == 0 {
        cached = as_int(raw.get("cache_read_input_tokens"));
    }
    let cache_write = as_int(raw.get("cache_creation_input_tokens"));
    json!({
        "type": "usage",
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "total_tokens": total,
        "cached_tokens": cached,
        "cache_write_tokens": cache_write,
        "cost_usd": cost_value(raw),
    })
}

fn anthropic_usage_row(raw: &Map<String, Value>) -> Value {
    let value = Value::Object(raw.clone());
    let prompt = as_int(value.get("input_tokens"));
    let completion = as_int(value.get("output_tokens"));
    let mut total = as_int(value.get("total_tokens"));
    if total == 0 {
        total = prompt + completion;
    }
    json!({
        "type": "usage",
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "total_tokens": total,
        "cached_tokens": as_int(value.get("cache_read_input_tokens")),
        "cache_write_tokens": as_int(value.get("cache_creation_input_tokens")),
        "cost_usd": cost_value(&value),
    })
}

fn responses_usage_row(raw: &Map<String, Value>) -> Value {
    let value = Value::Object(raw.clone());
    let prompt = as_int(value.get("input_tokens"));
    let completion = as_int(value.get("output_tokens"));
    let mut total = as_int(value.get("total_tokens"));
    if total == 0 {
        total = prompt + completion;
    }
    let details = value.get("input_tokens_details");
    json!({
        "type": "usage",
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "total_tokens": total,
        "cached_tokens": details
            .and_then(|details| details.get("cached_tokens"))
            .map(|value| as_int(Some(value)))
            .unwrap_or(0),
        "cache_write_tokens": details
            .and_then(|details| details.get("cache_write_tokens"))
            .map(|value| as_int(Some(value)))
            .unwrap_or(0),
        "cost_usd": cost_value(&value),
    })
}

fn google_usage_row(raw: &Map<String, Value>) -> Value {
    let value = Value::Object(raw.clone());
    let prompt = as_int(value.get("promptTokenCount"));
    let completion = as_int(value.get("candidatesTokenCount"));
    let mut total = as_int(value.get("totalTokenCount"));
    if total == 0 {
        total = prompt + completion;
    }
    json!({
        "type": "usage",
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "total_tokens": total,
        "cached_tokens": as_int(value.get("cachedContentTokenCount")),
        "cache_write_tokens": 0,
        "cost_usd": cost_value(&value),
    })
}

fn sse_chunks(stream: &str) -> Result<Vec<Value>, String> {
    let mut chunks = Vec::new();
    for line in stream.lines() {
        if line.is_empty() || line.starts_with(':') {
            continue;
        }
        let Some(rest) = line.strip_prefix("data:") else {
            continue;
        };
        let data = rest.trim();
        if data == "[DONE]" {
            break;
        }
        let chunk: Value =
            serde_json::from_str(data).map_err(|error| format!("malformed chunk: {error}"))?;
        if chunk.is_object() {
            chunks.push(chunk);
        }
    }
    Ok(chunks)
}

fn tool_delta(index: i64, id: &str, name: &str, arguments: &str) -> Value {
    json!({
        "type": "tool_delta",
        "index": index,
        "id": if id.is_empty() { Value::Null } else { Value::String(id.to_string()) },
        "name": if name.is_empty() { Value::Null } else { Value::String(name.to_string()) },
        "arguments": arguments,
    })
}

fn done_row(
    finish_reason: Option<String>,
    model: Option<String>,
    tool_parts: &BTreeMap<i64, (String, String, String)>,
) -> Value {
    let calls: Vec<Value> = tool_parts
        .iter()
        .filter(|(_, (_, name, _))| !name.is_empty())
        .map(|(index, (id, name, arguments))| {
            let call_id = if id.is_empty() {
                format!("call_{index}")
            } else {
                id.clone()
            };
            json!({"id": call_id, "name": name, "arguments": arguments})
        })
        .collect();
    json!({
        "type": "done",
        "finish_reason": finish_reason,
        "model": model,
        "tool_calls": calls,
    })
}

fn has_calls(tool_parts: &BTreeMap<i64, (String, String, String)>) -> bool {
    tool_parts.iter().any(|(_, (_, name, _))| !name.is_empty())
}

fn parse_openai(chunks: &[Value]) -> Vec<Value> {
    let mut events: Vec<Value> = Vec::new();
    let mut tool_parts: BTreeMap<i64, (String, String, String)> = BTreeMap::new();
    let mut finish_reason: Option<String> = None;
    let mut response_model: Option<String> = None;
    for chunk in chunks {
        let Some(chunk) = chunk.as_object() else {
            continue;
        };
        if let Some(model) = chunk.get("model").and_then(Value::as_str) {
            if !model.is_empty() {
                response_model = Some(model.to_string());
            }
        }
        if let Some(usage) = chunk.get("usage") {
            if usage.as_object().map(|object| !object.is_empty()).unwrap_or(false) {
                events.push(openai_usage_row(usage));
            }
        }
        let Some(choices) = chunk.get("choices").and_then(Value::as_array) else {
            continue;
        };
        let Some(choice) = choices.first().and_then(Value::as_object) else {
            continue;
        };
        if let Some(reason) = choice.get("finish_reason").and_then(Value::as_str) {
            finish_reason = Some(reason.to_string());
        }
        let Some(delta) = choice.get("delta").and_then(Value::as_object) else {
            continue;
        };
        if let Some(text) = delta.get("content").and_then(Value::as_str) {
            if !text.is_empty() {
                events.push(json!({"type": "text", "text": text}));
            }
        }
        if let Some(fragments) = delta.get("tool_calls").and_then(Value::as_array) {
            for fragment in fragments {
                let Some(fragment) = fragment.as_object() else {
                    continue;
                };
                let index = as_int(fragment.get("index"));
                let slot = tool_parts
                    .entry(index)
                    .or_insert_with(|| (String::new(), String::new(), String::new()));
                if let Some(id) = fragment.get("id").and_then(Value::as_str) {
                    if !id.is_empty() {
                        slot.0 = id.to_string();
                    }
                }
                let function = fragment.get("function").and_then(Value::as_object);
                let raw_arguments = function
                    .and_then(|function| function.get("arguments"))
                    .and_then(Value::as_str)
                    .unwrap_or("");
                if let Some(function) = function {
                    if let Some(name) = function.get("name").and_then(Value::as_str) {
                        if !name.is_empty() {
                            slot.1 = name.to_string();
                        }
                    }
                    if let Some(arguments) = function.get("arguments").and_then(Value::as_str) {
                        if !arguments.is_empty() {
                            slot.2.push_str(arguments);
                        }
                    }
                }
                events.push(tool_delta(index, &slot.0, &slot.1, raw_arguments));
            }
        }
    }
    events.push(done_row(finish_reason, response_model, &tool_parts));
    events
}

fn anthropic_stop(raw: &str) -> String {
    match raw {
        "end_turn" | "stop_sequence" | "pause_turn" => "stop".into(),
        "tool_use" => "tool_calls".into(),
        "max_tokens" => "length".into(),
        "refusal" => "content_filter".into(),
        other => other.to_string(),
    }
}

fn parse_anthropic(chunks: &[Value]) -> Result<Vec<Value>, String> {
    let mut events: Vec<Value> = Vec::new();
    let mut tool_parts: BTreeMap<i64, (String, String, String)> = BTreeMap::new();
    let mut usage: Map<String, Value> = Map::new();
    let mut finish_reason: Option<String> = None;
    let mut response_model: Option<String> = None;
    for chunk in chunks {
        let Some(chunk) = chunk.as_object() else {
            continue;
        };
        match chunk.get("type").and_then(Value::as_str) {
            Some("error") => return Err(format!("mid-stream error: {chunk:?}")),
            Some("message_start") => {
                if let Some(frame) = chunk.get("message").and_then(Value::as_object) {
                    if let Some(model) = frame.get("model").and_then(Value::as_str) {
                        if !model.is_empty() {
                            response_model = Some(model.to_string());
                        }
                    }
                    merge_usage(&mut usage, frame.get("usage"));
                }
            }
            Some("content_block_start") => {
                let index = as_int(chunk.get("index"));
                let Some(block) = chunk.get("content_block").and_then(Value::as_object) else {
                    continue;
                };
                if block.get("type").and_then(Value::as_str) == Some("tool_use") {
                    let slot = tool_parts
                        .entry(index)
                        .or_insert_with(|| (String::new(), String::new(), String::new()));
                    if let Some(id) = block.get("id").and_then(Value::as_str) {
                        if !id.is_empty() {
                            slot.0 = id.to_string();
                        }
                    }
                    if let Some(name) = block.get("name").and_then(Value::as_str) {
                        if !name.is_empty() {
                            slot.1 = name.to_string();
                        }
                    }
                    events.push(tool_delta(index, &slot.0, &slot.1, ""));
                } else if block.get("type").and_then(Value::as_str) == Some("text") {
                    if let Some(text) = block.get("text").and_then(Value::as_str) {
                        if !text.is_empty() {
                            events.push(json!({"type": "text", "text": text}));
                        }
                    }
                }
            }
            Some("content_block_delta") => {
                let index = as_int(chunk.get("index"));
                let Some(delta) = chunk.get("delta").and_then(Value::as_object) else {
                    continue;
                };
                match delta.get("type").and_then(Value::as_str) {
                    Some("text_delta") => {
                        if let Some(text) = delta.get("text").and_then(Value::as_str) {
                            if !text.is_empty() {
                                events.push(json!({"type": "text", "text": text}));
                            }
                        }
                    }
                    Some("input_json_delta") => {
                        if let Some(fragment) = delta.get("partial_json").and_then(Value::as_str) {
                            if !fragment.is_empty() {
                                let slot = tool_parts.entry(index).or_insert_with(|| {
                                    (String::new(), String::new(), String::new())
                                });
                                slot.2.push_str(fragment);
                                events.push(tool_delta(index, &slot.0, &slot.1, fragment));
                            }
                        }
                    }
                    _ => {}
                }
            }
            Some("message_delta") => {
                if let Some(delta) = chunk.get("delta").and_then(Value::as_object) {
                    if let Some(reason) = delta.get("stop_reason").and_then(Value::as_str) {
                        finish_reason = Some(anthropic_stop(reason));
                    }
                }
                merge_usage(&mut usage, chunk.get("usage"));
            }
            _ => {}
        }
    }
    if !usage.is_empty() {
        events.push(anthropic_usage_row(&usage));
    }
    if finish_reason.is_none() {
        finish_reason = Some(if has_calls(&tool_parts) {
            "tool_calls".into()
        } else {
            "stop".into()
        });
    }
    events.push(done_row(finish_reason, response_model, &tool_parts));
    Ok(events)
}

fn parse_responses(chunks: &[Value]) -> Result<Vec<Value>, String> {
    let mut events: Vec<Value> = Vec::new();
    let mut tool_parts: BTreeMap<i64, (String, String, String)> = BTreeMap::new();
    let mut usage: Map<String, Value> = Map::new();
    let mut finish_reason: Option<String> = None;
    let mut response_model: Option<String> = None;
    for chunk in chunks {
        let Some(chunk) = chunk.as_object() else {
            continue;
        };
        let kind = chunk.get("type").and_then(Value::as_str).unwrap_or("");
        if kind == "error" || kind == "response.failed" {
            return Err(format!("mid-stream error: {chunk:?}"));
        }
        if kind == "response.created" || kind == "response.in_progress" {
            if let Some(frame) = chunk.get("response").and_then(Value::as_object) {
                if let Some(model) = frame.get("model").and_then(Value::as_str) {
                    if !model.is_empty() {
                        response_model = Some(model.to_string());
                    }
                }
            }
            continue;
        }
        if kind == "response.output_item.added" {
            let index = as_int(chunk.get("output_index"));
            let Some(item) = chunk.get("item").and_then(Value::as_object) else {
                continue;
            };
            if item.get("type").and_then(Value::as_str) != Some("function_call") {
                continue;
            }
            let slot = tool_parts
                .entry(index)
                .or_insert_with(|| (String::new(), String::new(), String::new()));
            if let Some(call_id) = item.get("call_id").and_then(Value::as_str) {
                if !call_id.is_empty() {
                    slot.0 = call_id.to_string();
                }
            }
            if let Some(name) = item.get("name").and_then(Value::as_str) {
                if !name.is_empty() {
                    slot.1 = name.to_string();
                }
            }
            events.push(tool_delta(index, &slot.0, &slot.1, ""));
            continue;
        }
        if kind == "response.function_call_arguments.delta" {
            let index = as_int(chunk.get("output_index"));
            if let Some(delta) = chunk.get("delta").and_then(Value::as_str) {
                if !delta.is_empty() {
                    let slot = tool_parts
                        .entry(index)
                        .or_insert_with(|| (String::new(), String::new(), String::new()));
                    slot.2.push_str(delta);
                    events.push(tool_delta(index, &slot.0, &slot.1, delta));
                }
            }
            continue;
        }
        if kind == "response.function_call_arguments.done" {
            let index = as_int(chunk.get("output_index"));
            if let Some(arguments) = chunk.get("arguments").and_then(Value::as_str) {
                let slot = tool_parts
                    .entry(index)
                    .or_insert_with(|| (String::new(), String::new(), String::new()));
                slot.2 = arguments.to_string();
            }
            continue;
        }
        if kind == "response.output_item.done" {
            let index = as_int(chunk.get("output_index"));
            let Some(item) = chunk.get("item").and_then(Value::as_object) else {
                continue;
            };
            if item.get("type").and_then(Value::as_str) != Some("function_call") {
                continue;
            }
            let slot = tool_parts
                .entry(index)
                .or_insert_with(|| (String::new(), String::new(), String::new()));
            if let Some(call_id) = item.get("call_id").and_then(Value::as_str) {
                if !call_id.is_empty() {
                    slot.0 = call_id.to_string();
                }
            }
            if let Some(name) = item.get("name").and_then(Value::as_str) {
                if !name.is_empty() {
                    slot.1 = name.to_string();
                }
            }
            if let Some(arguments) = item.get("arguments").and_then(Value::as_str) {
                if !arguments.is_empty() {
                    slot.2 = arguments.to_string();
                }
            }
            continue;
        }
        if kind == "response.output_text.delta" || kind == "response.refusal.delta" {
            if let Some(delta) = chunk.get("delta").and_then(Value::as_str) {
                if !delta.is_empty() {
                    events.push(json!({"type": "text", "text": delta}));
                }
            }
            continue;
        }
        if kind == "response.completed" || kind == "response.incomplete" {
            let Some(frame) = chunk.get("response").and_then(Value::as_object) else {
                continue;
            };
            if let Some(model) = frame.get("model").and_then(Value::as_str) {
                if !model.is_empty() {
                    response_model = Some(model.to_string());
                }
            }
            merge_usage(&mut usage, frame.get("usage"));
            if kind == "response.incomplete" {
                let reason = frame
                    .get("incomplete_details")
                    .and_then(Value::as_object)
                    .and_then(|details| details.get("reason"))
                    .and_then(Value::as_str)
                    .unwrap_or("");
                finish_reason = Some(if reason == "max_output_tokens" {
                    "length".into()
                } else {
                    "incomplete".into()
                });
            }
        }
    }
    if !usage.is_empty() {
        events.push(responses_usage_row(&usage));
    }
    if finish_reason.is_none() {
        finish_reason = Some(if has_calls(&tool_parts) {
            "tool_calls".into()
        } else {
            "stop".into()
        });
    }
    events.push(done_row(finish_reason, response_model, &tool_parts));
    Ok(events)
}

fn google_finish(raw: &str) -> String {
    match raw {
        "STOP" | "OTHER" => "stop".into(),
        "MAX_TOKENS" => "length".into(),
        "SAFETY" | "RECITATION" | "BLOCKLIST" | "PROHIBITED_CONTENT" | "SPII" => {
            "content_filter".into()
        }
        other => other.to_lowercase(),
    }
}

fn tool_input(arguments: Option<&Value>) -> Value {
    match arguments {
        Some(Value::Object(map)) => Value::Object(map.clone()),
        Some(Value::String(text)) if !text.trim().is_empty() => {
            match serde_json::from_str::<Value>(text) {
                Ok(Value::Object(map)) => Value::Object(map),
                _ => json!({}),
            }
        }
        _ => json!({}),
    }
}

fn parse_google(chunks: &[Value]) -> Result<Vec<Value>, String> {
    let mut events: Vec<Value> = Vec::new();
    let mut slots: BTreeMap<i64, (String, String, String)> = BTreeMap::new();
    let mut usage: Map<String, Value> = Map::new();
    let mut finish_reason: Option<String> = None;
    let mut response_model: Option<String> = None;
    let mut next_index = 0_i64;
    for chunk in chunks {
        let Some(chunk) = chunk.as_object() else {
            continue;
        };
        if let Some(error) = chunk.get("error") {
            return Err(format!("mid-stream error: {error}"));
        }
        if let Some(reason) = chunk
            .get("promptFeedback")
            .and_then(Value::as_object)
            .and_then(|feedback| feedback.get("blockReason"))
            .and_then(Value::as_str)
        {
            return Err(format!("prompt blocked: {reason}"));
        }
        if let Some(model) = chunk.get("modelVersion").and_then(Value::as_str) {
            if !model.is_empty() {
                response_model = Some(model.to_string());
            }
        }
        merge_usage(&mut usage, chunk.get("usageMetadata"));
        let Some(candidates) = chunk.get("candidates").and_then(Value::as_array) else {
            continue;
        };
        for candidate in candidates {
            let Some(candidate) = candidate.as_object() else {
                continue;
            };
            let parts = candidate
                .get("content")
                .and_then(Value::as_object)
                .and_then(|content| content.get("parts"))
                .and_then(Value::as_array);
            for part in parts.into_iter().flatten() {
                let Some(part) = part.as_object() else {
                    continue;
                };
                if part.get("thought").and_then(Value::as_bool) == Some(true) {
                    continue;
                }
                if let Some(text) = part.get("text").and_then(Value::as_str) {
                    if !text.is_empty() {
                        events.push(json!({"type": "text", "text": text}));
                    }
                }
                let Some(call) = part.get("functionCall").and_then(Value::as_object) else {
                    continue;
                };
                let name = call.get("name").and_then(Value::as_str).unwrap_or("").trim();
                if name.is_empty() {
                    continue;
                }
                let id = call.get("id").and_then(Value::as_str).unwrap_or("").trim();
                let call_id = if id.is_empty() {
                    format!("call_{next_index}")
                } else {
                    id.to_string()
                };
                if slots.iter().any(|(_, (slot_id, _, _))| slot_id == &call_id) {
                    continue;
                }
                let index = next_index;
                next_index += 1;
                let arguments = serde_json::to_string(&tool_input(call.get("args")))
                    .unwrap_or_else(|_| "{}".into());
                slots.insert(
                    index,
                    (call_id.clone(), name.to_string(), arguments.clone()),
                );
                events.push(tool_delta(index, &call_id, name, &arguments));
            }
            if let Some(reason) = candidate.get("finishReason").and_then(Value::as_str) {
                if reason == "MALFORMED_FUNCTION_CALL" {
                    return Err("provider could not form a valid tool call".into());
                }
                finish_reason = Some(google_finish(reason));
            }
        }
    }
    if !usage.is_empty() {
        events.push(google_usage_row(&usage));
    }
    if finish_reason.is_none() {
        finish_reason = Some(if has_calls(&slots) {
            "tool_calls".into()
        } else {
            "stop".into()
        });
    } else if has_calls(&slots) && finish_reason.as_deref() == Some("stop") {
        finish_reason = Some("tool_calls".into());
    }
    events.push(done_row(finish_reason, response_model, &slots));
    Ok(events)
}

#[derive(Debug)]
pub struct ProviderShadow {
    pub protocols: Vec<Value>,
    pub mismatches: Vec<String>,
}

pub fn shadow_provider(directory: &Path) -> Result<ProviderShadow, Box<dyn std::error::Error>> {
    let cases: Value =
        serde_json::from_str(&std::fs::read_to_string(directory.join("cases.json"))?)?;
    let protocols = cases
        .get("protocols")
        .and_then(Value::as_array)
        .ok_or("cases.json is missing the protocols array")?;
    let mut rows = Vec::new();
    let mut mismatches = Vec::new();
    for item in protocols {
        let name = item
            .get("name")
            .and_then(Value::as_str)
            .ok_or("protocol is missing name")?;
        let stream_name = item
            .get("stream")
            .and_then(Value::as_str)
            .ok_or("protocol is missing stream")?;
        let stream = std::fs::read_to_string(directory.join(stream_name))?;
        let chunks = sse_chunks(&stream)?;
        let events = match name {
            "openai-chat" => parse_openai(&chunks),
            "anthropic" => parse_anthropic(&chunks)?,
            "responses" => parse_responses(&chunks)?,
            "google" => parse_google(&chunks)?,
            other => return Err(format!("unknown protocol: {other}").into()),
        };
        let mut protocol_mismatches = Vec::new();
        if let Some(expected) = item.get("expected").and_then(Value::as_array) {
            if events.len() != expected.len() {
                protocol_mismatches.push(format!(
                    "{} event count: expected {}, got {}",
                    name,
                    expected.len(),
                    events.len()
                ));
            }
            for (index, expected_row) in expected.iter().enumerate() {
                match events.get(index) {
                    Some(row) if row == expected_row => {}
                    Some(row) => protocol_mismatches.push(format!(
                        "{name} event {index}: expected {expected_row}, got {row}"
                    )),
                    None => protocol_mismatches.push(format!("{name} event {index}: missing")),
                }
            }
        }
        mismatches.extend(protocol_mismatches.iter().cloned());
        rows.push(json!({
            "name": name,
            "events": events,
            "mismatches": protocol_mismatches,
        }));
    }
    Ok(ProviderShadow {
        protocols: rows,
        mismatches,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn as_int_never_goes_negative() {
        assert_eq!(as_int(Some(&json!(-4))), 0);
        assert_eq!(as_int(Some(&json!("10"))), 10);
        assert_eq!(as_int(Some(&json!("10.5"))), 0);
        assert_eq!(as_int(None), 0);
    }

    #[test]
    fn merges_partial_usage_frames() {
        let mut usage = Map::new();
        merge_usage(
            &mut usage,
            Some(&json!({"input_tokens": 10, "cache_read_input_tokens": 3})),
        );
        merge_usage(&mut usage, Some(&json!({"output_tokens": 5})));
        assert_eq!(usage.get("input_tokens"), Some(&json!(10)));
        assert_eq!(usage.get("output_tokens"), Some(&json!(5)));
        assert_eq!(usage.get("cache_read_input_tokens"), Some(&json!(3)));
    }

    #[test]
    fn parses_anthropic_stop_reasons() {
        assert_eq!(anthropic_stop("tool_use"), "tool_calls");
        assert_eq!(anthropic_stop("max_tokens"), "length");
        assert_eq!(anthropic_stop("end_turn"), "stop");
        assert_eq!(anthropic_stop("custom"), "custom");
    }

    #[test]
    fn parses_google_finish_reasons() {
        assert_eq!(google_finish("STOP"), "stop");
        assert_eq!(google_finish("MAX_TOKENS"), "length");
        assert_eq!(google_finish("SAFETY"), "content_filter");
        assert_eq!(google_finish("ODD"), "odd");
    }
}
