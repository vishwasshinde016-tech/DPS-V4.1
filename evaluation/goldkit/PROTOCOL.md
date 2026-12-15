# Answer-set protocol for analysts (DPS phase 0)

This is how the analyst-checked answer set ("gold set") is built. DPS accuracy is measured against it, so it must be right, complete and independent of DPS.

## What you receive

One workbook per document and analyst, with four sheets:

| Sheet | What you do |
|---|---|
| **Instructions** | Read it once. |
| **Suggestions** | DPS's items. For each row choose a **DECISION**: `CORRECT`, `EDIT` (fix the yellow columns), `NOT_A_COVENANT`, or `DUPLICATE`. |
| **Missed** | Add every covenant you find that is not in Suggestions. |
| **Pages** | Put `Y` against each page once you have read all of it. A workbook with an unread page is rejected. |

## Rules

1. **Read the whole document from the original PDF**, every page, including schedules, annexures and forms. Do not work only from the suggestions: the purpose is to find what DPS missed.
2. **One row = one atomic obligation.** "The Borrower shall maintain a DSCR of 1.5 and deliver accounts within 90 days" is two rows.
3. **Include** duties and restrictions of the borrower, issuer, company, guarantor or security provider:
   - financial tests (ratios, net worth, minimum balances, cover);
   - reporting and certificates, with deadlines;
   - affirmative duties (insurance, books, compliance, maintenance);
   - negative covenants and consent requirements (debt, liens, disposals, dividends, mergers, change of control);
   - security creation and perfection, with deadlines;
   - mandatory prepayment triggers;
   - events of default;
   - schedule terms: test dates, cure periods, grace periods;
   - majority or consent thresholds that holders or lenders need to act (record them as `CONDITIONAL`).
4. **Exclude** lender or trustee rights that put no duty on the borrower, representations and warranties, conditions precedent to drawdown, fees, interest and payment mechanics, definitions on their own, and recitals. If you are unsure, include it and write the doubt in `comment`.
5. **Quotes:** copy 8–40 consecutive words exactly from the page, including every number.
6. **Thresholds:** copy the number exactly as printed in `threshold` (for example `2.0:1`, `5,000 Crores`, `$250,000,000`). Put the ISO currency code (INR, USD, LKR, …) in `currency` and the unit (RATIO, PERCENT, DAYS, AMOUNT) in `unit`.
7. **A value that is only in a schedule or annexure table still counts.** Add it, and note "only in schedule" in `comment`.
8. **Template placeholders** (`INR [Amount]`) count as obligations, with `threshold` left empty and "placeholder" in `comment`.

## Two analysts, then adjudication

- Analyst A labels every document. Analyst B independently labels at least **30%** of the documents. Do not discuss a document until both are finished.
- `agreement.py` compares A and B and writes an adjudication workbook. An adjudicator resolves each difference, and the decision log becomes guidance for future labelling.
- Report the agreement F1. If it is below 0.9, the rules above need clarifying before going on.

## Development and holdout documents

- **Holdout** documents are labelled once, from the document only. Their workbook carries no suggestions, so DPS cannot influence the labels.
- Holdout results are reported only as totals. Nobody who writes prompts or rules sees the individual holdout misses.
- Target size: at least **300 atomic obligations** in the holdout for a 99% recall claim (0 misses of 300 bounds the miss rate below 1% with 95% confidence), and about **40 documents** in total (Part 21 of the architecture).

## Time

About 2–4 analyst hours per 85-page agreement (estimate, to be tracked).

## Files

```
python goldkit/make_sheet.py <pdf> <dps_items.json> <out.xlsx> --analyst A --split dev
python goldkit/import_labels.py <filled.xlsx> <gold_A.json>
python goldkit/agreement.py <gold_A.json> <gold_B.json> <adjudication.xlsx>
python goldkit/score.py <gold.json> <dps_items.json> --show-misses
```
