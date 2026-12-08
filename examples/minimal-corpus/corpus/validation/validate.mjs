// Minimal validator scaffolded by `panda init --scaffold`.
//
// Contract: print one JSON report to stdout and exit 0 only when every check
// passes. Replace the checks with the rules of your corpus; Panda treats this
// report as authoritative and never reimplements them.
import { existsSync, readFileSync } from "node:fs";
import { join } from "node:path";

const root = process.cwd();
const checks = [];
const add = (name, ok, reason = "") =>
  checks.push({ name, ok, skipped: false, reason, errors: ok ? [] : [reason], warnings: [] });

const indexPath = join(root, "corpus", "studies", "INDEX.md");
add("study", existsSync(indexPath), "corpus/studies/INDEX.md is missing");

const readJsonl = (relative) => {
  const path = join(root, relative);
  if (!existsSync(path)) {
    add(relative, true);
    checks.at(-1).skipped = true;
    checks.at(-1).reason = "not created yet";
    return;
  }
  const lines = readFileSync(path, "utf8").split("\n").filter((line) => line.trim());
  const bad = [];
  lines.forEach((line, index) => {
    try {
      JSON.parse(line);
    } catch {
      bad.push(index + 1);
    }
  });
  add(relative, bad.length === 0, bad.length ? `invalid JSON on lines ${bad.join(", ")}` : "");
};
readJsonl("corpus/evidence/evidence.jsonl");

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
  add("numbers", true);
  checks.at(-1).skipped = true;
  checks.at(-1).reason = "not created yet";
}

add("claims", true);
checks.at(-1).skipped = true;
checks.at(-1).reason = "no claims yet";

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
