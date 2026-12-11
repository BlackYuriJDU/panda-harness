//! Shell classifier shadow: the argv reading of `panda_core.shell_policy`.
//!
//! It classifies a command by its tokens, not by a glob over the joined text, so
//! `git -C . reset --hard` and `git diff --output=README.md` are seen for what they
//! do. The Python module is the oracle; this port keeps its decisions and rule ids.

pub fn severity(effect: &str) -> u8 {
    match effect {
        "allow" => 0,
        "ask" => 1,
        "deny" => 2,
        "hard_deny" => 3,
        _ => 1,
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ShellVerdict {
    pub effect: &'static str,
    pub rule_id: String,
    /// Positional tokens of a read-only git command, checked against `read` rules.
    pub read_paths: Vec<String>,
}

const SUFFIX_SCAN_LIMIT: usize = 1000;

fn verdict(effect: &'static str, rule_id: &str) -> ShellVerdict {
    ShellVerdict {
        effect,
        rule_id: rule_id.to_string(),
        read_paths: Vec::new(),
    }
}

const WRAPPERS: [&str; 17] = [
    "env", "sudo", "doas", "timeout", "nice", "ionice", "stdbuf", "time", "exec", "command",
    "nohup", "setsid", "chrt", "taskset", "xargs", "flock", "busybox",
];
const SHELLS: [&str; 7] = ["sh", "bash", "dash", "zsh", "ksh", "ash", "fish"];
const SUFFIX_PROGRAMS: [&str; 3] = ["git", "rm", "find"];
const GIT_VALUE_GLOBALS: [&str; 7] = [
    "-C",
    "-c",
    "--git-dir",
    "--work-tree",
    "--namespace",
    "--exec-path",
    "--config-env",
];
const GIT_FLAG_GLOBALS: [&str; 13] = [
    "--no-pager",
    "-P",
    "-p",
    "--paginate",
    "--bare",
    "--no-optional-locks",
    "--no-advice",
    "--glob-pathspecs",
    "--noglob-pathspecs",
    "--literal-pathspecs",
    "--icase-pathspecs",
    "--no-replace-objects",
    "--no-lazy-fetch",
];
const READ_ONLY: [&str; 4] = ["status", "diff", "log", "show"];
const GIT_VALUE_FLAGS: [&str; 11] = [
    "--grep",
    "--author",
    "--committer",
    "--since",
    "--until",
    "--after",
    "--before",
    "--max-count",
    "-n",
    "-S",
    "-G",
];
const FORBIDDEN_READ_FLAGS: [(&str, usize); 3] =
    [("--output", 5), ("--no-index", 7), ("--ext-diff", 5)];
const FIND_ACTIONS: [&str; 7] = [
    "-exec", "-execdir", "-ok", "-okdir", "-fprint", "-fprint0", "-fls",
];
const SAFE_FLAG_LONG: [&str; 44] = [
    "stat",
    "shortstat",
    "numstat",
    "name-only",
    "name-status",
    "oneline",
    "graph",
    "decorate",
    "no-decorate",
    "abbrev-commit",
    "no-abbrev-commit",
    "no-color",
    "color",
    "cached",
    "staged",
    "short",
    "branch",
    "porcelain",
    "patch",
    "no-patch",
    "summary",
    "all",
    "merges",
    "no-merges",
    "first-parent",
    "reverse",
    "word-diff",
    "check",
    "raw",
    "relative",
    "full-index",
    "no-renames",
    "find-renames",
    "minimal",
    "patience",
    "histogram",
    "abbrev",
    "date",
    "max-count",
    "since",
    "until",
    "author",
    "grep",
    "diff-filter",
];
const SAFE_FLAG_LONG_MORE: [&str; 6] = [
    "unified",
    "format",
    "pretty",
    "skip",
    "untracked-files",
    "ignored",
];
const SAFE_BRANCH_LONG: [&str; 13] = [
    "list",
    "all",
    "remotes",
    "show-current",
    "no-color",
    "color",
    "verbose",
    "ignore-case",
    "contains",
    "merged",
    "no-merged",
    "sort",
    "format",
];
const SAFE_BRANCH_LONG_MORE: [&str; 2] = ["points-at", "abbrev"];

/// Programs that publish or send something outside the machine (R2-204).
fn publish_subcommands(program: &str) -> &'static [&'static str] {
    match program {
        "twine" => &["upload", "register"],
        "npm" => &[
            "publish",
            "unpublish",
            "deprecate",
            "dist-tag",
            "owner",
            "login",
            "adduser",
        ],
        "pnpm" | "uv" | "poetry" | "flit" | "hatch" => &["publish"],
        "yarn" => &["publish", "npm"],
        "cargo" => &["publish", "yank", "owner", "login"],
        "gem" => &["push", "yank", "owner"],
        "docker" | "podman" => &["push", "login"],
        _ => &[],
    }
}
const GH_READ_ONLY: [&str; 5] = ["view", "list", "status", "diff", "checks"];
const NETWORK: [&str; 12] = [
    "curl", "wget", "scp", "sftp", "ssh", "rsync", "nc", "ncat", "netcat", "ftp", "telnet", "socat",
];
/// Local checks whose only effect is to run the workspace's own code and report.
const LOCAL_TOOLS: [&str; 4] = ["pytest", "py.test", "ruff", "mypy"];
const LOCAL_MODULES: [&str; 5] = ["pytest", "ruff", "mypy", "compileall", "unittest"];

fn wrapper_value_options(program: &str) -> &'static [&'static str] {
    match program {
        "env" => &["-u", "--unset", "-C", "--chdir", "-S", "--split-string"],
        "sudo" => &[
            "-u",
            "--user",
            "-g",
            "--group",
            "-C",
            "--close-from",
            "-h",
            "--host",
            "-p",
            "--prompt",
            "-r",
            "--role",
            "-t",
            "--type",
            "-U",
            "--other-user",
            "-D",
            "--chdir",
            "-R",
            "--chroot",
            "-T",
            "--command-timeout",
        ],
        "doas" => &["-u", "-C"],
        "timeout" => &["-s", "--signal", "-k", "--kill-after"],
        "nice" => &["-n", "--adjustment"],
        "ionice" => &["-c", "--class", "-n", "--classdata"],
        "stdbuf" => &["-i", "--input", "-o", "--output", "-e", "--error"],
        "time" => &["-f", "--format", "-o", "--output"],
        "exec" => &["-a"],
        "chrt" => &[
            "-T",
            "--sched-runtime",
            "-P",
            "--sched-period",
            "-D",
            "--sched-deadline",
        ],
        "taskset" => &["--cpu-list"],
        "xargs" => &[
            "-I",
            "-i",
            "-n",
            "--max-args",
            "-P",
            "--max-procs",
            "-d",
            "--delimiter",
            "-E",
            "-e",
            "-L",
            "-l",
            "-s",
            "--max-chars",
            "-a",
            "--arg-file",
        ],
        "flock" => &["-w", "--timeout", "-E", "--conflict-exit-code"],
        _ => &[],
    }
}

