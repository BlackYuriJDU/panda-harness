// Minimal validator scaffolded by `panda init --scaffold`.
//
// Contract: print one JSON report to stdout and exit 0 only when every check
// passes. Panda requires the nine unconditional checks (schema, study, track,
// evidence, numbers, claims, findings, license, secrets) to be present and run;
// a missing or skipped one is a contract failure. Replace these starter checks
// with the rules of your corpus; Panda treats this report as authoritative and
// never reimplements them.
import { existsSync, readFileSync, readdirSync, statSync } from "node:fs";
import { join } from "node:path";

const root = process.cwd();
const checks = [];
const add = (name, ok, reason = "", warnings = []) =>
  checks.push({
    name, ok, skipped: false, reason: ok ? "" : reason, errors: ok ? [] : [reason], warnings,
  });
const starter = (name, note) => add(name, true, "", [`starter check: ${note}`]);

const indexPath = join(root, "corpus", "studies", "INDEX.md");
const index = existsSync(indexPath) ? readFileSync(indexPath, "utf8") : null;
add("schema", index !== null && index.includes("| ID |"),
    "corpus/studies/INDEX.md has no registry table");
add("study", index !== null, "corpus/studies/INDEX.md is missing");
starter("track", "no track rules yet");

const evidencePath = join(root, "corpus", "evidence", "evidence.jsonl");
if (existsSync(evidencePath)) {
  const lines = readFileSync(evidencePath, "utf8").split("\n").filter((line) => line.trim());
  const bad = [];
  lines.forEach((line, number) => {
    try {
      JSON.parse(line);
    } catch {
      bad.push(number + 1);
    }
  });
  add("evidence", bad.length === 0,
      bad.length ? `invalid JSON on lines ${bad.join(", ")}` : "");
} else {
  starter("evidence", "no evidence yet");
}

const numbersPath = join(root, "corpus", "numbers.json");
if (existsSync(numbersPath)) {
  try {
    const parsed = JSON.parse(readFileSync(numbersPath, "utf8"));
    add("numbers", parsed !== null && typeof parsed === "object",
        "numbers.json must be a list or object");
  } catch {
    add("numbers", false, "numbers.json is not valid JSON");
  }
} else {
  starter("numbers", "no numbers yet");
}

starter("claims", "no claim rules yet");
starter("findings", "no finding rules yet");
starter("license", "no license rules yet");

// A cheap scan for obvious credentials in corpus text files.
const secretPatterns = [
  /-----BEGIN [A-Z ]*PRIVATE KEY-----/,
  /\bAKIA[0-9A-Z]{16}\b/,
  /\bsk-[A-Za-z0-9_-]{20,}/,
  /\bgh[pousr]_[A-Za-z0-9]{30,}/,
];
const leaks = [];
const scan = (directory) => {
  for (const name of readdirSync(directory)) {
    const path = join(directory, name);
    const info = statSync(path);
    if (info.isDirectory()) {
      scan(path);
    } else if (info.size <= 1_000_000) {
      const text = readFileSync(path, "utf8");
      if (secretPatterns.some((pattern) => pattern.test(text))) {
        leaks.push(path.slice(root.length + 1).split("\\").join("/"));
      }
    }
  }
};
if (existsSync(join(root, "corpus"))) {
  scan(join(root, "corpus"));
}
add("secrets", leaks.length === 0, `possible credentials in: ${leaks.join(", ")}`);

const ok = checks.every((check) => check.ok);
const report = {
  ok,
  generated_at: new Date().toISOString(),
  root,
  release_mode: process.argv.includes("--release"),
  checks,
};
console.log(JSON.stringify(report, null, 2));
process.exit(ok ? 0 : 1);
