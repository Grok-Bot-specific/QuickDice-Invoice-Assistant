# QuickDice CLI PoC architecture / SOP

Target: existing Phase 2B-A4 in the parent project. Private; never publish.

GUI Start calls `fast_batch.execute`, with `batch_manifest.scan`, `Store.config`
and `fast_batch.choose_model`. CLI calls these exact services, not GUI controls.
Core owns OCR/AI, Unit/Code, GSCode transactions, 17-column Excel, cache identities,
PDF scope, QLockFile and recovery. Read commands use Store's existing methods on
read-only connections. The adapter owns only command parsing and JSON projections.

No independent invoice engine, database schema or business session is introduced.
No GUI import, screenshot, REPL undo/redo, preview or ERP adapter is appropriate to
this seven-command PoC. REPL reuses the one-shot commands, with no separate state.
`process --all` is an explicit scoped cloud operation, not a dry-run. Agents must
already have user permission. Ctrl+C requests cooperative cancellation, not a
second request. Re-execution uses the core's recovery policy, never forces retry.

JSON schema: quickdice-cli/v1. All operation responses contain success, command,
data, warnings, errors. Failure adds error_code/message/retryable; nonzero exit.
No secrets/raw model JSON/prompts/stack traces, including --verbose. For imported
errors only allowlisted adapter messages and exception type are emitted.

CLI-Anything method: source analysis → minimal architecture → Click/namespace
implementation → TEST.md first → unit/native/subprocess tests → generated Skill
then reviewed safety-specific corrections → isolated local editable installation.
No CLI-Hub / PyPI publication. Official helper provenance recorded separately.
