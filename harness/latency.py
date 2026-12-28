"""Report latency by setup from saved replies, without running or grading providers."""

from __future__ import annotations

import argparse
import shlex
import json
import subprocess
import sys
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
    if provider in {"nimble-lite", "nimble-standard", "seltz-search-web", "epochal-search"}:
        return "search_only", raw.get("search_latency_ms")
    if provider in {"crustdata", "zoominfo"} and not row.get("batch_response_file"):
        return "harness", None
    return "harness", row.get("latency_ms")


def vendor_clock(row: dict[str, Any]) -> int | None:
    """An agent job's run time by the vendor's own timestamps. Not the published latency, which is our clock like
    every other setup's; it is reported beside it as a check that our clock adds no more than its poll step."""
    provider = row["provider"]
    raw = row.get("raw") or {}
    if provider == "exa-agent":
        response = raw.get("response") or {}
        return duration_ms(response.get("createdAt"), response.get("completedAt"))
    if provider in {"parallel", "parallel-pro"}:
        run = (raw.get("result") or {}).get("run") or {}
        return duration_ms(run.get("created_at"), run.get("modified_at"))
    if provider in {"nimble-agents", "nimble-agents-medium", "nimble-agents-low"}:
        created = raw.get("create_response") or {}
        polls = raw.get("polls") or []
        finished = polls[-1] if polls else created
        return duration_ms(created.get("created_at"), finished.get("completed_at"))
    return None


WARM_UP_FILE = "warm_up.json"