fn wrapper_positional(program: &str) -> usize {
    match program {
        "timeout" | "chrt" | "taskset" | "flock" => 1,
        _ => 0,
    }
}

fn command_string_options(program: &str) -> &'static [&'static str] {
    match program {
        "env" => &["-S", "--split-string"],
        "flock" | "script" => &["-c", "--command"],
        _ => &[],
    }
}

/// Python's `str.isspace` (and so the `\s` class) for one character.
fn py_space(ch: char) -> bool {
    ch.is_whitespace() || ('\u{1c}'..='\u{1f}').contains(&ch)
}

/// `^...$` in Python also matches before one trailing newline.
fn py_fullmatch(text: &str, matcher: impl Fn(&str) -> bool) -> bool {
    matcher(text) || text.strip_suffix('\n').is_some_and(&matcher)
}

fn char_len(text: &str) -> usize {
    text.chars().count()
}

/// Characters after the first one, as Python's `text[1:]`.
fn tail(text: &str) -> &str {
    let mut chars = text.chars();
    chars.next();
    chars.as_str()
}

fn before_equals(text: &str) -> &str {
    text.split('=').next().unwrap_or(text)
}

fn long_with_value(text: &str, names: &[&[&str]]) -> bool {
    let Some(rest) = text.strip_prefix("--") else {
        return false;
    };
    names.iter().flat_map(|list| list.iter()).any(|name| {
        rest.strip_prefix(name).is_some_and(|after| {
            after.is_empty()
                || after
                    .strip_prefix('=')
                    .is_some_and(|value| !value.chars().any(py_space))
        })
    })
}

