# QuickDice CLI (private PoC)

Requires this existing Windows project and its working `.venv`, data and models.
No ERP integration. Uses the same Python services as the GUI, not screen controls.

Install locally: see `agent-harness/install.ps1`. The isolated environment borrows
the existing application dependency path but never installs into its `.venv`.
Use `.\agent-harness\quickdice.cmd --json status` from the project, or add
`.experiments\cli-venv\Scripts` to the current shell PATH for `quickdice`.

Commands (global --json / --verbose / --company ID come before subcommands):

```text
quickdice --json status
quickdice --json company list
quickdice --json invoice scan
quickdice --json invoice process --all
quickdice --json invoice status
quickdice --json errors list
quickdice --json results path
```

`invoice process --all` authorizes processing the current company's entire saved
invoice root with its configured Gemini platform; uncached inputs may be uploaded
and incur unknown cost. An Agent needs user authorization before this command.
No GUI confirmation is required. Ctrl+C pauses after the current request, then
repeat the same command to resume. No automatic retries of uncertain API requests.
No price/quantity/Code/Unit rules are implemented here.

All operation responses are JSON v1 envelopes (compact with --json), stdout only;
help is text. Nonzero exit means command/batch failure. `errors list` is a successful
query even if its data contains problems. `process` returns nonzero for incomplete
output. `--verbose` exposes only safe adapter diagnostics, never raw model data.
No arguments opens the official REPL skin in a terminal; in a pipe, returns status.

The environment variable QUICKDICE_PROJECT_ROOT can select an isolated **data**
root for tests; business code always comes from the original sibling src folder.
Do not use it to mix companies or bypass authorization. --company selects an
existing company without changing the GUI's saved active company.

Uninstall: remove the isolated `cli-venv` environment and `agent-harness` directory;
optionally remove `.experiments/CLI-Anything` and the installed user CLI-Anything
Skill. Retain audit reports if needed. No main source revert/database migration.
No global PATH change, package publication or private-source upload is performed.
