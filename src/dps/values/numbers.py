"""Number tagging and the Decimal normaliser (D58, Part 22.4).

Every amount, ratio, percentage, day count and plain number in the text gets a tag id.
The model cites the tag; the value is read here, never typed by the model.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

_SCALE = {
    "crore": Decimal(10) ** 7,
    "crores": Decimal(10) ** 7,
    "cr": Decimal(10) ** 7,
    "lakh": Decimal(10) ** 5,
    "lakhs": Decimal(10) ** 5,
    "lac": Decimal(10) ** 5,
    "lacs": Decimal(10) ** 5,
    "million": Decimal(10) ** 6,
    "millions": Decimal(10) ** 6,
    "mn": Decimal(10) ** 6,
    "mm": Decimal(10) ** 6,
    "m": Decimal(10) ** 6,
    "billion": Decimal(10) ** 9,
    "billions": Decimal(10) ** 9,
    "bn": Decimal(10) ** 9,
    "b": Decimal(10) ** 9,
    "thousand": Decimal(10) ** 3,
    "k": Decimal(10) ** 3,
    "trillion": Decimal(10) ** 12,
}

# Any currency: ISO codes, symbols and common local forms (round-22 recall work: "any currency").
_ISO = (
    "INR|USD|EUR|GBP|JPY|CNY|RMB|HKD|SGD|AUD|NZD|CAD|CHF|AED|SAR|QAR|KWD|BHD|OMR|LKR|PKR|BDT|NPR|"
    "MUR|SCR|KES|SRD|MYR|IDR|THB|PHP|VND|KRW|ZAR|NGN|EGP|TRY|BRL|MXN|RUB|SEK|NOK|DKK|PLN"
)
# codes also accepted in title case before a figure; "Try"/"Rub" are English words, so only capitals count for them
_ISO_SET = set(_ISO.split("|")) - {"TRY", "RUB"}
_SYM = r"R\$|US\$|S\$|A\$|C\$|HK\$|[₹$€£¥₩₦₱₫₺₽]|(?:Rs\.?|Dhs\.?|AED|SR|Rp\.?|RM|R(?=\s+\d))(?![A-Za-z])"
_SYM_CS = re.compile(
    r"\s*(R\$|US\$|S\$|A\$|C\$|HK\$|[₹$€£¥₩₦₱₫₺₽]|(?:Rs\.?|RS\.?|Dhs\.?|DHS\.?|AED|SR|Rp\.?|RP\.?|RM|Tk\.?|R(?=\s+\d))(?![A-Za-z]))"
)
_CUR = rf"(?:(?:{_ISO})\.?|{_SYM})"
# a comma after the decimal point is part of the figure ("1.234,56"), so a broken grouping is seen whole and rejected
_NUM = r"\d[\d,]*(?:\.\d{3})*(?:\.[\d,]*\d)?(?:,\d+)?"
_WESTERN = re.compile(r"\d{1,3}(?:,\d{3})+")
# lakh grouping: 1,00,000 / 12,34,56,789; crores >999 keep 3-digit or 4-5 digit prefix (e.g. 3000,00,00,000)
_INDIAN = re.compile(r"\d{1,3}(?:,\d{3})*(?:,\d{2})+,\d{3}|\d{1,5}(?:,\d{2}){2,},\d{3}")
# European formatting: dot thousands + comma decimals ("1.234,56") or multi-group dot integer ("1.234.567")
_EU_GROUPED = re.compile(r"\d{1,3}(?:\.\d{3})+,\d+")
_EU_INT_MULTI = re.compile(r"\d{1,3}(?:\.\d{3}){2,}")
_EU_COMMA_DEC = re.compile(r"\d+,\d{1,2}")
_EU_DEC_CUR = re.compile(r"(?:\b(?:EUR|CHF|SEK|NOK|DKK|PLN|BRL|IDR|VND|RUB|TRY)\b|[€₺₽]|R\$|Rp\.?)", re.I)
_SIGN = "-–−"  # hyphen-minus, en dash, minus sign
_SCALEWORD = r"(?:crores?|cr\.?|lakhs?|lacs?|millions?|mn|mm|billions?|bn|thousand|trillion|[mbk])"
_STRICT_SCALEWORD = r"(?:crores?|cr\.?|lakhs?|lacs?|millions?|mn|mm|billions?|bn|thousand|trillion)"
_CUR_WORD = (
    r"(?:(?:Sri\s+Lankan?|Indian|Pakistani?|Nepalese|Mauritian|Mauritius|Seychellois|Seychelles)\s+rupees?|rupees?"
    r"|(?:US\s+|United States\s+|Surinamese?|Suriname\s+)?dollars?"
    r"|(?:Kenyan?\s+)?shillings?|(?:South\s+African\s+)?rand"
    r"|euros?|pounds?(?:\s+sterling)?|dirhams?|riyals?|dinars?|yen|yuan|renminbi|ringgit|rupiah|baht|pesos?|naira|won)"
)
_BRIDGE = r"(?:(?:an?\s+)?(?:sum|amount|value|aggregate(?:\s+(?:principal\s+)?amount)?)\s+of\s+|of\s+)?"

PATTERNS = [
    ("AMOUNT", re.compile(rf"(?<![A-Za-z]){_CUR}\s*{_BRIDGE}{_NUM}(?:\s*{_SCALEWORD}\b\.?)?", re.I)),
    ("AMOUNT", re.compile(rf"(?<![A-Za-z]){_CUR_WORD}\.?\s+{_BRIDGE}{_NUM}(?:\s*{_SCALEWORD}\b\.?)?", re.I)),
    # e.g. Rupees 25 lakh / Sri Lanka Rupees 500 Mn
    ("AMOUNT", re.compile(rf"{_NUM}\s*(?:{_SCALEWORD}\s+)?(?:{_ISO})\.?\b", re.I)),  # 5,000 crore INR / 25 million USD
    ("AMOUNT", re.compile(rf"{_NUM}\s*(?:{_SCALEWORD}\s+)?{_CUR_WORD}\b", re.I)),  # 250 million dollars
    ("AMOUNT", re.compile(rf"(?<![\w.]){_NUM}\s+{_STRICT_SCALEWORD}\b\.?", re.I)),  # 25 Lakh / 50 crores / 1,000 Mn
    # "(?!\d|\.\d)": a sentence-ending full stop ("not more than 1.50:1.") must not block the match
    # (acceptance fix: AED 440m p82 gearing 1.50:1 was read as 1)
    ("RATIO", re.compile(rf"{_NUM}\s?(?::|to)\s?1(?:\.0+)?(?!\d|\.\d)", re.I)),
    ("TIMES", re.compile(rf"{_NUM}\s?(?:x|times)\b", re.I)),
    ("BPS", re.compile(rf"{_NUM}\s?(?:basis\s+points?|bps|b\.p\.)(?![A-Za-z])", re.I)),
    ("PERCENT", re.compile(rf"{_NUM}\s?(?:%|per\s?cent|percent)", re.I)),
    ("DAYS", re.compile(r"\b\d{1,4}\s?(?:\(\s?[a-z\- ]+\s?\)\s?)?(?:business\s|calendar\s|working\s)?days?\b", re.I)),
    ("NUMBER", re.compile(rf"(?<![\w.]){_NUM}(?![\w])")),
]

_WORDS = {
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "eleven": 11,
    "twelve": 12,
    "thirteen": 13,
    "fourteen": 14,
    "fifteen": 15,
    "sixteen": 16,
    "seventeen": 17,
    "eighteen": 18,
    "nineteen": 19,
    "twenty": 20,
    "thirty": 30,
    "forty": 40,
    "fifty": 50,
    "sixty": 60,
    "seventy": 70,
    "eighty": 80,
    "ninety": 90,
}
# a count written only in words: "up to three times", "on more than two occasions" (not "three (3) times": the
# figure is tagged already)
_COUNT_WORD = re.compile(
    r"\b(one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve)\s+(?=(?:times|occasions?)\b)", re.I
)
_WORD_UNITS = {
    "hundred": 100,
    "thousand": 10**3,
    "lakh": 10**5,
    "lakhs": 10**5,
    "crore": 10**7,
    "crores": 10**7,
    "million": 10**6,
    "billion": 10**9,
}
_WORDNUM = r"((?:(?:" + "|".join(list(_WORDS) + list(_WORD_UNITS) + ["and"]) + r")[\s-]+)+)"
WORD_AMOUNT = re.compile(
    r"(?:(?:Indian\s+)?Rupees|(?:US\s+)?Dollars|Euros|Pounds|Dirhams|Riyals)\s+" + _WORDNUM + r"(?:only)?"
    r"|\(\s*" + _WORDNUM + r"(?:(?:Indian\s+)?Rupees|(?:US\s+|United States\s+)?Dollars|Euros|Pounds|Dirhams|Riyals)\b",
    re.I,
)


@dataclass
class NumTag:
    tag: str  # n1, n2, ...
    kind: str
    raw: str
    value: Decimal | None
    unit: str | None
    sentence_id: str
    start: int  # offset inside the sentence
    end: int


_EU_SINGLE_THOU = re.compile(r"(?<![\d.,])\d{1,3}\.\d{3}(?![\d.,])")
_ANGLO_DEC_CUR = re.compile(r"(?:\b(?:USD|GBP|INR|LKR|PKR|AUD|CAD|SGD|HKD|NZD|JPY)\b|[£₹$])", re.I)


def is_ambiguous_eu_single_dot(raw: str, kind: str = "AMOUNT", header_cur: str | None = None) -> bool:
    """True when figure has a single dot + 3 digits without comma ('EUR 1.500' or bare '1.500' under EU/TEUR header),
    unless explicitly stamped with an Anglo-decimal currency like USD/GBP."""
    if kind != "AMOUNT" or not _EU_SINGLE_THOU.search(raw or ""):
        return False
    if header_cur and header_cur.upper() in {
        "EUR",
        "CHF",
        "SEK",
        "NOK",
        "DKK",
        "PLN",
        "BRL",
        "IDR",
        "VND",
        "RUB",
        "TRY",
    }:
        return True
    if _EU_DEC_CUR.search(raw or ""):
        return True
    return not _ANGLO_DEC_CUR.search(raw or "")


def _parse_decimal(digits: str, kind: str = "", raw: str = "") -> Decimal | None:
    """Parse an English, Indian, or unambiguous European number string into Decimal, else None."""
    try:
        if _EU_GROUPED.fullmatch(digits):
            return Decimal(digits.replace(".", "").replace(",", "."))
        if _EU_INT_MULTI.fullmatch(digits):
            return Decimal(digits.replace(".", ""))
        if grouping_ok(digits):
            return Decimal(digits.replace(",", ""))
        if _EU_COMMA_DEC.fullmatch(digits) and (
            kind in ("PERCENT", "RATIO", "TIMES", "BPS") or _EU_DEC_CUR.search(raw)
        ):
            return Decimal(digits.replace(",", "."))
    except InvalidOperation:
        return None
    return None


def grouping_ok(digits: str) -> bool:
    """A figure's digit grouping is well formed: at most one decimal point, no comma or extra dot after the decimal
    point, and comma groups of 3 digits (Indian lakh grouping: 2-digit groups before the last 3). "$25,000,0001",
    "2.082.8", "7,000.000.000" and mixed decimal/comma typos are rejected cleanly (None)."""
    whole, _, frac = digits.partition(".")
    if "," in frac or "." in frac:
        return False
    return "," not in whole or bool(_WESTERN.fullmatch(whole) or _INDIAN.fullmatch(whole))


def parse_value(kind: str, raw: str) -> tuple[Decimal | None, str | None]:
    """Exact Decimal value and unit for a tagged span. Indian grouping is handled by dropping commas; unambiguous
    European dot-thousands/comma-decimal ('1.234,56', '2,25%') are normalized safely. A leading hyphen, en dash or
    minus sign, or parentheses round the span, make it negative; a broken digit grouping gives no value (None)."""
    m = re.search(_NUM, raw)
    if not m:
        return None, None
    base = _parse_decimal(m.group(0), kind, raw)
    if base is None:
        return None, None
    t = raw.strip()
    neg = t[:1] in _SIGN or (t.startswith("(") and t.endswith(")"))
    base = -base if neg else base
    if kind == "AMOUNT":
        return base * _scale_after(raw[m.end() :]), currency_of(raw)
    if kind in ("RATIO", "TIMES"):
        return base, "RATIO"
    if kind == "BPS":
        return base, "BPS"
    if kind == "PERCENT":
        return base, "PERCENT"
    if kind == "DAYS":
        return base, "DAYS"
    return base, None


_SYMBOL_ISO = {
    "RS": "INR",
    "RS.": "INR",
    "₹": "INR",
    "R": "ZAR",
    "US$": "USD",
    "$": "USD",
    "S$": "SGD",
    "A$": "AUD",
    "C$": "CAD",
    "HK$": "HKD",
    "€": "EUR",
    "£": "GBP",
    "¥": "JPY",
    "₩": "KRW",
    "₦": "NGN",
    "₱": "PHP",
    "₫": "VND",
    "₺": "TRY",
    "₽": "RUB",
    "R$": "BRL",
    "DHS": "AED",
    "DHS.": "AED",
    "SR": "SAR",
    "RP": "IDR",
    "RP.": "IDR",
    "RM": "MYR",
    "TK": "BDT",
    "TK.": "BDT",
}
_RUPEE_COUNTRY = {
    "sri lanka": "LKR",
    "pakistan": "PKR",
    "nepal": "NPR",
    "mauritius": "MUR",
    "seychelles": "SCR",
    "india": "INR",
}
_WORD_ISO = [
    ("sri lankan rupee", "LKR"),
    ("sri lanka rupee", "LKR"),
    ("pakistani rupee", "PKR"),
    ("pakistan rupee", "PKR"),
    ("nepalese rupee", "NPR"),
    ("nepal rupee", "NPR"),
    ("mauritian rupee", "MUR"),
    ("mauritius rupee", "MUR"),
    ("seychellois rupee", "SCR"),
    ("seychelles rupee", "SCR"),
    ("indian rupee", "INR"),
    ("india rupee", "INR"),
    ("kenyan shilling", "KES"),
    ("kenya shilling", "KES"),
    ("kshs", "KES"),
    ("ksh", "KES"),
    ("bangladeshi taka", "BDT"),
    ("bangladesh taka", "BDT"),
    ("taka", "BDT"),
    ("surinamese dollar", "SRD"),
    ("suriname dollar", "SRD"),
    ("south african rand", "ZAR"),
    ("rupee", "INR"),
    ("dollar", "USD"),
    ("euro", "EUR"),
    ("pound", "GBP"),
    ("dirham", "AED"),
    ("riyal", "SAR"),
    ("yen", "JPY"),
    ("yuan", "CNY"),
    ("renminbi", "CNY"),
    ("ringgit", "MYR"),
    ("rupiah", "IDR"),
    ("baht", "THB"),
    ("peso", "PHP"),
    ("rand", "ZAR"),
    ("naira", "NGN"),
    ("won", "KRW"),
]


# Symbols and bare currency words several currencies print ("$" is USD, AUD, CAD, SGD ...; "Rs." is INR, LKR, PKR,
# NPR). An amount printed with only one of these has no currency of its own: the document's own definition
# ('"Dollars" and "$" mean lawful money of the United States') or a specific code beside it settles it, else review.
AMBIGUOUS = {
    "$": {"USD", "AUD", "CAD", "SGD", "HKD", "NZD"},
    "DOLLARS": {"USD", "AUD", "CAD", "SGD", "HKD", "NZD"},
    "RS": {"INR", "LKR", "PKR", "NPR"},
    "RUPEES": {"INR", "LKR", "PKR", "NPR"},
    "¥": {"JPY", "CNY"},
}
_COUNTRY_ISO = [
    (r"united\s+states|u\.?s\.?a?\b", "USD"),
    (r"australia", "AUD"),
    (r"canada", "CAD"),
    (r"singapore", "SGD"),
    (r"hong\s+kong", "HKD"),
    (r"new\s+zealand", "NZD"),
    (r"india\b", "INR"),
    (r"sri\s+lanka", "LKR"),
    (r"pakistan", "PKR"),
    (r"nepal", "NPR"),
    (r"japan", "JPY"),
    (r"china", "CNY"),
]
_DEF = re.compile(
    r"((?:[“\"][^”\"]{1,30}[”\"](?:\s*,\s*|\s+and\s+|\s+or\s+)?)+)\s*(?:each\s+)?(?:shall\s+)?"
    r"(?:means?|denotes?|refers?\s+to)\s+(?:the\s+)?(?:dollars\s+in\s+)?lawful\s+(?:money|currency)\s+(?:for\s+the\s+time\s+being\s+)?"
    r"of\s+(?:the\s+)?([A-Za-z .]{2,60})",
    re.I,
)


def _ambiguous_key(term: str) -> str | None:
    k = re.sub(r"\s+", " ", term.strip().rstrip(".").upper())
    if k in ("$", "RS", "¥"):
        return k
    return {"DOLLAR": "DOLLARS", "DOLLARS": "DOLLARS", "RUPEE": "RUPEES", "RUPEES": "RUPEES"}.get(k)


def currency_definitions(text: str) -> dict[str, str]:
    """{ambiguous key: ISO} that a document defines for itself: '"Dollar" and "$" mean lawful money of the United
    States' (NV5 credit agreement p19) gives {"DOLLARS": "USD", "$": "USD"}. A key defined two ways is left out."""
    seen: dict[str, set[str]] = {}
    for m in _DEF.finditer(" ".join(text.split())):
        iso = next((c for pat, c in _COUNTRY_ISO if re.match(pat, m.group(2).strip(), re.I)), None)
        for term in re.findall(r"[“\"]([^”\"]{1,30})[”\"]", m.group(1)):
            key = _ambiguous_key(term)
            if key and iso in AMBIGUOUS[key]:
                seen.setdefault(key, set()).add(iso)
    return {k: next(iter(v)) for k, v in seen.items() if len(v) == 1}


