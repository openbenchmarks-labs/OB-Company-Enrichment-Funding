"""stale_event(): cases from the 26 Nov 2026 validation run (public val set, HF commit 78d42e9)."""
from __future__ import annotations

import unittest

from judge.judge import stale_event
from judge.recheck import recheck


def case(key_stage, key_date, key_amount, vendor_stage, vendor_date, vendor_amount, correct=True, basis="equivalent_stage"):
    record = {
        "record_id": "r",
        "company_name": "c",
        "ground_truth": {"latest_stage": key_stage, "latest_announced_on": key_date, "latest_amount": key_amount},
        "vendor": {"run_status": "ok", "latest_stage": vendor_stage, "latest_announced_on": vendor_date, "latest_amount": vendor_amount},
    }
    return record, {"record_id": "r", "scoreable": True, "correct": correct, "decision_basis": basis, "reason": "model"}


class StaleEventFails(unittest.TestCase):
    """Older rounds of the same stage that the model passed. Each now fails."""

    def assertFails(self, *args, **kwargs):
        record, judgment = case(*args, **kwargs)
        result = stale_event(record, judgment)
        self.assertFalse(result["correct"])
        self.assertEqual(result["decision_basis"], "stale_event")

    def test_debt_anthropic_explorium(self):
        self.assertFails("debt_or_credit", "2026-10-01", "42000000000", "debt financing", "2025-05-16T00:00:00", 2500000000)

    def test_private_equity_fever_explorium(self):
        self.assertFails("private_equity", "2026-09-17", "250000000", "private equity", "2025-06-04T00:00:00", 100000000)

    def test_seed_avenue_explorium(self):
        self.assertFails("seed", "2026-01-12", "5700000", "seed", "2024-10-22T00:00:00", 2500000)

    def test_seed_noah_explorium(self):
        self.assertFails("seed", "2026-10-07", "16000000", "seed", "2025-06-10T00:00:00", 22000000)

    def test_seed_noah_seltz_companies(self):
        self.assertFails("seed", "2026-10-07", "16000000", "Seed Round", "2025-07-10", 22000000)

    def test_seed_nettle_seltz_companies(self):
        self.assertFails("seed", "2026-10-06", "4800000", "Seed", "2025-05-01", 1899999)

    def test_series_a_subeca_company_enrich(self):
        self.assertFails("series_a", "2026-10-12", "3000000", "Series A", "2024-05-20T00:00:00", 6000000, basis="same_series_letter")

    def test_series_a_treble_explorium(self):
        self.assertFails("series_a", "2026-09-17", "18000000", "series a", "2024-09-03T00:00:00", 12153420, basis="same_series_letter")

    def test_old_event_with_no_amount_fails(self):
        self.assertFails("series_b", "2026-09-30", "50000000", "Series B", "2024-01-10", None, basis="same_series_letter")


class StaleEventKeeps(unittest.TestCase):
    def assertKeeps(self, *args, **kwargs):
        record, judgment = case(*args, **kwargs)
        self.assertEqual(stale_event(record, judgment), judgment)

    def test_same_round_earlier_close_fortem(self):
        # Every setup found Fortem's $50M Series B; data APIs date it April (first close), the key 30 Sep.
        self.assertKeeps("series_b", "2026-09-30", "50000000", "Series B", "2026-04-01T00:00:00.000+00:00", 25000000, basis="same_series_letter")
        self.assertKeeps("series_b", "2026-09-30", "50000000", "series_b", "2026-04-22", None, basis="same_series_letter")

    def test_same_round_by_amount_over_a_year(self):
        # A key dated by a later filing: same amount, so the same round.
        self.assertKeeps("seed", "2026-02-23", "11624525", "Seed", "2024-12-09", 11600000)

    def test_exact_date(self):
        self.assertKeeps("debt_or_credit", "2026-10-01", "42000000000", "Debt", "2026-10-01", 15000000000)

    def test_no_vendor_date(self):
        self.assertKeeps("series_h", "2026-05-13", "5000000000", "Series H", None, 5000000000, basis="same_series_letter")

    def test_newer_vendor_date(self):
        self.assertKeeps("series_d", "2026-10-09", "445000000", "Series D", "2026-11-16", None, basis="same_series_letter")

    def test_partial_vendor_date(self):
        self.assertKeeps("seed", "2026-10-06", "4800000", "Seed", "2025-05", None)

    def test_blank_key_stage(self):
        self.assertKeeps(None, "2026-10-15", "1850000000", "secondary market", "2025-03-03", 150000000, basis="blank_ground_truth_pass")

    def test_no_key_date(self):
        self.assertKeeps("series_a", None, None, "Series A", "2020-01-01", 1000000, basis="same_series_letter")

    def test_fail_stays_fail(self):
        self.assertKeeps("series_a", "2026-10-12", "3000000", "Seed", "2020-01-01", 1, correct=False, basis="incorrect")


class Recheck(unittest.TestCase):
    def test_lists_only_changed_verdicts(self):
        stale, stale_judgment = case("debt_or_credit", "2026-10-01", "42000000000", "debt", "2025-05-16", 2500000000)
        fresh, fresh_judgment = case("seed", "2026-10-06", "4800000", "Seed", "2026-10-06", 4800000)
        fresh = {**fresh, "record_id": "f"}
        fresh_judgment = {**fresh_judgment, "record_id": "f"}
        batch = {"provider": "p", "records": [stale, fresh], "judgments": [stale_judgment, fresh_judgment]}
        new, changed = recheck(batch)
        self.assertEqual([row["record_id"] for row in changed], ["r"])
        self.assertEqual([row["correct"] for row in new["judgments"]], [False, True])
        self.assertTrue(batch["judgments"][0]["correct"])


if __name__ == "__main__":
    unittest.main()
