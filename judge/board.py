"""Build the board from saved judgments: stage correct over every company in the cohort.

Every company counts in the denominator (a blank answer-key stage passes every
answer, rule 6 of the judge prompt). A company is correct when the judge says so.
"""
from __future__ import annotations

import argparse
import json
from collections import defaultdict
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_JUDGMENTS = ROOT / "runs" / "judgments"
JUDGE_FIELDS = ("judge_model", "judge_reasoning_effort", "prompt_sha256", "schema_sha256")


def judge_signature(row: dict[str, Any]) -> tuple[str | None, ...] | None:
    """Return the recorded judge signature tuple, or None for legacy files without metadata."""
    values = tuple(row.get(field) for field in JUDGE_FIELDS)
    return values if any(value is not None for value in values) else None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--judgments-dir", type=Path, default=DEFAULT_JUDGMENTS)
    parser.add_argument("--allow-mixed-judge", action="store_true", help="Allow ranking setups graded under different judge configs.")
    args = parser.parse_args()
    totals: dict[str, dict[str, int]] = defaultdict(lambda: {"eligible": 0, "correct": 0})
    seen: set[tuple[str, str]] = set()
    signatures: dict[str, set[tuple[str | None, ...] | None]] = defaultdict(set)
    for path in sorted(args.judgments_dir.glob("*.json")):
        row = json.loads(path.read_text())
        provider = row["provider"]
        signatures[provider].add(judge_signature(row))
        for judgment in row["judgments"]:
            key = (provider, judgment["record_id"])
            if key in seen:
                raise RuntimeError(f"duplicate judgment for {key}")
            seen.add(key)
            totals[provider]["eligible"] += 1
            totals[provider]["correct"] += 1 if judgment["correct"] else 0
    # Every setup must be judged on the same companies; a judge run that stopped part way, or a setup left out for our
    # own failures, would otherwise rank on fewer companies.
    ids = defaultdict(set)
    for provider, record_id in seen:
        ids[provider].add(record_id)
    every = set().union(*ids.values()) if ids else set()
    short = {provider: len(every - got) for provider, got in ids.items() if got != every}
    if short:
        raise RuntimeError(f"setups judged on fewer companies than the others (missing count): {short}")
    if not args.allow_mixed_judge:
        distinct = {sig for sigs in signatures.values() for sig in sigs}
        if len(distinct) > 1:
            summary = {
                provider: [dict(zip(JUDGE_FIELDS, sig)) if sig else "legacy_no_metadata" for sig in sorted(sigs, key=str)]
                for provider, sigs in sorted(signatures.items())
            }
            raise RuntimeError(f"setups judged under different judge configurations: {summary}")
    board = sorted(
        ({"provider": provider, "eligible_stage_cases": value["eligible"], "correct_stage_count": value["correct"],
          "stage_correct_yield_pct": round(100 * value["correct"] / value["eligible"], 2)}
         for provider, value in totals.items()),
        key=lambda row: -row["stage_correct_yield_pct"],
    )
    print(json.dumps(board, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