fn safe_flag(arg: &str) -> bool {
    py_fullmatch(arg, |text| {
        let Some(body) = text.strip_prefix('-') else {
            return false;
        };
        let mut chars = body.chars();
        let first = chars.next();
        let rest = chars.as_str();
        match first {
            Some(ch) if "psvbwzq".contains(ch) && rest.is_empty() => true,
            Some(ch) if ch.is_ascii_digit() && rest.chars().all(|c| c.is_ascii_digit()) => true,
            Some('U') if !rest.is_empty() && rest.chars().all(|c| c.is_ascii_digit()) => true,
            Some('n') if rest.chars().all(|c| c.is_ascii_digit()) => true,
            Some('u') if rest.chars().all(|c| c.is_ascii_lowercase()) => true,
            Some('S' | 'G') if !rest.is_empty() && !rest.chars().any(py_space) => true,
            _ => long_with_value(text, &[&SAFE_FLAG_LONG, &SAFE_FLAG_LONG_MORE]),
        }
    })
}

fn safe_branch(arg: &str) -> bool {
    py_fullmatch(arg, |text| {
        if text == "-vv" {
            return true;
        }
        let mut chars = text.chars();
        if chars.next() == Some('-') {
            let rest: Vec<char> = chars.collect();
            if rest.len() == 1 && "arvli".contains(rest[0]) {
                return true;
            }
        }
        long_with_value(text, &[&SAFE_BRANCH_LONG, &SAFE_BRANCH_LONG_MORE])
    })
}

/// The program a token names, across Windows spellings (R2-317).
pub fn program(token: &str) -> String {
    let path = token.replace('\\', "/");
    let base = path.rsplit('/').next().unwrap_or("");
    let mut name = base.to_lowercase();
    if let Some(position) = name.find("::") {
        name.truncate(position);
    }
    let mut name = name.trim_end_matches(['.', ' ']).to_string();
    for suffix in [".exe", ".cmd", ".bat", ".com"] {
        if let Some(stem) = name.strip_suffix(suffix) {
            name = stem.trim_end_matches(['.', ' ']).to_string();
            break;
        }
    }
    // 8.3 short names: `GIT~1.EXE` starts git.
    if let Some((stem, number)) = name.split_once('~') {
        let stem_ok = (1..=6).contains(&stem.len())
            && stem
                .chars()
                .all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || c == '_');
        let number_ok = !number.is_empty() && number.chars().all(|c| c.is_ascii_digit());
        if stem_ok && number_ok {
            return stem.to_string();
        }
    }
    name
}

fn long(arg: &str, full: &str, minimum: usize) -> bool {
    let name = before_equals(arg);
    name.starts_with("--") && char_len(name) >= minimum && full.starts_with(name)
}

fn long_any(args: &[String], full: &str, minimum: usize) -> bool {
    args.iter().any(|arg| long(arg, full, minimum))
}

fn short(args: &[String], letter: char) -> bool {
    args.iter()
        .any(|arg| arg.starts_with('-') && !arg.starts_with("--") && tail(arg).contains(letter))
}

fn force(args: &[String]) -> bool {
    short(args, 'f')
        || args
            .iter()
            .any(|arg| before_equals(arg).starts_with("--force") || long(arg, "--force", 3))
}

fn unsafe_path(token: &str) -> bool {
    let text = token.replace('\\', "/");
    text.starts_with('/')
        || text.chars().nth(1) == Some(':')
        || text.split('/').any(|part| part == "..")
}

fn git(args: &[String]) -> Option<ShellVerdict> {
    let mut index = 0;
    let mut config = false;
    let mut unknown_option = false;
    let mut settings: Vec<String> = Vec::new();
    while index < args.len() && args[index].starts_with('-') {
        let token = &args[index];
        let name = before_equals(token);
        let attached = token.contains('=') && token.starts_with("--");
        if GIT_VALUE_GLOBALS.contains(&name) {
            if name == "-c" || name == "--config-env" {
                config = true;
                if attached {
                    let value = token.split_once('=').map(|(_, v)| v).unwrap_or("");
                    settings.push(value.to_lowercase());
                } else if index + 1 < args.len() {
                    settings.push(args[index + 1].to_lowercase());
                }
            }
            index += if attached { 1 } else { 2 };
        } else if GIT_FLAG_GLOBALS.contains(&token.as_str()) {
            index += 1;
        } else {
            // Keep reading: an unknown global must not hide `clean -fdx` (R2-202).
            unknown_option = true;
            index += 1;
        }
    }
    if index >= args.len() {
        return None;
    }
    let found = git_subcommand(&args[index], &args[index + 1..], config, &settings);
    if unknown_option && severity(found.effect) < severity("ask") {
        return Some(verdict("ask", "shell-git-option"));
    }
    Some(found)
}

