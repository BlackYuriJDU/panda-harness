//! Two mock tools: `workspace_info` (read-only) and `session_note` (ledger).

use crate::session::SessionLog;
use serde_json::{json, Value};
use std::path::Path;

pub fn specs() -> Vec<Value> {
    vec![
        json!({
            "type": "function",
            "function": {
                "name": "workspace_info",
                "description": "Describe the workspace root.",
                "parameters": {"type": "object", "properties": {}},
            },
        }),
        json!({
            "type": "function",
            "function": {
                "name": "session_note",
                "description": "Record a note in the session ledger.",
                "parameters": {
                    "type": "object",
                    "properties": {"message": {"type": "string"}},
                    "required": ["message"],
                },
            },
        }),
    ]
}

pub fn execute(name: &str, arguments: &Value, root: &Path, session: &mut SessionLog) -> Value {
    match name {
        "workspace_info" => {
            let entries = std::fs::read_dir(root)
                .map(|iterator| iterator.count())
                .unwrap_or(0);
            json!({
                "ok": true,
                "tool": name,
                "root": root.display().to_string(),
                "entries": entries,
            })
        }
        "session_note" => {
            let message = arguments
                .get("message")
                .and_then(Value::as_str)
                .unwrap_or("");
            match session.append(
                "note",
                json!({"tool": "session_note", "message": message}),
            ) {
                Ok(event) => json!({
                    "ok": true,
                    "tool": name,
                    "session_id": session.session_id,
                    "seq": event.seq,
                }),
                Err(error) => json!({"ok": false, "tool": name, "error": error.to_string()}),
            }
        }
        other => json!({"ok": false, "tool": other, "error": format!("unknown tool: {other}")}),
    }
}
