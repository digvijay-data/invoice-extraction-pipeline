"""Indian tax-identifier helpers: GSTIN, PAN, IFSC, HSN/SAC and state codes.

The GSTIN checksum is the mod-36 Luhn variant published by GSTN: each of the
first 14 characters is mapped to 0-35, multiplied by an alternating factor
(1, 2, 1, 2 ...), the quotient and remainder of the product by 36 are summed,
and the check character is (36 - total % 36) % 36.
"""

from __future__ import annotations

import re
from datetime import date

CHARSET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"

STATE_CODES: dict[str, str] = {
    "01": "Jammu and Kashmir", "02": "Himachal Pradesh", "03": "Punjab",
    "04": "Chandigarh", "05": "Uttarakhand", "06": "Haryana", "07": "Delhi",
    "08": "Rajasthan", "09": "Uttar Pradesh", "10": "Bihar", "11": "Sikkim",
    "12": "Arunachal Pradesh", "13": "Nagaland", "14": "Manipur", "15": "Mizoram",
    "16": "Tripura", "17": "Meghalaya", "18": "Assam", "19": "West Bengal",
    "20": "Jharkhand", "21": "Odisha", "22": "Chhattisgarh", "23": "Madhya Pradesh",
    "24": "Gujarat", "26": "Dadra and Nagar Haveli and Daman and Diu",
    "27": "Maharashtra", "29": "Karnataka", "30": "Goa", "31": "Lakshadweep",
    "32": "Kerala", "33": "Tamil Nadu", "34": "Puducherry",
    "35": "Andaman and Nicobar Islands", "36": "Telangana", "37": "Andhra Pradesh",
    "38": "Ladakh", "97": "Other Territory",
}
STATE_BY_NAME = {v.lower(): k for k, v in STATE_CODES.items()}

GSTIN_RE = re.compile(r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$")
GSTIN_SEARCH_RE = re.compile(r"\b[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]\b")
PAN_RE = re.compile(r"^[A-Z]{3}[ABCFGHLJPT][A-Z][0-9]{4}[A-Z]$")
IFSC_RE = re.compile(r"^[A-Z]{4}0[A-Z0-9]{6}$")
INVOICE_NO_RE = re.compile(r"^[A-Za-z0-9/\-]{1,16}$")

PAN_ENTITY = {
    "P": "Individual", "C": "Company", "H": "HUF", "F": "Firm / LLP",
    "A": "Association of Persons", "T": "Trust", "B": "Body of Individuals",
    "L": "Local Authority", "J": "Artificial Juridical Person", "G": "Government",
}

# GST 2.0 (effective 22 Sep 2025) collapsed the 12% and 28% slabs into 5% / 18%
# with a 40% rate for demerit goods. 0.25% and 3% remain for rough diamonds and
# precious metals. Older slabs are still valid on invoices dated before the change.
GST_REFORM_DATE = date(2025, 9, 22)
CURRENT_SLABS = {0.0, 0.25, 3.0, 5.0, 18.0, 40.0}
LEGACY_SLABS = {0.0, 0.25, 3.0, 5.0, 12.0, 18.0, 28.0}


def gstin_check_char(first14: str) -> str:
    total = 0
    for i, ch in enumerate(first14.upper()):
        product = CHARSET.index(ch) * (2 if i % 2 else 1)
        total += product // 36 + product % 36
    return CHARSET[(36 - total % 36) % 36]


def make_gstin(state_code: str, pan: str, entity_no: str = "1") -> str:
    body = f"{state_code}{pan}{entity_no}Z"
    return body + gstin_check_char(body)


def validate_gstin(gstin: str | None) -> tuple[bool, str]:
    """Return (ok, reason). Checks format, state code and checksum."""
    if not gstin:
        return False, "missing"
    g = gstin.strip().upper()
    if not GSTIN_RE.match(g):
        return False, "bad format"
    if g[:2] not in STATE_CODES:
        return False, f"unknown state code {g[:2]}"
    if not PAN_RE.match(g[2:12]):
        return False, "embedded PAN is not valid"
    if gstin_check_char(g[:14]) != g[14]:
        return False, "checksum mismatch"
    return True, "ok"


def validate_pan(pan: str | None) -> tuple[bool, str]:
    if not pan:
        return False, "missing"
    p = pan.strip().upper()
    if not PAN_RE.match(p):
        return False, "bad format"
    return True, PAN_ENTITY.get(p[3], "unknown entity")


def validate_ifsc(ifsc: str | None) -> bool:
    return bool(ifsc and IFSC_RE.match(ifsc.strip().upper()))


def validate_hsn(code: str | None) -> tuple[bool, str]:
    """HSN (goods) is 4, 6 or 8 digits; SAC (services) is 6 digits starting with 99."""
    if not code:
        return False, "missing"
    c = code.strip()
    if not c.isdigit():
        return False, "not numeric"
    if len(c) not in (4, 6, 8):
        return False, f"{len(c)} digits (expected 4, 6 or 8)"
    return True, "SAC" if c.startswith("99") and len(c) == 6 else "HSN"


def state_of(gstin: str | None) -> str | None:
    if gstin and len(gstin) >= 2 and gstin[:2] in STATE_CODES:
        return gstin[:2]
    return None


def valid_slabs(invoice_date: date | None) -> set[float]:
    if invoice_date is None or invoice_date >= GST_REFORM_DATE:
        return CURRENT_SLABS
    return LEGACY_SLABS


_ONES = ["", "One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight", "Nine",
         "Ten", "Eleven", "Twelve", "Thirteen", "Fourteen", "Fifteen", "Sixteen",
         "Seventeen", "Eighteen", "Nineteen"]
_TENS = ["", "", "Twenty", "Thirty", "Forty", "Fifty", "Sixty", "Seventy", "Eighty", "Ninety"]


def _two(n: int) -> str:
    if n < 20:
        return _ONES[n]
    return (_TENS[n // 10] + " " + _ONES[n % 10]).strip()


def _three(n: int) -> str:
    h, r = divmod(n, 100)
    parts = []
    if h:
        parts.append(_ONES[h] + " Hundred")
    if r:
        parts.append(_two(r))
    return " ".join(parts)


def amount_in_words(amount: float) -> str:
    """Indian numbering (lakh, crore): 125430.50 -> 'Rupees One Lakh Twenty Five
    Thousand Four Hundred Thirty and Fifty Paise Only'."""
    rupees = int(round(amount * 100)) // 100
    paise = int(round(amount * 100)) % 100
    if rupees == 0:
        words = "Zero"
    else:
        crore, rem = divmod(rupees, 10_000_000)
        lakh, rem = divmod(rem, 100_000)
        thousand, rem = divmod(rem, 1000)
        parts = []
        if crore:
            parts.append(_three(crore) + " Crore")
        if lakh:
            parts.append(_two(lakh) + " Lakh")
        if thousand:
            parts.append(_two(thousand) + " Thousand")
        if rem:
            parts.append(_three(rem))
        words = " ".join(parts)
    out = f"Rupees {words}"
    if paise:
        out += f" and {_two(paise)} Paise"
    return out + " Only"


def normalise_words(s: str) -> str:
    return re.sub(r"[^a-z]", "", s.lower().replace("rupees", "").replace("only", ""))
