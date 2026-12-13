# Principal Data Engineer Take-Home: Merchant Activity Report

## The business question

A fictional marketplace’s compliance team wants a simple, trustworthy report to help decide which merchants may need a closer look. They want to see sales and refunds by merchant, the merchant’s risk level, and the latest screening result.

The report is a way to prioritize review. A high refund rate or a screening result is **not proof of wrongdoing**. Your pipeline should make the data and its limits clear.

## Your task

Using Python, read the supplied CSV files, clean and combine them, and produce a small set of tables or files that answer the business question. You choose the exact design and tools. Explain the important choices in plain language.

The data is fictional. Keep the original CSVs unchanged.

## What each file contains

- `source_data/transactions.csv` — one row for a sale or refund. `transaction_date` is when it happened; `loaded_at` is when the file received it. Refunds point to the sale they relate to.
- `source_data/merchants.csv` — merchant name and risk level, with dates showing when each risk level applied.
- `source_data/screening_results.csv` — screening checks. A merchant can have more than one check; use the newest check for the current report.

The files contain a few intentional problems, such as repeated rows, a corrected transaction, a late-arriving refund, and values that should not be included without review.

## What to produce

1. **A clean transaction table** with one chosen version of each valid transaction and a clear way to find rows you set aside.
2. **A merchant summary** showing completed sales amount, completed refund amount, and refund-to-sales percentage. Keep pending refunds visible, but separate from completed refunds.
3. Add the merchant’s relevant risk level and latest screening result. Keep `POSSIBLE_MATCH` separate from `CONFIRMED_MATCH`; do not label a merchant guilty or fraudulent.
4. Show at least two findings from the report. For example: which merchants have the highest refund percentage, and which merchants combine a higher refund percentage with a high risk level or a non-clear screening result.
5. Include a short run summary: how many rows were read, kept, repeated, or set aside, and why.
6. Write a short README explaining how to run your code and the main choices you made.

You do not need to build a dashboard, use cloud services, or create a large system. A CSV, SQLite database, or another local format is fine.

## Decisions to explain

- How did you handle repeated transaction IDs, including a row where the later copy has a different amount?
- How did you include a late-arriving refund?
- Which merchant risk level did you use for each transaction, and how did you choose it?
- How did you decide which screening result is current?
- Which rows did you set aside, and what would you ask the business before using them?
- How would your approach change if the data were much larger and arrived every 30 minutes?

## Deliverables and effort

Submit your Python code, README, output tables or report, and a brief note about any AI tools you used and what you personally checked. AI use is allowed; be ready to explain your own solution.

Suggested effort: **about 3–4 hours**. Use Python 3.10+ and common local tools. A few checks for key assumptions are helpful; a large test suite is not expected.

## Follow-up discussion

In the review, you will walk through one finding from the original rows to the report, explain one design choice, and discuss how you would adapt the solution to a new requirement. We are interested in clear reasoning and practical judgment, not one specific tool or one exact table design.
