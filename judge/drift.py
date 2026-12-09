"""List answer keys that newer rounds may have overtaken, from saved judgments. No calls.

A key is the latest round announced on or before the run date. A company is listed when at least --min-setups setups
name an event dated more than --gap-days after the key's date and on or before the run date, or when its key has no
date. Exit 1 when any company is listed, so a run is not scored on keys that need a look.
"""
from __future__ import annotations

import argparse
import json
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path

from judge.board import DEFAULT_JUDGMENTS


def day(value: object) -> date | None:
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--judgments-dir", type=Path, default=DEFAULT_JUDGMENTS)
    parser.add_argument("--run-date", type=date.fromisoformat, required=True, help="the day the providers were asked, YYYY-MM-DD")
    parser.add_argument("--min-setups", type=int, default=3)
    parser.add_argument("--gap-days", type=int, default=30)
    args = parser.parse_args()
    companies: dict[str, dict] = {}
    later: dict[str, list] = defaultdict(list)
    for path in sorted(args.judgments_dir.glob("*.json")):
        batch = json.loads(path.read_text())
        for record in batch["records"]:
            truth, vendor = record["ground_truth"], record["vendor"]
            key_day, answer_day = day(truth.get("latest_announced_on")), day(vendor.get("latest_announced_on"))
            companies[record["record_id"]] = {"domain": record["company_domain"], "key_stage": truth.get("latest_stage"),
                                              "key_date": truth.get("latest_announced_on")}
            if key_day and answer_day and key_day + timedelta(days=args.gap_days) < answer_day <= args.run_date:
                later[record["record_id"]].append([batch["provider"], vendor.get("latest_stage"), str(answer_day)])
    listed = 0
    for record_id, company in sorted(companies.items(), key=lambda item: item[1]["domain"]):
        if company["key_date"] and len(later[record_id]) < args.min_setups:
            continue
        listed += 1
        reason = "newer round named by setups" if company["key_date"] else "key has no date"
        print(json.dumps({"record_id": record_id, **company, "reason": reason, "setups": sorted(later[record_id])}))
    print(json.dumps({"companies": len(companies), "listed": listed}))
    return 1 if listed else 0


if __name__ == "__main__":
    raise SystemExit(main())
