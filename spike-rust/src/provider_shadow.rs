//! Provider shadow layer (R3): OpenAI-chat SSE parser.

use serde_json::{json, Value};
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

fn usage_row(raw: &Value) -> Value {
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

#[derive(Debug)]
pub struct ProviderShadow {
    pub events: Vec<Value>,
    pub mismatches: Vec<String>,
}

pub fn shadow_provider(directory: &Path) -> Result<ProviderShadow, Box<dyn std::error::Error>> {
    let stream = std::fs::read_to_string(directory.join("stream.sse"))?;
    let cases: Value =
        serde_json::from_str(&std::fs::read_to_string(directory.join("cases.json"))?)?;
    let expected = cases.get("expected").and_then(Value::as_array);
    let mut events: Vec<Value> = Vec::new();
    let mut tool_parts: BTreeMap<i64, (String, String, String)> = BTreeMap::new();
    let mut finish_reason: Option<String> = None;
    let mut response_model: Option<String> = None;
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
        let chunk: Value = serde_json::from_str(data)
            .map_err(|error| format!("malformed stream chunk: {error}"))?;
        let Some(chunk) = chunk.as_object() else {
            continue;
        };
        if let Some(error) = chunk.get("error") {
            return Err(format!("mid-stream error: {error}").into());
        }
        if let Some(model) = chunk.get("model").and_then(Value::as_str) {
            if !model.is_empty() {
                response_model = Some(model.to_string());
            }
        }
        if let Some(usage) = chunk.get("usage") {
            if usage.as_object().map(|object| !object.is_empty()).unwrap_or(false) {
                events.push(usage_row(usage));
            }
        }
        let choices = chunk.get("choices").and_then(Value::as_array);
        let Some(choices) = choices else {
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
        if let Some(content) = delta.get("content").and_then(Value::as_str) {
            if !content.is_empty() {
                events.push(json!({"type": "text", "text": content}));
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
                events.push(json!({
                    "type": "tool_delta",
                    "index": index,
                    "id": if slot.0.is_empty() { Value::Null } else { Value::String(slot.0.clone()) },
                    "name": if slot.1.is_empty() { Value::Null } else { Value::String(slot.1.clone()) },
                    "arguments": raw_arguments,
                }));
            }
        }
    }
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
    events.push(json!({
        "type": "done",
        "finish_reason": finish_reason,
        "model": response_model,
        "tool_calls": calls,
    }));

    let mut mismatches = Vec::new();
    if let Some(expected) = expected {
        if events.len() != expected.len() {
            mismatches.push(format!(
                "event count: expected {}, got {}",
                expected.len(),
                events.len()
            ));
        }
        for (index, expected_row) in expected.iter().enumerate() {
            match events.get(index) {
                Some(row) if row == expected_row => {}
                Some(row) => mismatches.push(format!(
                    "event {index}: expected {expected_row}, got {row}"
                )),
                None => mismatches.push(format!("event {index}: missing")),
            }
        }
    }
    Ok(ProviderShadow { events, mismatches })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn usage_matches_the_python_normalization() {
        let raw = json!({
            "prompt_tokens": 10,
            "completion_tokens": 5,
            "prompt_tokens_details": {"cached_tokens": 3},
            "cache_creation_input_tokens": 2,
            "cost": 0.001,
        });
        let row = usage_row(&raw);
        assert_eq!(row["total_tokens"], 15);
        assert_eq!(row["cached_tokens"], 3);
        assert_eq!(row["cache_write_tokens"], 2);
        assert_eq!(row["cost_usd"], 0.001);
    }

    #[test]
    fn as_int_never_goes_negative() {
        assert_eq!(as_int(Some(&json!(-4))), 0);
        assert_eq!(as_int(Some(&json!("10"))), 10);
        assert_eq!(as_int(Some(&json!("10.5"))), 0);
        assert_eq!(as_int(None), 0);
    }
}