fn git_subcommand(sub: &str, rest: &[String], config: bool, settings: &[String]) -> ShellVerdict {
    let positional: Vec<&String> = rest.iter().filter(|arg| !arg.starts_with('-')).collect();
    if sub == "push" {
        let destructive = force(rest)
            || long_any(rest, "--mirror", 3)
            || long_any(rest, "--delete", 3)
            || long_any(rest, "--prune", 3)
            || short(rest, 'd')
            || positional
                .iter()
                .any(|arg| arg.starts_with('+') || arg.starts_with(':'))
            || settings
                .iter()
                .any(|item| item.starts_with("remote.") && item.contains(".mirror"));
        if destructive {
            return verdict("hard_deny", "shell-git-push-force");
        }
        return verdict("ask", "shell-git-push");
    }
    if sub == "reset" && long_any(rest, "--hard", 3) {
        return verdict("hard_deny", "shell-git-reset-hard");
    }
    if sub == "clean" && force(rest) {
        return verdict("hard_deny", "shell-git-clean");
    }
    let has = |word: &str| rest.iter().any(|arg| arg == word);
    if sub == "send-email" || (sub == "remote" && has("set-url") && has("--push")) {
        return verdict("ask", "shell-git-push");
    }
    if sub == "branch" {
        return branch(rest, !positional.is_empty());
    }
    if READ_ONLY.contains(&sub) {
        return read_only(rest, config);
    }
    verdict("ask", "shell-git")
}

fn branch(rest: &[String], has_positional: bool) -> ShellVerdict {
    if short(rest, 'D') || short(rest, 'd') || force(rest) || long_any(rest, "--delete", 3) {
        return verdict("hard_deny", "shell-git-branch-delete");
    }
    let flags: Vec<&String> = rest.iter().filter(|arg| arg.starts_with('-')).collect();
    let listing = flags
        .iter()
        .any(|arg| arg.as_str() == "-l" || arg.starts_with("--list"));
    if flags.iter().all(|arg| safe_branch(arg)) && (listing || !has_positional) {
        return verdict("allow", "shell-git-branch-list");
    }
    verdict("ask", "shell-git-branch")
}

fn read_only(rest: &[String], config: bool) -> ShellVerdict {
    let mut effect = "allow";
    let mut rule = "shell-git-readonly";
    let mut paths = Vec::new();
    let mut after_separator = false;
    let mut takes_value = false;
    for arg in rest {
        if takes_value {
            // The value of `--grep x`, `--author x`... is not a path operand.
            takes_value = false;
            continue;
        }
        if !after_separator && GIT_VALUE_FLAGS.contains(&arg.as_str()) {
            takes_value = true;
            continue;
        }
        if arg == "--" && !after_separator {
            after_separator = true;
            continue;
        }
        if after_separator || !arg.starts_with('-') {
            if arg.contains(':') || unsafe_path(arg) {
                effect = "ask";
                rule = "shell-git-path";
            } else {
                paths.push(arg.clone());
            }
        } else if FORBIDDEN_READ_FLAGS
            .iter()
            .any(|(full, size)| long(arg, full, *size))
        {
            return verdict("deny", "shell-git-output");
        } else if !safe_flag(arg) && effect == "allow" {
            effect = "ask";
            rule = "shell-git-flag";
        }
    }
    if config && effect == "allow" {
        effect = "ask";
        rule = "shell-git-config";
    }
    ShellVerdict {
        effect,
        rule_id: rule.to_string(),
        read_paths: paths,
    }
}

