"""Judge each provider's latest funding stage against the answer key with gpt-5.6-terra.

Reads the company CSV (answer key) and the saved run cells under runs/raw, sends
one Responses API call per 50 records, and writes every judgment to runs/judgments.
"""
from __future__ import annotations

import argparse
import json
import os
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date
from pathlib import Path
from typing import Any

from harness import llm
from harness.cases import read_cases
from harness.data_apis import load_environment


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_INPUT = ROOT / "data" / "sample.csv"
DEFAULT_RAW_DIR = ROOT / "runs" / "raw"
DEFAULT_OUTPUT_DIR = ROOT / "runs" / "judgments"
BATCH_SIZE = 50
# On Azure OpenAI this is the deployment name. OPENAI_JUDGE_MODEL and OPENAI_JUDGE_REASONING_EFFORT override them.
JUDGE_MODEL = "gpt-5.6-terra"
JUDGE_REASONING_EFFORT = "medium"
# The model sometimes copies a long record id wrong, so each record goes out under a short key ("1", "2", ...) that is
# mapped back; a batch whose keys still come back wrong is asked again.
JUDGE_ATTEMPTS = 3
_DAY = re.compile(r"\d{4}-\d{2}-\d{2}(?=$|[T ])")
# Amounts reach the judge as plain numbers, the key's in its own currency. A vendor string that names a currency other
# than a dollar sign or USD is not read and stays None.
_AMOUNT = re.compile(r"^\s*(?:USD\s*|\$)?\s*([0-9]+(?:\.[0-9]+)?)\s*([KMB])?\s*(?:USD)?\s*$", re.IGNORECASE)
_THOUSANDS = re.compile(r"(?<=\d),(?=\d{3}\b)")
_SCALE = {"K": 1e3, "M": 1e6, "B": 1e9}
# Stale event check (stale_event()): a pass whose event is dated more than STALE_DAYS before the key's event is an
# older round of the same stage, unless its amount is within SAME_ROUND_AMOUNT of the key's (the same round under an
# earlier date, such as a first close or a Form D).
STALE_DAYS = 365
SAME_ROUND_AMOUNT = 0.10

PROMPT = """You are a strict evaluator for a company-funding benchmark. Evaluate each record independently.

Use only the supplied values. Do not research companies, infer facts, or use outside knowledge.
Ignore capitalization, underscores, hyphens, extra spaces, and the words \"round\" or \"financing\" when they do not change a funding type.

Rules:
1. Series A through Series H are strict: the vendor must state the same letter. A same-letter suffix does not change the Series: Series B matches B, B1, B2, B3, B+, B Plus, Series B, Series B+, and series_b_plus. A date or amount never rescues a wrong or missing Series letter. Seed, Pre-Seed, Venture, Private Equity, Debt, and unspecified funding rounds do not match a Series letter.
2. The following non-Series labels are equivalent, in either direction:
   - Seed, Seed Bridge, and Pre-Series A.
   - Private Equity, PE, PE Growth, Growth Investment, Growth Equity,
     Strategic Funding, Strategic Round, Strategic Investment, Corporate
     Investment, and Corporate Round.
   - Equity Crowdfunding, Grant, and Non-Equity Assistance.
3. Seed and Pre-Seed are distinct: neither matches the other. The Seed / Pre-Series A equivalence in rule 2 is the only exception involving Pre-Series A.
4. If ground truth is Early Stage, Seed and Pre-Seed vendor stages are correct.
5. If ground truth is Undisclosed, an Undisclosed or null/blank vendor stage is correct.
6. If ground truth stage is null or blank, every vendor answer is correct.
7. For every other non-Series ground-truth stage: accept a clearly equivalent
   stage. If stages are not equivalent, accept only if dates are both present
   and exactly identical, or amounts are both present and exactly numerically
   identical. Amounts are whole major-currency units; never use approximate
   equality.
8. Generic or vague labels (funding, funding round, venture, other, unknown,
   private financing, early-stage, structured financing) are not stage matches
   unless explicitly allowed above.

Return exactly one result for every input record. Copy its record_id exactly. Reasons must be concise and name the rule used.
"""

