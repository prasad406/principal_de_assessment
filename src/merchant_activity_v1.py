#!/usr/bin/env python3
"""Build a local merchant activity review dataset from provided three source CSV files."""

from __future__ import annotations

import argparse
import csv
import json
import sqlite3
from collections import defaultdict
from datetime import date, datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from typing import Iterable, Mapping


ACTIVITY_TYPES = {"SALE", "REFUND"}
LIFECYCLE_STATES = {"COMPLETED", "PENDING"}
CENT = Decimal("0.01")
ZERO = Decimal("0")
ONE_HUNDRED = Decimal("100")


def read_csv(path: Path) -> list[dict[str, str]]:
    with path.open("r", encoding="utf-8-sig", newline="") as stream:
        return [dict(row) for row in csv.DictReader(stream)]


def calendar_day(text: str) -> date:
    return date.fromisoformat(text.strip())


def timestamp(text: str) -> datetime:
    return datetime.fromisoformat(text.strip().replace("Z", "+00:00"))


def decimal_amount(text: str) -> Decimal | None:
    try:
        value = Decimal(text.strip())
    except (InvalidOperation, AttributeError):
        return None

    if not value.is_finite() or value < ZERO:
        return None
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def fmt_decimal(value: Decimal) -> str:
    return format(value.quantize(CENT, rounding=ROUND_HALF_UP), "f")


def refund_ratio(refunds: Decimal, sales: Decimal) -> str:
    if sales == ZERO:
        return "0.00"
    ratio = refunds * ONE_HUNDRED / sales
    return format(ratio.quantize(CENT, rounding=ROUND_HALF_UP), "f")


def write_csv(path: Path, field_names: list[str], records: Iterable[Mapping[str, object]]) -> None:
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=field_names, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(records)


def risk_for_day(
    history: list[dict[str, str]],
    merchant_name: str,
    day: date,
) -> str:
    active = []
    for period in history:
        starts = calendar_day(period["valid_from"])
        finishes = (
            calendar_day(period["valid_to"])
            if period["valid_to"].strip()
            else None
        )
        if starts <= day and (finishes is None or day <= finishes):
            active.append(period)

    if not active:
        return "UNKNOWN"
    if len(active) == 1:
        return active[0]["risk_level"].strip()

    # Do not silently choose one in an overlap. Keeping an audit hint makes the
    # ambiguity visible to the person reviewing the report.
    return "AMBIGUOUS"


def newest_screenings(rows: list[dict[str, str]]) -> dict[str, dict[str, str]]:
    picked: dict[str, dict[str, str]] = {}

    for candidate in rows:
        merchant_key = candidate["merchant_id"].strip()
        try:
            checked = timestamp(candidate["checked_at"])
        except (TypeError, ValueError):
            continue

        incumbent = picked.get(merchant_key)
        if incumbent is None:
            picked[merchant_key] = candidate
            continue

        incumbent_key = (
            timestamp(incumbent["checked_at"]),
            incumbent["screening_id"].strip(),
        )
        candidate_key = (
            checked,
            candidate["screening_id"].strip(),
        )
        if candidate_key > incumbent_key:
            picked[merchant_key] = candidate

    return picked


