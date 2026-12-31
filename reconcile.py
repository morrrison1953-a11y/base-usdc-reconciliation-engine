# -*- coding: utf-8 -*-
"""
Deterministic Base USDC Payment Reconciliation Engine.
Matches expected payment obligations against blockchain transaction events with
Decimal precision, two-layer replay idempotency, partial-payment accumulation,
and structured CSV/JSON audit logs.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_OBLIGATIONS = BASE_DIR / "samples" / "obligations.csv"
DEFAULT_EVENTS = BASE_DIR / "samples" / "events.json"


@dataclass
class Obligation:
    """Expected stablecoin payment obligation tracked during reconciliation."""

    obligation_id: str
    reference: str
    expected_amount: Decimal
    token: str
    chain_id: int
    due_at: datetime
    paid_amount: Decimal = Decimal("0.00")
    pending_amount: Decimal = Decimal("0.00")
    status: str = "UNPAID"
    matched_txs: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def _parse_iso(ts: str) -> datetime:
    cleaned = ts.strip()
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    dt = datetime.fromisoformat(cleaned)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _event_fingerprint(ev: dict[str, Any]) -> str:
    canonical = "|".join(
        [
            str(ev.get("event_id", "")),
            str(ev.get("tx_hash", "")).lower(),
            str(ev.get("log_index", 0)),
            str(ev.get("reference", "")),
            str(ev.get("amount", "")),
            str(ev.get("token", "")),
            str(ev.get("chain_id", "")),
            str(ev.get("status", "")),
        ]
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def load_obligations(csv_path: Path) -> dict[str, Obligation]:
    """Load expected invoice/order obligations from UTF-8 CSV keyed by reference."""
    obligations: dict[str, Obligation] = {}
    with csv_path.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            ob = Obligation(
                obligation_id=row["obligation_id"].strip(),
                reference=row["reference"].strip(),
                expected_amount=Decimal(row["expected_amount"].strip()),
                token=row["token"].strip().upper(),
                chain_id=int(row["chain_id"].strip()),
                due_at=_parse_iso(row["due_at"]),
            )
            obligations[ob.reference] = ob
    return obligations


def reconcile_events(
    obligations: dict[str, Obligation],
    events: list[dict[str, Any]],
    seen_fingerprints: set[str] | None = None,
    seen_tx_keys: set[tuple[str, int, str]] | None = None,
) -> dict[str, Any]:
    """Apply transaction events to obligations with strict idempotency and mismatch guards."""
    seen = seen_fingerprints if seen_fingerprints is not None else set()
    tx_keys = seen_tx_keys if seen_tx_keys is not None else set()
    audit_log: list[dict[str, Any]] = []
    unmatched_events: list[dict[str, Any]] = []
    stats = {
        "total_events": len(events),
        "applied_confirmed": 0,
        "recorded_pending": 0,
        "ignored_failed": 0,
        "deduplicated_replays": 0,
        "rejected_mismatch": 0,
        "unmatched": 0,
    }

    for ev in events:
        fp = _event_fingerprint(ev)
        tx_key = (
            str(ev.get("tx_hash", "")).lower(),
            int(ev.get("log_index", 0)),
            str(ev.get("status", "")).lower(),
        )
        if fp in seen or tx_key in tx_keys:
            seen.add(fp)
            tx_keys.add(tx_key)
            stats["deduplicated_replays"] += 1
            audit_log.append(
                {
                    "event_id": ev.get("event_id"),
                    "reference": ev.get("reference"),
                    "tx_hash": ev.get("tx_hash"),
                    "outcome": "DUPLICATE_REPLAY_IGNORED",
                    "fingerprint": fp,
                }
            )
            continue

        seen.add(fp)
        tx_keys.add(tx_key)

        ref = str(ev.get("reference", "")).strip()
        ob = obligations.get(ref)
        if ob is None:
            stats["unmatched"] += 1
            unmatched_events.append(ev)
            audit_log.append(
                {
                    "event_id": ev.get("event_id"),
                    "reference": ref,
                    "tx_hash": ev.get("tx_hash"),
                    "outcome": "UNMATCHED_REFERENCE",
                    "fingerprint": fp,
                }
            )
            continue

        ev_token = str(ev.get("token", "")).strip().upper()
        ev_chain = int(ev.get("chain_id", -1))
        ev_amount = Decimal(str(ev.get("amount", "0")))
        ev_status = str(ev.get("status", "")).strip().lower()
        ev_time = _parse_iso(str(ev.get("timestamp")))

        if ev_token != ob.token or ev_chain != ob.chain_id:
            stats["rejected_mismatch"] += 1
            ob.notes.append(f"Mismatch on {ev.get('tx_hash')}: {ev_token}@{ev_chain}")
            audit_log.append(
                {
                    "event_id": ev.get("event_id"),
                    "reference": ref,
                    "tx_hash": ev.get("tx_hash"),
                    "outcome": "REJECTED_ASSET_OR_CHAIN_MISMATCH",
                    "fingerprint": fp,
                }
            )
            continue

        if ev_amount <= Decimal("0"):
            stats["rejected_mismatch"] += 1
            audit_log.append(
                {
                    "event_id": ev.get("event_id"),
                    "reference": ref,
                    "tx_hash": ev.get("tx_hash"),
                    "outcome": "REJECTED_NON_POSITIVE_AMOUNT",
                    "fingerprint": fp,
                }
            )
            continue

        if ev_status == "failed":
            stats["ignored_failed"] += 1
            ob.notes.append(f"Failed tx {ev.get('tx_hash')}")
            if ob.paid_amount == Decimal("0.00") and ob.pending_amount == Decimal("0.00"):
                ob.status = "FAILED_ATTEMPT"
            audit_log.append(
                {
                    "event_id": ev.get("event_id"),
                    "reference": ref,
                    "tx_hash": ev.get("tx_hash"),
                    "outcome": "FAILED_TX_RECORDED_NO_BALANCE_CHANGE",
                    "fingerprint": fp,
                }
            )
            continue

        if ev_status == "pending":
            stats["recorded_pending"] += 1
            ob.pending_amount += ev_amount
            ob.notes.append(f"Pending tx {ev.get('tx_hash')} ({ev_amount} {ob.token})")
            if ob.paid_amount == Decimal("0.00"):
                ob.status = "PENDING"
            audit_log.append(
                {
                    "event_id": ev.get("event_id"),
                    "reference": ref,
                    "tx_hash": ev.get("tx_hash"),
                    "outcome": "PENDING_RECORDED",
                    "fingerprint": fp,
                }
            )
            continue

        if ev_status == "confirmed":
            stats["applied_confirmed"] += 1
            ob.paid_amount += ev_amount
            ob.matched_txs.append(str(ev.get("tx_hash")))
            if ev_time > ob.due_at:
                ob.notes.append(f"Late confirmation after due_at ({ev_time.isoformat()})")
            if ob.paid_amount == ob.expected_amount:
                ob.status = "SETTLED_LATE" if ev_time > ob.due_at else "SETTLED"
            elif ob.paid_amount > ob.expected_amount:
                ob.status = "OVERPAID"
            else:
                ob.status = "PARTIAL"
            audit_log.append(
                {
                    "event_id": ev.get("event_id"),
                    "reference": ref,
                    "tx_hash": ev.get("tx_hash"),
                    "outcome": f"CONFIRMED_APPLIED_{ob.status}",
                    "fingerprint": fp,
                }
            )
            continue

        stats["rejected_mismatch"] += 1
        audit_log.append(
            {
                "event_id": ev.get("event_id"),
                "reference": ref,
                "tx_hash": ev.get("tx_hash"),
                "outcome": f"UNKNOWN_STATUS_{ev_status}",
                "fingerprint": fp,
            }
        )

    summary_rows = []
    for ob in obligations.values():
        delta = ob.paid_amount - ob.expected_amount
        summary_rows.append(
            {
                "obligation_id": ob.obligation_id,
                "reference": ob.reference,
                "token": ob.token,
                "chain_id": ob.chain_id,
                "expected_amount": f"{ob.expected_amount:.2f}",
                "paid_amount": f"{ob.paid_amount:.2f}",
                "pending_amount": f"{ob.pending_amount:.2f}",
                "delta": f"{delta:.2f}",
                "status": ob.status,
                "tx_count": len(ob.matched_txs),
                "notes": "; ".join(ob.notes),
            }
        )

    return {
        "stats": stats,
        "obligations": summary_rows,
        "unmatched_events": unmatched_events,
        "audit_log": audit_log,
    }


def write_csv_report(rows: list[dict[str, Any]], out_csv: Path) -> None:
    """Write normalized reconciliation summary rows to UTF-8 BOM CSV."""
    if not rows:
        return
    fieldnames = list(rows[0].keys())
    out_csv.parent.mkdir(parents=True, exist_ok=True)
    with out_csv.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Base USDC Payment Reconciliation CLI")
    parser.add_argument("--obligations", type=Path, default=DEFAULT_OBLIGATIONS)
    parser.add_argument("--events", type=Path, default=DEFAULT_EVENTS)
    parser.add_argument("--out-csv", type=Path, default=None)
    args = parser.parse_args(argv)

    obligations = load_obligations(args.obligations)
    events = json.loads(args.events.read_text(encoding="utf-8-sig"))
    result = reconcile_events(obligations, events)
    if args.out_csv is not None:
        write_csv_report(result["obligations"], args.out_csv)
    print(json.dumps(result["stats"], ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
