# Known issues

Defects the reviewer found that the change did not introduce. Append only. The
reviewer returns `pre-existing` findings in its report; the executor records them
in the `<!-- cstack-run -->` PR comment, and `cstack-retro` (or a housekeeping
PR) batch-appends them here. The writer does not edit this file.

| Found | Defect | Where | Evidence | Status |
|---|---|---|---|---|
| 2026-12-11 | Missing `Dict` import from `typing` raises `NameError: name 'Dict' is not defined` on import, breaking both `src.sealed_snapshot` and `src.main` | `src/sealed_snapshot.py:85` | Discovered during `cstack-start` onboarding smoke check (`python3 -c "import src.main"`) | fixed (PR #1) |
| 2026-12-11 | Deprecated FastAPI `@app.on_event("startup")` hook emits `DeprecationWarning` during app startup and tests | `src/main.py:42` | Observed during PR #1 hardening test runs; tracked in #2 | fixed (PR #21, closes #2) |
| 2026-12-11 | Independent collector daily budgets (`DAILY_CALL_BUDGET = 95`, `targeted_snapshot` `DEFAULT_BUDGET = 92`, `sealed_snapshot` `DEFAULT_BUDGET = 10`) could sum above the 100 req/day RapidAPI quota when run on the same day | `src/snapshot.py:26`, `src/targeted_snapshot.py:53`, `src/sealed_snapshot.py:33` | Observed during PR #1 code/domain review; tracked in #3 | fixed (PR #13, closes #3) |

## Rules

- A pre-existing finding never blocks a merge. It lands here instead.
- A row leaves the open set when a change fixes it, and that change links the row.
- An empty table is normal for a project with no review history yet.
- A defect that repeats here is a candidate for the eval set: it is a real miss the
  reviewer can be scored against.