def reconcile_activity(
    source_rows: list[dict[str, str]],
    known_merchants: dict[str, dict[str, str]],
) -> tuple[list[dict], list[dict[str, str]], dict[str, int]]:
    grouped: dict[str, list[dict[str, str]]] = defaultdict(list)
    for row in source_rows:
        grouped[row["transaction_id"].strip()].append(row)

    clean: list[dict] = []
    exceptions: list[dict[str, str]] = []
    repeated_ids: set[str] = set()
    superseded_count = 0

    for activity_id, copies in grouped.items():
        selected: list[dict[str, str]]

        if len(copies) == 1:
            selected = copies
        else:
            repeated_ids.add(activity_id)
            latest = max(
                copies,
                key=lambda row: (
                    timestamp(row["loaded_at"])
                    if row["loaded_at"].strip()
                    else datetime.min,
                    row["amount_usd"].strip(),
                ),
            )
            selected = [latest]

            for copy in copies:
                if copy is latest:
                    continue

                same_value = copy["amount_usd"].strip() == latest["amount_usd"].strip()
                reason = "EXACT_DUPLICATE" if same_value else "DUPLICATE_SUPERSEDED"
                exceptions.append(
                    {
                        **copy,
                        "set_aside_reason": reason,
                        "evidence": (
                            f"Chose {latest['loaded_at']} with amount "
                            f"{latest['amount_usd']} for transaction_id={activity_id}"
                        ),
                    }
                )
                superseded_count += 1

        for row in selected:
            merchant_key = row["merchant_id"].strip()
            kind = row["type"].strip()
            state = row["status"].strip()
            amount = decimal_amount(row["amount_usd"])
            problems: list[str] = []

            if amount is None:
                problems.append("INVALID_AMOUNT")
            if merchant_key not in known_merchants:
                problems.append("UNKNOWN_MERCHANT")
            if kind not in ACTIVITY_TYPES:
                problems.append("INVALID_TRANSACTION_TYPE")
            if state not in LIFECYCLE_STATES:
                problems.append("INVALID_STATUS")

            try:
                business_day = calendar_day(row["transaction_date"])
                timestamp(row["loaded_at"])
            except (TypeError, ValueError):
                problems.append("INVALID_DATE")
                business_day = None

            related_id = row["original_transaction_id"].strip()
            if kind == "REFUND":
                if not related_id:
                    problems.append("REFUND_MISSING_ORIGINAL_TRANSACTION")
                else:
                    sale_copies = [
                        parent
                        for parent in grouped.get(related_id, [])
                        if parent["type"].strip() == "SALE"
                        and parent["merchant_id"].strip() == merchant_key
                    ]
                    if not sale_copies:
                        problems.append("REFUND_ORIGINAL_MISSING_OR_MISMATCHED")

            if problems:
                exceptions.append(
                    {
                        **row,
                        "set_aside_reason": ";".join(problems),
                        "evidence": "Review source value(s) and business mapping",
                    }
                )
                continue

            clean.append(
                {
                    "activity_id": activity_id,
                    "merchant_key": merchant_key,
                    "merchant_label": known_merchants[merchant_key]["merchant_name"].strip(),
                    "activity_kind": kind,
                    "business_day": business_day.isoformat(),
                    "received_at": row["loaded_at"].strip(),
                    "net_value": fmt_decimal(amount),
                    "lifecycle": state,
                    "related_activity_id": related_id,
                    "_amount": amount,
                }
            )

    reconciliation = {
        "transaction_ids_with_repeated_rows": len(repeated_ids),
        "repeated_rows_superseded": superseded_count,
    }
    return clean, exceptions, reconciliation


def make_rollup(
    clean: list[dict],
    merchant_rows: list[dict[str, str]],
    risk_history: dict[str, list[dict[str, str]]],
    screenings: dict[str, dict[str, str]],
    as_of: date,
) -> list[dict[str, object]]:
    merchant_names = {
        row["merchant_id"].strip(): row["merchant_name"].strip()
        for row in merchant_rows
    }
    rollup: list[dict[str, object]] = []

    for merchant_key in sorted(merchant_names):
        own_events = [
            event for event in clean
            if event["merchant_key"] == merchant_key
        ]
        posted_sales = sum(
            (
                event["_amount"]
                for event in own_events
                if event["activity_kind"] == "SALE"
                and event["lifecycle"] == "COMPLETED"
            ),
            ZERO,
        )
        posted_refunds = sum(
            (
                event["_amount"]
                for event in own_events
                if event["activity_kind"] == "REFUND"
                and event["lifecycle"] == "COMPLETED"
            ),
            ZERO,
        )
        waiting_refunds = sum(
            (
                event["_amount"]
                for event in own_events
                if event["activity_kind"] == "REFUND"
                and event["lifecycle"] == "PENDING"
            ),
            ZERO,
        )
        sales_count = sum(
            event["activity_kind"] == "SALE"
            and event["lifecycle"] == "COMPLETED"
            for event in own_events
        )
        refunds_count = sum(
            event["activity_kind"] == "REFUND"
            and event["lifecycle"] == "COMPLETED"
            for event in own_events
        )
        waiting_count = sum(
            event["activity_kind"] == "REFUND"
            and event["lifecycle"] == "PENDING"
            for event in own_events
        )

        check = screenings.get(merchant_key)
        rollup.append(
            {
                "merchant_key": merchant_key,
                "merchant_label": merchant_names[merchant_key],
                "posted_sales": fmt_decimal(posted_sales),
                "posted_refunds": fmt_decimal(posted_refunds),
                "waiting_refunds": fmt_decimal(waiting_refunds),
                "refund_ratio_pct": refund_ratio(posted_refunds, posted_sales),
                "posted_sale_count": sales_count,
                "posted_refund_count": refunds_count,
                "waiting_refund_count": waiting_count,
                "active_risk": risk_for_day(
                    risk_history[merchant_key],
                    merchant_names[merchant_key],
                    as_of,
                ),
                "latest_check_id": check["screening_id"].strip() if check else "",
                "latest_check_result": check["result"].strip() if check else "NO_RESULT",
                "latest_check_at": check["checked_at"].strip() if check else "",
            }
        )

    return rollup


