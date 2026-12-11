//! Tools shadow layer (R3): read_file and list_files over the same workspace.

use crate::policy::{decide, fnmatch, PolicyDoc};
use serde_json::{json, Value};
use std::fs;
use std::path::{Component, Path, PathBuf};

const MAX_READ_BYTES: u64 = 1_048_576;
const RESULT_WINDOW_SHARE: f64 = 0.2;
const RESULT_LIMIT_MAX: usize = 200_000;
const RESULT_LIMIT_MIN: usize = 8_000;
const LINE_LIMIT: usize = 2_000;
const DEFAULT_CONTEXT_WINDOW: u64 = 131_072;
const IGNORED_DIRS: [&str; 13] = [
    ".git",
    ".hg",
    ".svn",
    ".panda",
    ".venv",
    "venv",
    "node_modules",
    "__pycache__",
    ".pytest_cache",
    ".ruff_cache",
    ".mypy_cache",
    "dist",
    "build",
];

fn normalize_lexically(path: &Path) -> PathBuf {
    let mut out = PathBuf::new();
    for component in path.components() {
        match component {
            Component::CurDir => {}
            Component::ParentDir => {
                out.pop();
            }
            other => out.push(other.as_os_str()),
        }
    }
    out
}

fn resolve_inside(root: &Path, value: &str) -> Result<(PathBuf, String), String> {
    let text = value.trim();
    if text.is_empty() {
        return Err("path must not be empty".into());
    }
    if text.contains('\0') {
        return Err("path contains a NUL byte".into());
    }
    let raw = Path::new(text);
    let candidate = if raw.is_absolute() {
        raw.to_path_buf()
    } else {
        root.join(raw)
    };
    let resolved = normalize_lexically(&candidate);
    let normalized_root = normalize_lexically(root);
    let relative_text = resolved
        .strip_prefix(&normalized_root)
        .map_err(|_| format!("path escapes the workspace: {value}"))?
        .to_string_lossy()
        .replace('\\', "/");
    Ok((resolved, relative_text))
}

/// Mirrors `ToolContext.max_result_chars`: a fifth of the context window at about
/// four characters per token, clamped (R2-408).
fn max_result_chars(root: &Path) -> usize {
    let window = fs::read_to_string(root.join(".panda").join("config.json"))
        .ok()
        .and_then(|text| serde_json::from_str::<Value>(&text).ok())
        .and_then(|config| {
            config
                .pointer("/provider/context_window")
                .and_then(Value::as_u64)
        })
        .unwrap_or(DEFAULT_CONTEXT_WINDOW);
    let share = (window as f64 * 4.0 * RESULT_WINDOW_SHARE) as usize;
    share.clamp(RESULT_LIMIT_MIN, RESULT_LIMIT_MAX)
}

/// Mirrors `_bounded`: no single result may exceed the per-result budget.
fn bounded(result: (bool, String, Value), limit: usize) -> (bool, String, Value) {
    let (ok, content, mut data) = result;
    let size = content.chars().count();
    if size <= limit {
        return (ok, content, data);
    }
    let note = |omitted: usize| {
        format!(
            "\n[result truncated: {omitted} of {size} characters omitted; narrow the request \
             (a smaller range, a tighter pattern or a lower limit)]"
        )
    };
    // The notice counts against the budget, as in Python's `_bounded`.
    if note(size).chars().count() > limit {
        if let Some(object) = data.as_object_mut() {
            object.insert("result_truncated".into(), json!(true));
            object.insert("result_chars".into(), json!(size));
        }
        let short: String = format!("[result truncated: {size} characters]")
            .chars()
            .take(limit)
            .collect();
        return (ok, short, data);
    }
    let keep = limit - note(size).chars().count();
    let cut: String = content.chars().take(keep).collect();
    let note = note(size - keep);
    if let Some(object) = data.as_object_mut() {
        object.insert("result_truncated".into(), json!(true));
        object.insert("result_chars".into(), json!(size));
    }
    (ok, cut + &note, data)
}

