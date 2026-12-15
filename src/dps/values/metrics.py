"""Controlled metric vocabulary for agreement facts (8 Dec 2026).

The independent score of 635e873 showed that the onboarding model names one fact differently on each run
(NV5 credit agreement: COMMITMENT_REDUCTION / COMMITMENT_REDUCTION_AMOUNT, EXTERNAL_DEBT_AMOUNT /
EXTERNAL_INDEBTEDNESS): same page, value and quote, another code. Spring keys covenants by code, and adjudicated
equivalences bind to codes, so an unstable code is a defect. Two layers fix it:

1. the extractor prompt offers VOCAB (one concept per code, with its meaning) instead of free names;
2. canonical() maps any name the model still writes onto VOCAB, deterministically: synonyms and plurals are folded,
   then ordered concept rules decide. Distinct concepts stay distinct (net vs gross leverage, secured vs unsecured
   debt, guarantor cover vs security cover, assets/liabilities vs liabilities/assets). A name no rule covers is kept
   (normalised), never forced into a wrong concept. A tranche- or class-specific name (CLASS_A_ICR, SENIOR_RAR) is
   kept: those are separate covenants of one document.

The vocabulary was built from the 262 names DPS produced on the development documents (onboarding and amendment
runs of 5-8 Dec 2026). Shared concepts only, no borrower names.
"""

from __future__ import annotations

import re