def make_review_findings(rollup: list[dict[str, object]]) -> list[dict[str, object]]:
    findings: list[dict[str, object]] = []

    ranked = sorted(
        rollup,
        key=lambda item: (
            -Decimal(str(item["refund_ratio_pct"])),
            str(item["merchant_key"]),
        ),
    )
    for position, merchant in enumerate(ranked[:3], start=1):
        findings.append(
            {
                "review_category": "HIGHEST_REFUND_PERCENTAGE",
                "position": position,
                "merchant_key": merchant["merchant_key"],
                "merchant_label": merchant["merchant_label"],
                "review_note": (
                    f"Posted refunds are {merchant['refund_ratio_pct']}% of posted sales "
                    f"({merchant['posted_refunds']} / {merchant['posted_sales']}). "
                    "This is a review signal, not evidence of wrongdoing."
                ),
            }
        )

    combined = [
        merchant
        for merchant in rollup
        if merchant["active_risk"] == "HIGH"
        or merchant["latest_check_result"] in {"POSSIBLE_MATCH", "CONFIRMED_MATCH"}
    ]
    combined.sort(
        key=lambda item: (
            -Decimal(str(item["refund_ratio_pct"])),
            str(item["merchant_key"]),
        )
    )
    for position, merchant in enumerate(combined, start=1):
        findings.append(
            {
                "review_category": "HIGHER_REFUND_AND_RISK_OR_MATCH",
                "position": position,
                "merchant_key": merchant["merchant_key"],
                "merchant_label": merchant["merchant_label"],
                "review_note": (
                    f"Refund ratio is {merchant['refund_ratio_pct']}%; "
                    f"risk is {merchant['active_risk']}; "
                    f"latest check is {merchant['latest_check_result']}."
                ),
            }
        )

    return findings


def insert_rows(
    connection: sqlite3.Connection,
    table_name: str,
    records: list[dict],
) -> None:
    if not records:
        return
    columns = list(records[0])
    placeholders = ", ".join("?" for _ in columns)
    names = ", ".join(f'"{column}"' for column in columns)
    values = ([record.get(column) for column in columns] for record in records)
    connection.executemany(
        f'INSERT INTO "{table_name}" ({names}) VALUES ({placeholders})',
        values,
    )


