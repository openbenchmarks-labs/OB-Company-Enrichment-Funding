"""judge: a Nimble cell cut off mid-call is not graded as the vendor's answer. No network, no model."""
from __future__ import annotations

import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from harness import run_research
from judge import judge

CASES = [{"candidate_id": f"case-{n}", "company_name": f"Company {n}", "company_domain": f"company{n}.com"} for n in (1, 2)]
ANSWER = {"latest_stage": "Seed", "latest_announced_on": "2026-09-16", "latest_amount": 9000000, "currency": "USD",
          "total_raised": None, "funding_round_count": None}


class UnfinishedCells(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {"OPENAI_API_KEY": "test", "NIMBLE_API_KEY": "test"}))
        self.enterContext(patch("judge.judge.load_environment"))
        self.key = self.root / "key.csv"
        self.key.write_text("candidate_id,company_name,company_domain,answer_stage,answer_announced_on,answer_amount\n" + "".join(
            f"{c['candidate_id']},{c['company_name']},{c['company_domain']},seed,2026-09-16,9000000\n" for c in CASES))
        self.sent: list[dict] = []

    def cell(self, provider: str, case: dict, **fields) -> None:
        path = self.root / "raw" / provider / f"{case['company_domain']}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"provider": provider, "status": "ok", "normalized": ANSWER, **fields}))

    def run_judge(self) -> tuple[int, str]:
        def create(**request):
            records = json.loads(request["input"][1]["content"])["records"]
            self.sent.extend(records)
            return SimpleNamespace(id="resp", output_text=json.dumps({"results": [
                {"record_id": r["record_id"], "scoreable": True, "correct": True, "decision_basis": "equivalent_stage",
                 "reason": "test"} for r in records]}))

        client = SimpleNamespace(responses=SimpleNamespace(create=create))
        argv = ["judge", "--input", str(self.key), "--raw-dir", str(self.root / "raw"), "--output-dir", str(self.root / "judgments")]
        out = io.StringIO()
        with patch("judge.judge.llm.client", return_value=client), patch("sys.argv", argv), contextlib.redirect_stdout(out):
            code = judge.main()
        return code, out.getvalue()

    def judged(self) -> list[str]:
        return sorted(path.name for path in (self.root / "judgments").glob("*.json"))

    def test_cell_left_by_a_killed_run_is_not_judged(self):
        """The cell comes from the runner itself: a run stopped during the vendor call leaves its checkpoint."""
        provider = "nimble-agents-low"
        self.cell(provider, CASES[0])
        with patch("harness.run_research.request_json", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            run_research.run_one(provider, CASES[1], self.root / "raw" / provider)
        code, out = self.run_judge()
        self.assertEqual(code, 1)
        self.assertEqual(self.sent, [])
        self.assertEqual(self.judged(), [])
        self.assertIn(f"{provider} (1 of 2)", out)
        self.assertIn(f"{provider}/company2.com", out)
        self.assertIn("--retry-status in_progress", out)

    def test_other_setups_are_still_judged(self):
        for case in CASES:
            self.cell("exa", case)
            self.cell("nimble-lite", case, status="in_progress", normalized={})
        code, _ = self.run_judge()
        self.assertEqual(code, 1)
        self.assertEqual(self.judged(), ["exa-1.json"])

    def test_finished_setup_is_judged_in_full(self):
        """A vendor's own failure and a not_found stay in the count, as before."""
        self.cell("nimble-lite", CASES[0], status="error", error_class="vendor", normalized={})
        self.cell("nimble-lite", CASES[1], status="not_found", normalized={})
        code, out = self.run_judge()
        self.assertEqual(code, 0)
        self.assertEqual(len(self.sent), 2)
        self.assertNotIn("not judged", out)

    def test_our_failure_alone_does_not_mention_unfinished_cells(self):
        self.cell("nimble-lite", CASES[0])
        self.cell("nimble-lite", CASES[1], status="error", error_class="ours", normalized={})
        code, out = self.run_judge()
        self.assertEqual(code, 1)
        self.assertIn("nimble-lite (1 of 2)", out)
        self.assertNotIn("in_progress", out)


if __name__ == "__main__":
    unittest.main()
