# Review log

Append only. One row per repeated finding class, and one row per eval run.

## Finding classes

A class is what repeats, not the line. "Screen-reader labels missing on new
controls" is a class. "Missing label on line 42" is not.

| Date | Class | Where the check now lives | Evidence |
|---|---|---|---|
| | | <!-- REVIEW.md, a lint rule, an eval case, or a line in a skill --> | |

A class with two rows and an empty "where the check now lives" column is a check
that was written down and never built. That is an audit finding, not a note.

## Eval runs

| Date | Set size | Recall | False positives | Change tested | Result |
|---|---|---|---|---|---|
| | | | | <!-- prompt, model, harness, or REVIEW.md --> | keep, revert, or none |

Keep the run history. A reviewer that looks fine today and was better last month is
a regression, and this table is the only place it shows.
