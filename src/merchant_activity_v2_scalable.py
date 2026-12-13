#!/usr/bin/env python3
"""Build the merchant activity report from the three source CSVs.

The report is for prioritizing reviews, not proof of wrongdoing.
"""

from __future__ import annotations

import argparse
import csv
import json
import sqlite3
from collections import Counter, defaultdict
from contextlib import closing
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from statistics import median

# most rows load the same day
LATE_AFTER_DAYS = 1
CENT = Decimal("0.01")
TOP_REFUND_MERCHANTS = 3

TRANSACTION_COLUMNS = [
    "transaction_id", "merchant_id", "type", "transaction_date",
    "loaded_at", "amount_usd", "status", "original_transaction_id",
]
MERCHANT_COLUMNS = [
    "merchant_id", "merchant_name", "risk_level", "valid_from", "valid_to",
]
SCREENING_COLUMNS = ["screening_id", "merchant_id", "result", "checked_at"]

# used for both the CSV headers and the SQLite tables
OUTPUT_TABLES = {
    "clean_transactions": {
        "transaction_id": "TEXT PRIMARY KEY",
        "merchant_id": "TEXT NOT NULL",
        "merchant_name": "TEXT NOT NULL",
        "type": "TEXT NOT NULL",
        "transaction_date": "TEXT NOT NULL",
        "loaded_at": "TEXT NOT NULL",
        "amount_usd": "NUMERIC NOT NULL",
        "status": "TEXT NOT NULL",
        "original_transaction_id": "TEXT",
        "risk_level": "TEXT NOT NULL",
        "late_arrival": "TEXT NOT NULL",
        "source_line": "INTEGER NOT NULL",
    },
    "set_aside_transactions": {
        "source_line": "INTEGER PRIMARY KEY",
        **{column: "TEXT" for column in TRANSACTION_COLUMNS},
        "set_aside_reason": "TEXT NOT NULL",
        "evidence": "TEXT NOT NULL",
    },
    "merchant_summary": {
        "merchant_id": "TEXT PRIMARY KEY",
        "merchant_name": "TEXT NOT NULL",
        "completed_sales_usd": "NUMERIC NOT NULL",
        "completed_refunds_usd": "NUMERIC NOT NULL",
        "refund_to_sales_pct": "NUMERIC",
        "pending_refunds_usd": "NUMERIC NOT NULL",
        "late_completed_refunds_usd": "NUMERIC NOT NULL",
        "completed_sale_count": "INTEGER NOT NULL",
        "completed_refund_count": "INTEGER NOT NULL",
        "pending_refund_count": "INTEGER NOT NULL",
        "risk_level": "TEXT NOT NULL",
        "latest_screening_id": "TEXT",
        "latest_screening_result": "TEXT NOT NULL",
        "latest_screening_checked_at": "TEXT",
    },
    "findings": {
        "finding_type": "TEXT NOT NULL",
        "rank": "INTEGER NOT NULL",
        "merchant_id": "TEXT NOT NULL",
        "merchant_name": "TEXT NOT NULL",
        "detail": "TEXT NOT NULL",
    },
}


