//! R2 spike: a Rust process that completes the same scripted turn as the Python
//! `tool-loop` bench case and reports boot, RSS, wall time and chain verification.

mod agent_shadow;
mod cli_shadow;
mod policy;
mod provider;
mod provider_shadow;
mod session;
mod shell_policy;
mod shadow_tools;
mod tools;

use clap::Parser;
use provider::{ChatMessage, HttpProvider, Provider, ScriptedProvider};
use serde_json::{json, Value};
use session::SessionLog;
use std::path::{Path, PathBuf};
use std::time::Instant;

const MAX_STEPS: u32 = 4;

#[derive(Parser, Debug)]
#[command(name = "panda-spike", version, about = "R2 Rust parity spike for Panda")]
struct Cli {
    /// Workspace root; `.panda/sessions` is created when missing.
    #[arg(long, default_value = ".")]
    root: PathBuf,
    /// Emit one compact JSON object.
    #[arg(long)]
    json: bool,
    /// Use an OpenAI-compatible endpoint instead of the scripted provider.
    #[arg(long)]
    base_url: Option<String>,
    #[arg(
        long,
        default_value = "opencode-go/deepseek-v4.1-flash"
    )]
    model: String,
    /// Verify an existing session JSONL and exit.
    #[arg(long)]
    verify: Option<PathBuf>,
    /// R3 shadow mode: verify a Python session and print the normalized diff.
    #[arg(long)]
    shadow_session: Option<PathBuf>,
    /// R3 shadow mode: decide a Python policy corpus and print the diff.
    #[arg(long)]
    shadow_policy: Option<PathBuf>,
    /// R3 shadow mode: run read_file/list_files over the Python fixture.
    #[arg(long)]
    shadow_tools: Option<PathBuf>,
    /// R3 shadow mode: parse the Python provider stream and print the diff.
    #[arg(long)]
    shadow_provider: Option<PathBuf>,
    /// R3 shadow mode: run canonical trim and budget cases.
    #[arg(long)]
    shadow_agent: Option<PathBuf>,
    /// R3 shadow mode: check the CLI contract.
    #[arg(long)]
    shadow_cli: Option<PathBuf>,
    /// Print the same line as `panda version`.
    #[arg(long)]
    cli_version: bool,
}

fn main() {
    let started = Instant::now();
    let cli = Cli::parse();
    if cli.cli_version {
        match cli_shadow::version_from_file(Path::new(cli_shadow::VERSION_FILE)) {
            Ok(version) => {
                println!("panda {version}");
                std::process::exit(0);
            }
            Err(error) => {
                eprintln!("cli version failed: {error}");
                std::process::exit(1);
            }
        }
    }
    if let Some(directory) = cli.shadow_cli.clone() {
        match cli_shadow::shadow_cli(&directory) {
            Ok(shadow) => {
                let ok = shadow.mismatches.is_empty();
                if !ok {
                    for mismatch in &shadow.mismatches {
                        eprintln!("mismatch: {mismatch}");
                    }
                }
                let payload = json!({
                    "ok": ok,
                    "version": shadow.version,
                    "mismatches": shadow.mismatches,
                });
                println!("{}", serde_json::to_string(&payload).unwrap_or_else(|_| "{}".into()));
                std::process::exit(if ok { 0 } else { 4 });
            }
            Err(error) => {
                eprintln!("cli shadow failed: {error}");
                std::process::exit(1);
            }
        }
    }
    if let Some(directory) = cli.shadow_agent.clone() {
        match agent_shadow::shadow_agent(&directory) {
            Ok(shadow) => {
                let ok = shadow.mismatches.is_empty();
                if !ok {
                    for mismatch in &shadow.mismatches {
                        eprintln!("mismatch: {mismatch}");
                    }
                }
                let payload = json!({
                    "ok": ok,
                    "mismatches": shadow.mismatches,
                    "trims": shadow.trims,
                    "budgets": shadow.budgets,
                });
                println!("{}", serde_json::to_string(&payload).unwrap_or_else(|_| "{}".into()));
                std::process::exit(if ok { 0 } else { 4 });
            }
            Err(error) => {
                eprintln!("agent shadow failed: {error}");
                std::process::exit(1);
            }
        }
    }
    if let Some(directory) = cli.shadow_provider.clone() {
        match provider_shadow::shadow_provider(&directory) {
            Ok(shadow) => {
                let ok = shadow.mismatches.is_empty();
                if !ok {
                    for mismatch in &shadow.mismatches {
                        eprintln!("mismatch: {mismatch}");
                    }
                }
                let payload = json!({
                    "ok": ok,
                    "mismatches": shadow.mismatches,
                    "protocols": shadow.protocols,
                });
                println!("{}", serde_json::to_string(&payload).unwrap_or_else(|_| "{}".into()));
                std::process::exit(if ok { 0 } else { 4 });
            }
            Err(error) => {
                eprintln!("provider shadow failed: {error}");
                std::process::exit(1);
            }
        }
    }
    if let Some(directory) = cli.shadow_tools.clone() {
        match shadow_tools::shadow_tools(&directory) {
            Ok(shadow) => {
                let ok = shadow.mismatches.is_empty();
                if !ok {
                    for mismatch in &shadow.mismatches {
                        eprintln!("mismatch: {mismatch}");
                    }
                }
                let payload = json!({
                    "ok": ok,
                    "mismatches": shadow.mismatches,
                    "results": shadow.results,
                });
                println!(
                    "{}",
                    serde_json::to_string(&payload).unwrap_or_else(|_| "{}".into())
                );
                std::process::exit(if ok { 0 } else { 4 });
            }
            Err(error) => {
                eprintln!("tools shadow failed: {error}");
                std::process::exit(1);
            }
        }
    }
    if let Some(directory) = cli.shadow_policy.clone() {
        match policy::shadow_policy(&directory) {
            Ok(shadow) => {
                let ok = shadow.mismatches.is_empty();
                if !ok {
                    for mismatch in &shadow.mismatches {
                        eprintln!("mismatch: {mismatch}");
                    }
                }
                let payload = json!({
                    "ok": ok,
                    "mismatches": shadow.mismatches,
                    "decisions": shadow.decisions,
                });
                println!(
                    "{}",
                    serde_json::to_string(&payload).unwrap_or_else(|_| "{}".into())
                );
                std::process::exit(if ok { 0 } else { 4 });
            }
            Err(error) => {
                eprintln!("policy shadow failed: {error}");
                std::process::exit(1);
            }
        }
    }
    if let Some(path) = cli.shadow_session.clone() {
        let anchor = path.with_extension("anchor.json");
        let report = session::verify_session(&path, Some(&anchor));
        let payload = json!({
            "ok": report.ok,
            "events": report.events,
            "event_types": report.event_types,
            "errors": report.errors,
        });
        println!(
            "{}",
            serde_json::to_string(&payload).unwrap_or_else(|_| "{}".into())
        );
        std::process::exit(if report.ok { 0 } else { 4 });
    }
    if let Some(path) = cli.verify.clone() {
        let report = session::verify_session(&path, None);
        let payload = json!({
            "ok": report.ok,
            "events": report.events,
            "errors": report.errors,
        });
        println!(
            "{}",
            serde_json::to_string_pretty(&payload).unwrap_or_else(|_| "{}".into())
        );
        std::process::exit(if report.ok { 0 } else { 4 });
    }
    let boot_ms = started.elapsed().as_secs_f64() * 1000.0;
    match run(&cli, boot_ms) {
        Ok(report) => {
            let text = if cli.json {
                serde_json::to_string(&report)
            } else {
                serde_json::to_string_pretty(&report)
            };
            println!("{}", text.unwrap_or_else(|_| "{}".into()));
        }
        Err(error) => {
            eprintln!("panda-spike failed: {error}");
            std::process::exit(1);
        }
    }
}