RESULT_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "results": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "record_id": {"type": "string"},
                    "scoreable": {"type": "boolean"},
                    "correct": {"type": "boolean"},
                    "decision_basis": {
                        "type": "string",
                        "enum": [
                            "same_series_letter", "equivalent_stage", "exact_date_match",
                            "exact_amount_match", "blank_ground_truth_pass", "incorrect",
                        ],
                    },
                    "reason": {"type": "string"},
                },
                "required": ["record_id", "scoreable", "correct", "decision_basis", "reason"],
            },
        },
    },
    "required": ["results"],
}


def chunks(values: list[Any], size: int) -> list[list[Any]]:
    return [values[index:index + size] for index in range(0, len(values), size)]


def usd_amount(value: Any) -> int | float | None:
    """A positive amount as a number. Numbers and strings such as "5000000", "9M", "$4.35M" or "9000000 USD" are
    converted; a string naming another currency, or anything else, becomes None."""
    if value is None or isinstance(value, bool):
        return None
    match = _AMOUNT.match(_THOUSANDS.sub("", str(value)))
    if not match:
        return None
    number = float(match.group(1)) * _SCALE.get((match.group(2) or "").upper(), 1)
    if number != number or number <= 0:
        return None
    return int(number) if number.is_integer() else number


def day(value: Any) -> Any:
    """An ISO date with a time part ("2026-08-24T00:00:00") cut to the day, so rule 7 compares days, as the key does."""
    match = _DAY.match(str(value).strip()) if value else None
    return match.group(0) if match else value


def record(case: dict[str, str], run: dict[str, Any]) -> dict[str, Any]:
    vendor = run.get("normalized") or {}
    return {
        "record_id": case["candidate_id"],
        "company_name": case["company_name"],
        "company_domain": case["company_domain"],
        "ground_truth": {
            "latest_stage": case["answer_stage"] or None,
            "latest_amount": case["answer_amount"] or None,
            "latest_announced_on": case["answer_announced_on"] or None,
        },
        "vendor": {"run_status": run.get("status"), "latest_stage": vendor.get("latest_stage"), "latest_amount": usd_amount(vendor.get("latest_amount")), "latest_announced_on": day(vendor.get("latest_announced_on") or vendor.get("latest_date"))},
    }


def _date(value: Any) -> date | None:
    try:
        return date.fromisoformat(day(value)) if value else None
    except (TypeError, ValueError):
        return None


def stale_event(record: dict[str, Any], judgment: dict[str, Any]) -> dict[str, Any]:
    """Turn a pass into a fail when the vendor's event is an older round of the same stage.

    The model matches stages; dates and amounts only rescue a stage that does not match (rule 7). So an old event of
    the same stage passed: a May 2025 credit line against a 1 Oct 2026 debt key, a 2024 Series A against a 2026
    Series A key. Here, on any key with a stage and a date, a pass fails when the vendor's date is more than
    STALE_DAYS before the key's and its amount is not within SAME_ROUND_AMOUNT of the key's. A pass with no vendor
    date, or a newer date, is left as the model decided: an amount alone does not tell rounds apart (the same round
    is often reported as a tranche or a total)."""
    truth, vendor = record["ground_truth"], record["vendor"]
    if not judgment.get("correct") or not (truth.get("latest_stage") or "").strip():
        return judgment
    key_day, vendor_day = _date(truth.get("latest_announced_on")), _date(vendor.get("latest_announced_on"))
    if key_day is None or vendor_day is None or (key_day - vendor_day).days <= STALE_DAYS:
        return judgment
    key_amount, vendor_amount = usd_amount(truth.get("latest_amount")), usd_amount(vendor.get("latest_amount"))
    if key_amount and vendor_amount and abs(vendor_amount - key_amount) <= SAME_ROUND_AMOUNT * key_amount:
        return judgment
    return {
        **judgment,
        "correct": False,
        "decision_basis": "stale_event",
        "reason": f"Stale event (code): vendor date {vendor_day} is {(key_day - vendor_day).days} days before the key's {key_day} and the amount does not match. Model: {judgment.get('reason', '')}",
    }


