//! Hash-chained session ledger, mirroring `docs/FORMATS.md` section 3.

use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::fs::{self, OpenOptions};
use std::io::{BufRead, BufReader, Write};
use std::path::{Path, PathBuf};
use time::OffsetDateTime;

pub const SESSION_SCHEMA: &str = "panda.session.event.v1";
pub const ANCHOR_SCHEMA: &str = "panda.session.anchor.v1";

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct SessionEvent {
    pub schema: String,
    pub seq: u64,
    pub ts: String,
    pub session_id: String,
    #[serde(rename = "type")]
    pub event_type: String,
    pub data: Value,
    pub prev: Option<String>,
    pub hash: String,
}

impl SessionEvent {
    fn without_hash(&self) -> Value {
        json!({
            "schema": self.schema,
            "seq": self.seq,
            "ts": self.ts,
            "session_id": self.session_id,
            "type": self.event_type,
            "data": self.data,
            "prev": self.prev,
        })
    }

    fn digest(&self) -> String {
        let canonical = serde_json::to_string(&self.without_hash()).expect("serializable record");
        hex(&Sha256::digest(canonical.as_bytes()))
    }
}

#[derive(Debug)]
pub struct VerifyReport {
    pub ok: bool,
    pub events: usize,
    pub errors: Vec<String>,
    pub event_types: Vec<String>,
}

pub struct SessionLog {
    pub path: PathBuf,
    anchor_path: PathBuf,
    pub session_id: String,
    tail: Option<(u64, String)>,
}

impl SessionLog {
    pub fn create(sessions_dir: &Path) -> std::io::Result<Self> {
        fs::create_dir_all(sessions_dir)?;
        let now = OffsetDateTime::now_utc();
        let date = now
            .format(&time::macros::format_description!(
                "[year][month][day]T[hour][minute][second]Z"
            ))
            .unwrap_or_else(|_| "unknown".into());
        let nanos = now.unix_timestamp_nanos() as u64;
        let salt = format!("{:06x}", (u64::from(std::process::id()) ^ nanos) & 0xff_ffff);
        let session_id = format!("s_{date}_{salt}");
        let path = sessions_dir.join(format!("{session_id}.jsonl"));
        let anchor_path = sessions_dir.join(format!("{session_id}.anchor.json"));
        let log = Self {
            path,
            anchor_path,
            session_id,
            tail: None,
        };
        Ok(log)
    }

    pub fn append(&mut self, event_type: &str, data: Value) -> std::io::Result<SessionEvent> {
        let seq = self.tail.as_ref().map(|(value, _)| *value).unwrap_or(0) + 1;
        let mut event = SessionEvent {
            schema: SESSION_SCHEMA.into(),
            seq,
            ts: now_iso(),
            session_id: self.session_id.clone(),
            event_type: event_type.into(),
            data,
            prev: self.tail.as_ref().map(|(_, hash)| hash.clone()),
            hash: String::new(),
        };
        event.hash = event.digest();
        let mut handle = OpenOptions::new()
            .create(true)
            .append(true)
            .open(&self.path)?;
        handle.write_all(serde_json::to_string(&event)?.as_bytes())?;
        handle.write_all(b"\n")?;
        self.tail = Some((event.seq, event.hash.clone()));
        self.write_anchor()?;
        Ok(event)
    }

    fn write_anchor(&self) -> std::io::Result<()> {
        let Some((seq, hash)) = self.tail.as_ref() else {
            return Ok(());
        };
        let payload = json!({
            "schema": ANCHOR_SCHEMA,
            "session_id": self.session_id,
            "seq": seq,
            "hash": hash,
            "updated_at": now_iso(),
        });
        let temp = self.anchor_path.with_extension("tmp");
        fs::write(&temp, serde_json::to_string_pretty(&payload)? + "\n")?;
        fs::rename(&temp, &self.anchor_path)?;
        Ok(())
    }

    pub fn verify(&self) -> VerifyReport {
        verify_session(&self.path, Some(&self.anchor_path))
    }
}