fn run(cli: &Cli, boot_ms: f64) -> Result<Value, Box<dyn std::error::Error>> {
    let root = cli.root.canonicalize().unwrap_or_else(|_| cli.root.clone());
    std::fs::create_dir_all(&root)?;
    let mut session = SessionLog::create(&root.join(".panda").join("sessions"))?;
    session.append(
        "session.start",
        json!({"label": "rust-spike", "private": false, "metadata": {"spike": true}}),
    )?;
    session.append("turn.start", json!({"turn": 1, "max_steps": MAX_STEPS}))?;

    let specs = tools::specs();
    let mut conversation = vec![
        ChatMessage::system("You are Panda, a fail-closed research harness."),
        ChatMessage::user("Record two notes with the session ledger."),
    ];
    let mut provider: Box<dyn Provider> = match cli.base_url.as_deref() {
        Some(base) => Box::new(HttpProvider::new(
            base,
            cli.model.clone(),
            std::env::var("OPENCODE_API_KEY").unwrap_or_default(),
        )),
        None => Box::new(ScriptedProvider::default()),
    };

    let wall_start = Instant::now();
    let mut steps = 0_u32;
    let mut tool_calls = 0_u32;
    let mut status = "max_steps";
    while steps < MAX_STEPS {
        steps += 1;
        let completion = provider.complete(&conversation, &specs)?;
        let names: Vec<String> = completion
            .tool_calls
            .iter()
            .map(|call| call.name.clone())
            .collect();
        session.append(
            "message.assistant",
            json!({
                "content": completion.content,
                "chars": completion.content.chars().count(),
                "tool_calls": names,
            }),
        )?;
        conversation.push(ChatMessage::assistant(completion.content.clone()));
        if completion.tool_calls.is_empty() {
            status = "completed";
            break;
        }
        for call in &completion.tool_calls {
            tool_calls += 1;
            session.append(
                "tool.call",
                json!({
                    "id": call.id,
                    "name": call.name,
                    "arguments": serde_json::to_string(&call.arguments)?,
                }),
            )?;
            let result = tools::execute(&call.name, &call.arguments, &root, &mut session);
            let ok = result.get("ok").and_then(Value::as_bool).unwrap_or(false);
            session.append(
                "tool.result",
                json!({"id": call.id, "name": call.name, "ok": ok, "content": result}),
            )?;
            conversation.push(ChatMessage::tool(result.to_string()));
        }
    }
    let wall_ms = wall_start.elapsed().as_secs_f64() * 1000.0;
    session.append(
        "turn.end",
        json!({"turn": 1, "status": status, "steps": steps, "tool_calls": tool_calls}),
    )?;
    let verify = session.verify();
    Ok(json!({
        "ok": verify.ok && status == "completed",
        "status": status,
        "steps": steps,
        "tool_calls": tool_calls,
        "session": session.path.display().to_string(),
        "events": verify.events,
        "verify_ok": verify.ok,
        "boot_ms": boot_ms,
        "wall_ms": wall_ms,
        "rss_mb": rss_mb(),
    }))
}

fn rss_mb() -> f64 {
    if let Ok(text) = std::fs::read_to_string("/proc/self/status") {
        for line in text.lines() {
            if let Some(rest) = line.strip_prefix("VmRSS:") {
                if let Some(kb) = rest
                    .split_whitespace()
                    .next()
                    .and_then(|value| value.parse::<f64>().ok())
                {
                    return kb / 1024.0;
                }
            }
        }
    }
    0.0
}
