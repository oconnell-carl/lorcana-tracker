# Review log

Append only. One row per repeated finding class, and one row per eval run.

## Finding classes

A class is what repeats, not the line. "Screen-reader labels missing on new
controls" is a class. "Missing label on line 42" is not.

| Date | Class | Where the check now lives | Evidence |
|---|---|---|---|
| 2026-12-11 | `dotenv-before-module-import` | `tests/test_invariants.py::test_dotenv_loads_before_module_level_env_reads` (PR #1) and `docs/decisions.md` (Environment loading) | PR #1 (`F1`, `P1`, `F3`): reordering `load_dotenv()` for `ruff` `E402` shifted module-level `os.environ` reads ahead of `.env` loading and broke foreign-cwd execution until anchored in `src/__init__.py` |
| 2026-12-11 | `incomplete-AST-import-spelling` | `tests/test_invariants.py::test_internal_import_resolver_catches_all_spellings` (PR #1) and `tests/test_invariants.py::test_module_layer_import_boundaries_traverses_nested_subpackages` (PR #16, closes #5) | PR #1 (`V1`): initial AST layer-boundary checker missed `from src import main` |
| 2026-12-11 | `comment-strip-rationale-loss` | `tests/test_invariants.py::test_claims_domain_constants_pinned_to_decisions` and `tests/test_invariants.py::test_claims_domain_constants_validator_detects_drift` (PR #22, closes #6), plus `docs/decisions.md` | PR #1 (`C1`, `C2`): stripping inline `#` comments on `claims` paths dropped documented rationale for `DAILY_CALL_BUDGET = 95` and the `0.5s` courtesy delay until Domain R1 flagged them |
| 2026-12-11 | `env-metadata-leak-in-public-docs` | `tests/test_invariants.py::test_no_private_network_or_local_paths` and `tests/test_invariants.py::test_private_network_and_local_path_detector_catches_leaks` (PR #16, closes #5) | PR #1 (`S1`): a personal environment hostname leaked into public docs and PR templates until Security R1 flagged it |

A class with two rows and an empty "where the check now lives" column is a check
that was written down and never built. That is an audit finding, not a note.

## Eval runs

Eval baseline is still pending (0 eval runs recorded; reviewer recall and false-positive rate are not yet measured).

| Date | Set size | Recall | False positives | Change tested | Result |
|---|---|---|---|---|---|
| | | | | <!-- prompt, model, harness, or REVIEW.md --> | keep, revert, or none |

Keep the run history. A reviewer that looks fine today and was better last month is
a regression, and this table is the only place it shows.