VOCAB: dict[str, str] = {
    # financial ratio and level covenants
    "TOTAL_DEBT_TO_EBITDA": "gross leverage: total debt / EBITDA (leverage ratio, consolidated leverage)",
    "NET_LEVERAGE": "net debt / EBITDA",
    "LEVERAGE_HEADROOM": "a margin or headroom below a leverage limit (e.g. 0.25 under the applicable ratio)",
    "INTEREST_COVER": "EBITDA or EBIT / interest expense (interest coverage, ICR)",
    "DSCR": "debt service cover: cash flow / debt service",
    "FIXED_CHARGE_COVER": "fixed charge coverage ratio",
    "LEASE_PAYMENT_COVER": "cover of lease payments or lease debt service",
    "CURRENT_RATIO": "current assets / current liabilities",
    "DEBT_TO_EQUITY": "debt / equity (gearing)",
    "LIABILITIES_TO_ASSETS": "total liabilities / total assets",
    "ASSETS_TO_LIABILITIES": "total assets / total liabilities",
    "TANGIBLE_NET_WORTH": "tangible net worth (minimum)",
    "NET_WORTH": "net worth / shareholders' funds (minimum)",
    "NET_TANGIBLE_ASSETS": "net tangible assets as a reference amount",
    "LOAN_TO_VALUE": "loan / collateral value (LTV)",
    "LOAN_TO_COST": "loan / project cost (LTC)",
    "FIXED_ASSETS_COVER": "fixed assets coverage ratio (FACR)",
    "SECURITY_COVER": "asset or security cover: collateral value / debt",
    "GUARANTOR_ASSET_COVER": "share of group assets held by guarantors",
    "GUARANTOR_REVENUE_COVER": "share of group revenue earned by guarantors",
    "GUARANTOR_EBITDA_COVER": "share of group EBITDA earned by guarantors",
    "MINIMUM_LIQUIDITY": "minimum liquidity / available liquidity",
    "NET_WORKING_CAPITAL": "working capital (minimum)",
    "EBITDA": "an EBITDA level (minimum or target)",
    "DIVIDEND_PAYOUT_RATIO": "dividends / earnings",
    "CAPITAL_EXPENDITURES": "capital expenditure limit",
    "MARGIN_STOCK_RATIO": "margin stock as a share of assets",
    # debt baskets and restrictions (amounts or percentages)
    "SUBORDINATED_DEBT": "subordinated debt basket",
    "PURCHASE_MONEY_DEBT": "capital lease and purchase money debt basket",
    "ACQUIRED_DEBT": "debt of acquired subsidiaries / acquisition debt basket",
    "SECURED_DEBT": "secured debt basket",
    "UNSECURED_DEBT": "other unsecured debt basket",
    "TRADE_DEBT": "trade credit / trade indebtedness basket",
    "TRADE_DEBT_TENOR": "maximum tenor of trade credit",
    "INSURANCE_FINANCING_DEBT": "insurance premium financing basket",
    "EXTERNAL_DEBT": "external / other indebtedness basket",
    "DISPOSAL_LIMIT": "permitted disposals: basket, proceeds or consideration conditions",
    "RESTRICTED_PAYMENTS": "dividends and other restricted payments basket",
    "INVESTMENT_LIMIT": "permitted investments basket",
    "ACQUISITION_LIMIT": "permitted acquisitions: consideration or conditions",
    "LIEN_LIMIT": "permitted liens basket",
    "CASH_COLLATERAL_AMOUNT": "cash collateral required or minimum collateral amount",
    "ACCOUNT_BALANCE": "balance of a deposit, reserve or collection account",
    "EMPLOYEE_ADVANCES": "loans or advances to employees",
    "SWAP_TERMINATION_VALUE": "hedging / swap termination value",
    # events of default thresholds
    "CROSS_DEFAULT_AMOUNT": "cross-default threshold",
    "JUDGMENT_AMOUNT": "judgment default threshold",
    "ERISA_LIABILITY": "pension / ERISA / withdrawal liability threshold",
    "UNINSURED_LOSS": "uninsured loss threshold",
    # facility mechanics
    "LOAN_PRINCIPAL": "loan or commitment principal amount",
    "MINIMUM_BORROWING_AMOUNT": "minimum or integral amount of a borrowing / utilisation",
    "INCREMENTAL_FACILITY_AMOUNT": "incremental facility / accordion amounts",
    "PREPAYMENT_AMOUNT": "minimum or integral amount of a voluntary prepayment",
    "MANDATORY_PREPAYMENT_PERCENT": "share of proceeds to be prepaid (disposals, insurance, extraordinary receipts)",
    "EXCESS_CASH_FLOW_SWEEP": "share or amount of excess cash flow to be prepaid",
    "CANCELLATION_AMOUNT": "minimum or integral amount of a cancellation / commitment reduction",
    "REPAYMENT_INSTALMENT": "scheduled repayment instalment",
    "REVOLVING_EXPOSURE": "revolving, swingline, L/C or fronting exposure limit",
    "OUTSTANDING_LOAN_COUNT": "maximum number of loans outstanding",
    "INTEREST_PERIOD_COUNT": "maximum number of interest periods",
    "INTEREST_RATE": "interest rate, margin, spread or default interest",
    # time, schedule and governance terms
    "REPORTING_DEADLINE": (
        "days or months to deliver financial statements, certificates or reports, or to deliver, adopt or implement "
        "a required plan or manual"
    ),
    "NOTICE_PERIOD": "notice period or notice time",
    "CURE_PERIOD": "cure, remedy or grace period",
    "CURE_COUNT": "maximum number of cures",
    "PAYMENT_DEADLINE": "payment time, cut-off or working days to pay or transfer",
    "FINANCIAL_YEAR_END": "financial year end",
    "TENOR_YEARS": "tenor or term in years",
    "CONSENT_THRESHOLD": "lender or holder consent / approval threshold",
    "OWNERSHIP_PERCENT": "ownership or control percentage",
    "FEE_AMOUNT": "fees, costs, expenses, remuneration or reimbursement",
    "WEIGHTED_AVERAGE_LIFE": "weighted average life",
    "TAX_PAYMENT": "a tax payment obligation",
    "SCHEDULED_PAYMENT": "a row of an amortisation schedule (total payment; set by the schedule reader)",
}