pub fn verify_session(path: &Path, anchor: Option<&Path>) -> VerifyReport {
    let mut errors = Vec::new();
    let mut events = 0usize;
    let mut prev: Option<String> = None;
    let mut event_types = Vec::new();
    let file = match fs::File::open(path) {
        Ok(handle) => handle,
        Err(error) => {
            return VerifyReport {
                ok: false,
                events: 0,
                errors: vec![format!("cannot open session: {error}")],
                event_types,
            }
        }
    };
    for (index, line) in BufReader::new(file).lines().enumerate() {
        let line = match line {
            Ok(text) => text,
            Err(error) => {
                errors.push(format!("line {}: {error}", index + 1));
                continue;
            }
        };
        if line.trim().is_empty() {
            continue;
        }
        let event: SessionEvent = match serde_json::from_str(&line) {
            Ok(value) => value,
            Err(error) => {
                errors.push(format!("line {}: {error}", index + 1));
                continue;
            }
        };
        events += 1;
        event_types.push(event.event_type.clone());
        if event.schema != SESSION_SCHEMA {
            errors.push(format!("seq {}: unexpected schema", event.seq));
        }
        if event.prev != prev {
            errors.push(format!("seq {}: prev does not match", event.seq));
        }
        if event.digest() != event.hash {
            errors.push(format!("seq {}: hash mismatch", event.seq));
        }
        prev = Some(event.hash.clone());
    }
    if let Some(anchor_path) = anchor {
        if anchor_path.is_file() {
            match fs::read_to_string(anchor_path)
                .ok()
                .and_then(|text| serde_json::from_str::<Value>(&text).ok())
            {
                Some(value) => {
                    let seq = value.get("seq").and_then(Value::as_u64);
                    let hash = value.get("hash").and_then(Value::as_str);
                    if seq != Some(events as u64) || hash != prev.as_deref() {
                        errors.push("anchor does not match the tail".into());
                    }
                }
                None => errors.push("anchor is unreadable".into()),
            }
        } else {
            errors.push("anchor is missing".into());
        }
    }
    VerifyReport {
        ok: errors.is_empty(),
        events,
        errors,
        event_types,
    }
}

pub fn now_iso() -> String {
    OffsetDateTime::now_utc()
        .format(&time::macros::format_description!(
            "[year]-[month]-[day]T[hour]:[minute]:[second].[subsecond digits:3]Z"
        ))
        .unwrap_or_else(|_| "1970-01-01T00:00:00.000Z".into())
}

pub fn hex(bytes: &[u8]) -> String {
    let mut out = String::with_capacity(bytes.len() * 2);
    for byte in bytes {
        out.push_str(&format!("{byte:02x}"));
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn chain_is_contiguous_and_verifies() {
        let dir = tempfile::tempdir().expect("temp dir");
        let mut log = SessionLog::create(dir.path()).expect("session");
        log.append("session.start", json!({"label": "spike"})).unwrap();
        log.append("turn.start", json!({"turn": 1})).unwrap();
        log.append("turn.end", json!({"status": "completed"})).unwrap();
        let report = log.verify();
        assert!(report.ok, "{:?}", report.errors);
        assert_eq!(report.events, 3);
        assert_eq!(
            report.event_types,
            vec!["session.start", "turn.start", "turn.end"]
        );
    }

    #[test]
    fn tampering_is_detected() {
        let dir = tempfile::tempdir().expect("temp dir");
        let mut log = SessionLog::create(dir.path()).expect("session");
        log.append("session.start", json!({"label": "spike"})).unwrap();
        log.append("turn.start", json!({"turn": 1})).unwrap();
        let text = fs::read_to_string(&log.path).unwrap();
        let tampered = text.replacen("\"turn\":1", "\"turn\":2", 1);
        fs::write(&log.path, tampered).unwrap();
        let report = log.verify();
        assert!(!report.ok);
        assert!(report.errors.iter().any(|error| error.contains("hash mismatch")));
    }

    #[test]
    fn canonical_json_sorts_keys() {
        let value = json!({"b": 1, "a": 2});
        assert_eq!(serde_json::to_string(&value).unwrap(), r#"{"a":2,"b":1}"#);
    }
}