_RUPEE_PREFIX_OK = {
    "indian",
    "india",
    "crore",
    "crores",
    "lakh",
    "lakhs",
    "lac",
    "lacs",
    "thousand",
    "hundred",
    "million",
    "billion",
    "five",
    "ten",
    "one",
    "two",
    "three",
    "four",
    "six",
    "seven",
    "eight",
    "nine",
    "of",
    "in",
    "sum",
    "amount",
    "and",
    "to",
    "the",
    "a",
    "any",
}


def word_currency(raw: str) -> str:
    """ISO code of an amount in words, or 'AMBIGUOUS:<key>' when the currency word alone does not name one country."""
    low = " ".join(raw.lower().split())
    for word, code in _WORD_ISO:
        if word != "rupee" and word != "dollar" and word in low:
            return code
    if re.search(r"\b(?:u\.?s\.?|united states)\s+dollar", low):
        return "USD"
    if "rupee" in low:
        return "AMBIGUOUS:RUPEES"
    if "dollar" in low:
        return "AMBIGUOUS:DOLLARS"
    return currency_of(raw) or "AMBIGUOUS:WORDS"


def amount_currency(raw: str, kind: str) -> str | None:
    """ISO code of a cited amount, 'AMBIGUOUS:<key>' when only an ambiguous symbol or word names it, else None.
    Unlike currency_of, a bare "$", "Rs." or "Dollars" is never read as one currency."""
    if kind == "WORDS":
        return word_currency(raw)
    if re.search(rf"\b(?:{_ISO})\b", raw, re.I):
        return currency_of(raw)
    low = " ".join(raw.lower().split())
    if "sri lanka rupee" in low or "sri lankan rupee" in low:
        return "LKR"
    if "indian rupee" in low:
        return "INR"
    if "pakistani rupee" in low or "pakistan rupee" in low:
        return "PKR"
    if "nepalese rupee" in low or "nepal rupee" in low:
        return "NPR"
    sym = _SYM_CS.match(raw)
    if sym:
        key = _ambiguous_key(sym.group(1))
        return f"AMBIGUOUS:{key}" if key else currency_of(raw)
    if re.search(r"\b(?:u\.?s\.?|united states)\s+dollar", low):
        return "USD"
    word = re.search(r"\b(dollars?|rupees?)\b", raw, re.I)
    if word and not re.search(
        r"\b(?:u\.?s\.?|united states|indian|sri lankan?|pakistan\w*|nepal\w*)\s+(?:dollar|rupee)", raw, re.I
    ):
        return f"AMBIGUOUS:{_ambiguous_key(word.group(1))}"
    return currency_of(raw)


