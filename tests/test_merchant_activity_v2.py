"""Unit tests for the merchant activity v2 report."""

import csv
import shutil
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import merchant_activity_v2_scalable as report  # noqa: E402


class ReportTest(unittest.TestCase):
    def build(self, *extra_transactions: str) -> None:
        """Run the report on a copy of the supplied data plus any extra rows."""
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        source, output = Path(temp.name) / "source", Path(temp.name) / "output"
        shutil.copytree(ROOT / "source_data", source)
        if extra_transactions:
            path = source / "transactions.csv"
            text = path.read_text(encoding="utf-8").rstrip("\n")
            path.write_text("\n".join([text, *extra_transactions]) + "\n", encoding="utf-8")

        self.run_summary = report.run(source, output)["transactions"]
        self.clean = self.read(output / "clean_transactions.csv", "transaction_id")
        self.merchants = self.read(output / "merchant_summary.csv", "merchant_id")
        with (output / "set_aside_transactions.csv").open(encoding="utf-8", newline="") as f:
            self.set_aside = list(csv.DictReader(f))

    @staticmethod
    def read(path: Path, key: str) -> dict[str, dict]:
        with path.open(encoding="utf-8", newline="") as f:
            return {row[key]: row for row in csv.DictReader(f)}

    def reasons(self, transaction_id: str) -> list[str]:
        return [
            row["set_aside_reason"] for row in self.set_aside
            if row["transaction_id"] == transaction_id
        ]

    def test_row_counts(self):
        self.build()
        self.assertEqual(self.run_summary["rows_read"], 42)
        self.assertEqual(self.run_summary["rows_kept"], 36)
        self.assertEqual(self.run_summary["set_aside_as_repeats"], 2)
        self.assertEqual(self.run_summary["set_aside_for_review"], 4)

    def test_correction_replaces_original_and_duplicate_counts_once(self):
        self.build()
        self.assertEqual(self.clean["T006"]["amount_usd"], "175.00")
        self.assertEqual(self.reasons("T006"), ["SUPERSEDED_BY_CORRECTION"])
        self.assertEqual(self.merchants["M102"]["completed_sales_usd"], "425.00")
        self.assertEqual(self.reasons("T008"), ["EXACT_DUPLICATE"])
        self.assertEqual(self.merchants["M103"]["completed_sales_usd"], "300.00")

    def test_invalid_correction_does_not_replace_good_row(self):
        self.build("T001,M101,SALE,2026-01-09,2026-03-05T00:00:00Z,unknown,COMPLETED,")
        self.assertEqual(self.clean["T001"]["amount_usd"], "100.00")
        self.assertEqual(self.reasons("T001"), ["INVALID_AMOUNT"])

    def test_late_refund_is_counted_and_flagged(self):
        self.build()
        self.assertEqual(self.run_summary["late_arrivals_kept"], ["R005"])
        self.assertEqual(self.merchants["M104"]["completed_refunds_usd"], "500.00")
        self.assertEqual(self.merchants["M104"]["late_completed_refunds_usd"], "300.00")

    def test_pending_refund_is_not_in_the_percentage(self):
        self.build()
        self.assertEqual(self.merchants["M106"]["pending_refunds_usd"], "25.00")
        self.assertEqual(self.merchants["M106"]["refund_to_sales_pct"], "25.00")

    def test_risk_level_follows_effective_dates(self):
        rows = report.read_csv(ROOT / "source_data" / "merchants.csv", report.MERCHANT_COLUMNS)
        periods = report.group_merchants(rows)["M104"]
        self.assertEqual(report.risk_on(periods, date(2023, 12, 31)), "UNKNOWN")
        self.assertEqual(report.risk_on(periods, date(2024, 12, 31)), "MEDIUM")
        self.assertEqual(report.risk_on(periods, date(2025, 1, 1)), "HIGH")

    def test_newest_screening_is_used(self):
        self.build()
        self.assertEqual(self.merchants["M105"]["latest_screening_id"], "S006")
        self.assertEqual(self.merchants["M105"]["latest_screening_result"], "CLEAR")

    def test_refunds_above_the_sale_are_reported(self):
        self.build()
        self.assertEqual(self.run_summary["over_refunded_sales"], [])
        # R001 already refunded 20.00 of the 100.00 sale
        self.build("R900,M101,REFUND,2026-01-15,2026-01-15T04:00:00Z,90.00,COMPLETED,T001")
        self.assertEqual(self.run_summary["over_refunded_sales"], [{
            "transaction_id": "T001",
            "merchant_id": "M101",
            "sale_usd": "100.00",
            "completed_refunds_usd": "110.00",
            "refund_ids": ["R001", "R900"],
        }])
        self.assertIn("R900", self.clean)


if __name__ == "__main__":
    unittest.main()