def write_database(
    path: Path,
    clean: list[dict],
    exceptions: list[dict[str, str]],
    rollup: list[dict[str, object]],
    findings: list[dict[str, object]],
) -> None:
    if path.exists():
        path.unlink()

    connection = sqlite3.connect(path)
    connection.executescript(
        """
        CREATE TABLE clean_transactions (
            transaction_id TEXT PRIMARY KEY,
            merchant_id TEXT NOT NULL,
            merchant_name TEXT NOT NULL,
            type TEXT NOT NULL,
            transaction_date TEXT NOT NULL,
            loaded_at TEXT NOT NULL,
            amount_usd TEXT NOT NULL,
            status TEXT NOT NULL,
            original_transaction_id TEXT,
            risk_level TEXT NOT NULL
        );
        CREATE TABLE set_aside_transactions (
            transaction_id TEXT,
            merchant_id TEXT,
            type TEXT,
            transaction_date TEXT,
            loaded_at TEXT,
            amount_usd TEXT,
            status TEXT,
            original_transaction_id TEXT,
            set_aside_reason TEXT NOT NULL,
            evidence TEXT NOT NULL
        );
        CREATE TABLE merchant_summary (
            merchant_id TEXT PRIMARY KEY,
            merchant_name TEXT NOT NULL,
            completed_sales_usd TEXT NOT NULL,
            completed_refunds_usd TEXT NOT NULL,
            pending_refunds_usd TEXT NOT NULL,
            refund_to_sales_pct TEXT NOT NULL,
            completed_sale_count INTEGER NOT NULL,
            completed_refund_count INTEGER NOT NULL,
            pending_refund_count INTEGER NOT NULL,
            risk_level TEXT NOT NULL,
            latest_screening_id TEXT,
            latest_screening_result TEXT NOT NULL,
            latest_screening_checked_at TEXT
        );
        CREATE TABLE findings (
            finding_type TEXT NOT NULL,
            rank INTEGER NOT NULL,
            merchant_id TEXT NOT NULL,
            merchant_name TEXT NOT NULL,
            detail TEXT NOT NULL
        );
        """
    )

    clean_for_storage = [
        {
            "transaction_id": row["activity_id"],
            "merchant_id": row["merchant_key"],
            "merchant_name": row["merchant_label"],
            "type": row["activity_kind"],
            "transaction_date": row["business_day"],
            "loaded_at": row["received_at"],
            "amount_usd": row["net_value"],
            "status": row["lifecycle"],
            "original_transaction_id": row["related_activity_id"],
            "risk_level": row["risk_level"],
        }
        for row in clean
    ]
    rollup_for_storage = [
        {
            "merchant_id": row["merchant_key"],
            "merchant_name": row["merchant_label"],
            "completed_sales_usd": row["posted_sales"],
            "completed_refunds_usd": row["posted_refunds"],
            "pending_refunds_usd": row["waiting_refunds"],
            "refund_to_sales_pct": row["refund_ratio_pct"],
            "completed_sale_count": row["posted_sale_count"],
            "completed_refund_count": row["posted_refund_count"],
            "pending_refund_count": row["waiting_refund_count"],
            "risk_level": row["active_risk"],
            "latest_screening_id": row["latest_check_id"],
            "latest_screening_result": row["latest_check_result"],
            "latest_screening_checked_at": row["latest_check_at"],
        }
        for row in rollup
    ]
    findings_for_storage = [
        {
            "finding_type": row["review_category"],
            "rank": row["position"],
            "merchant_id": row["merchant_key"],
            "merchant_name": row["merchant_label"],
            "detail": row["review_note"],
        }
        for row in findings
    ]
    insert_rows(connection, "clean_transactions", clean_for_storage)
    insert_rows(connection, "set_aside_transactions", exceptions)
    insert_rows(connection, "merchant_summary", rollup_for_storage)
    insert_rows(connection, "findings", findings_for_storage)
    connection.commit()
    connection.close()


def exception_totals(rows: list[dict[str, str]]) -> dict[str, int]:
    totals: dict[str, int] = defaultdict(int)
    for row in rows:
        for code in row["set_aside_reason"].split(";"):
            totals[code] += 1
    return dict(sorted(totals.items()))