def p90(values: list[float]) -> float | None:
    """Nearest-rank 90th percentile."""
    if not values:
        return None
    ordered = sorted(values)
    return ordered[-(-len(ordered) * 9 // 10) - 1]


def warm_up_files(directory: Path) -> frozenset[str]:
    path = directory / WARM_UP_FILE
    return frozenset(json.loads(path.read_text())["files"]) if path.exists() else frozenset()


def summarize(directory: Path) -> dict[str, Any]:
    statuses: Counter[str] = Counter()
    timings = defaultdict(dict)
    model_ms: list[int] = []
    untimed = 0
    warm_up = warm_up_files(directory)
    for path in directory.glob("*.json"):
        if path.name == WARM_UP_FILE or path.name in warm_up:
            continue
        row = json.loads(path.read_bytes())
        if row.get("provider") != directory.name:
            continue
        status = row["status"]
        statuses[status] += 1
        if status != "ok":
            continue
        extraction = (row.get("raw") or {}).get("extraction") or {}
        if extraction.get("latency_ms") is not None:
            model_ms.append(extraction["latency_ms"])
        basis, value = measured_latency(row)
        if value is None:
            untimed += 1
            continue
        batch = row.get("batch_response_file")
        method = f"{basis}_connection_adjusted" if row.get("connection_setup_excluded") else f"{basis}_wall"
        if batch:
            method += "_per_batch"
        original = row.get("latency_ms")
        timings[method][batch or path.name] = (value, original)
        check = vendor_clock(row)
        if check is not None:
            timings["vendor_clock_check"][path.name] = (check, None)
    measurements: dict[str, Any] = {}
    for method, calls in sorted(timings.items()):
        values = [value for value, _ in calls.values()]
        originals = [original for _, original in calls.values() if original is not None]
        measurements[method] = {
            "timed": len(values),
            "median_ms": median(values),
            "p90_ms": p90(values),
            "stored_median_ms": median(originals) if originals else None,
        }
    return {"rows": statuses.total(), "statuses": dict(statuses), "untimed_ok": untimed, "measurements": measurements,
            "model_median_ms": median(model_ms) if model_ms else None, "model_calls": len(model_ms)}


def runner_command(setup: str, input_path: Path, out: Path, extra: list[str]) -> list[str]:
    from harness import data_apis, run_research  # imported here: the report reads saved files and needs no HTTP stack

    if setup in data_apis.PROVIDERS:
        return [sys.executable, "-m", "harness.run_data_apis", "--only", setup, "--input", str(input_path),
                "--raw-dir", str(out), *extra]
    if setup in run_research.PROVIDERS:
        return [sys.executable, "-m", "harness.run_research", setup, "--input", str(input_path),
                "--raw-dir", str(out / setup), "--concurrency", "1", *extra]
    raise ValueError(f"{setup}: not an item-at-a-time setup; batched runners (crustdata, zoominfo) are not latency-passed")


def first_case_csv(path: Path) -> str:
    lines = path.read_text(encoding="utf-8-sig").splitlines(keepends=True)
    return "".join(lines[:1] if lines[0].lstrip().startswith("{") else lines[:2])


def run_pass(setups: list[str], input_path: Path, out: Path, dry_run: bool) -> None:
    """One setup after another, one item at a time. Each setup first runs one untimed warm-up item (its connection
    opens; the item is not counted). Finished items are skipped by the runners, so a rerun continues the pass."""
    out.mkdir(parents=True, exist_ok=True)
    for setup in setups:
        if dry_run:
            print(shlex.join(runner_command(setup, input_path, out, [])), "  # warm-up: first item, untimed, then the full run")
            continue
        raw = out / setup
        if not (raw / WARM_UP_FILE).exists():
            before = {path.name for path in raw.glob("*.json")} if raw.exists() else set()
            first = out / "warm_up" / f"{setup}.csv"
            first.parent.mkdir(parents=True, exist_ok=True)
            first.write_text(first_case_csv(input_path))
            subprocess.run(runner_command(setup, first, out, []), check=True)
            raw.mkdir(parents=True, exist_ok=True)
            new = sorted(path.name for path in raw.glob("*.json") if path.name not in before)
            (raw / WARM_UP_FILE).write_text(json.dumps({"files": new, "note": "first item, untimed, not counted"}, indent=2) + "\n")
        subprocess.run(runner_command(setup, input_path, out, []), check=True)


def write_report(raw_dir: Path) -> Path:
    report = {directory.name: summarize(directory) for directory in sorted(raw_dir.iterdir()) if directory.is_dir()}
    report = {setup: row for setup, row in report.items() if row["rows"]}
    (raw_dir / "latency.json").write_text(json.dumps(report, indent=2) + "\n")
    lines = [
        "# Latency by setup", "",
        "Vendor call latency: successful calls only; our connection setup and failed tries left out. Poll waits stay in, "
        "because the vendor is still working during them. The untimed warm-up item is not counted. Agent jobs (Parallel "
        "Task, Exa agent, Nimble agents) are timed by us like every other setup, from the create request to the reply "
        "that carries the finished result, polled every 2 s; their own run clock is the vendor_clock_check row, not a "
        "latency. Jobs without a vendor "
        "clock (Firecrawl agent) are timed by us, with an error bar of one 5 s poll step. A setup that searches and then "
        "reads the results with our extraction model has the search call as its vendor time and the model call in its "
        "own column.", "",
        "| Setup | Basis | Median ms | p90 ms | Timed calls | Items ok | Untimed ok | Extraction model median ms |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for setup, row in report.items():
        ok, untimed = row["statuses"].get("ok", 0), row["untimed_ok"]
        model = "—" if row["model_median_ms"] is None else row["model_median_ms"]
        if not row["measurements"]:
            lines.append(f"| {setup} | none | — | — | 0 | {ok} | {untimed} | {model} |")
        for method, m in row["measurements"].items():
            lines.append(f"| {setup} | {method} | {m['median_ms']} | {m['p90_ms']} | {m['timed']} | {ok} | {untimed} "
                         f"| {model} |")
    path = raw_dir / "latency.md"
    path.write_text("\n".join(lines) + "\n")
    return path


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("raw_dir", type=Path, nargs="?", help="Summarize saved replies in this directory.")
    parser.add_argument("--write", action="store_true", help="With raw_dir: also write latency.md and latency.json there.")
    parser.add_argument("--run", metavar="SETUPS", help="Latency pass: comma-separated setups, run in this order.")
    parser.add_argument("--input", type=Path, help="Companies CSV for --run.")
    parser.add_argument("--out", type=Path, help="Output root for --run.")
    parser.add_argument("--dry-run", action="store_true", help="With --run: show each runner's plan, make no calls.")
    args = parser.parse_args()
    if args.run:
        if not args.input or not args.out:
            parser.error("--run needs --input and --out")
        run_pass([setup.strip() for setup in args.run.split(",") if setup.strip()], args.input, args.out, args.dry_run)
        if not args.dry_run:
            print(write_report(args.out))
        return 0
    if not args.raw_dir:
        parser.error("give raw_dir, or --run")
    if args.write:
        print(write_report(args.raw_dir))
        return 0
    report = {directory.name: summarize(directory) for directory in sorted(args.raw_dir.iterdir()) if directory.is_dir()}
    print(json.dumps({provider: row for provider, row in report.items() if row["rows"]}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