def read_csv(path: Path, columns: list[str]) -> list[dict]:
    with path.open(encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        missing = set(columns) - set(reader.fieldnames or [])
        if missing:
            raise ValueError(f"{path.name} is missing columns: {', '.join(sorted(missing))}")
        return [
            {"source_line": reader.line_num, **{c: (row[c] or "").strip() for c in columns}}
            for row in reader
        ]


def parse_date(text: str) -> date | None:
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def parse_timestamp(text: str) -> datetime | None:
    try:
        # Python 3.10 can't parse the trailing Z
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def parse_amount(text: str) -> Decimal | None:
    # refunds are positive in the source, so negatives are bad data
    try:
        amount = round_cents(Decimal(text))
    except InvalidOperation:
        return None
    return amount if amount.is_finite() and amount >= 0 else None


def round_cents(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def group_merchants(rows: list[dict]) -> dict[str, list[dict]]:
    # oldest period first, so [-1] is the current one
    merchants = defaultdict(list)
    for row in sorted(rows, key=lambda r: date.fromisoformat(r["valid_from"])):
        merchants[row["merchant_id"]].append(row)
    return dict(merchants)


def risk_on(periods: list[dict], day: date) -> str:
    levels = set()
    for period in periods:
        started = date.fromisoformat(period["valid_from"]) <= day
        ended = period["valid_to"] and date.fromisoformat(period["valid_to"]) < day
        if started and not ended:
            levels.add(period["risk_level"])

    if not levels:
        return "UNKNOWN"
    # overlapping periods with different levels: don't guess
    return levels.pop() if len(levels) == 1 else "AMBIGUOUS"


def find_problems(row: dict, merchants: dict[str, list[dict]]) -> list[tuple[str, str]]:
    """Return a (reason, evidence) pair for each problem in the row."""
    problems = []
    if not row["transaction_id"]:
        problems.append(("MISSING_TRANSACTION_ID", "transaction_id is blank"))
    if not row["merchant_id"]:
        problems.append(("MISSING_MERCHANT", "merchant_id is blank"))
    elif row["merchant_id"] not in merchants:
        problems.append(("UNKNOWN_MERCHANT", f"{row['merchant_id']} is not in merchants.csv"))
    if row["type"] not in ("SALE", "REFUND"):
        problems.append(("INVALID_TYPE", f"type is {row['type']!r}"))
    if row["status"] not in ("COMPLETED", "PENDING"):
        problems.append(("INVALID_STATUS", f"status is {row['status']!r}"))
    if parse_amount(row["amount_usd"]) is None:
        problems.append(("INVALID_AMOUNT", f"amount_usd is {row['amount_usd']!r}"))
    if parse_date(row["transaction_date"]) is None:
        problems.append(("INVALID_DATE", f"transaction_date is {row['transaction_date']!r}"))
    if parse_timestamp(row["loaded_at"]) is None:
        problems.append(("INVALID_DATE", f"loaded_at is {row['loaded_at']!r}"))
    return problems


def find_refund_problems(row: dict, latest: dict[str, dict]) -> list[tuple[str, str]]:
    original_id = row["original_transaction_id"]
    if not original_id:
        return [("REFUND_WITHOUT_ORIGINAL", "original_transaction_id is blank")]
    original = latest.get(original_id)
    if original is None or original["type"] != "SALE":
        return [("REFUND_ORIGINAL_NOT_FOUND", f"no valid sale with id {original_id}")]
    if original["merchant_id"] != row["merchant_id"]:
        return [("REFUND_MERCHANT_MISMATCH", f"{original_id} belongs to {original['merchant_id']}")]
    return []


def describe_repeat(row: dict, chosen: dict) -> tuple[str, str]:
    changed = [
        column for column in TRANSACTION_COLUMNS
        if column != "loaded_at" and row[column] != chosen[column]
    ]
    kept = f"kept line {chosen['source_line']} loaded {chosen['loaded_at']}"
    if not changed:
        return "EXACT_DUPLICATE", kept
    changes = ", ".join(f"{c} {row[c]!r} -> {chosen[c]!r}" for c in changed)
    return "SUPERSEDED_BY_CORRECTION", f"{kept}; {changes}"


def pick_latest_versions(rows: list[dict]) -> tuple[dict[str, dict], dict[str, datetime]]:
    """Return the latest copy of each transaction and when it was first loaded."""
    latest, first_loaded = {}, {}
    # later loads overwrite earlier ones; on a tie the lower row in the file wins
    for row in sorted(rows, key=lambda r: parse_timestamp(r["loaded_at"])):
        transaction_id = row["transaction_id"]
        first_loaded.setdefault(transaction_id, parse_timestamp(row["loaded_at"]))
        latest[transaction_id] = row
    return latest, first_loaded


def reconcile_transactions(
    rows: list[dict], merchants: dict[str, list[dict]]
) -> tuple[list[dict], list[dict]]:
    """Split the source rows into clean and set-aside."""
    # validate first, otherwise a bad correction could replace a good row
    checked = [(row, find_problems(row, merchants)) for row in rows]
    latest, first_loaded = pick_latest_versions(
        [row for row, problems in checked if not problems]
    )

    clean, set_aside = [], []
    for row, problems in checked:
        chosen = latest.get(row["transaction_id"])
        if not problems and row is not chosen:
            problems = [describe_repeat(row, chosen)]
        elif row["type"] == "REFUND":
            problems = problems + find_refund_problems(row, latest)

        if problems:
            set_aside.append({
                **row,
                "set_aside_reason": ";".join(reason for reason, _ in problems),
                "evidence": "; ".join(evidence for _, evidence in problems),
            })
            continue

        periods = merchants[row["merchant_id"]]
        happened_on = parse_date(row["transaction_date"])
        # use the first load, so corrections don't count as late
        days_to_arrive = (first_loaded[row["transaction_id"]].date() - happened_on).days
        clean.append({
            **row,
            "merchant_name": periods[-1]["merchant_name"],
            "amount_usd": parse_amount(row["amount_usd"]),
            "risk_level": risk_on(periods, happened_on),
            "late_arrival": "YES" if days_to_arrive > LATE_AFTER_DAYS else "NO",
        })
    return clean, set_aside


def find_over_refunded_sales(clean: list[dict]) -> list[dict]:
    """Return sales whose completed refunds add up to more than the sale."""
    # reported, not set aside: we can't tell which refund (or the sale) is wrong
    refunds = defaultdict(list)
    for row in clean:
        if row["type"] == "REFUND" and row["status"] == "COMPLETED":
            refunds[row["original_transaction_id"]].append(row)

    return [
        {
            "transaction_id": sale["transaction_id"],
            "merchant_id": sale["merchant_id"],
            "sale_usd": str(sale["amount_usd"]),
            "completed_refunds_usd": str(total(refunds[sale["transaction_id"]])),
            "refund_ids": [row["transaction_id"] for row in refunds[sale["transaction_id"]]],
        }
        for sale in clean
        if sale["type"] == "SALE"
        and total(refunds[sale["transaction_id"]]) > sale["amount_usd"]
    ]


def pick_latest_screenings(
    rows: list[dict], merchants: dict[str, list[dict]]
) -> tuple[dict[str, dict], list[dict]]:
    """Return the newest check per merchant and any we couldn't use."""
    usable, set_aside = [], []
    for row in rows:
        if row["merchant_id"] not in merchants:
            reason = "UNKNOWN_MERCHANT"
        elif parse_timestamp(row["checked_at"]) is None:
            reason = "INVALID_DATE"
        else:
            usable.append(row)
            continue
        set_aside.append({
            "screening_id": row["screening_id"],
            "merchant_id": row["merchant_id"],
            "reason": reason,
        })

    usable.sort(key=lambda r: (parse_timestamp(r["checked_at"]), r["screening_id"]))
    return {row["merchant_id"]: row for row in usable}, set_aside


def get_report_date(clean: list[dict], screenings: dict[str, dict]) -> date:
    # latest date in the data, not today, so reruns give the same result
    seen = [parse_timestamp(row["loaded_at"]) for row in clean]
    seen += [parse_timestamp(row["checked_at"]) for row in screenings.values()]
    if not seen:
        raise ValueError("no usable transactions or screenings, nothing to report")
    return max(seen).date()


def total(rows: list[dict]) -> Decimal:
    return sum((row["amount_usd"] for row in rows), Decimal("0.00"))


def summarize_merchants(
    clean: list[dict],
    merchants: dict[str, list[dict]],
    screenings: dict[str, dict],
    report_date: date,
) -> list[dict]:
    activity = defaultdict(list)
    for row in clean:
        activity[row["merchant_id"], row["type"], row["status"]].append(row)

    summary = []
    for merchant_id, periods in sorted(merchants.items()):
        sales = activity[merchant_id, "SALE", "COMPLETED"]
        refunds = activity[merchant_id, "REFUND", "COMPLETED"]
        pending = activity[merchant_id, "REFUND", "PENDING"]
        sales_usd, refunds_usd = total(sales), total(refunds)

        # leave blank if there are no sales, 0% would be misleading
        refund_pct = round_cents(refunds_usd * 100 / sales_usd) if sales_usd else None

        screening = screenings.get(merchant_id, {})
        summary.append({
            "merchant_id": merchant_id,
            "merchant_name": periods[-1]["merchant_name"],
            "completed_sales_usd": sales_usd,
            "completed_refunds_usd": refunds_usd,
            "refund_to_sales_pct": refund_pct,
            "pending_refunds_usd": total(pending),
            "late_completed_refunds_usd": total(
                [row for row in refunds if row["late_arrival"] == "YES"]
            ),
            "completed_sale_count": len(sales),
            "completed_refund_count": len(refunds),
            "pending_refund_count": len(pending),
            "risk_level": risk_on(periods, report_date),
            "latest_screening_id": screening.get("screening_id"),
            "latest_screening_result": screening.get("result", "NOT_SCREENED"),
            "latest_screening_checked_at": screening.get("checked_at"),
        })
    return summary


def make_finding(finding_type: str, rank: int, merchant: dict, detail: str) -> dict:
    return {
        "finding_type": finding_type,
        "rank": rank,
        "merchant_id": merchant["merchant_id"],
        "merchant_name": merchant["merchant_name"],
        "detail": f"{detail} Review signal only, not proof of wrongdoing.",
    }


def has_risk_signal(merchant: dict) -> bool:
    return (
        merchant["risk_level"] == "HIGH"
        or merchant["latest_screening_result"] not in ("CLEAR", "NOT_SCREENED")
    )


def build_findings(summary: list[dict]) -> list[dict]:
    ranked = [m for m in summary if m["refund_to_sales_pct"] is not None]
    ranked.sort(key=lambda m: (-m["refund_to_sales_pct"], m["merchant_id"]))
    if not ranked:
        return []

    findings = []
    for rank, m in enumerate(ranked[:TOP_REFUND_MERCHANTS], start=1):
        detail = (
            f"Completed refunds are {m['refund_to_sales_pct']}% of completed sales "
            f"({m['completed_refunds_usd']} / {m['completed_sales_usd']} USD)."
        )
        if m["late_completed_refunds_usd"]:
            detail += f" Includes {m['late_completed_refunds_usd']} USD that arrived late."
        if m["pending_refunds_usd"]:
            detail += f" A further {m['pending_refunds_usd']} USD is pending and not counted."
        findings.append(make_finding("HIGHEST_REFUND_PCT", rank, m, detail))

    # median, because one big merchant skews the overall rate
    typical_pct = round_cents(median(m["refund_to_sales_pct"] for m in ranked))
    flagged = [
        m for m in ranked if m["refund_to_sales_pct"] > typical_pct and has_risk_signal(m)
    ]
    for rank, m in enumerate(flagged, start=1):
        detail = (
            f"Refund percentage {m['refund_to_sales_pct']}% is above the merchant median of "
            f"{typical_pct}%. Risk level {m['risk_level']}, latest screening "
            f"{m['latest_screening_result']}."
        )
        findings.append(make_finding("ELEVATED_REFUNDS_WITH_RISK_SIGNAL", rank, m, detail))
    return findings


def write_csv(path: Path, columns: list[str], rows: list[dict]) -> None:
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def write_database(path: Path, tables: dict[str, list[dict]]) -> None:
    path.unlink(missing_ok=True)
    with closing(sqlite3.connect(path)) as connection, connection:
        for table, columns in OUTPUT_TABLES.items():
            ddl = ", ".join(f"{name} {sql_type}" for name, sql_type in columns.items())
            connection.execute(f"CREATE TABLE {table} ({ddl})")
            placeholders = ", ".join("?" for _ in columns)
            connection.executemany(
                f"INSERT INTO {table} VALUES ({placeholders})",
                [
                    [str(v) if isinstance(v, Decimal) else v for v in map(row.get, columns)]
                    for row in tables[table]
                ],
            )


def build_run_summary(
    rows: list[dict],
    clean: list[dict],
    set_aside: list[dict],
    screening_rows: list[dict],
    screenings_set_aside: list[dict],
    report_date: date,
) -> dict:
    if len(clean) + len(set_aside) != len(rows):
        raise RuntimeError(
            f"row counts don't reconcile: read {len(rows)}, "
            f"kept {len(clean)}, set aside {len(set_aside)}"
        )

    reasons = Counter(
        reason for row in set_aside for reason in row["set_aside_reason"].split(";")
    )
    repeated = reasons["EXACT_DUPLICATE"] + reasons["SUPERSEDED_BY_CORRECTION"]
    return {
        "report_as_of": report_date.isoformat(),
        "transactions": {
            "rows_read": len(rows),
            "rows_kept": len(clean),
            "rows_set_aside": len(set_aside),
            "set_aside_as_repeats": repeated,
            "set_aside_for_review": len(set_aside) - repeated,
            # a row can have more than one reason
            "set_aside_reasons": dict(sorted(reasons.items())),
            "late_arrivals_kept": [
                row["transaction_id"] for row in clean if row["late_arrival"] == "YES"
            ],
            "over_refunded_sales": find_over_refunded_sales(clean),
        },
        "screenings": {
            "rows_read": len(screening_rows),
            "set_aside": screenings_set_aside,
        },
    }


def run(source_dir: Path, output_dir: Path) -> dict:
    transaction_rows = read_csv(source_dir / "transactions.csv", TRANSACTION_COLUMNS)
    merchant_rows = read_csv(source_dir / "merchants.csv", MERCHANT_COLUMNS)
    screening_rows = read_csv(source_dir / "screening_results.csv", SCREENING_COLUMNS)

    merchants = group_merchants(merchant_rows)
    clean, set_aside = reconcile_transactions(transaction_rows, merchants)
    screenings, screenings_set_aside = pick_latest_screenings(screening_rows, merchants)
    report_date = get_report_date(clean, screenings)
    summary = summarize_merchants(clean, merchants, screenings, report_date)
    run_summary = build_run_summary(
        transaction_rows, clean, set_aside, screening_rows, screenings_set_aside, report_date
    )

    tables = {
        "clean_transactions": clean,
        "set_aside_transactions": set_aside,
        "merchant_summary": summary,
        "findings": build_findings(summary),
    }
    output_dir.mkdir(parents=True, exist_ok=True)
    for name, rows in tables.items():
        write_csv(output_dir / f"{name}.csv", list(OUTPUT_TABLES[name]), rows)
    write_database(output_dir / "merchant_activity.sqlite", tables)
    (output_dir / "run_summary.json").write_text(
        json.dumps(run_summary, indent=2) + "\n", encoding="utf-8"
    )
    return run_summary


def main() -> None:
    project_root = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description="Build the merchant activity report.")
    parser.add_argument("--source-dir", type=Path, default=project_root / "source_data")
    parser.add_argument("--output-dir", type=Path, default=project_root / "output")
    args = parser.parse_args()
    print(json.dumps(run(args.source_dir, args.output_dir), indent=2))


if __name__ == "__main__":
    main()
