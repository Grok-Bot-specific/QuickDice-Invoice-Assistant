---
name: cli-anything-quickdice
description: Scan company invoices, run the existing QuickDice AI-to-Excel batch, inspect warnings and locate outputs through the private Windows CLI. No ERP access.
---

# QuickDice Agent CLI

Use for company invoice scans, batch processing, Excel generation, task status and
business warnings. Use the installed `quickdice` (alias `cli-anything-quickdice`)
in `.experiments/cli-venv/Scripts`, or `agent-harness/quickdice.cmd`. Requires the
existing project and its Python 3.12+ environment. This private package is **not on
PyPI**. Install locally with `agent-harness/install.ps1` only.

Always put `--json` before the command and parse stdout as one JSON document:

```text
quickdice --json status
quickdice --json company list
quickdice --json invoice scan
quickdice --json invoice process --all
quickdice --json invoice status
quickdice --json errors list
quickdice --json results path
```

`invoice process --all` can upload uncached PDFs to the current company's configured
Gemini model and incur fees. Execute only when the user has authorized that company
and folder scope. Scan first; do not extend authorization to another company or
new scope. Reuse Windows Credential Manager through the core; never read keys
directly, request them in chat, print them or pass them as command arguments.

Check process exit code **and** `success`. Response schema `quickdice-cli/v1` has
`command`, `data`, `warnings`, `errors`; failure also has `error_code`, `message`,
`retryable`. Unknown costs remain unknown. Failure details are also on stdout,
not necessarily stderr. Warnings may accompany successful Excel generation.
Use `data.files` for per-PDF status; do not infer financial approval from success.

Ctrl+C requests pause after the in-flight request. Re-run the same command to use
core cache/recovery. Never force-delete journals or retry uncertain paid calls.
`--company ID` can select an existing company without changing GUI selection, but
requires its own scope authorization. `--verbose` only adds safe diagnostics.

Do not operate ERP, change source PDFs, change Unit/Code/Excel mapping rules, access
keys directly, or claim files were accepted by ERP or financially reviewed.
No GUI, screenshots or mouse are needed. No undo/redo, project-new, or public-hub
commands exist. Interactive REPL uses the same commands and no saved history.