fn read_file(root: &Path, policy: &PolicyDoc, arguments: &Value) -> (bool, String, Value) {
    let path_value = arguments.get("path").and_then(Value::as_str).unwrap_or("");
    let (path, relative) = match resolve_inside(root, path_value) {
        Ok(value) => value,
        Err(error) => return failure("read_file", &error),
    };
    if !path.is_file() {
        return failure("read_file", &format!("file not found: {relative}"));
    }
    let size = fs::metadata(&path).map(|meta| meta.len()).unwrap_or(0);
    if size > MAX_READ_BYTES {
        return failure(
            "read_file",
            &format!("file is larger than {MAX_READ_BYTES} bytes; use grep or a narrower tool"),
        );
    }
    let text = String::from_utf8_lossy(&fs::read(&path).unwrap_or_default()).to_string();
    let lines: Vec<&str> = text.lines().collect();
    let total = lines.len();
    let start = arguments
        .get("start_line")
        .and_then(Value::as_u64)
        .unwrap_or(1)
        .clamp(1, 1_000_000) as usize;
    let limit = arguments
        .get("max_lines")
        .and_then(Value::as_u64)
        .unwrap_or(400)
        .clamp(1, 2_000) as usize;
    if start > total.max(1) {
        return failure(
            "read_file",
            &format!("start_line {start} is past the end ({total} lines)"),
        );
    }
    let last = total.min(start.saturating_sub(1) + limit);
    // The result budget, less room for the header and the resume hint (R2-408).
    let budget = max_result_chars(root).saturating_sub(200);
    let mut rendered: Vec<String> = Vec::new();
    let mut used = 0usize;
    let mut cut_lines = 0usize;
    let mut end = start - 1;
    for number in start..=last {
        let mut line = lines[number - 1].to_string();
        let length = line.chars().count();
        if length > LINE_LIMIT {
            let kept: String = line.chars().take(LINE_LIMIT).collect();
            line = format!("{kept} [line cut: {} more chars]", length - LINE_LIMIT);
            cut_lines += 1;
        }
        let entry = format!("{number:>5}  {line}");
        let size = entry.chars().count();
        if !rendered.is_empty() && used + size + 1 > budget {
            break;
        }
        rendered.push(entry);
        used += size + 1;
        end = number;
    }
    let header = format!("{relative}:{start}-{end} of {total} lines");
    let mut body = if rendered.is_empty() {
        format!("{header}\n(empty)")
    } else {
        format!("{header}\n{}", rendered.join("\n"))
    };
    let rule = decide(policy, "read", &relative).rule_id;
    let truncated = end < total;
    let mut data = json!({
        "ok": true,
        "tool": "read_file",
        "path": relative,
        "total_lines": total,
        "start_line": start,
        "end_line": end,
        "truncated": truncated,
        "rule": rule,
    });
    if truncated {
        data["next_start_line"] = json!(end + 1);
        let reason = if end < last {
            "the result budget"
        } else {
            "max_lines"
        };
        body.push_str(&format!(
            "\n[truncated at line {end} by {reason}; call read_file with start_line={} to \
             continue]",
            end + 1
        ));
    }
    if cut_lines > 0 {
        data["lines_cut"] = json!(cut_lines);
    }
    (true, body, data)
}

fn list_files(root: &Path, policy: &PolicyDoc, arguments: &Value) -> (bool, String, Value) {
    let pattern = arguments
        .get("pattern")
        .and_then(Value::as_str)
        .unwrap_or("*");
    let limit = arguments
        .get("limit")
        .and_then(Value::as_u64)
        .unwrap_or(200)
        .clamp(1, 2_000) as usize;
    if Path::new(pattern).is_absolute() || pattern.split('/').any(|part| part == "..") {
        return failure(
            "list_files",
            "pattern must be relative and stay inside the workspace",
        );
    }
    let segments: Vec<&str> = pattern.split('/').filter(|part| !part.is_empty()).collect();
    let mut listing = Listing {
        root,
        policy,
        found: Vec::new(),
        omitted: 0,
        limit,
        more: false,
    };
    collect(&mut listing, root, &segments);
    let omitted = listing.omitted;
    let more = listing.more;
    let mut entries = Vec::new();
    for candidate in listing.found {
        let Ok(relative) = candidate.strip_prefix(root) else {
            continue;
        };
        let relative = relative.to_string_lossy().replace('\\', "/");
        entries.push(if candidate.is_dir() {
            format!("{relative}/")
        } else {
            relative
        });
    }
    let rule = decide(policy, "read", ".").rule_id;
    let mut data = json!({
        "ok": true,
        "tool": "list_files",
        "pattern": pattern,
        "count": entries.len(),
        "omitted_by_policy": omitted,
        "truncated": more,
        "entries": entries,
        "rule": rule,
    });
    if more {
        // R2-402: a capped listing says so, and how to see the rest.
        data["next_step"] = json!(format!(
            "more than {limit} entries match; raise limit (max 2000) or narrow the pattern"
        ));
    }
    (true, serde_json::to_string(&data).unwrap_or_default(), data)
}