def judge(provider: str, records: list[dict[str, Any]], output: Path) -> dict[str, Any]:
    keys = {str(index): row["record_id"] for index, row in enumerate(records, start=1)}
    sent = [{**row, "record_id": key} for key, row in zip(keys, records)]
    discarded = []
    for attempt in range(1, JUDGE_ATTEMPTS + 1):
        response = llm.client().responses.create(
            model=os.getenv("OPENAI_JUDGE_MODEL", JUDGE_MODEL),
            reasoning={"effort": os.getenv("OPENAI_JUDGE_REASONING_EFFORT", JUDGE_REASONING_EFFORT)},
            text={"verbosity": "low", "format": {"type": "json_schema", "name": "funding_stage_judgments", "strict": True, "schema": RESULT_SCHEMA}},
            max_output_tokens=12_000,
            input=[{"role": "developer", "content": PROMPT}, {"role": "user", "content": json.dumps({"records": sent}, separators=(",", ":"))}],
        )
        judgments = json.loads(response.output_text)["results"]
        if {row["record_id"] for row in judgments} == set(keys) and len(judgments) == len(records):
            break
        discarded.append(response.id)
        if attempt == JUDGE_ATTEMPTS:
            raise RuntimeError(f"{provider}: response records do not exactly match request after {attempt} tries")
    by_key = dict(zip(keys, records))
    judgments = [{**stale_event(by_key[row["record_id"]], row), "record_id": keys[row["record_id"]]} for row in judgments]
    result = {"provider": provider, "response_id": response.id, "records": records, "judgments": judgments}
    if discarded:
        result["discarded_response_ids"] = discarded
    output.write_text(json.dumps(result, indent=2) + "\n")
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=DEFAULT_INPUT, help="Company CSV or Hugging Face dataset file (JSONL) with the answer key.")
    parser.add_argument("--raw-dir", type=Path, default=DEFAULT_RAW_DIR, help="One folder of saved cells per provider.")
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR)
    parser.add_argument("--only", help="comma-separated providers")
    parser.add_argument("--max-workers", type=int, default=11)
    args = parser.parse_args()
    load_environment()
    if llm.missing():
        raise RuntimeError(f"{llm.missing()[0]} is required")
    cases = read_cases(args.input)
    providers = sorted(path.name for path in args.raw_dir.iterdir() if path.is_dir() and not path.name.endswith("-batches"))
    if args.only:
        providers = [provider for provider in providers if provider in {value.strip() for value in args.only.split(",")}]
    tasks = []
    unasked = []
    uncertain = []
    args.output_dir.mkdir(parents=True, exist_ok=True)
    for provider in providers:
        rows = []
        ours = 0
        for case in cases:
            path = args.raw_dir / provider / f"{case['company_domain']}.json"
            if not path.exists():
                raise RuntimeError(f"{provider}: no saved cell for {case['company_domain']}")
            run = json.loads(path.read_text())
            if run.get("error_class") == "ours":
                ours += 1  # our own failure: not the vendor's answer; run_research asks the case again
                if run.get("delivery_unknown"):
                    uncertain.append(f"{provider}/{case['company_domain']}")
                continue
            rows.append(record(case, run))
        # The board reads every batch file, so an earlier run's batches go first, also for a provider not judged now.
        for old in args.output_dir.glob(f"{provider}-*.json"):
            if old.stem.removeprefix(f"{provider}-").isdigit():
                old.unlink()
        if ours:
            # Judging the rest would put this setup on the board over fewer companies than the others.
            unasked.append(f"{provider} ({ours} of {len(cases)})")
            continue
        for index, group in enumerate(chunks(sorted(rows, key=lambda row: row["record_id"]), BATCH_SIZE), start=1):
            tasks.append((provider, group, args.output_dir / f"{provider}-{index}.json"))
    with ThreadPoolExecutor(max_workers=args.max_workers) as executor:
        futures = [executor.submit(judge, *task) for task in tasks]
        for future in as_completed(futures):
            result = future.result()
            print(json.dumps({"provider": result["provider"], "response_id": result["response_id"], "records": len(result["records"])}), flush=True)
    if unasked:
        print(f"not judged, our own failures left companies unasked: {', '.join(unasked)}; run that setup again first")
        if uncertain:
            print(f"not replayed automatically: {', '.join(uncertain)}; after checking whether a call should be sent again, pass an input with only that company and --no-resume")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