/// Python's `shlex.shlex(text, posix=True, punctuation_chars="();<>|&\\n")` with
/// `whitespace = " \\t\\r"`, `whitespace_split = True` and no comment characters:
/// words, quotes and runs of punctuation, where a newline is punctuation.
fn shlex_punctuation(text: &str) -> Option<Vec<String>> {
    const PUNCTUATION: &str = "();<>|&\n";
    const WHITESPACE: &str = " \t\r";
    #[derive(Clone, Copy, PartialEq)]
    enum State {
        Space,
        Word,
        Punct,
        Quote(char),
        Escape,
    }
    let chars: Vec<char> = text.chars().collect();
    let mut position = 0;
    let mut pushback: Option<char> = None;
    let mut tokens = Vec::new();
    let mut state = State::Space;
    let mut escaped = State::Space;
    loop {
        // One token per pass, as `read_token`.
        let mut token = String::new();
        let mut quoted = false;
        let mut finished = false;
        loop {
            let next = if let Some(ch) = pushback.take() {
                Some(ch)
            } else if position < chars.len() {
                position += 1;
                Some(chars[position - 1])
            } else {
                None
            };
            match state {
                State::Space => match next {
                    None => {
                        finished = true;
                        break;
                    }
                    Some(ch) if WHITESPACE.contains(ch) => {
                        if !token.is_empty() || quoted {
                            break;
                        }
                    }
                    Some('\\') => {
                        escaped = State::Word;
                        state = State::Escape;
                    }
                    Some(ch) if PUNCTUATION.contains(ch) => {
                        token.push(ch);
                        state = State::Punct;
                    }
                    Some(ch @ ('\'' | '"')) => state = State::Quote(ch),
                    Some(ch) => {
                        token.push(ch);
                        state = State::Word;
                    }
                },
                State::Quote(quote) => {
                    quoted = true;
                    match next {
                        None => return None,
                        Some(ch) if ch == quote => state = State::Word,
                        Some('\\') if quote == '"' => {
                            escaped = state;
                            state = State::Escape;
                        }
                        Some(ch) => token.push(ch),
                    }
                }
                State::Escape => {
                    let ch = next?;
                    if let State::Quote(quote) = escaped {
                        if ch != '\\' && ch != quote {
                            token.push('\\');
                        }
                    }
                    token.push(ch);
                    state = escaped;
                }
                State::Word | State::Punct => match next {
                    None => {
                        finished = true;
                        break;
                    }
                    Some(ch) if WHITESPACE.contains(ch) => {
                        state = State::Space;
                        if !token.is_empty() || quoted {
                            break;
                        }
                    }
                    Some(ch) if state == State::Punct => {
                        if PUNCTUATION.contains(ch) {
                            token.push(ch);
                        } else {
                            if !WHITESPACE.contains(ch) {
                                pushback = Some(ch);
                            }
                            state = State::Space;
                            break;
                        }
                    }
                    Some(ch @ ('\'' | '"')) => state = State::Quote(ch),
                    Some('\\') => {
                        escaped = State::Word;
                        state = State::Escape;
                    }
                    Some(ch) if !PUNCTUATION.contains(ch) => token.push(ch),
                    Some(ch) => {
                        pushback = Some(ch);
                        state = State::Space;
                        if !token.is_empty() || quoted {
                            break;
                        }
                    }
                },
            }
        }
        if token.is_empty() && !quoted {
            // An empty, unquoted token is the end of the stream.
            return Some(tokens);
        }
        tokens.push(token);
        if finished {
            return Some(tokens);
        }
    }
}

/// Commands in a shell string, split at `;`, `&&`, `||`, `|`, `&` and newlines.
fn split_command_string(text: &str) -> Vec<Vec<String>> {
    let tokens = shlex_punctuation(text).unwrap_or_else(|| {
        text.replace('\n', " ; ")
            .split(py_space)
            .filter(|part| !part.is_empty())
            .map(str::to_string)
            .collect()
    });
    let mut commands: Vec<Vec<String>> = vec![Vec::new()];
    for token in tokens {
        if !token.is_empty() && token.chars().all(|ch| ";&|()\n".contains(ch)) {
            commands.push(Vec::new());
        } else if let Some(last) = commands.last_mut() {
            last.push(token);
        }
    }
    commands
        .into_iter()
        .filter(|command| !command.is_empty())
        .collect()
}

/// Shell syntax that runs a command the classifier cannot see as argv.
const SUBSTITUTIONS: [&str; 4] = ["`", "$(", "<(", ">("];

