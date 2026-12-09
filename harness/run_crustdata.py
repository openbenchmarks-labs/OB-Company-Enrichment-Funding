#!/usr/bin/env python3
"""Rate-limited Crustdata funding enrichment for the benchmark cohort."""

from __future__ import annotations

import argparse
import json
import os
import time
from datetime import UTC, datetime
from pathlib import Path
from urllib.error import HTTPError

from harness.cases import read_cases
from harness.data_apis import connect_seconds, failure_class, load_environment, vendor_session


ROOT = Path(__file__).resolve().parents[1]
INPUT = ROOT / "data" / "sample.csv"
RAW = ROOT / "runs" / "raw" / "crustdata"
BATCH_RAW = ROOT / "runs" / "raw" / "crustdata-batches"
URL = "https://api.crustdata.com/company/enrich"
CHUNK_SIZE = 25  # API maximum.
REQUEST_INTERVAL_SECONDS = 4.1  # 14.6 requests/minute; API limit is 15.


def now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def write(path: Path, body: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(body, indent=2) + "\n")
    temporary.replace(path)


def is_final(path: Path) -> bool:
    if not path.exists():
        return False
    return json.loads(path.read_text()).get("status") in {"ok", "not_found"}


def choose(matches: list[dict], domain: str) -> dict | None:
    if not matches:
        return None
    # Highest confidence wins; exact primary-domain match resolves score ties.
    return max(matches, key=lambda match: (
        match.get("confidence_score") or 0,
        (((match.get("company_data") or {}).get("basic_info") or {}).get("primary_domain") or "").lower() == domain.lower(),
    ))


def request(domains: list[str]) -> list[dict]:
    headers = {
        "authorization": f"Bearer {os.environ['CRUSTDATA_API_KEY']}",
        "content-type": "application/json",
        "x-api-version": "2025-11-01",
    }
    payload = json.dumps({"domains": domains, "exact_match": True, "fields": ["funding"]}).encode()
    with vendor_session().post(URL, data=payload, headers=headers, timeout=120, allow_redirects=False, stream=True) as response:
        if not 200 <= response.status_code < 300:
            raise HTTPError(URL, response.status_code, response.reason, response.headers, None)
        return response.json()


def main() -> int:
    # Cohort size and location are arguments now: freshness snapshots are their
    # own cohorts, separate from the frozen enrichment input.
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=INPUT)
    parser.add_argument("--raw-dir", type=Path, default=RAW)
    parser.add_argument("--batch-dir", type=Path, default=BATCH_RAW)
    parser.add_argument("--limit", type=int, default=None, help="Only process this many pending domains.")
    parser.add_argument("--dry-run", action="store_true", help="Show pending cases and configuration without calling Crustdata.")
    args = parser.parse_args()
    load_environment()
    raw, batch_raw = args.raw_dir, args.batch_dir
    if args.limit is not None and args.limit < 1:
        raise RuntimeError("--limit must be at least 1")
    cases = read_cases(args.input)
    if not cases:
        raise RuntimeError(f"{args.input} has no rows")
    pending = [case for case in cases if not is_final(raw / f"{case['company_domain']}.json")]
    saved = len(cases) - len(pending)
    if args.limit is not None:
        pending = pending[:args.limit]
    missing_env = [] if os.environ.get("CRUSTDATA_API_KEY") else ["CRUSTDATA_API_KEY"]
    print(json.dumps({
        "total": len(cases),
        "saved": saved,
        "pending": len(pending),
        "batches": (len(pending) + CHUNK_SIZE - 1) // CHUNK_SIZE,
        "chunk_size": CHUNK_SIZE,
        "request_interval_seconds": REQUEST_INTERVAL_SECONDS,
        "dry_run": args.dry_run,
        "missing_env": missing_env,
    }), flush=True)
    if args.dry_run:
        return 0
    if missing_env:
        raise RuntimeError("CRUSTDATA_API_KEY is required")
    for index in range(0, len(pending), CHUNK_SIZE):
        group = pending[index:index + CHUNK_SIZE]
        before = connect_seconds()
        started = time.perf_counter()
        try:
            response = request([case["company_domain"] for case in group])
            latency_ms = round((time.perf_counter() - started - (connect_seconds() - before)) * 1000)
            # Save the complete paid response before parsing any individual row.
            # This makes a parser failure recoverable without another API call.
            batch_file = f"{index // CHUNK_SIZE + 1:02d}-{now().replace(':', '-')}.json"
            write(batch_raw / batch_file, {
                "requested_domains": [case["company_domain"] for case in group],
                "completed_at": now(), "response": response,
            })
            by_input = {item.get("matched_on", "").lower(): item for item in response}
            for case in group:
                domain = case["company_domain"]
                envelope = by_input.get(domain.lower(), {})
                selected = choose(envelope.get("matches") or [], domain)
                company_data = (selected or {}).get("company_data") or {}
                normalized = company_data.get("funding") or {}
                row = {
                    "provider": "crustdata", "case_slug": case["candidate_id"],
                    "input": {"company_name": case["company_name"], "domain": domain},
                    "source": "live_api", "completed_at": now(),
                    "status": "ok" if company_data else "not_found",
                    "latency_ms": latency_ms,
                    "connection_setup_excluded": True,
                    "batch_response_file": batch_file,
                    "normalized": {
                        "latest_stage": normalized.get("last_round_type"),
                        "latest_announced_on": normalized.get("last_fundraise_date"),
                        "latest_amount": normalized.get("last_round_amount_usd"),
                        "currency": "USD" if normalized.get("last_round_amount_usd") is not None else None,
                        "total_raised": normalized.get("total_investment_usd"),
                    },
                    "raw": {"envelope": envelope, "selected_match": selected},
                }
                write(raw / f"{domain}.json", row)
        except Exception as error:
            for case in group:
                write(raw / f"{case['company_domain']}.json", {
                    "provider": "crustdata", "case_slug": case["candidate_id"],
                    "input": {"company_name": case["company_name"], "domain": case["company_domain"]},
                    "source": "live_api", "completed_at": now(), "status": "error",
                    "failure_reason": f"{type(error).__name__}: {error}", "error_class": failure_class(error),
                    "latency_ms": round((time.perf_counter() - started) * 1000), "normalized": {},
                })
        print(json.dumps({"batch": index // CHUNK_SIZE + 1, "of": (len(pending) + CHUNK_SIZE - 1) // CHUNK_SIZE, "saved": min(index + CHUNK_SIZE, len(pending))}), flush=True)
        if index + CHUNK_SIZE < len(pending):
            time.sleep(REQUEST_INTERVAL_SECONDS)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