/// Mirrors `_readable_by_policy`: `read` must be plainly allowed under the
/// entry's own name and, for a symlink, under its target as well.
fn readable_by_policy(root: &Path, policy: &PolicyDoc, candidate: &Path, relative: &str) -> bool {
    if decide(policy, "read", relative).effect != "allow" {
        return false;
    }
    let (Ok(target), Ok(real_root)) = (candidate.canonicalize(), root.canonicalize()) else {
        return false;
    };
    let Ok(resolved) = target.strip_prefix(&real_root) else {
        return false;
    };
    let resolved = resolved.to_string_lossy().replace('\\', "/");
    resolved == relative || decide(policy, "read", &resolved).effect == "allow"
}

/// Mirrors `_iter_files`: a candidate whose target resolves outside the workspace
/// is skipped before it can take one of the `limit` slots.
fn inside_root(root: &Path, path: &Path) -> bool {
    match (path.canonicalize(), root.canonicalize()) {
        (Ok(target), Ok(real_root)) => target.starts_with(real_root),
        _ => false,
    }
}

/// What the listing keeps: an accepted candidate takes one of the `limit` slots,
/// a refused one is only counted, as `_iter_files` does with its `accept` check.
struct Listing<'a> {
    root: &'a Path,
    policy: &'a PolicyDoc,
    found: Vec<PathBuf>,
    omitted: usize,
    limit: usize,
    /// An accepted candidate arrived after `limit` were kept (R2-402).
    more: bool,
}

impl Listing<'_> {
    fn offer(&mut self, path: PathBuf) {
        if !inside_root(self.root, &path) {
            return;
        }
        let Ok(relative) = path.strip_prefix(self.root) else {
            return;
        };
        let relative = relative.to_string_lossy().replace('\\', "/");
        if !readable_by_policy(self.root, self.policy, &path, &relative) {
            self.omitted += 1;
        } else if self.found.len() >= self.limit {
            self.more = true;
        } else {
            self.found.push(path);
        }
    }

    /// The walk stops once one accepted candidate past the limit was seen.
    fn full(&self) -> bool {
        self.more
    }
}

fn collect(listing: &mut Listing, base: &Path, segments: &[&str]) {
    if listing.full() || segments.is_empty() {
        return;
    }
    let segment = segments[0];
    let rest = &segments[1..];
    let is_glob = segment.contains('*') || segment.contains('?') || segment.contains('[');
    if is_glob {
        let mut entries: Vec<_> = fs::read_dir(base)
            .map(|iterator| iterator.filter_map(Result::ok).collect())
            .unwrap_or_default();
        entries.sort_by_key(|entry| entry.file_name());
        for entry in entries {
            let name = entry.file_name().to_string_lossy().to_string();
            if IGNORED_DIRS.contains(&name.as_str()) || !fnmatch(segment, &name) {
                continue;
            }
            let path = entry.path();
            if rest.is_empty() {
                listing.offer(path);
            } else if path.is_dir() {
                collect(listing, &path, rest);
            }
            if listing.full() {
                return;
            }
        }
    } else {
        let next = base.join(segment);
        if rest.is_empty() {
            if next.exists() {
                listing.offer(next);
            }
        } else if next.is_dir() {
            collect(listing, &next, rest);
        }
    }
}