def run(source_dir: Path, destination: Path) -> dict[str, object]:
    source_merchants = read_csv(source_dir / "merchants.csv")
    source_activity = read_csv(source_dir / "transactions.csv")
    source_checks = read_csv(source_dir / "screening_results.csv")

    merchant_catalog: dict[str, dict[str, str]] = {}
    risk_history: dict[str, list[dict[str, str]]] = defaultdict(list)
    for merchant in source_merchants:
        key = merchant["merchant_id"].strip()
        merchant_catalog[key] = merchant
        risk_history[key].append(merchant)

    clean, exceptions, reconciliation = reconcile_activity(
        source_activity,
        merchant_catalog,
    )

    if clean:
        report_day = max(
            calendar_day(row["business_day"])
            for row in clean
        )
    else:
        report_day = date.today()

    # Resolve risk on the report date, but resolve each clean activity at its own
    # business date while producing the activity table.
    for event in clean:
        event["risk_level"] = risk_for_day(
            risk_history[event["merchant_key"]],
            event["merchant_label"],
            calendar_day(event["business_day"]),
        )

    screenings = newest_screenings(source_checks)
    rollup = make_rollup(
        clean,
        source_merchants,
        risk_history,
        screenings,
        report_day,
    )
    findings = make_review_findings(rollup)

    destination.mkdir(parents=True, exist_ok=True)
    clean_fields = [
        "transaction_id",
        "merchant_id",
        "merchant_name",
        "type",
        "transaction_date",
        "loaded_at",
        "amount_usd",
        "status",
        "original_transaction_id",
        "risk_level",
    ]
    exception_fields = [
        "transaction_id",
        "merchant_id",
        "type",
        "transaction_date",
        "loaded_at",
        "amount_usd",
        "status",
        "original_transaction_id",
        "set_aside_reason",
        "evidence",
    ]
    rollup_fields = [
        "merchant_id",
        "merchant_name",
        "completed_sales_usd",
        "completed_refunds_usd",
        "pending_refunds_usd",
        "refund_to_sales_pct",
        "completed_sale_count",
        "completed_refund_count",
        "pending_refund_count",
        "risk_level",
        "latest_screening_id",
        "latest_screening_result",
        "latest_screening_checked_at",
    ]
    finding_fields = [
        "finding_type",
        "rank",
        "merchant_id",
        "merchant_name",
        "detail",
    ]

    clean_for_export = [
        {
            "transaction_id": row["activity_id"],
            "merchant_id": row["merchant_key"],
            "merchant_name": row["merchant_label"],
            "type": row["activity_kind"],
            "transaction_date": row["business_day"],
            "loaded_at": row["received_at"],
            "amount_usd": row["net_value"],
            "status": row["lifecycle"],
            "original_transaction_id": row["related_activity_id"],
            "risk_level": row["risk_level"],
        }
        for row in clean
    ]
    rollup_for_export = [
        {
            "merchant_id": row["merchant_key"],
            "merchant_name": row["merchant_label"],
            "completed_sales_usd": row["posted_sales"],
            "completed_refunds_usd": row["posted_refunds"],
            "pending_refunds_usd": row["waiting_refunds"],
            "refund_to_sales_pct": row["refund_ratio_pct"],
            "completed_sale_count": row["posted_sale_count"],
            "completed_refund_count": row["posted_refund_count"],
            "pending_refund_count": row["waiting_refund_count"],
            "risk_level": row["active_risk"],
            "latest_screening_id": row["latest_check_id"],
            "latest_screening_result": row["latest_check_result"],
            "latest_screening_checked_at": row["latest_check_at"],
        }
        for row in rollup
    ]
    findings_for_export = [
        {
            "finding_type": row["review_category"],
            "rank": row["position"],
            "merchant_id": row["merchant_key"],
            "merchant_name": row["merchant_label"],
            "detail": row["review_note"],
        }
        for row in findings
    ]
    write_csv(destination / "clean_transactions.csv", clean_fields, clean_for_export)
    write_csv(destination / "set_aside_transactions.csv", exception_fields, exceptions)
    write_csv(destination / "merchant_summary.csv", rollup_fields, rollup_for_export)
    write_csv(destination / "findings.csv", finding_fields, findings_for_export)
    write_database(
        destination / "merchant_activity.sqlite",
        clean,
        exceptions,
        rollup,
        findings,
    )

    unknown_check_count = sum(
        1
        for check in source_checks
        if check["merchant_id"].strip() not in merchant_catalog
    )
    manifest: dict[str, object] = {
        "transaction_rows_read": len(source_activity),
        "transaction_rows_kept": len(clean),
        "transaction_rows_set_aside": len(exceptions),
        "merchant_rows_read": len(source_merchants),
        "screening_rows_read": len(source_checks),
        "screening_rows_for_unknown_merchants": unknown_check_count,
        "quarantine_counts": exception_totals(exceptions),
        "report_as_of": report_day.isoformat(),
        **reconciliation,
    }
    with (destination / "run_summary.json").open("w", encoding="utf-8") as stream:
        json.dump(manifest, stream, indent=2)

    return manifest


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Prepare the merchant activity review tables",
    )
    project_root = Path(__file__).resolve().parent.parent
    parser.add_argument(
        "--source-dir",
        type=Path,
        default=project_root / "source_data",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=project_root / "output",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    manifest = run(args.source_dir.resolve(), args.output_dir.resolve())
    print(json.dumps(manifest, indent=2))


if __name__ == "__main__":
    main()