def settle_currency(cur: str | None, quote: str, defs: dict[str, str] | None) -> tuple[str | None, str | None]:
    """(ISO or None, how it was settled) for a currency from amount_currency. An ambiguous one is settled by the
    document's own definition, else by exactly one specific code of its family printed in the same quote
    ("INR 50,00,00,000 (Fifty Crore Rupees)"); otherwise it stays unsettled (None)."""
    if not cur or not cur.startswith("AMBIGUOUS:"):
        return cur, None
    key = cur.split(":", 1)[1]
    allowed = AMBIGUOUS.get(key, set())
    if (defs or {}).get(key) in allowed:
        return defs[key], f"defined:{key}"
    near = {c.upper() for c in re.findall(rf"\b(?:{_ISO})\b", quote, re.I)} & allowed
    marks = (("US$", "USD"), ("A$", "AUD"), ("S$", "SGD"), ("C$", "CAD"), ("HK$", "HKD"), ("₹", "INR"))
    near |= {iso for k, iso in marks if k in quote} & allowed
    if len(near) == 1:
        return next(iter(near)), f"beside:{next(iter(near))}"
    return None, None


def currency_of(raw: str) -> str | None:
    """ISO code for a tagged amount, from an explicit ISO code, multi-word/specific currency word, or symbol."""
    # T-10: ISO codes are printed in capitals; a lower-case "try", "rub" or "sek" in prose is a word, not a currency
    iso = re.search(rf"\b(?:{_ISO})\b", raw)
    if iso:
        return iso.group(0)
    # a title-case code printed right before the figure ("Php 5,000", "Usd 2m") is still a code; a title-case word
    # elsewhere ("Try to pay") is not
    titled = re.search(r"\b([A-Z][a-z]{2})\.?\s?(?=[\d(])", raw)
    if titled and titled.group(1).upper() in _ISO_SET:
        return titled.group(1).upper()
    low = " ".join(raw.lower().split())
    after = re.search(r"\brupees?\s+(sri\s+lanka|pakistan|nepal|mauritius|seychelles|india)\b", low)
    if after:  # "Rupees Sri Lanka 1,000": the country after the word
        return _RUPEE_COUNTRY[" ".join(after.group(1).split())]
    for word, code in _WORD_ISO:
        if word == "rupee":
            m_adj = re.search(r"\b([a-z]{3,})\s+rupees?\b", low)
            if m_adj and m_adj.group(1) not in _RUPEE_PREFIX_OK:
                return "AMBIGUOUS:RUPEES"
        if re.search(rf"\b{re.escape(word)}", low):
            return code
    if re.match(r"^\s*R(?=\s+\d)", raw):
        return "ZAR"
    sym = _SYM_CS.match(raw)
    if sym:
        return _SYMBOL_ISO.get(sym.group(1).upper(), sym.group(1).upper())
    return None


