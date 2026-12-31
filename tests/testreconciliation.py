# -*- coding: utf-8 -*-
"""Automated test suite for the Base USDC Payment Reconciliation Engine."""

from __future__ import annotations

import csv
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

import reconcile  # noqa: E402


class TestPaymentReconciliation(unittest.TestCase):
    def setUp(self) -> None:
        self.obligations = reconcile.load_obligations(ROOT_DIR / "samples" / "obligations.csv")
        self.events = json.loads(
            (ROOT_DIR / "samples" / "events.json").read_text(encoding="utf-8-sig")
        )

    def test_twelve_synthetic_cases_and_outcomes(self) -> None:
        res = reconcile.reconcile_events(self.obligations, self.events)
        by_ref = {row["reference"]: row for row in res["obligations"]}

        self.assertEqual(by_ref["INV-2026-101"]["status"], "SETTLED")
        self.assertEqual(by_ref["INV-2026-101"]["paid_amount"], "150.00")
        self.assertEqual(by_ref["INV-2026-101"]["tx_count"], 1)

        self.assertEqual(by_ref["INV-2026-102"]["status"], "PENDING")
        self.assertEqual(by_ref["INV-2026-102"]["paid_amount"], "0.00")
        self.assertEqual(by_ref["INV-2026-102"]["pending_amount"], "200.00")

        self.assertEqual(by_ref["INV-2026-103"]["status"], "FAILED_ATTEMPT")
        self.assertEqual(by_ref["INV-2026-103"]["paid_amount"], "0.00")

        self.assertEqual(by_ref["INV-2026-104"]["status"], "SETTLED")
        self.assertEqual(by_ref["INV-2026-104"]["paid_amount"], "120.00")
        self.assertEqual(by_ref["INV-2026-104"]["tx_count"], 2)

        self.assertEqual(by_ref["INV-2026-105"]["status"], "PARTIAL")
        self.assertEqual(by_ref["INV-2026-105"]["delta"], "-200.00")

        self.assertEqual(by_ref["INV-2026-106"]["status"], "OVERPAID")
        self.assertEqual(by_ref["INV-2026-106"]["delta"], "5.00")

        self.assertEqual(by_ref["INV-2026-107"]["status"], "SETTLED_LATE")
        self.assertEqual(by_ref["INV-2026-108"]["status"], "UNPAID")
        self.assertEqual(by_ref["INV-2026-109"]["status"], "UNPAID")
        self.assertEqual(by_ref["INV-2026-110"]["status"], "UNPAID")

        self.assertEqual(res["stats"]["deduplicated_replays"], 1)
        self.assertEqual(res["stats"]["rejected_mismatch"], 2)
        self.assertEqual(res["stats"]["unmatched"], 1)

    def test_full_batch_replay_never_double_counts(self) -> None:
        seen: set[str] = set()
        seen_tx: set[tuple[str, int, str]] = set()
        first = reconcile.reconcile_events(
            self.obligations, self.events, seen_fingerprints=seen, seen_tx_keys=seen_tx
        )
        second = reconcile.reconcile_events(
            self.obligations, self.events, seen_fingerprints=seen, seen_tx_keys=seen_tx
        )

        self.assertEqual(first["obligations"], second["obligations"])
        self.assertEqual(second["stats"]["applied_confirmed"], 0)
        self.assertEqual(second["stats"]["deduplicated_replays"], len(self.events))

    def test_non_positive_amount_and_csv_export(self) -> None:
        extra_events = [
            {
                "event_id": "evt-neg",
                "reference": "INV-2026-110",
                "tx_hash": "0xbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
                "log_index": 0,
                "amount": "-10.00",
                "token": "USDC",  # nosec B105
                "chain_id": 8453,
                "status": "confirmed",
                "timestamp": "2026-12-29T09:30:00Z",
            }
        ]
        res = reconcile.reconcile_events(self.obligations, extra_events)
        self.assertEqual(res["stats"]["rejected_mismatch"], 1)
        self.assertEqual(res["audit_log"][0]["outcome"], "REJECTED_NON_POSITIVE_AMOUNT")

        with tempfile.TemporaryDirectory() as tmp:
            out_csv = Path(tmp) / "audit-report.csv"
            rc = reconcile.main(["--out-csv", str(out_csv)])
            self.assertEqual(rc, 0)
            self.assertTrue(out_csv.is_file())
            with out_csv.open("r", encoding="utf-8-sig", newline="") as fh:
                rows = list(csv.DictReader(fh))
            self.assertEqual(len(rows), 10)


if __name__ == "__main__":
    unittest.main(verbosity=2)
