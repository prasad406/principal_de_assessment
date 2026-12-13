# Candidate package

- `Candidate_Assessment.md`: the exercise brief.
- `source_data/`: three small fictional CSV files.

Treat source files as read-only. The data includes a few intentional duplicates, corrections, late-arriving data, and invalid or unmatched rows.

# Merchant Activity Report

This project builds a local merchant activity review report from three CSV files. The report helps prioritize manual review; a high refund rate or screening result is not proof of wrongdoing.

See `Candidate_Assessment.md` for the exercise brief. The supplied data is fictional, and the source files are treated as read-only.

Two implementations are provided. `src/merchant_activity_v1.py` is the baseline implementation for small, static inputs. `src/merchant_activity_v2_scalable.py` is the recommended version for medium-to-large **batch** workloads because it has stricter reconciliation, richer audit output, and explicit late-arrival reporting. Both currently load their inputs into memory and write local files, so v2 is not a streaming or distributed processing system.

## Inputs

- `source_data/transactions.csv`: sales and refunds, including transaction and load timestamps.
- `source_data/merchants.csv`: merchant details and dated risk-level history.
- `source_data/screening_results.csv`: screening results, which may contain multiple checks per merchant.

The source files are treated as read-only. They include intentional duplicates, corrections, late-arriving data, and invalid or unmatched rows.

## Design and Implementation

Both scripts use Python's standard library and follow the same broad pipeline:

1. Read the three CSV inputs and normalize values for processing. Monetary amounts use `Decimal` and are rounded to cents.
2. Validate transactions and reconcile repeated transaction IDs. Invalid or superseded rows are kept in a set-aside output with a reason rather than silently included in totals.
3. Check refund references against sale transactions and associate activity with merchant records.
4. Resolve merchant risk using its effective dates and select the latest usable screening result.
5. Calculate merchant sales, completed and pending refunds, refund percentages, and review findings.
6. Write CSV tables, a SQLite database, and a JSON run summary.

The versions differ in the details. V1 selects the newest loaded copy for a repeated transaction ID and then validates the selected row. V2 validates rows before choosing the newest usable version, records source-line information, checks that input transaction row counts reconcile to kept and set-aside rows, and uses the first load time to identify late arrivals. V2 also includes additional review evidence in its run summary. The implementations use different field names and calculation rules in some outputs, so compare their results rather than assuming the files are interchangeable.

## Version Comparison

| Version | Advantages | Trade-offs |
| --- | --- | --- |
| V1 | Straightforward baseline; produces the core clean, set-aside, summary, and findings reports; suitable for exploring the small supplied dataset. | Less detailed reconciliation and run-level audit information; does not report late arrivals as a dedicated measure; selects a repeated row before validating it. |
| V2 | Validates before selecting a repeated transaction version; includes source-line and exception evidence, late-arrival reporting, row-count reconciliation, and more detailed run statistics. Better starting point for medium-to-large batch processing and operational review. | More rules and output detail to maintain; still reads all input rows into memory and replaces the local SQLite output on each run, so it is not suitable as-is for very large, incremental, or continuously arriving workloads. |

**Recommendation:** use v2 for medium-to-large batch processing when its input size fits available memory. For substantially larger or frequent incremental workloads, move ingestion and reconciliation to a database or warehouse, process data in chunks or incremental batches, and add appropriate persistence and indexing.

## Execution

Requirements: Python 3.10 or later. No third-party packages are required. Run commands from the repository root.

Check that Python is available:

```powershell
python --version
```

Run either implementation with the supplied inputs. Separate output folders let you compare versions without one run replacing the other's files:

```powershell
python src/merchant_activity_v1.py --source-dir source_data --output-dir output/v1
python src/merchant_activity_v2_scalable.py --source-dir source_data --output-dir output/v2
```

Both scripts accept `--source-dir` and `--output-dir`; if omitted, they use `source_data/` and `output/` in this repository. Each run creates:

- `clean_transactions.csv`
- `set_aside_transactions.csv`
- `merchant_summary.csv`
- `findings.csv`
- `merchant_activity.sqlite`
- `run_summary.json`

The CSV and SQLite schemas vary slightly between versions. Review `set_aside_transactions.csv` and `run_summary.json` alongside the findings so exclusions and data-quality limitations are visible.

## AI Adoption

GitHub Copilot was used to assist with README documentation, suggest code refinements, and evaluate solution design choices and trade-offs. Its use was limited to task-relevant context, with care taken to protect data privacy and code confidentiality.