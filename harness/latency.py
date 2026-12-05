"""Report latency by setup from saved replies, without running or grading providers."""

from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from statistics import median
from typing import Any


def duration_ms(start: str | None, finish: str | None) -> int | None:
    try:
        begin, end = datetime.fromisoformat(start), datetime.fromisoformat(finish)
    except (TypeError, ValueError):
        return None
    if begin.tzinfo is None or end.tzinfo is None or end < begin:
        return None
    return round((end - begin).total_seconds() * 1000)


def measured_latency(row: dict[str, Any]) -> tuple[str, int | float | None]:
    provider = row["provider"]
    raw = row.get("raw") or {}
    if provider in {"nimble-lite", "nimble-standard", "seltz-search-web"}:
        return "search_only", raw.get("search_latency_ms")
    if provider == "exa-agent":
        response = raw.get("response") or {}
        return "vendor_clock", duration_ms(response.get("createdAt"), response.get("completedAt"))
    if provider == "parallel":
        run = (raw.get("result") or {}).get("run") or {}
        return "vendor_clock", duration_ms(run.get("created_at"), run.get("modified_at"))
    if provider in {"nimble-agents", "nimble-agents-medium"}:
        created = raw.get("create_response") or {}
        polls = raw.get("polls") or []
        finished = polls[-1] if polls else created
        return "vendor_clock", duration_ms(created.get("created_at"), finished.get("completed_at"))
    if provider in {"crustdata", "zoominfo"} and not row.get("batch_response_file"):
        return "harness", None
    return "harness", row.get("latency_ms")


def summarize(directory: Path) -> dict[str, Any]:
    statuses: Counter[str] = Counter()
    timings = defaultdict(dict)
    untimed = 0
    for path in directory.glob("*.json"):
        row = json.loads(path.read_bytes())
        if row.get("provider") != directory.name:
            continue
        status = row["status"]
        statuses[status] += 1
        if status != "ok":
            continue
        basis, value = measured_latency(row)
        if value is None:
            untimed += 1
            continue
        batch = row.get("batch_response_file")
        method = basis if basis == "vendor_clock" else (
            f"{basis}_connection_adjusted" if row.get("connection_setup_excluded") else f"{basis}_wall"
        )
        if batch:
            method += "_per_batch"
        original = row.get("latency_ms")
        timings[method][batch or path.name] = (value, original)
    return {
        "rows": statuses.total(), "statuses": dict(statuses), "untimed_ok": untimed,
        "measurements": {
            method: {
                "timed": len(calls),
                "median_ms": median(value for value, _ in calls.values()),
                "stored_median_ms": median(originals) if (originals := [
                    original for _, original in calls.values() if original is not None
                ]) else None,
            }
            for method, calls in sorted(timings.items())
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("raw_dir", type=Path)
    args = parser.parse_args()
    report = {directory.name: summarize(directory) for directory in sorted(args.raw_dir.iterdir()) if directory.is_dir()}
    print(json.dumps({provider: row for provider, row in report.items() if row["rows"]}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