/// Mirrors `_combine`: the strictest child decides, a child the classifier does
/// not know counts as `shell-unknown`, and every child's read paths are kept.
fn combine(verdicts: Vec<Option<ShellVerdict>>) -> Option<ShellVerdict> {
    if verdicts.iter().all(Option::is_none) {
        return None;
    }
    let found: Vec<ShellVerdict> = verdicts
        .into_iter()
        .map(|item| item.unwrap_or_else(|| verdict("ask", "shell-unknown")))
        .collect();
    let mut paths: Vec<String> = Vec::new();
    for item in &found {
        for path in &item.read_paths {
            if !paths.contains(path) {
                paths.push(path.clone());
            }
        }
    }
    let mut best = found[0].clone();
    for item in &found[1..] {
        if severity(item.effect) > severity(best.effect) {
            best = item.clone();
        }
    }
    best.read_paths = paths;
    Some(best)
}

fn string_verdicts(text: &str, depth: usize) -> Vec<Option<ShellVerdict>> {
    let mut verdicts: Vec<Option<ShellVerdict>> = split_command_string(text)
        .iter()
        .map(|command| classify_at(command, depth + 1, true))
        .collect();
    if SUBSTITUTIONS.iter().any(|mark| text.contains(mark)) {
        verdicts.push(Some(verdict("ask", "shell-substitution")));
    }
    if has_redirection(text) {
        // The shell opens the file itself, outside the read and write rules.
        verdicts.push(Some(verdict("ask", "shell-redirection")));
    }
    verdicts
}

/// Mirrors `_has_redirection`: a punctuation-only token with `<` or `>`.
fn has_redirection(text: &str) -> bool {
    match shlex_punctuation(text) {
        Some(tokens) => tokens.iter().any(|token| {
            !token.is_empty()
                && token.chars().all(|ch| "();<>|&\n".contains(ch))
                && (token.contains('<') || token.contains('>'))
        }),
        None => text.contains('<') || text.contains('>'),
    }
}

fn unwrap(program_name: &str, args: &[String], depth: usize) -> Option<ShellVerdict> {
    let value_options = wrapper_value_options(program_name);
    let string_options = command_string_options(program_name);
    let mut nested: Vec<Option<ShellVerdict>> = Vec::new();
    let mut index = 0;
    while index < args.len() {
        let arg = &args[index];
        let name = before_equals(arg);
        if arg == "--" {
            index += 1;
            break;
        }
        if program_name == "env" && arg.contains('=') && !arg.starts_with('-') {
            index += 1; // NAME=VALUE
            continue;
        }
        if !arg.starts_with('-') || arg == "-" {
            break;
        }
        let prefix: String = name.chars().take(2).collect();
        let mut value: Option<String> = None;
        if value_options.contains(&name) || string_options.contains(&name) {
            if let Some((_, attached)) = arg.split_once('=') {
                value = Some(attached.to_string());
                index += 1;
            } else {
                value = Some(args.get(index + 1).cloned().unwrap_or_default());
                index += 2;
            }
        } else if char_len(name) > 2
            && !name.starts_with("--")
            && value_options.contains(&prefix.as_str())
        {
            value = Some(name.chars().skip(2).collect()); // attached: `-oL`, `-uroot`
            index += 1;
        } else {
            index += 1;
        }
        if let Some(value) = value {
            if string_options.contains(&name) || string_options.contains(&prefix.as_str()) {
                nested.extend(string_verdicts(&value, depth));
            }
        }
    }
    for _ in 0..wrapper_positional(program_name) {
        if index < args.len() && !(program_name == "flock" && args[index].starts_with('-')) {
            index += 1;
        }
    }
    if program_name == "flock"
        && index < args.len()
        && (args[index] == "-c" || args[index] == "--command")
    {
        if let Some(text) = args.get(index + 1) {
            nested.extend(string_verdicts(text, depth));
        }
        return combine(nested);
    }
    let remaining = if index <= args.len() {
        &args[index..]
    } else {
        &[]
    };
    nested.push(classify_at(remaining, depth + 1, true));
    combine(nested)
}

/// `sh -c "git push --force"`: classify each command of the string.
fn shell_string(args: &[String], depth: usize) -> Option<ShellVerdict> {
    for (index, arg) in args.iter().enumerate() {
        if arg == "-c" || (arg.starts_with('-') && !arg.starts_with("--") && arg.contains('c')) {
            let text = args.get(index + 1)?;
            return combine(string_verdicts(text, depth));
        }
        if !arg.starts_with('-') {
            return None;
        }
    }
    None
}

