#!/usr/bin/env python3
"""Compute a change's minimum risk tier from a tier map and a list of files.

    tier-floor.py --map tier-map.json --files <path|-> [--declared X]

Reads the changed file list, one path per line, and prints the tier each file
forces. The change's floor is the highest of them. The declared tier is what the
merge card says; it may be higher than the floor and never lower.

Exit codes:
  0  the declared tier meets the floor
  1  the declared tier is missing or below the floor
  2  the map or the file list could not be read

This script only applies the project's own map. It does not know what a path
means, it never lowers a tier, and it is deliberately not a model.
"""

import argparse
import json
import sys

ORDER = {"A": 0, "B": 1, "C": 2, "D": 3}


def load_map(path):
    """Return (rules, default) where rules is [(pattern, tier)]."""
    with open(path, encoding="utf-8") as f:
        m = json.load(f)

    default = m.get("default", "C")
    if default not in ORDER:
        raise ValueError(f"default tier {default!r} is not A, B, C or D")

    rules = []
    for tier, patterns in m.get("paths", {}).items():
        if tier not in ORDER:
            raise ValueError(f"tier {tier!r} in paths is not A, B, C or D")
        if isinstance(patterns, str):
            patterns = [patterns]
        for p in patterns:
            if p.endswith("/"):
                kind = "prefix"
            elif p.endswith("*"):
                kind = "glob_prefix"
            else:
                kind = "exact"
            rules.append((kind, p, tier))

    for tier, suffixes in m.get("suffixes", {}).items():
        if tier not in ORDER:
            raise ValueError(f"tier {tier!r} in suffixes is not A, B, C or D")
        if isinstance(suffixes, str):
            suffixes = [suffixes]
        for s in suffixes:
            rules.append(("suffix", s, tier))

    return rules, default


def tier_for(path, rules, default):
    """The most specific rule wins. A tie goes to the higher tier."""
    best = None  # (specificity, tier)
    for kind, pattern, tier in rules:
        if kind == "prefix":
            if path != pattern[:-1] and not path.startswith(pattern):
                continue
            specificity = len(pattern)
        elif kind == "glob_prefix":
            stem = pattern[:-1]
            if not path.startswith(stem):
                continue
            specificity = len(stem)
        elif kind == "exact":
            if path != pattern:
                continue
            # An exact file rule beats a directory rule of the same length.
            specificity = len(pattern) + 1
        else:
            if not path.endswith(pattern):
                continue
            specificity = len(pattern)
        if (
            best is None
            or specificity > best[0]
            or (specificity == best[0] and ORDER[tier] > ORDER[best[1]])
        ):
            best = (specificity, tier)
    return best[1] if best else default


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--map", required=True, help="the project's tier-map.json")
    ap.add_argument("--files", required=True, help="changed file list, or - for stdin")
    ap.add_argument("--declared", default="", help="the tier on the merge card")
    ap.add_argument("--null", "-z", action="store_true", help="file list is NUL-delimited (git diff -z)")
    a = ap.parse_args()

    try:
        rules, default = load_map(a.map)
    except (OSError, ValueError) as e:
        print(f"error: cannot read the tier map: {e}", file=sys.stderr)
        return 2

    try:
        if a.files == "-":
            raw = sys.stdin.read()
        else:
            with open(a.files, encoding="utf-8") as f:
                raw = f.read()
    except OSError as e:
        print(f"error: cannot read the file list: {e}", file=sys.stderr)
        return 2

    if a.null or "\0" in raw:
        files = [entry for entry in raw.split("\0") if entry]
    else:
        files = [line.rstrip("\r") for line in raw.split("\n") if line.rstrip("\r")]
    if not files:
        print("No files in the diff. No floor to check.")
        return 0

    floor = "A"
    forced = []
    for path in files:
        tier = tier_for(path, rules, default)
        if ORDER[tier] > ORDER[floor]:
            floor = tier
        if ORDER[tier] >= ORDER["C"]:
            forced.append(f"  {path}: {tier}")

    if forced:
        print("Paths that raise the floor:")
        print("\n".join(forced))
    print(f"Floor: {floor}")

    declared = (a.declared or "").strip().upper()
    if not declared:
        print(
            "error: the pull request does not state a tier. "
            "Put '**Tier:** A|B|C|D' in the card.",
            file=sys.stderr,
        )
        return 1
    if declared not in ORDER:
        print(f"error: declared tier {declared!r} is not A, B, C or D", file=sys.stderr)
        return 1
    if ORDER[declared] < ORDER[floor]:
        print(
            f"error: the card declares {declared}, and the tier map requires at "
            f"least {floor}.",
            file=sys.stderr,
        )
        print("Either raise the tier or split the change.", file=sys.stderr)
        return 1

    if ORDER[declared] > ORDER[floor]:
        print(f"Declared {declared}, above the floor {floor}. Allowed.")
    else:
        print(f"Declared {declared}, which is the floor.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