def _scale_after(rest: str) -> Decimal:
    sc = re.match(rf"\s?({_SCALEWORD})\b", rest, re.I)
    if sc:
        key = sc.group(1).lower().rstrip(".")
        return _SCALE.get(key, Decimal(1))
    return Decimal(1)


def words_to_number(words: str) -> Decimal | None:
    """'Five Thousand Crores' -> 50000000000. Supports Indian and western units."""
    total, current = 0, 0
    for w in re.split(r"[\s-]+", words.lower().strip()):
        if not w or w == "and":
            continue
        if w in _WORDS:
            current += _WORDS[w]
        elif w == "hundred":
            current *= 100
        elif w in _WORD_UNITS:
            unit = _WORD_UNITS[w]
            if unit < 1000:
                current = max(current, 1) * unit
            elif current == 0 and total > 0:
                total *= unit  # "Five Thousand Crores": the crore scales the thousand
            else:
                total += max(current, 1) * unit
                current = 0
        else:
            return None
    total += current
    return Decimal(total) if total else None


def tag_sentence(sentence_id: str, text: str, counter: list[int]) -> list[NumTag]:
    """Tag numbers in one sentence. Longer, more specific patterns win over plain numbers."""
    taken: list[tuple[int, int]] = []
    tags: list[NumTag] = []
    for kind, rx in PATTERNS:
        for m in rx.finditer(text):
            s, e = m.span()
            if any(s < te and e > ts for ts, te in taken):
                continue
            if s and text[s - 1] in _SIGN and (s < 2 or not (text[s - 2].isalnum() or text[s - 2] in "%.,)")):
                s -= 1  # a sign touching the figure ("at least -1.0x", "–5,000"); not a range ("2019-2020")
            raw = text[s:e]
            value, unit = parse_value(kind, raw)
            if kind == "NUMBER" and value is not None:
                if re.fullmatch(r"\d{1,2}(?:\.\d+){2,3}", raw):
                    continue  # multi-dot clause numbers such as 8.2.3
                if re.fullmatch(r"\d{1,2}\.\d+", raw) and (
                    s <= 5
                    or re.search(
                        r"\b(?:clause|section|article|paragraph|part|item)\s+$", text[max(0, s - 18) : s], re.I
                    )
                ):
                    continue  # leading/referenced clause numbers such as 9.1 or Section 9.1
            counter[0] += 1
            tags.append(NumTag(f"n{counter[0]}", kind, raw, value, unit, sentence_id, s, e))
            taken.append((s, e))
    # SIM-010: AED 23.5.3 "up to three times" had no tag, so no check saw it. Its own id ("P083-S010.w1"), not the
    # next "n" number: every later tag keeps its id, so saved runs still replay against the same numbers.
    for j, m in enumerate(_COUNT_WORD.finditer(text), 1):
        s, e = m.span(1)
        if any(s < te and e > ts for ts, te in taken):
            continue
        value = Decimal(_WORDS[m.group(1).lower()])
        tags.append(NumTag(f"{sentence_id}.w{j}", "NUMBER", m.group(1), value, None, sentence_id, s, e))
    for m in WORD_AMOUNT.finditer(text):
        value = words_to_number(m.group(1) or m.group(2) or "")
        if value is None:
            continue
        counter[0] += 1
        cur = word_currency(m.group(0))
        tags.append(NumTag(f"n{counter[0]}", "WORDS", m.group(0), value, cur, sentence_id, *m.span()))
    tags.sort(key=lambda t: t.start)
    return tags
