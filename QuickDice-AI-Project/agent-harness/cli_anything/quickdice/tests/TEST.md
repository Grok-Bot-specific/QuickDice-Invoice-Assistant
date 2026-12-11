# Test plan (written before test implementation)

## Inventory
- test_core.py: approximately 15 isolated tests of JSON, scopes and errors.
- test_full_e2e.py: approximately 10 installed-command tests with real backend.
- scripts/acceptance.py: separately authorized five-real-PDF workflow and repeat.

## Unit plan
Read-only Store must not initialize/write SQLite. Current-company selection and
explicit company scope must remain separate. Changed PDF hash must become pending.
Missing/modified Excel must become needs_attention. Counts distinguish candidate
generation from financial review. Errors must not expose exception text/secrets.
All seven commands, parse errors, missing paths/model, partial failure, --all,
cancel and no-argument JSON response need stable envelopes and exit codes.
Use synthetic data only for error/transport boundary tests, never accuracy claims.

## E2E plan
Resolve installed `cli-anything-quickdice` with CLI_ANYTHING_FORCE_INSTALLED=1.
Use actual Store, PDF scan and Excel export core. Subprocesses must work outside
project cwd. On the real current five-PDF dataset: run status → scan → process
→ invoice status → errors → results path. Repeat process. Compare all XLSX cells,
number formats, paths/hashes and source hashes with Phase 2B-A4 baseline. Compare
API journal attempt counts and GSCode reservations before/after. No GUI required.
Test source changes/corrupt PDF/company isolation on isolated fixture folders.
Preserve all prior core tests; run the full existing regression independently.

## Results
Final isolated harness run: 35 passed, 0 failed, 0 skipped. Installed-command mode required. The separate real-file acceptance reused legitimate A4 evidence and compared all five actual XLSX files. Full core regression is documented separately.


## Full final harness pytest output

