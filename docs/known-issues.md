# Known issues

Defects the reviewer found that the change did not introduce. Append only. The
reviewer returns `pre-existing` findings in its report; the executor records them
in the `<!-- cstack-run -->` PR comment, and `cstack-retro` (or a housekeeping
PR) batch-appends them here. The writer does not edit this file.

| Found | Defect | Where | Evidence | Status |
|---|---|---|---|---|
| 2026-12-11 | Missing `Dict` import from `typing` raises `NameError: name 'Dict' is not defined` on import, breaking both `src.sealed_snapshot` and `src.main` | `src/sealed_snapshot.py:85` | Discovered during `cstack-start` onboarding smoke check (`python3 -c "import src.main"`) | open |

## Rules

- A pre-existing finding never blocks a merge. It lands here instead.
- A row leaves the open set when a change fixes it, and that change links the row.
- An empty table is normal for a project with no review history yet.
- A defect that repeats here is a candidate for the eval set: it is a real miss the
  reviewer can be scored against.
