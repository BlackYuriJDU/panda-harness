//! Policy shadow layer (R3): rule matching, last-match-wins, hard_deny first.

use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::path::Path;

#[derive(Debug, Deserialize)]
pub struct PolicyDoc {
    #[serde(default)]
    pub schema_version: u32,
    #[serde(default = "default_ask")]
    pub default: String,
    #[serde(default)]
    pub rules: Vec<Rule>,
}

fn default_ask() -> String {
    "ask".into()
}

#[derive(Debug, Deserialize)]
pub struct Rule {
    pub id: String,
    pub actions: Vec<String>,
    pub resources: Vec<String>,
    pub effect: String,
    #[serde(default)]
    pub risk: String,
    #[serde(default)]
    pub reason: String,
}

impl Rule {
    fn matches(&self, action: &str, resource: &str) -> bool {
        let action_ok = self
            .actions
            .iter()
            .any(|pattern| fnmatch(pattern, action));
        let resource_ok = self
            .resources
            .iter()
            .any(|pattern| fnmatch(pattern, resource));
        action_ok && resource_ok
    }
}

#[derive(Debug, Serialize, Deserialize, PartialEq, Eq)]
pub struct DecisionRow {
    pub action: String,
    pub resource: String,
    pub effect: String,
    pub rule_id: Option<String>,
    pub allowed: bool,
}

fn decision(action: &str, resource: &str, effect: &str, rule_id: Option<String>) -> DecisionRow {
    DecisionRow {
        action: action.to_string(),
        resource: resource.to_string(),
        effect: effect.to_string(),
        allowed: effect == "allow",
        rule_id,
    }
}

pub fn decide(policy: &PolicyDoc, action: &str, resource: &str) -> DecisionRow {
    let normalized = resource.replace('\\', "/");
    let matched: Vec<&Rule> = policy
        .rules
        .iter()
        .filter(|rule| rule.matches(action, &normalized))
        .collect();
    if let Some(rule) = matched.iter().rev().find(|rule| rule.effect == "hard_deny") {
        return decision(action, &normalized, "hard_deny", Some(rule.id.clone()));
    }
    if let Some(rule) = matched.last() {
        return decision(action, &normalized, &rule.effect, Some(rule.id.clone()));
    }
    decision(action, &normalized, &policy.default, None)
}

/// Case-insensitive fnmatch: `*`, `?` and `[seq]` / `[!seq]` classes.
pub fn fnmatch(pattern: &str, value: &str) -> bool {
    let pattern: Vec<char> = pattern.to_lowercase().chars().collect();
    let value: Vec<char> = value.to_lowercase().chars().collect();
    let (n, m) = (pattern.len(), value.len());
    let mut dp = vec![vec![false; m + 1]; n + 1];
    dp[0][0] = true;
    for i in 0..n {
        for j in 0..=m {
            if !dp[i][j] {
                continue;
            }
            match pattern[i] {
                '*' => {
                    dp[i + 1][j] = true;
                    if j < m {
                        dp[i][j + 1] = true;
                    }
                }
                '?' => {
                    if j < m {
                        dp[i + 1][j + 1] = true;
                    }
                }
                '[' => match class_match(&pattern, i, value.get(j).copied()) {
                    Some((ok, next)) => {
                        if ok && j < m {
                            dp[next][j + 1] = true;
                        }
                    }
                    None => {
                        // No closing bracket: the '[' is a literal.
                        if j < m && value[j] == '[' {
                            dp[i + 1][j + 1] = true;
                        }
                    }
                },
                literal => {
                    if j < m && value[j] == literal {
                        dp[i + 1][j + 1] = true;
                    }
                }
            }
        }
    }
    dp[n][m]
}

