//! CLI shadow (R3): version source of truth and usage-error exit code.

use serde_json::{json, Value};
use std::path::Path;

pub const VERSION_FILE: &str = "src/panda_core/version.py";
pub const USAGE_ERROR: i64 = 2;

pub fn parse_version(source: &str) -> Option<String> {
    for line in source.lines() {
        let line = line.trim();
        let Some(rest) = line.strip_prefix("__version__") else {
            continue;
        };
        let rest = rest.trim();
        let Some(rest) = rest.strip_prefix('=') else {
            continue;
        };
        let rest = rest.trim();
        let Some(rest) = rest.strip_prefix('"') else {
            continue;
        };
        let Some(end) = rest.find('"') else {
            continue;
        };
        return Some(rest[..end].to_string());
    }
    None
}

pub fn version_from_file(path: &Path) -> Result<String, Box<dyn std::error::Error>> {
    let source = std::fs::read_to_string(path)?;
    parse_version(&source).ok_or_else(|| format!("no __version__ in {}", path.display()).into())
}

#[derive(Debug)]
pub struct CliShadow {
    pub version: String,
    pub mismatches: Vec<String>,
}

pub fn shadow_cli(directory: &Path) -> Result<CliShadow, Box<dyn std::error::Error>> {
    let cases: Value =
        serde_json::from_str(&std::fs::read_to_string(directory.join("cases.json"))?)?;
    let version_file = cases
        .get("version_file")
        .and_then(Value::as_str)
        .unwrap_or(VERSION_FILE);
    let version = version_from_file(Path::new(version_file))?;
    let mut mismatches = Vec::new();
    let printed = format!("panda {version}");
    let expected_version = cases
        .pointer("/expected/version/stdout")
        .and_then(Value::as_str);
    if expected_version != Some(printed.as_str()) {
        mismatches.push(format!(
            "version stdout: expected {expected_version:?}, got {printed:?}"
        ));
    }
    let version_exit = cases
        .pointer("/expected/version/exit")
        .and_then(Value::as_i64);
    if version_exit != Some(0) {
        mismatches.push(format!("version exit: expected {version_exit:?}, contract is 0"));
    }
    let usage_exit = cases
        .pointer("/expected/usage_error/exit")
        .and_then(Value::as_i64);
    if usage_exit != Some(USAGE_ERROR) {
        mismatches.push(format!(
            "usage exit: expected {usage_exit:?}, contract is {USAGE_ERROR}"
        ));
    }
    Ok(CliShadow {
        version,
        mismatches,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_the_python_version_literal() {
        let source = "__version__ = "1.2.3"
";
        assert_eq!(parse_version(source).as_deref(), Some("1.2.3"));
        assert_eq!(parse_version("VERSION = '1.2.3'
"), None);
    }

    #[test]
    fn prints_the_same_shape_as_panda_version() {
        let version = parse_version("__version__ = "9.9.9"
").expect("version");
        assert_eq!(format!("panda {version}"), "panda 9.9.9");
    }
}
