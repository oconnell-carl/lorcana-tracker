# Holdout tests

This directory holds owner-maintained holdout tests outside the writer's scope.

- Writers must never edit files in `holdout/`.
- `.github/workflows/cstack-holdout.yml` fails any pull request whose diff touches `holdout/`.
- `.github/cstack/tier-map.json` classifies `holdout/` as Tier D.