fn class_match(pattern: &[char], start: usize, value: Option<char>) -> Option<(bool, usize)> {
    let mut index = start + 1;
    let negate = index < pattern.len() && (pattern[index] == '!' || pattern[index] == '^');
    if negate {
        index += 1;
    }
    let mut matched = false;
    let mut first = true;
    while index < pattern.len() {
        if pattern[index] == ']' && !first {
            if value.is_none() {
                return None;
            }
            return Some((matched != negate, index + 1));
        }
        first = false;
        if index + 2 < pattern.len()
            && pattern[index + 1] == '-'
            && pattern[index + 2] != ']'
        {
            let low = pattern[index];
            let high = pattern[index + 2];
            if let Some(value) = value {
                if value >= low && value <= high {
                    matched = true;
                }
            }
            index += 3;
        } else {
            if let Some(value) = value {
                if pattern[index] == value {
                    matched = true;
                }
            }
            index += 1;
        }
    }
    None
}

#[derive(Debug)]
pub struct PolicyShadow {
    pub decisions: Vec<DecisionRow>,
    pub mismatches: Vec<String>,
}

pub fn shadow_policy(directory: &Path) -> Result<PolicyShadow, Box<dyn std::error::Error>> {
    let policy_text = std::fs::read_to_string(directory.join("policy.json"))?;
    let policy: PolicyDoc = serde_json::from_str(&policy_text)?;
    let cases_text = std::fs::read_to_string(directory.join("cases.json"))?;
    let cases: Value = serde_json::from_str(&cases_text)?;
    let list = cases
        .get("cases")
        .and_then(Value::as_array)
        .ok_or("cases.json is missing the cases array")?;
    let expected = cases.get("expected").and_then(Value::as_array);
    let mut decisions = Vec::new();
    let mut mismatches = Vec::new();
    for (index, case) in list.iter().enumerate() {
        let action = case
            .get("action")
            .and_then(Value::as_str)
            .ok_or("case is missing action")?;
        let resource = case
            .get("resource")
            .and_then(Value::as_str)
            .ok_or("case is missing resource")?;
        let row = decide(&policy, action, resource);
        if let Some(expected_row) = expected.and_then(|items| items.get(index)) {
            let expected_decision: DecisionRow = serde_json::from_value(expected_row.clone())?;
            if expected_decision != row {
                mismatches.push(format!(
                    "{} {}: expected {:?}, got {:?}",
                    action, resource, expected_decision, row
                ));
            }
        }
        decisions.push(row);
    }
    Ok(PolicyShadow {
        decisions,
        mismatches,
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn policy(rules: Value) -> PolicyDoc {
        serde_json::from_value(json!({
            "schema_version": 1,
            "default": "ask",
            "rules": rules,
        }))
        .expect("policy")
    }

    #[test]
    fn fnmatch_supports_star_question_and_classes() {
        assert!(fnmatch("corpus/*", "corpus/studies/a.md"));
        assert!(fnmatch("*/.env", "home/user/.env"));
        assert!(fnmatch("git push *--force*", "git push origin --force main"));
        assert!(fnmatch("file?.txt", "file1.txt"));
        assert!(fnmatch("[a-c]at", "bat"));
        assert!(!fnmatch("[!a-c]at", "bat"));
        assert!(fnmatch("[!a-c]at", "zat"));
        assert!(!fnmatch("*.pem", "notes.txt"));
    }

    #[test]
    fn last_match_wins_and_hard_deny_wins_over_later_allow() {
        let policy = policy(json!([
            {"id": "read-default", "actions": ["read"], "resources": ["*"], "effect": "allow"},
            {"id": "read-secrets", "actions": ["read"], "resources": ["*.env"], "effect": "hard_deny"},
            {"id": "read-late-allow", "actions": ["read"], "resources": ["*"], "effect": "allow"},
        ]));
        let allowed = decide(&policy, "read", "notes.txt");
        assert_eq!(allowed.effect, "allow");
        assert_eq!(allowed.rule_id.as_deref(), Some("read-late-allow"));
        let denied = decide(&policy, "read", ".env");
        assert_eq!(denied.effect, "hard_deny");
        assert_eq!(denied.rule_id.as_deref(), Some("read-secrets"));
        assert!(!denied.allowed);
    }

    #[test]
    fn unmatched_resource_uses_the_default() {
        let policy = policy(json!([]));
        let row = decide(&policy, "spend", "10");
        assert_eq!(row.effect, "ask");
        assert_eq!(row.rule_id, None);
        assert!(!row.allowed);
    }
}
