//! Tools shadow layer (R3): read_file and list_files over the same workspace.

use crate::policy::{decide, fnmatch, PolicyDoc};
use serde_json::{json, Value};
use std::fs;
use std::path::{Component, Path, PathBuf};

const MAX_READ_BYTES: u64 = 1_048_576;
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

fn read_file(root: &Path, policy: &PolicyDoc, arguments: &Value) -> (bool, String, Value) {
    let path_value = arguments
        .get("path")
        .and_then(Value::as_str)
        .unwrap_or("");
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
    let end = total.min(start.saturating_sub(1) + limit);
    let numbered = (start..=end)
        .filter(|number| *number <= total)
        .map(|number| format!("{number:>5}  {}", lines[number - 1]))
        .collect::<Vec<_>>()
        .join("\n");
    let header = format!("{relative}:{start}-{end} of {total} lines");
    let body = if numbered.is_empty() {
        format!("{header}\n(empty)")
    } else {
        format!("{header}\n{numbered}")
    };
    let rule = decide(policy, "read", &relative).rule_id;
    let data = json!({
        "ok": true,
        "tool": "read_file",
        "path": relative,
        "total_lines": total,
        "start_line": start,
        "end_line": end,
        "truncated": end < total,
        "rule": rule,
    });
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
    };
    collect(&mut listing, root, &segments);
    let omitted = listing.omitted;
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
    let data = json!({
        "ok": true,
        "tool": "list_files",
        "pattern": pattern,
        "count": entries.len(),
        "omitted_by_policy": omitted,
        "entries": entries,
        "rule": rule,
    });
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
        if readable_by_policy(self.root, self.policy, &path, &relative) {
            self.found.push(path);
        } else {
            self.omitted += 1;
        }
    }

    fn full(&self) -> bool {
        self.found.len() >= self.limit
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
        let arguments = case
            .get("arguments")
            .cloned()
            .unwrap_or_else(|| json!({}));
        let (ok, content, data) = match tool {
            "read_file" => read_file(&workspace, &policy, &arguments),
            "list_files" => list_files(&workspace, &policy, &arguments),
            other => failure(other, &format!("unknown tool: {other}")),
        };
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
                mismatches.push(format!("{tool} case {index}: expected {expected_row}, got {row}"));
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
            ("corpus/studies/a.md", "# A\nline two\nline three\nline four\n"),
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
}
