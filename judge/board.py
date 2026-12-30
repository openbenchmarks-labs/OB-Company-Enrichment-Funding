"""Build the board from saved judgments: stage correct over every company in the cohort.

Every company counts in the denominator (a blank answer-key stage passes every
answer, rule 6 of the judge prompt). A company is correct when the judge says so.
"""
from __future__ import annotations

import argparse
import json
import math
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_JUDGMENTS = ROOT / "runs" / "judgments"
DEFAULT_RAW = ROOT / "runs" / "raw"


def percentile(sorted_values: list[int | float], pct: float) -> int | float | None:
    """Nearest-rank percentile over pre-sorted numeric values."""
    if not sorted_values:
        return None
    index = max(0, math.ceil(pct / 100 * len(sorted_values)) - 1)
    return sorted_values[index]


def extract_cell_cost(raw_payload: Any) -> tuple[float | None, tuple[str, float] | None]:
    """Return (usd_cost, (unit_name, unit_amount)) from a saved cell's `raw` envelope."""
    if not isinstance(raw_payload, dict):
        return None, None
    usd = raw_payload.get("cost_dollars")
    if usd is None:
        usd = raw_payload.get("search_price_usd_per_request")
    usd_cost = float(usd) if isinstance(usd, (int, float)) and not isinstance(usd, bool) else None

    if isinstance(raw_payload.get("credits_used"), (int, float)) and not isinstance(raw_payload.get("credits_used"), bool):
        return usd_cost, ("credit", float(raw_payload["credits_used"]))
    units = raw_payload.get("cost_units")
    unit_name = raw_payload.get("cost_unit")
    if isinstance(units, (int, float)) and not isinstance(units, bool) and isinstance(unit_name, str) and unit_name:
        return usd_cost, (unit_name, float(units))
    return usd_cost, None


def summarize_raw(raw_dir: Path, provider: str) -> dict[str, Any]:
    """Aggregate coverage, latency, and reported cost from raw provider cells."""
    provider_dir = raw_dir / provider
    if not provider_dir.is_dir():
        return {
            "raw_cells": 0, "status_counts": {}, "coverage_ok_pct": None,
            "median_latency_ms": None, "p95_latency_ms": None,
            "reported_cost_usd": None, "reported_cost_units": {},
        }
    status_counts: Counter[str] = Counter()
    latencies: list[int | float] = []
    usd_total = 0.0
    has_usd = False
    unit_totals: Counter[str] = Counter()
    cell_count = 0

    for path in sorted(provider_dir.glob("*.json")):
        cell = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(cell, dict):
            continue
        cell_count += 1
        status = cell.get("status") or "unknown"
        status_counts[str(status)] += 1
        latency = cell.get("latency_ms")
        if isinstance(latency, (int, float)) and not isinstance(latency, bool):
            latencies.append(latency)
        usd_cost, unit_cost = extract_cell_cost(cell.get("raw"))
        if usd_cost is not None:
            usd_total += usd_cost
            has_usd = True
        if unit_cost is not None:
            unit_totals[unit_cost[0]] += unit_cost[1]

    latencies.sort()
    return {
        "raw_cells": cell_count,
        "status_counts": dict(sorted(status_counts.items())),
        "coverage_ok_pct": round(100 * status_counts.get("ok", 0) / cell_count, 2) if cell_count else None,
        "median_latency_ms": percentile(latencies, 50),
        "p95_latency_ms": percentile(latencies, 95),
        "reported_cost_usd": round(usd_total, 6) if has_usd else None,
        "reported_cost_units": {k: round(v, 6) for k, v in sorted(unit_totals.items())},
    }


def build_board(
    judgments_dir: Path,
    *,
    raw_dir: Path | None = None,
    include_metrics: bool = False,
) -> list[dict[str, Any]]:
    """Aggregate per-provider accuracy and optional raw latency/cost/coverage metrics."""
    totals: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"eligible": 0, "correct": 0, "basis": Counter()}
    )
    seen: set[tuple[str, str]] = set()
    for path in sorted(judgments_dir.glob("*.json")):
        row = json.loads(path.read_text(encoding="utf-8"))
        provider = row["provider"]
        entry_totals = totals[provider]
        for judgment in row["judgments"]:
            key = (provider, judgment["record_id"])
            if key in seen:
                raise RuntimeError(f"duplicate judgment for {key}")
            seen.add(key)
            entry_totals["eligible"] += 1
            entry_totals["correct"] += 1 if judgment["correct"] else 0
            basis = judgment.get("decision_basis")
            if isinstance(basis, str) and basis:
                entry_totals["basis"][basis] += 1

    # Every setup must be judged on the same companies; a judge run that stopped part way, or a setup left out for our
    # own failures, would otherwise rank on fewer companies.
    ids = {provider: set() for provider in totals}
    for provider, record_id in seen:
        ids[provider].add(record_id)
    every = set().union(*ids.values()) if ids else set()
    short = {provider: len(every - got) for provider, got in ids.items() if got != every}
    if short:
        raise RuntimeError(f"setups judged on fewer companies than the others (missing count): {short}")

    board: list[dict[str, Any]] = []
    for provider, value in totals.items():
        eligible = value["eligible"]
        entry: dict[str, Any] = {
            "provider": provider,
            "eligible_stage_cases": eligible,
            "correct_stage_count": value["correct"],
            "stage_correct_yield_pct": round(100 * value["correct"] / eligible, 2) if eligible else None,
        }
        if include_metrics:
            entry["decision_basis_counts"] = dict(sorted(value["basis"].items()))
            if raw_dir is not None:
                entry.update(summarize_raw(raw_dir, provider))
        board.append(entry)

    board.sort(key=lambda row: (row["stage_correct_yield_pct"] is None, -(row["stage_correct_yield_pct"] or 0)))
    return board


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--judgments-dir", type=Path, default=DEFAULT_JUDGMENTS)
    parser.add_argument("--raw-dir", type=Path, default=DEFAULT_RAW)
    parser.add_argument("--metrics", action="store_true", help="Include decision basis, latency, coverage, and cost metrics from raw cells.")
    args = parser.parse_args()
    board = build_board(args.judgments_dir, raw_dir=args.raw_dir, include_metrics=args.metrics)
    print(json.dumps(board, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