fn classify_program(program_name: &str, args: &[String]) -> Option<ShellVerdict> {
    let words: Vec<&String> = args.iter().filter(|arg| !arg.starts_with('-')).collect();
    let first = words.first().map(|word| word.as_str()).unwrap_or("");
    if publish_subcommands(program_name).contains(&first) {
        return Some(verdict("ask", "shell-publish"));
    }
    if program_name == "gh" && !(words.len() >= 2 && GH_READ_ONLY.contains(&words[1].as_str())) {
        return Some(verdict("ask", "shell-publish"));
    }
    if NETWORK.contains(&program_name) {
        return Some(verdict("ask", "shell-network"));
    }
    let local_module = program_name.starts_with("python")
        && args.len() >= 2
        && args[0] == "-m"
        && LOCAL_MODULES.contains(&args[1].as_str());
    if LOCAL_TOOLS.contains(&program_name) || local_module {
        // Not an objection: the rules decide (the catch-all asks).
        return Some(verdict("allow", "shell-local"));
    }
    let recursive = short(args, 'r') || short(args, 'R') || long_any(args, "--recursive", 3);
    if program_name == "rm" && recursive {
        return Some(verdict("hard_deny", "shell-rm-recursive"));
    }
    if program_name == "find" {
        if args.iter().any(|arg| arg == "-delete") {
            return Some(verdict("hard_deny", "shell-find-delete"));
        }
        if args.iter().any(|arg| FIND_ACTIONS.contains(&arg.as_str())) {
            return Some(verdict("ask", "shell-find-exec"));
        }
    }
    None
}

/// A verdict for commands the classifier understands, else None.
pub fn classify_shell(argv: &[String]) -> Option<ShellVerdict> {
    classify_at(argv, 0, true)
}

fn classify_at(argv: &[String], depth: usize, scan_suffix: bool) -> Option<ShellVerdict> {
    if argv.is_empty() || depth > 4 {
        return None;
    }
    let name = program(&argv[0]);
    let args = &argv[1..];
    if WRAPPERS.contains(&name.as_str()) {
        return unwrap(&name, args, depth);
    }
    if SHELLS.contains(&name.as_str()) {
        return shell_string(args, depth);
    }
    if name == "git" {
        return git(args);
    }
    if let Some(head) = classify_program(&name, args) {
        return Some(head);
    }
    if !scan_suffix {
        return None;
    }
    if argv.len() > SUFFIX_SCAN_LIMIT {
        // Mirrors Python: a very long argv is not scanned suffix by suffix.
        return Some(verdict("ask", "shell-too-long"));
    }
    // An unknown program followed by a known dangerous one (`mywrap git push --force`)
    // may be a wrapper Panda does not know: never let it look harmless. Each suffix
    // is classified once, without its own suffix scan.
    for offset in 1..argv.len() {
        if SUFFIX_PROGRAMS.contains(&program(&argv[offset]).as_str()) {
            if let Some(suffix) = classify_at(&argv[offset..], depth + 1, false) {
                if severity(suffix.effect) >= severity("ask") {
                    return Some(verdict("ask", "shell-wrapped-command"));
                }
            }
        }
    }
    None
}

#[cfg(test)]
mod tests {
    use super::*;

    fn argv(text: &str) -> Vec<String> {
        text.split(' ').map(str::to_string).collect()
    }

    fn rule(text: &str) -> Option<(String, String)> {
        classify_shell(&argv(text)).map(|v| (v.effect.to_string(), v.rule_id))
    }

    #[test]
    fn git_forms_are_read_from_tokens() {
        let cases = [
            ("git -C . reset --hard", "hard_deny", "shell-git-reset-hard"),
            ("git push origin fix-foo", "ask", "shell-git-push"),
            (
                "git push --force-with-lease",
                "hard_deny",
                "shell-git-push-force",
            ),
            ("git push origin +main", "hard_deny", "shell-git-push-force"),
            ("git status --short", "allow", "shell-git-readonly"),
            ("git diff --output=README.md", "deny", "shell-git-output"),
            ("git diff --outp=x", "deny", "shell-git-output"),
            ("git log --grep .npmrc", "allow", "shell-git-readonly"),
            ("git log --pretty --output=x", "deny", "shell-git-output"),
            ("git diff ../x", "ask", "shell-git-path"),
            ("git -c core.pager=x status", "ask", "shell-git-config"),
            ("git --weird clean -fdx", "hard_deny", "shell-git-clean"),
            ("git --weird status", "ask", "shell-git-option"),
            (
                "git branch -D topic",
                "hard_deny",
                "shell-git-branch-delete",
            ),
            ("git branch --list", "allow", "shell-git-branch-list"),
            ("git branch topic", "ask", "shell-git-branch"),
            ("git commit -m x", "ask", "shell-git"),
        ];
        for (text, effect, id) in cases {
            assert_eq!(rule(text), Some((effect.into(), id.into())), "{text}");
        }
    }