```text
============================= test session starts =============================
platform win32 -- Python 3.12.14, pytest-9.1.1, pluggy-1.7.0 -- E:\QuickDice-AI-Project\.experiments\cli-venv\Scripts\python.exe
cachedir: .pytest_cache
rootdir: E:\QuickDice-AI-Project
configfile: pyproject.toml
collecting ... collected 35 items

agent-harness/cli_anything/quickdice/tests/test_core.py::test_readonly_queries_do_not_modify_configuration PASSED [  2%]
agent-harness/cli_anything/quickdice/tests/test_core.py::test_query_envelopes_and_no_vault[command0] PASSED [  5%]
agent-harness/cli_anything/quickdice/tests/test_core.py::test_query_envelopes_and_no_vault[command1] PASSED [  8%]
agent-harness/cli_anything/quickdice/tests/test_core.py::test_query_envelopes_and_no_vault[command2] PASSED [ 11%]
agent-harness/cli_anything/quickdice/tests/test_core.py::test_query_envelopes_and_no_vault[command3] PASSED [ 14%]
agent-harness/cli_anything/quickdice/tests/test_core.py::test_query_envelopes_and_no_vault[command4] PASSED [ 17%]
agent-harness/cli_anything/quickdice/tests/test_core.py::test_query_envelopes_and_no_vault[command5] PASSED [ 20%]
agent-harness/cli_anything/quickdice/tests/test_core.py::test_query_envelopes_and_no_vault[command6] PASSED [ 22%]
agent-harness/cli_anything/quickdice/tests/test_core.py::test_parse_errors_are_json_nonzero[command0] PASSED [ 25%]
agent-harness/cli_anything/quickdice/tests/test_core.py::test_parse_errors_are_json_nonzero[command1] PASSED [ 28%]
agent-harness/cli_anything/quickdice/tests/test_core.py::test_parse_errors_are_json_nonzero[command2] PASSED [ 31%]
agent-harness/cli_anything/quickdice/tests/test_core.py::test_process_missing_model_does_not_touch_vault PASSED [ 34%]
agent-harness/cli_anything/quickdice/tests/test_core.py::test_exception_never_discloses_secret PASSED [ 37%]
agent-harness/cli_anything/quickdice/tests/test_core.py::test_wrong_company_result_rejected PASSED [ 40%]
agent-harness/cli_anything/quickdice/tests/test_core.py::test_changed_folder_does_not_reuse_former_folder_results PASSED [ 42%]
agent-harness/cli_anything/quickdice/tests/test_core.py::test_hash_changed_new_version_pending PASSED [ 45%]
agent-harness/cli_anything/quickdice/tests/test_core.py::test_missing_or_changed_output_requires_attention PASSED [ 48%]
agent-harness/cli_anything/quickdice/tests/test_core.py::test_partial_batch_nonzero_and_never_financially_reviewed PASSED [ 51%]
agent-harness/cli_anything/quickdice/tests/test_core.py::test_corrupt_pdf_scan_reports_failure PASSED [ 54%]
agent-harness/cli_anything/quickdice/tests/test_core.py::test_live_status_uses_existing_journal PASSED [ 57%]
agent-harness/cli_anything/quickdice/tests/test_core.py::test_cancel_nonzero PASSED [ 60%]
agent-harness/cli_anything/quickdice/tests/test_core.py::test_core_engine_is_called_not_reimplemented PASSED [ 62%]
agent-harness/cli_anything/quickdice/tests/test_core.py::test_repl_uses_same_commands_and_does_not_store_history PASSED [ 65%]
agent-harness/cli_anything/quickdice/tests/test_full_e2e.py::TestCLISubprocess::test_seven_read_surfaces[command0] PASSED [ 68%]
agent-harness/cli_anything/quickdice/tests/test_full_e2e.py::TestCLISubprocess::test_seven_read_surfaces[command1] PASSED [ 71%]
agent-harness/cli_anything/quickdice/tests/test_full_e2e.py::TestCLISubprocess::test_seven_read_surfaces[command2] PASSED [ 74%]
agent-harness/cli_anything/quickdice/tests/test_full_e2e.py::TestCLISubprocess::test_seven_read_surfaces[command3] PASSED [ 77%]
agent-harness/cli_anything/quickdice/tests/test_full_e2e.py::TestCLISubprocess::test_seven_read_surfaces[command4] PASSED [ 80%]
agent-harness/cli_anything/quickdice/tests/test_full_e2e.py::TestCLISubprocess::test_seven_read_surfaces[command5] PASSED [ 82%]
agent-harness/cli_anything/quickdice/tests/test_full_e2e.py::TestCLISubprocess::test_help PASSED [ 85%]
agent-harness/cli_anything/quickdice/tests/test_full_e2e.py::TestCLISubprocess::test_failed_process_exit_code PASSED [ 88%]
agent-harness/cli_anything/quickdice/tests/test_full_e2e.py::TestCLISubprocess::test_invalid_company PASSED [ 91%]
agent-harness/cli_anything/quickdice/tests/test_full_e2e.py::TestCLISubprocess::test_missing_backend PASSED [ 94%]
agent-harness/cli_anything/quickdice/tests/test_full_e2e.py::TestCLISubprocess::test_subprocess_actual_pdf_scan PASSED [ 97%]
agent-harness/cli_anything/quickdice/tests/test_full_e2e.py::TestCLISubprocess::test_query_can_see_actual_export_core_output PASSED [100%]

- generated xml file: E:\QuickDice-AI-Project\agent-harness\reports\HARNESS-RELEASE-TEST-RESULTS.xml -
======================= 35 passed in 162.09s (0:02:42) ========================

```

## Existing core regression

424 tests executed: 423 passed, one Windows vault integration test failed under restricted execution. The same unchanged test passed under normal-user execution. Final aggregate has 459 distinct passing cases including the 35 harness tests; see reports/TEST-RESULTS.xml and original source XMLs.