_SYN = {
    "COVERAGE": "COVER", "INDEBTEDNESS": "DEBT", "BORROWINGS": "DEBT", "DISPOSITION": "DISPOSAL",
    "DISPOSITIONS": "DISPOSAL", "DISPOSALS": "DISPOSAL", "CASHFLOW": "CASH_FLOW", "INSTALLMENT": "INSTALMENT",
    "INSTALMENTS": "INSTALMENT", "OUTSTANDINGS": "OUTSTANDING", "JUDGMENTS": "JUDGMENT", "JUDGEMENT": "JUDGMENT",
    "DIVIDENDS": "DIVIDEND", "PAYMENTS": "PAYMENT", "INVESTMENTS": "INVESTMENT", "LOANS": "LOAN", "CLAIMS": "CLAIM",
    "EXPENDITURE": "EXPENDITURES", "LIENS": "LIEN", "PERCENTAGE": "PERCENT", "PCT": "PERCENT", "ADVANCE": "ADVANCES",
    "LTV": "LOAN_TO_VALUE", "CAPEX": "CAPITAL_EXPENDITURES", "UTILIZATION": "UTILISATION", "COSTS": "COST",
    "EXPENSES": "EXPENSE", "RECEIPTS": "RECEIPT", "AKTIVA": "ASSETS", "GESAMTVERMOEGEN": "TOTAL_ASSETS",
    "EIGENKAPITAL": "EQUITY", "FREMDKAPITAL": "LIABILITIES", "VERBINDLICHKEITEN": "LIABILITIES",
    "UMSATZERLOESE": "REVENUE", "UMSATZ": "REVENUE",
}  # fmt: skip
# a class / tranche / series name marks one of several covenants of a document: kept as written
_KEEP = {"CLASS", "SENIOR", "JUNIOR", "TRANCHE", "SERIES", "TYPE"}

