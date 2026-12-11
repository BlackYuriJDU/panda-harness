//! Agent-loop shadow (R3): canonical trim and the budget predicate.

use serde_json::{json, Value};
use std::path::Path;

fn role(message: &Value) -> String {
    message
        .get("role")
        .and_then(Value::as_str)
        .unwrap_or("")
        .to_string()
}

fn messages_chars(messages: &[Value]) -> i64 {
    messages
        .iter()
        .map(|message| {
            serde_json::to_string(message)
                .map(|text| text.chars().count() as i64)
                .unwrap_or(0)
        })
        .sum()
}

fn budget_chars(window: i64) -> i64 {
    let scaled = (window as f64 * 4.0 * 0.9).trunc() as i64;
    scaled.max(4_000)
}

/// Trimming never drops the most recent messages unless the budget needs it.
const KEEP_RECENT_MESSAGES: usize = 6;

fn shift(position: &mut Option<usize>, start: usize, count: usize) {
    if let Some(current) = *position {
        if current >= start + count {
            *position = Some(current - count);
        }
    }
}

/// Mirrors `ContextAssembler.trim`: the goal and the latest request stay, the
/// recent window gives way only when the budget needs it, tool results leave
/// with their assistant message, and one marker after the goal stands for
/// everything removed.
fn trim(messages: &mut Vec<Value>, window: i64) -> usize {
    let budget = budget_chars(window);
    let mut goal = messages.iter().position(|message| role(message) == "user");
    let mut latest = messages.iter().rposition(|message| role(message) == "user");
    let mut removed: Vec<Value> = Vec::new();
    for keep_recent in [KEEP_RECENT_MESSAGES, 0] {
        while messages_chars(messages) > budget {
            let upper = messages.len().saturating_sub(keep_recent).max(1);
            let Some(index) = (1..upper).find(|i| Some(*i) != goal && Some(*i) != latest) else {
                break;
            };
            let mut end = index + 1;
            if matches!(role(&messages[index]).as_str(), "assistant" | "tool") {
                while end < messages.len() && role(&messages[end]) == "tool" {
                    end += 1;
                }
            }
            let count = end - index;
            shift(&mut goal, index, count);
            shift(&mut latest, index, count);
            removed.extend(messages.drain(index..end));
        }
    }
    if !removed.is_empty() {
        let mut tools: std::collections::BTreeMap<String, usize> = std::collections::BTreeMap::new();
        for message in &removed {
            if let Some(calls) = message.get("tool_calls").and_then(Value::as_array) {
                for call in calls {
                    let name = call
                        .get("function")
                        .and_then(|function| function.get("name"))
                        .and_then(Value::as_str)
                        .unwrap_or("?")
                        .to_string();
                    *tools.entry(name).or_insert(0) += 1;
                }
            }
        }
        let mut content = format!("[contexto resumido: {} mensagens]", removed.len());
        if !tools.is_empty() {
            let listed: Vec<String> = tools.iter().map(|(name, count)| format!("{name} x{count}")).collect();
            content.push_str(&format!("\nferramentas usadas nas mensagens removidas: {}", listed.join(", ")));
        }
        let position = match goal {
            Some(index) => index + 1,
            None if messages.first().map(role).as_deref() == Some("system") => 1,
            None => 0,
        };
        messages.insert(position, json!({"role": "user", "content": content}));
    }
    removed.len()
}

fn project(messages: &[Value]) -> Vec<Value> {
    messages
        .iter()
        .map(|message| {
            json!({
                "role": message.get("role").cloned().unwrap_or(Value::Null),
                "content": message.get("content").cloned().unwrap_or(Value::Null),
            })
        })
        .collect()
}

fn budget_exceeded(
    max_tokens: Option<i64>,
    max_cost: Option<f64>,
    total_tokens: i64,
    cost: Option<f64>,
) -> bool {
    if let Some(limit) = max_tokens {
        if total_tokens >= limit {
            return true;
        }
    }
    if let Some(limit) = max_cost {
        if let Some(value) = cost {
            if value >= limit {
                return true;
            }
        }
    }
    false
}

#[derive(Debug)]
pub struct AgentShadow {
    pub trims: Vec<Value>,
    pub budgets: Vec<Value>,
    pub mismatches: Vec<String>,
}