    #[test]
    fn wrappers_shells_and_windows_spellings_are_unwrapped() {
        let cases = [
            (
                "sudo -u root git push --force",
                "hard_deny",
                "shell-git-push-force",
            ),
            (
                "timeout 60 git push --force",
                "hard_deny",
                "shell-git-push-force",
            ),
            ("env A=1 git push", "ask", "shell-git-push"),
            ("GIT~1.EXE push -f", "hard_deny", "shell-git-push-force"),
            (
                "C:\\bin\\git.exe. reset --hard",
                "hard_deny",
                "shell-git-reset-hard",
            ),
            ("mywrap git push --force", "ask", "shell-wrapped-command"),
            ("rm -rf /tmp/x", "hard_deny", "shell-rm-recursive"),
            ("find . -delete", "hard_deny", "shell-find-delete"),
            ("find . -exec rm {} ;", "ask", "shell-find-exec"),
            ("git send-email x.patch", "ask", "shell-git-push"),
            (
                "git remote set-url --push origin x",
                "ask",
                "shell-git-push",
            ),
            ("npm publish", "ask", "shell-publish"),
            ("gh pr merge 1", "ask", "shell-publish"),
            ("gh pr view 1", "", ""),
            ("curl https://x", "ask", "shell-network"),
            ("python3 -m pytest -q", "allow", "shell-local"),
            ("sudo docker push img", "ask", "shell-publish"),
        ];
        for (text, effect, id) in cases {
            let expected = (!effect.is_empty()).then(|| (effect.into(), id.into()));
            assert_eq!(rule(text), expected, "{text}");
        }
        let shell = vec!["bash".into(), "-c".into(), "echo hi && git push -f".into()];
        let found = classify_shell(&shell).expect("verdict");
        assert_eq!(found.rule_id, "shell-git-push-force");
        assert_eq!(rule("echo hi"), None);
    }

    #[test]
    fn newline_ends_a_command_and_unknown_children_count() {
        assert_eq!(
            split_command_string("pytest -q\nssh x"),
            vec![
                vec!["pytest".to_string(), "-q".to_string()],
                vec!["ssh".to_string(), "x".to_string()],
            ]
        );
        let newline = vec!["sh".into(), "-c".into(), "pytest -q\nssh x".into()];
        assert_eq!(
            classify_shell(&newline).map(|v| v.rule_id),
            Some("shell-network".into())
        );
        let unknown = vec!["sh".into(), "-c".into(), "pytest -q; python3 -c x".into()];
        assert_eq!(
            classify_shell(&unknown).map(|v| (v.effect, v.rule_id)),
            Some(("ask", "shell-unknown".into()))
        );
        let reads = vec![
            "sh".into(),
            "-c".into(),
            "pytest; git diff -- s/a.txt".into(),
        ];
        assert_eq!(
            classify_shell(&reads).map(|v| v.read_paths),
            Some(vec!["s/a.txt".to_string()])
        );
        let many: Vec<String> = std::iter::once("unknown".to_string())
            .chain(std::iter::repeat_n("rm".to_string(), 200))
            .collect();
        assert_eq!(classify_shell(&many), None);
    }

    #[test]
    fn punctuation_split_matches_python_shlex() {
        assert_eq!(
            split_command_string("a 'b c'|d;e&&f # g"),
            vec![
                vec!["a".to_string(), "b c".to_string()],
                vec!["d".to_string()],
                vec!["e".to_string()],
                vec!["f".to_string(), "#".to_string(), "g".to_string()],
            ]
        );
        assert_eq!(
            split_command_string("x >out 'open"),
            vec![vec![
                "x".to_string(),
                ">out".to_string(),
                "'open".to_string()
            ]]
        );
        assert_eq!(
            split_command_string("a>b"),
            vec![vec!["a".to_string(), ">".to_string(), "b".to_string()]]
        );
    }
}