# ordered concept rules: (code, alternatives); an alternative is a set of tokens that must all appear; "-X" forbids X
_RULES: list[tuple[str, list[set[str]]]] = [
    ("LIABILITIES_TO_ASSETS", [{"LIABILITIES", "TO", "ASSETS", "-ASSETS_FIRST"}]),
    ("ASSETS_TO_LIABILITIES", [{"ASSETS", "TO", "LIABILITIES", "ASSETS_FIRST"}]),
    ("LEVERAGE_HEADROOM", [{"LEVERAGE", "HEADROOM"}, {"LEVERAGE", "MARGIN"}]),
    ("NET_LEVERAGE", [{"NET", "LEVERAGE"}, {"NET", "DEBT", "EBITDA"}]),
    ("TOTAL_DEBT_TO_EBITDA", [{"LEVERAGE"}, {"DEBT", "EBITDA", "-GUARANTOR"}]),
    ("FIXED_CHARGE_COVER", [{"FIXED", "CHARGE"}]),
    ("LEASE_PAYMENT_COVER", [{"LEASE", "COVER"}]),
    ("GUARANTOR_REVENUE_COVER", [{"GUARANTOR", "REVENUE"}]),
    ("GUARANTOR_EBITDA_COVER", [{"GUARANTOR", "EBITDA"}]),
    ("GUARANTOR_ASSET_COVER", [{"GUARANTOR", "ASSET"}, {"GUARANTOR", "ASSETS"}]),
    ("EBITDA", [{"EBITDA", "-DEBT", "-GUARANTOR", "-MARGIN"}]),
    ("DSCR", [{"DSCR"}, {"DEBT", "SERVICE"}]),
    ("INTEREST_COVER", [{"INTEREST", "COVER"}, {"ICR"}]),
    ("CURRENT_RATIO", [{"CURRENT", "RATIO"}]),
    ("DEBT_TO_EQUITY", [{"GEARING"}, {"DEBT", "EQUITY"}]),
    ("TANGIBLE_NET_WORTH", [{"TANGIBLE", "NET", "WORTH"}]),
    ("NET_WORTH", [{"NET", "WORTH"}]),
    ("LOAN_TO_VALUE", [{"LOAN_TO_VALUE"}, {"LOAN", "VALUE", "-PRINCIPAL"}]),
    ("LOAN_TO_COST", [{"LOAN", "COST"}, {"LTC"}]),
    ("FIXED_ASSETS_COVER", [{"FIXED", "ASSET", "COVER"}, {"FIXED", "ASSETS", "COVER"}, {"FACR"}]),
    ("SECURITY_COVER", [{"SECURITY", "COVER"}, {"ASSET", "COVER", "-FIXED"}, {"COLLATERAL", "COVER"}]),
    ("MINIMUM_LIQUIDITY", [{"LIQUIDITY"}]),
    ("NET_WORKING_CAPITAL", [{"WORKING", "CAPITAL"}]),
    ("DIVIDEND_PAYOUT_RATIO", [{"DIVIDEND", "EARNINGS"}]),
    ("CAPITAL_EXPENDITURES", [{"CAPITAL_EXPENDITURES"}, {"CAPITAL", "EXPENDITURES"}]),
    ("MARGIN_STOCK_RATIO", [{"MARGIN", "STOCK"}]),
    ("SUBORDINATED_DEBT", [{"SUBORDINATED"}]),
    ("PURCHASE_MONEY_DEBT", [{"PURCHASE", "MONEY"}, {"CAPITAL", "ASSET", "DEBT"}]),
    ("ACQUIRED_DEBT", [{"ACQUIRED"}, {"ACQUISITION", "DEBT"}]),
    ("UNSECURED_DEBT", [{"UNSECURED"}]),
    ("SECURED_DEBT", [{"SECURED", "DEBT"}]),
    ("TRADE_DEBT_TENOR", [{"TRADE", "TENOR"}]),
    ("TRADE_DEBT", [{"TRADE", "DEBT"}]),
    ("INSURANCE_FINANCING_DEBT", [{"INSURANCE", "FINANCING"}]),
    ("EXTERNAL_DEBT", [{"EXTERNAL"}]),
    ("MANDATORY_PREPAYMENT_PERCENT", [{"NET", "CASH", "PROCEEDS"}, {"EXTRAORDINARY"}]),
    ("DISPOSAL_LIMIT", [{"DISPOSAL"}, {"SALE", "CONSIDERATION"}, {"FAIR", "MARKET", "VALUE"}]),
    ("RESTRICTED_PAYMENTS", [{"RESTRICTED", "PAYMENT"}, {"DIVIDEND"}]),
    ("INVESTMENT_LIMIT", [{"INVESTMENT"}]),
    ("ACQUISITION_LIMIT", [{"ACQUISITION"}]),
    ("LIEN_LIMIT", [{"LIEN"}]),
    ("CROSS_DEFAULT_AMOUNT", [{"CROSS", "DEFAULT"}]),
    ("JUDGMENT_AMOUNT", [{"JUDGMENT"}]),
    ("ERISA_LIABILITY", [{"ERISA"}, {"WITHDRAWAL", "LIABILITY"}, {"PENSION"}]),
    ("UNINSURED_LOSS", [{"UNINSURED"}]),
    ("CASH_COLLATERAL_AMOUNT", [{"COLLATERAL"}]),
    ("ACCOUNT_BALANCE", [{"ACCOUNT"}, {"DEPOSIT"}, {"RESERVE"}, {"FSRA"}]),
    ("EMPLOYEE_ADVANCES", [{"EMPLOYEE"}]),
    ("SWAP_TERMINATION_VALUE", [{"SWAP"}, {"HEDGE"}, {"HEDGING"}]),
    ("EXCESS_CASH_FLOW_SWEEP", [{"EXCESS", "CASH"}, {"EXCESS", "CASH_FLOW"}]),
    ("INCREMENTAL_FACILITY_AMOUNT", [{"INCREMENTAL"}, {"ACCORDION"}]),
    ("OUTSTANDING_LOAN_COUNT", [{"LOAN", "COUNT"}, {"OUTSTANDING", "LOAN"}]),
    ("INTEREST_PERIOD_COUNT", [{"INTEREST", "PERIOD"}]),
    ("CANCELLATION_AMOUNT", [{"CANCELLATION"}, {"COMMITMENT", "REDUCTION"}, {"PARTIAL", "REDUCTION"}]),
    ("PREPAYMENT_AMOUNT", [{"PREPAYMENT"}]),
    ("REPAYMENT_INSTALMENT", [{"INSTALMENT"}, {"REPAYMENT"}]),
    ("REVOLVING_EXPOSURE", [{"REVOLVING"}, {"SWINGLINE"}, {"FRONTING"}, {"LC"}, {"OUTSTANDING"}]),
    ("MINIMUM_BORROWING_AMOUNT", [{"BORROWING"}, {"UTILISATION"}, {"MINIMUM", "PRINCIPAL"}]),
    ("LOAN_PRINCIPAL", [{"PRINCIPAL"}, {"LOAN", "AMOUNT"}]),
    ("INTEREST_RATE", [{"INTEREST", "RATE"}, {"SPREAD"}, {"DEFAULT", "INTEREST"}]),
    # a deadline for a non-payment duty (deliver, adopt or implement a plan or manual) is one concept: WB 9085
    # Schedule 2 read PLAN_ADOPTION_DEADLINE on one run and REPORTING_DEADLINE on the next
    (
        "REPORTING_DEADLINE",
        [
            {"CERTIFICATE", "DEADLINE"},
            {"REPORT", "DEADLINE"},
            {"FINANCIAL", "DEADLINE"},
            {"PLAN", "DEADLINE"},
            {"MANUAL", "DEADLINE"},
            {"ADOPTION", "DEADLINE"},
            {"DELIVERY", "DEADLINE"},
            {"IMPLEMENTATION", "DEADLINE"},
        ],
    ),
    ("CURE_COUNT", [{"CURE", "COUNT"}]),
    ("CURE_PERIOD", [{"CURE"}, {"REMEDY"}, {"GRACE"}]),
    ("NOTICE_PERIOD", [{"NOTICE"}, {"NOTIFICATION"}]),
    ("TAX_PAYMENT", [{"TAX"}, {"TAXES"}]),
    (
        "PAYMENT_DEADLINE",
        [
            {"CUTOFF"},
            {"PAYMENT", "TIME"},
            {"WORKING", "DAYS"},
            {"TRANSFER", "DAYS"},
            {"PAYMENT", "DEADLINE"},
            {"REIMBURSEMENT", "DEADLINE"},
            {"REIMBURSEMENT", "DAYS"},
        ],
    ),
    ("FINANCIAL_YEAR_END", [{"FINANCIAL", "YEAR"}]),
    ("TENOR_YEARS", [{"TENOR"}, {"TERM", "YEARS"}]),
    ("CONSENT_THRESHOLD", [{"CONSENT"}, {"APPROVAL"}]),
    ("OWNERSHIP_PERCENT", [{"OWNERSHIP"}]),
    # a time limit (DEADLINE, DAYS) or financial statement line / ratio is never an upfront fee amount
    (
        "FEE_AMOUNT",
        [
            {t, "-DEADLINE", "-DAYS", "-FINANCE", "-LOAN", "-LTC"}
            for t in ("FEE", "REMUNERATION", "COST", "EXPENSE", "REIMBURSEMENT")
        ],
    ),
    ("WEIGHTED_AVERAGE_LIFE", [{"WEIGHTED", "AVERAGE", "LIFE"}]),
]