pub fn shadow_agent(directory: &Path) -> Result<AgentShadow, Box<dyn std::error::Error>> {
    let cases: Value =
        serde_json::from_str(&std::fs::read_to_string(directory.join("cases.json"))?)?;
    let trim_cases = cases
        .get("trim")
        .and_then(Value::as_array)
        .ok_or("cases.json is missing trim")?;
    let budget_cases = cases
        .get("budget")
        .and_then(Value::as_array)
        .ok_or("cases.json is missing budget")?;
    let expected_trim = cases
        .get("expected")
        .and_then(|expected| expected.get("trim"))
        .and_then(Value::as_array);
    let expected_budget = cases
        .get("expected")
        .and_then(|expected| expected.get("budget"))
        .and_then(Value::as_array);
    let mut trims = Vec::new();
    let mut budgets = Vec::new();
    let mut mismatches = Vec::new();
    for (index, case) in trim_cases.iter().enumerate() {
        let window = case.get("window").and_then(Value::as_i64).unwrap_or(0);
        let mut messages: Vec<Value> = case
            .get("messages")
            .and_then(Value::as_array)
            .cloned()
            .unwrap_or_default();
        let dropped = trim(&mut messages, window);
        let row = json!({"window": window, "remaining": project(&messages), "dropped": dropped});
        if let Some(expected_row) = expected_trim.and_then(|items| items.get(index)) {
            if expected_row != &row {
                mismatches.push(format!(
                    "trim case {index}: expected {expected_row}, got {row}"
                ));
            }
        }
        trims.push(row);
    }
    for (index, case) in budget_cases.iter().enumerate() {
        let max_tokens = case.get("max_tokens").and_then(Value::as_i64);
        let max_cost = case.get("max_cost_usd").and_then(Value::as_f64);
        let total = case.get("total_tokens").and_then(Value::as_i64).unwrap_or(0);
        let cost = case.get("cost_usd").and_then(Value::as_f64);
        let exceeded = budget_exceeded(max_tokens, max_cost, total, cost);
        let mut row = case.clone();
        if let Some(object) = row.as_object_mut() {
            object.insert("exceeded".into(), json!(exceeded));
        }
        if let Some(expected_row) = expected_budget.and_then(|items| items.get(index)) {
            if expected_row != &row {
                mismatches.push(format!(
                    "budget case {index}: expected {expected_row}, got {row}"
                ));
            }
        }
        budgets.push(row);
    }
    Ok(AgentShadow {
        trims,
        budgets,
        mismatches,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn trim_pins_goal_and_latest_and_pairs_tools() {
        let mut messages = vec![
            json!({"role": "system", "content": "system prompt"}),
            json!({"role": "user", "content": "goal that must survive"}),
        ];
        for index in 0..3 {
            messages.push(json!({
                "role": "assistant",
                "content": null,
                "tool_calls": [{"id": format!("c{index}")}],
            }));
            messages.push(json!({
                "role": "tool",
                "tool_call_id": format!("c{index}"),
                "content": "x".repeat(4000),
            }));
        }
        messages.push(json!({"role": "user", "content": "latest request"}));
        let dropped = trim(&mut messages, 1024);
        assert_eq!(dropped, 6);
        assert_eq!(messages.len(), 4);
        let roles: Vec<String> = messages.iter().map(role).collect();
        assert_eq!(
            roles,
            vec![
                "system".to_string(),
                "user".to_string(),
                "user".to_string(),
                "user".to_string()
            ]
        );
        assert_eq!(messages[1]["content"], "goal that must survive");
        assert_eq!(
            messages[2]["content"],
            "[contexto resumido: 6 mensagens]\nferramentas usadas nas mensagens removidas: ? x3"
        );
        assert_eq!(messages[3]["content"], "latest request");
    }

    #[test]
    fn large_window_never_trims() {
        let mut messages = vec![
            json!({"role": "system", "content": "sys"}),
            json!({"role": "user", "content": "goal"}),
            json!({"role": "user", "content": "latest"}),
        ];
        let original = messages.clone();
        assert_eq!(trim(&mut messages, 131_072), 0);
        assert_eq!(messages, original);
    }

    #[test]
    fn budget_rules_match_python() {
        assert!(budget_exceeded(Some(100), None, 100, None));
        assert!(!budget_exceeded(Some(100), None, 99, None));
        assert!(budget_exceeded(None, Some(0.5), 1, Some(0.5)));
        assert!(!budget_exceeded(None, Some(0.5), 1, None));
        assert!(!budget_exceeded(None, None, 10, Some(1.0)));
    }
}
