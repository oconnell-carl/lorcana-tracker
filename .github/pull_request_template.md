## What changed

<!-- One sentence, outcome not implementation. -->

## Verdict

<!-- Leave blank. The executor derives it from the reviewer's verdict with the table in risk-and-merge.md §3: SAFE TO MERGE, MERGE WITH CONDITIONS, or DO NOT MERGE. The reviewer's own words go in Provenance, not here. -->

**Tier:** <!-- A, B, C, or D. Proposed by the writer with a reason; confirmed or raised by the reviewer. Never lowered by the executor. -->

## Criteria

| Must | Result | Evidence |
|---|---|---|
|  |  |  |

## Not verified

<!-- Mandatory. What was not tested or checked, and what that costs. Never empty on a non-trivial change. -->

## Undo

<!-- The exact steps and how long they take. -->

---

<details>
<summary>Appendix</summary>

### Evidence

<!-- CI run, review report, verifier output, preview link. Links, not claims. -->

### Shape

<!-- One line: what it will look like, the approach chosen, and the fork declined. "No fork" is a valid answer. D26. -->

### Design

<!-- One line, for a change that adds a module, a type boundary or a rule family: the interface chosen over the one declined, and the criterion. "No new boundary" is a valid answer. D30. -->

### Provenance

- **Production:** Local FastAPI app (`python -m src.main`) + daily scheduled snapshot/report runs on home NUC (`home-server`); no public hosted web production or error stream — CI smoke checks and daily market report output stand in (D33).
<!-- Writer: model and harness. Reviewer: model, harness, rounds, finding dispositions, and the verdict in its own words. Security pass: its verdict. Domain pass: its verdict, or "not run, no claims path". Autonomy: which skill was invoked, or none. -->

### Decisions taken without the owner

<!-- Each default the agent chose, and why. "None" is a valid answer. -->

### Blast radius

<!-- Who or what is affected if this is wrong. Move this into the decision block for tier C and D. -->

### Security

<!-- Secrets, input handling, authorisation, dependency changes, and the security pass verdict with any open finding. For a claims path, the domain pass verdict and the source each changed figure comes from. -->

</details>