def normalise(name: str | None) -> str:
    return re.sub(r"_+", "_", re.sub(r"[^A-Z0-9]+", "_", str(name or "").upper())).strip("_")


def _tokens(n: str) -> set[str]:
    toks = []
    for t in n.split("_"):
        t = _SYN.get(t, t)
        toks += t.split("_") if t not in ("LOAN_TO_VALUE", "CAPITAL_EXPENDITURES", "CASH_FLOW") else [t]
        if t == "CASH_FLOW":
            toks += ["CASH"]
    out = set(toks)
    if "ASSETS" in out and "LIABILITIES" in out and n.find("ASSETS") < n.find("LIABILITIES"):
        out.add("ASSETS_FIRST")
    return out


def canonical(name: str | None, dated: bool = False) -> str | None:
    """The vocabulary code of a metric name, or the normalised name when no concept rule covers it. `dated`: the item
    is a dated row of a schedule (a period label), where a principal amount is a repayment instalment (NV5 2.07(a):
    one run named the rows PRINCIPAL_REPAYMENT, the next TERM_LOAN_PRINCIPAL)."""
    code = _canonical(name)
    return "REPAYMENT_INSTALMENT" if dated and code == "LOAN_PRINCIPAL" else code


def apply_canonical(it: dict) -> str | None:
    """Store the vocabulary code of an item's metric in place and keep the model's own name as `metric_read`; return
    the visible note `METRIC_READ:<name>` when the code differs, else None. The one step both lanes use (text lane:
    gates.apply; scan lane: run_scanned.check_items), so the same concept keeps one code whichever lane reads it."""
    read = it.get("metric")
    code = canonical(read, dated=bool(it.get("period_label")))
    if not read or code == read:
        return None
    it["metric"], it["metric_read"] = code, read
    return f"METRIC_READ:{str(read)[:60]}"