fn failure(tool: &str, message: &str) -> (bool, String, Value) {
    let data = json!({
        "ok": false,
        "tool": tool,
        "error": message,
        "code": "invalid_input",
    });
    (
        false,
        serde_json::to_string(&data).unwrap_or_default(),
        data,
    )
}

fn same_content(left: &str, right: &str) -> bool {
    match (
        serde_json::from_str::<Value>(left),
        serde_json::from_str::<Value>(right),
    ) {
        (Ok(left), Ok(right)) => left == right,
        _ => left == right,
    }
}

#[derive(Debug)]
pub struct ToolsShadow {
    pub results: Vec<Value>,
    pub mismatches: Vec<String>,
}

pub fn shadow_tools(directory: &Path) -> Result<ToolsShadow, Box<dyn std::error::Error>> {
    let workspace = directory.join("workspace");
    let policy_text = fs::read_to_string(workspace.join(".panda").join("policy.json"))?;
    let policy: PolicyDoc = serde_json::from_str(&policy_text)?;
    let cases_text = fs::read_to_string(directory.join("cases.json"))?;
    let cases: Value = serde_json::from_str(&cases_text)?;
    let list = cases
        .get("cases")
        .and_then(Value::as_array)
        .ok_or("cases.json is missing the cases array")?;
    let expected = cases.get("expected").and_then(Value::as_array);
    let mut results = Vec::new();
    let mut mismatches = Vec::new();
    for (index, case) in list.iter().enumerate() {
        let tool = case
            .get("tool")
            .and_then(Value::as_str)
            .ok_or("case is missing tool")?;
        let arguments = case.get("arguments").cloned().unwrap_or_else(|| json!({}));
        let result = match tool {
            "read_file" => read_file(&workspace, &policy, &arguments),
            "list_files" => list_files(&workspace, &policy, &arguments),
            other => failure(other, &format!("unknown tool: {other}")),
        };
        let (ok, content, data) = bounded(result, max_result_chars(&workspace));
        let row = json!({
            "tool": tool,
            "arguments": arguments,
            "ok": ok,
            "content": content,
            "data": data,
        });
        if let Some(expected_row) = expected.and_then(|items| items.get(index)) {
            let expected_ok = expected_row.get("ok").and_then(Value::as_bool);
            let expected_content = expected_row.get("content").and_then(Value::as_str);
            let expected_data = expected_row.get("data");
            if expected_ok != Some(ok)
                || expected_content.map(|text| !same_content(text, &content)) == Some(true)
                || expected_data != Some(&data)
            {
                mismatches.push(format!(
                    "{tool} case {index}: expected {expected_row}, got {row}"
                ));
            }
        }
        results.push(row);
    }
    Ok(ToolsShadow {
        results,
        mismatches,
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn workspace() -> tempfile::TempDir {
        let dir = tempfile::tempdir().expect("temp dir");
        let files = [
            (
                "corpus/studies/a.md",
                "# A\nline two\nline three\nline four\n",
            ),
            ("corpus/studies/b.md", "# B\nonly line\n"),
            ("README.md", "# Shadow\n"),
        ];
        for (relative, content) in files {
            let path = dir.path().join(relative);
            fs::create_dir_all(path.parent().expect("parent")).expect("dir");
            fs::write(path, content).expect("file");
        }
        dir
    }

    fn policy() -> PolicyDoc {
        serde_json::from_value(json!({
            "schema_version": 1,
            "default": "ask",
            "rules": [
                {"id": "read-default", "actions": ["read"], "resources": ["*"], "effect": "allow"}
            ],
        }))
        .expect("policy")
    }

    #[test]
    fn read_file_matches_the_python_shape() {
        let dir = workspace();
        let (ok, content, data) = read_file(
            dir.path(),
            &policy(),
            &json!({"path": "corpus/studies/a.md"}),
        );
        assert!(ok);
        assert_eq!(
            content,
            "corpus/studies/a.md:1-4 of 4 lines\n    1  # A\n    2  line two\n    3  line three\n    4  line four"
        );
        assert_eq!(data["total_lines"], 4);
        assert_eq!(data["rule"], "read-default");
    }

    #[test]
    fn read_file_rejects_traversal_and_missing_files() {
        let dir = workspace();
        let (ok, content, _) = read_file(dir.path(), &policy(), &json!({"path": "../x"}));
        assert!(!ok);
        assert!(content.contains("path escapes the workspace"));
        let (ok, content, _) = read_file(dir.path(), &policy(), &json!({"path": "missing.md"}));
        assert!(!ok);
        assert!(content.contains("file not found: missing.md"));
    }

    #[test]
    fn list_files_globs_one_segment_and_ignores_dot_panda() {
        let dir = workspace();
        let (ok, _, data) = list_files(
            dir.path(),
            &policy(),
            &json!({"pattern": "corpus/studies/*.md"}),
        );
        assert!(ok);
        assert_eq!(
            data["entries"],
            json!(["corpus/studies/a.md", "corpus/studies/b.md"])
        );
        let (ok, _, data) = list_files(dir.path(), &policy(), &json!({"pattern": "*.md"}));
        assert!(ok);
        assert_eq!(data["entries"], json!(["README.md"]));
    }

    #[test]
    fn read_file_says_where_to_resume_and_cuts_long_lines() {
        let dir = workspace();
        let (ok, content, data) = read_file(
            dir.path(),
            &policy(),
            &json!({"path": "corpus/studies/a.md", "start_line": 2, "max_lines": 2}),
        );
        assert!(ok);
        assert!(content.ends_with(
            "[truncated at line 3 by max_lines; call read_file with start_line=4 to continue]"
        ));
        assert_eq!(data["next_start_line"], 4);
        let (ok, content, _) = read_file(
            dir.path(),
            &policy(),
            &json!({"path": "corpus/studies/a.md", "start_line": 9}),
        );
        assert!(!ok);
        assert!(content.contains("start_line 9 is past the end (4 lines)"));
        // A 1024-token window gives the 8 000-character floor: 3 lines of ~2 000 fit.
        fs::create_dir_all(dir.path().join(".panda")).expect("dir");
        fs::write(
            dir.path().join(".panda/config.json"),
            r#"{"provider": {"context_window": 1024}}"#,
        )
        .expect("config");
        let long = format!("{}\n", "x".repeat(2_500)).repeat(10);
        fs::write(dir.path().join("long.md"), long).expect("file");
        let (ok, content, data) = read_file(dir.path(), &policy(), &json!({"path": "long.md"}));
        assert!(ok);
        assert_eq!(data["end_line"], 3);
        // Python counts the cut line that did not fit too; the shadow mirrors it.
        assert_eq!(data["lines_cut"], 4);
        assert!(content.contains("[line cut: 500 more chars]"));
        assert!(content.contains("by the result budget; call read_file with start_line=4"));
    }

    #[test]
    fn list_files_says_when_more_entries_match() {
        let dir = workspace();
        let (ok, _, data) = list_files(
            dir.path(),
            &policy(),
            &json!({"pattern": "corpus/studies/*.md", "limit": 1}),
        );
        assert!(ok);
        assert_eq!(data["entries"], json!(["corpus/studies/a.md"]));
        assert_eq!(data["truncated"], true);
        assert!(data["next_step"]
            .as_str()
            .expect("hint")
            .contains("more than 1 entries"));
        let (_, _, data) = list_files(
            dir.path(),
            &policy(),
            &json!({"pattern": "corpus/studies/*.md", "limit": 2}),
        );
        assert_eq!(data["truncated"], false);
    }

    #[test]
    fn a_result_over_the_budget_is_cut_with_a_note() {
        let result = (true, "y".repeat(500), json!({"ok": true}));
        let (_, content, data) = bounded(result, 200);
        // The notice counts against the budget, as in Python's `_bounded`.
        assert!(content.chars().count() <= 200);
        let kept = content.chars().take_while(|c| *c == 'y').count();
        assert!(kept > 0);
        let expected = format!("\n[result truncated: {} of 500 characters", 500 - kept);
        assert!(content[kept..].starts_with(&expected));
        assert_eq!(data["result_truncated"], true);
        assert_eq!(data["result_chars"], 500);
    }
}
