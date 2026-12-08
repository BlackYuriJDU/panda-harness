# Quickstart (Windows-first)

A copy-paste path from zero to a green workspace on Windows PowerShell 7. The
same commands work on macOS/Linux with the activation line changed.

## 1. Prerequisites

```powershell
python --version   # 3.12 or newer
node --version     # 20 or newer, only for `panda validate`
```

If `python` opens the Microsoft Store, install Python 3.12+ from python.org and
tick **Add python.exe to PATH**. Node 20+ is required by the corpus validator,
not by the agent loop.

## 2. Install from source

```powershell
git clone https://github.com/BlackYuriJDU/panda-harness.git
cd panda-harness
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -e ".[mcp]"
```

If PowerShell refuses to run the activation script, allow it for the current
process only:

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
```

Omit `[mcp]` if you do not need `panda mcp serve`.

## 3. First run

**With an existing corpus** (a directory containing
`corpus/validation/validate.mjs`):

```powershell
cd C:\path\to\my-corpus
panda setup
```

**Without a corpus**:

```powershell
mkdir C:\path\to\my-corpus
cd C:\path\to\my-corpus
panda setup
```

`panda setup` creates the minimal validator and studies registry when they are
missing, asks for the model (press Enter for the default), asks for the API key
(empty to skip), and finishes with `panda doctor`. A missing key is a warning:
the workspace is valid, but `panda run` needs a key later.

Set the key for the current shell instead of storing it:

```powershell
$env:OPENCODE_API_KEY = "sk-..."   # macOS/Linux: export OPENCODE_API_KEY=...
```

## 4. Verify and run

```powershell
panda doctor
panda models
panda run "List the registered studies."
```

Open the interactive cockpit with `panda`; use `panda --plain` on terminals
without full-screen support.

## 5. Try the committed example

From the repository root, without writing anything:

```powershell
panda doctor --root examples/minimal-corpus
panda validate --root examples/minimal-corpus
```

`doctor` warns about the missing key and about the example not being a git
repository; both are expected. The validator exits `0`.

## 6. Measure the harness itself

No key, no network, no corpus:

```powershell
panda bench
panda bench --json
```

A regression against `bench/baseline.json` exits `1`. Rebaseline only with a real
run: `panda bench --update-baseline`.

## Troubleshooting

See [`TROUBLESHOOTING.md`](TROUBLESHOOTING.md) for missing key, missing validator,
missing Node, terminal issues, and exit codes.