# review 9 Dec 2026: an inverted ratio got the code of its reverse (EBITDA_TO_DEBT -> TOTAL_DEBT_TO_EBITDA,
# EQUITY_TO_DEBT -> DEBT_TO_EQUITY). For a name written X_TO_Y, a ratio rule applies only when its numerator is on the
# left and its denominator on the right; a level covenant (a minimum amount) never names a ratio
_ORDER = {"TOTAL_DEBT_TO_EBITDA": ("DEBT", "EBITDA"), "NET_LEVERAGE": ("DEBT", "EBITDA"),
          "DEBT_TO_EQUITY": ("DEBT", "EQUITY"), "LOAN_TO_VALUE": ("LOAN", "VALUE")}  # fmt: skip
_LEVELS = {"TANGIBLE_NET_WORTH", "NET_WORTH", "EBITDA", "NET_WORKING_CAPITAL"}


def _canonical(name: str | None) -> str | None:
    n = normalise(name)
    if not n:
        return None
    if n in VOCAB:
        return n
    toks = _tokens(n)
    if toks & _KEEP:
        return n
    sides = n.split("_TO_", 1) if "_TO_" in n else None
    left, right = (_tokens(sides[0]), _tokens(sides[1])) if sides else (set(), set())
    for code, alternatives in _RULES:
        if sides and code in _LEVELS:
            continue  # TANGIBLE_NET_WORTH_TO_TOTAL_DEBT is a ratio, not the tangible net worth level
        for alt in alternatives:
            need = {t for t in alt if not t.startswith("-")}
            ban = {t[1:] for t in alt if t.startswith("-")}
            if need <= toks and not ban & toks:
                num, den = _ORDER.get(code, (None, None))
                if sides and num in need and den in need and not (num in left and den in right):
                    continue  # the reverse ratio: never this code
                return code
    return n


# the codes a reader can confuse get a short gloss; every other code reads as its meaning (canonical() maps any other
# name the model writes onto its code, so the prompt carries codes only: ~1,100 tokens less per pack, 11 Dec 2026)
_GLOSS = {
    "TOTAL_DEBT_TO_EBITDA": "gross debt/EBITDA",
    "NET_LEVERAGE": "net debt/EBITDA",
    "LEVERAGE_HEADROOM": "margin below a leverage limit",
    "DSCR": "cash flow/debt service",
}


def prompt_codes() -> str:
    """The vocabulary as the compact wire prompt shows it: codes, comma-separated, a gloss only where needed."""
    return ", ".join(f"{c} ({_GLOSS[c]})" if c in _GLOSS else c for c in VOCAB)


def prompt_list() -> str:
    """The vocabulary as the extractor prompt shows it: one code per line with its meaning."""
    return "\n".join(f"{c}: {d}" for c, d in VOCAB.items())
