# base-usdc-reconciliation-engine

Deterministic Python 3.11+ engine for reconciling expected invoice obligations (`CSV`) against Base (`chain_id = 8453`) USDC transaction events (`JSON`) with exact `Decimal` math and replay protection.

## Problem

On-chain payment webhooks and indexer feeds routinely deliver duplicate events, out-of-order confirmations, partial transfers across multiple transactions, wrong-chain deposits, or wrong-token transfers (`USDT` instead of `USDC`). Reconciling those feeds with binary floats or naive event-ID caches causes rounding errors and double-counted invoice balances.

## Architecture

1. **Decimal Ledger State (`Obligation`):** Loads expected receivables from CSV using `decimal.Decimal` (`paid_amount`, `pending_amount`, `delta`) with no floating-point conversion.
2. **Two-Layer Replay Protection (`reconcile_events`):**
   - Computes a canonical SHA-256 event fingerprint across `event_id`, normalized `tx_hash`, `log_index`, `reference`, `amount`, `token`, `chain_id`, and `status`.
   - Tracks `(tx_hash, log_index, status)` tuples so replayed logs with different wrapper `event_id` values cannot double-credit an invoice.
3. **Strict Asset & Chain Guard:** Rejects events where `token != expected_token` or `chain_id != expected_chain_id`, rejects non-positive amounts, isolates unmatched references, and keeps `failed` / `pending` transactions separate from settled balances.
4. **Status Machine & Audit Trail:** Distinguishes `UNPAID`, `PENDING`, `FAILED_ATTEMPT`, `PARTIAL` (multi-tx accumulation), `SETTLED`, `SETTLED_LATE`, and `OVERPAID`, and writes both a structured `audit_log` and optional UTF-8 BOM CSV summary.

## Verification

Run syntax compilation and automated tests using standard library Python:

```bash
python -B -X utf8 -W error -m py_compile reconcile.py tests/testreconciliation.py
python -B -X utf8 -W error tests/testreconciliation.py
```

Or with `pytest`:

```bash
pytest
```

The synthetic fixture suite (`samples/obligations.csv` + `samples/events.json`) verifies:
- Full settlement, partial multi-transaction accumulation, overpayment, and late settlement
- Duplicate replay rejection (even with altered `event_id`) and full batch re-run idempotency
- Wrong token (`USDT`), wrong chain (`chain_id = 1`), non-positive amount, and unmatched reference handling
- End-to-end CLI execution and CSV report export

## Quickstart

Run the bundled synthetic batch and inspect reconciliation statistics:

```bash
python -B -X utf8 -W error reconcile.py
```

Export the full summary table to CSV:

```bash
python -B -X utf8 -W error reconcile.py --obligations samples/obligations.csv --events samples/events.json --out-csv audit-report.csv
```

## License

MIT License - see [LICENSE](LICENSE).
