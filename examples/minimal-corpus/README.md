# Minimal corpus

A workspace that already satisfies `panda init`, so a new user can see the
smallest valid layout before scaffolding their own:

```text
examples/minimal-corpus/
├── corpus/
│   ├── studies/
│   │   ├── INDEX.md        # registry: one row per study
│   │   └── example.md      # study card with frontmatter
│   └── validation/
│       └── validate.mjs    # minimal validator: JSON report + exit code contract
└── README.md
```

## Try it

From the repository root:

```bash
panda init --root examples/minimal-corpus --dry-run
panda doctor --root examples/minimal-corpus
panda validate --root examples/minimal-corpus
```

`panda doctor` will warn that no API key is set; that is expected. Add a key with
`panda auth set --root examples/minimal-corpus` before `panda run`.

The validator here is the same one `panda init --scaffold` writes: it checks that
`corpus/studies/INDEX.md` exists, that JSONL/JSON files parse, and that claims
are optional. Replace its checks with your corpus rules — Panda treats the report
as authoritative and never reimplements the checks.
