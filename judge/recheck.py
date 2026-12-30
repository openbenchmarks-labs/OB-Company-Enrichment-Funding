"""Apply the judge's code checks (stale_event()) to saved judgments, with no model call.

Reads every batch file in --judgments-dir, writes the rechecked files to --output-dir (same names) and prints each
verdict that changed. Run judge.board on the output dir for the new board.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from judge.judge import DEFAULT_OUTPUT_DIR, stale_event


def recheck(batch: dict) -> tuple[dict, list[dict]]:
    records = {row["record_id"]: row for row in batch["records"]}
    judgments, changed = [], []
    for old in batch["judgments"]:
        new = stale_event(records[old["record_id"]], old)
        judgments.append(new)
        if new["correct"] != old["correct"]:
            record = records[old["record_id"]]
            changed.append({"provider": batch["provider"], "record_id": old["record_id"], "company": record["company_name"],
                            "key": record["ground_truth"], "vendor": record["vendor"], "reason": new["reason"]})
    return {**batch, "judgments": judgments}, changed


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--judgments-dir", type=Path, default=DEFAULT_OUTPUT_DIR)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    if args.output_dir.resolve() == args.judgments_dir.resolve():
        raise SystemExit("--output-dir must differ from --judgments-dir, so the model's verdicts are kept")
    args.output_dir.mkdir(parents=True, exist_ok=True)
    for path in sorted(args.judgments_dir.glob("*.json")):
        batch, changed = recheck(json.loads(path.read_text()))
        (args.output_dir / path.name).write_text(json.dumps(batch, indent=2) + "\n")
        for row in changed:
            print(json.dumps(row), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
