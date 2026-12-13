# Candidate package

- `Candidate_Assessment.md`: the exercise brief.
- `source_data/`: three small fictional CSV files.

Treat source files as read-only. The data includes a few intentional duplicates, corrections, late-arriving data, and invalid or unmatched rows.
# Merchant Activity Report

A local Python pipeline that turns three CSV files into a report showing which merchants may need a closer look. It is a way to prioritize review. **A high refund rate or a screening result is not proof of wrongdoing.**

The exercise brief is in [Candidate_Assessment.md](Candidate_Assessment.md). The data is fictional, and the source files are never changed.

## Findings

Report as of 2026-03-02, the latest date in the usable data.

1. **Highest refund percentages:** Harbor Retail (M104) 41.67%, Northline Market (M106) 25.00%, and Cedar Goods (M102) 23.53%. Northline also has $25 in pending refunds, which is not counted in its percentage.
2. **Higher refunds combined with a risk or screening signal:** two merchants are above the merchant median of 16.04% and also have a high risk level or a non-clear screening result.

| Merchant | Completed sales | Completed refunds | Refund % | Risk level | Latest screening |
| --- | ---: | ---: | ---: | --- | --- |
| M104 Harbor Retail | $1,200 | $500 | 41.67% | HIGH | POSSIBLE_MATCH |
| M102 Cedar Goods | $425 | $100 | 23.53% | MEDIUM | CONFIRMED_MATCH |

Each merchant has only three sales, so one refund can move a percentage a lot.

**Run summary:** 42 transaction rows read, 36 kept, 6 set aside (2 repeats and 4 needing review).

## How to run

Requires Python 3.10 or later and no other packages. From the repository root:

```powershell
python src/merchant_activity_v2_scalable.py --source-dir source_data --output-dir output/v2
python -m unittest discover -s tests
```

The output reference results are available in [output/v2/](output/v2/):

| File | Contents |
| --- | --- |
| `clean_transactions.csv` | One chosen version of each valid transaction |
| `set_aside_transactions.csv` | Every excluded row, with its source line, reason and evidence |
| `merchant_summary.csv` | Sales, refunds, risk level and latest screening by merchant |
| `findings.csv` | The findings above |
| `run_summary.json` | Row counts, reasons, late arrivals and refunds that exceed their sale |
| `merchant_activity.sqlite` | The four tables above in one database |

## Main decisions

**Repeated transaction IDs.** Rows are validated first, then the valid copy with the latest `loaded_at` is kept. T006 was corrected from $150 to $175, so $175 is used. T008 appears twice with the same values, so it is counted once. Validating first means a broken correction cannot replace a good row.

**Late-arriving refund.** R005 ($300) happened on 2026-01-26 but loaded on 2026-03-02. It is counted under its transaction date and flagged as late. Without it, Harbor Retail's refund percentage would be 16.67% instead of 41.67%. A transaction is late if it first loaded more than one day after it happened. Corrections do not count as late.

**Risk level.** Each transaction uses the risk level that applied on its transaction date. The merchant summary uses the level on the report date. If no period applies, the level is `UNKNOWN`; if periods overlap with different levels, it is `AMBIGUOUS`.

**Current screening.** The check with the newest `checked_at` is used, so Juniper Shop (M105) is `CLEAR`, not its earlier `POSSIBLE_MATCH`. `POSSIBLE_MATCH` and `CONFIRMED_MATCH` are always shown separately.

**Refund percentage.** This is completed refunds divided by completed sales. Pending refunds have their own column. The percentage is blank if a merchant has no completed sales, because 0% would be misleading.

**Refunds larger than the sale.** If completed refunds for a sale add up to more than the sale, the sale is listed in `run_summary.json`. The refunds stay in the totals because the data cannot show which row is wrong. There are no cases in the supplied data.

## Rows set aside for review

| Row | Problem | Question for the business |
| --- | --- | --- |
| X001 | Amount is `unknown` | What was the sale amount, and can the source resend it? |
| X002 | No merchant ID | Which merchant made this $40 sale? |
| X003 | Type is `REVERSAL?` | Is this a refund, a cancelled sale or something else? Which transaction does it reverse? |
| X004 | Merchant M999 is unknown, and the refund points to a sale by M101 | Is M999 a missing merchant, or does this refund belong to M101? |
| S010 (screening) | Merchant M999 is unknown | Should M999 be in the merchant list? Its result is `POSSIBLE_MATCH`, so this should be checked first. |

The two other set-aside rows are the older copies of T006 and T008.

## If the data were much larger and arrived every 30 minutes

The current script loads all rows into memory and rebuilds the report on each run. That suits this data, but not frequent, large loads. I would:

1. **Store each raw batch unchanged** and record which batches have been processed.
2. **Move the tables to a database or warehouse** and update transactions by `transaction_id`, only when the incoming row is valid and newer. Rerunning a batch would then be safe.
3. **Recalculate only affected merchants**, including when a late refund changes an earlier period.
4. **Hold refunds whose sale has not arrived yet** and retry them in later batches, instead of treating them as errors straight away.
5. **Alert on problems** such as missing batches, unmatched row counts or a jump in set-aside rows.

## Limits

- Pending sales would be kept in the clean table but have no column in the merchant summary. The supplied data has none.
- Invalid dates in `merchants.csv` stop the run instead of being set aside.
- The one-day late rule and the median comparison are my assumptions and should be agreed with the compliance team.

## Two versions

**Please review v2**, `src/merchant_activity_v2_scalable.py`. The findings, output files and tests all come from it. `src/merchant_activity_v1.py` is my earlier draft, kept to show how the approach changed.

Both give the same merchant totals on the supplied data. They differ in these ways:

| | v1 (draft) | v2 (submitted) |
| --- | --- | --- |
| Repeated IDs | Picks the latest copy, then validates it, so a broken correction removes a good transaction | Validates first, then picks the latest valid copy |
| Late arrivals | Counted but not flagged | Counted and flagged |
| Set-aside rows | Reason, with a generic note for invalid rows | Reason, source line and the exact problem value |
| No completed sales | Shows 0% refunds | Leaves the percentage blank |

## AI use

- **GitHub Copilot** helped me with the README, code suggestions and weighing design options for the implementation. 
- I assure the usage is limited to task-relevant context, with care taken to protect data privacy and code confidentiality.

