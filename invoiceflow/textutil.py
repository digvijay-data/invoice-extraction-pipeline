"""Parsing helpers shared by the extractors: amounts, dates, OCR repair."""

from __future__ import annotations

import re
from datetime import date, datetime

from .gst import GSTIN_RE, PAN_RE, STATE_BY_NAME, STATE_CODES, gstin_check_char

MONEY_RE = re.compile(r"-?\d{1,3}(?:,\d{2,3})+(?:\.\d{1,2})?|-?\d+\.\d{1,2}|-?\d+")

_DATE_PATTERNS = [
    (re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b"), "ymd"),
    (re.compile(r"\b(\d{1,2})[-/.](\d{1,2})[-/.](\d{4})\b"), "dmy"),
    (re.compile(r"\b(\d{1,2})[\s-]+([A-Za-z]{3,9})[\s,-]+(\d{4})\b"), "dMy"),
]


def parse_amount(s: str | None) -> float | None:
    if s is None:
        return None
    t = s.replace("Rs.", "").replace("Rs", "").replace("INR", "").replace("\u20b9", "")
    t = t.replace(" ", "").replace("O", "0").replace("o", "0")
    m = MONEY_RE.search(t)
    if not m:
        return None
    try:
        return float(m.group(0).replace(",", ""))
    except ValueError:
        return None


def last_amount(line: str) -> float | None:
    """The right-most money figure on a line (totals are right-aligned)."""
    t = line.replace("Rs.", " ").replace("\u20b9", " ")
    found = MONEY_RE.findall(t)
    if not found:
        return None
    return float(found[-1].replace(",", ""))


def parse_date(s: str) -> date | None:
    for rx, kind in _DATE_PATTERNS:
        m = rx.search(s)
        if not m:
            continue
        try:
            if kind == "ymd":
                return date(int(m[1]), int(m[2]), int(m[3]))
            if kind == "dmy":
                return date(int(m[3]), int(m[2]), int(m[1]))
            mon = m[2][:3].title()
            return datetime.strptime(f"{m[1]} {mon} {m[3]}", "%d %b %Y").date()
        except ValueError:
            continue
    return None


_TO_DIGIT = str.maketrans({"O": "0", "o": "0", "D": "0", "Q": "0", "I": "1", "l": "1", "|": "1",
                           "S": "5", "B": "8", "Z": "2", "G": "6", "T": "7"})
_TO_ALPHA = str.maketrans({"0": "O", "1": "I", "5": "S", "8": "B", "2": "Z", "6": "G", "7": "T"})


def _shape_gstin(t: str) -> str:
    """Force each position to the character class GSTIN expects there."""
    if len(t) != 15:
        return t
    cls = "DDAAAAADDDDAXZX"  # D digit, A letter, X either, Z literal Z
    out = []
    for ch, c in zip(t, cls):
        if c == "D":
            out.append(ch.translate(_TO_DIGIT))
        elif c == "A":
            out.append(ch.translate(_TO_ALPHA))
        elif c == "Z":
            out.append("Z" if ch in "Z2" else ch)
        else:
            out.append(ch)
    return "".join(out)


def repair_gstin(token: str) -> tuple[str, bool]:
    """Fix common OCR confusions in a GSTIN. Returns (gstin, repaired?).

    Only position-class fixes (O at a digit position, 0 at a letter position)
    and one stray inserted character are corrected, and only when the result
    passes the checksum. A wrong check character is never "fixed": that is a
    real defect the validator must report.
    """
    t = re.sub(r"[^0-9A-Za-z]", "", token).upper()
    if GSTIN_RE.match(t):
        return t, False
    shaped = _shape_gstin(t)
    if GSTIN_RE.match(shaped) and gstin_check_char(shaped[:14]) == shaped[14]:
        return shaped, True
    if len(t) == 16:  # one stray character inserted by OCR
        cands = set()
        for i in range(16):
            cand = _shape_gstin(t[:i] + t[i + 1:])
            if (GSTIN_RE.match(cand) and cand[:2] in STATE_CODES
                    and gstin_check_char(cand[:14]) == cand[14]):
                cands.add(cand)
        if len(cands) == 1:
            return cands.pop(), True
    if GSTIN_RE.match(shaped):
        return shaped, shaped != t
    return t, False


def repair_pan(token: str) -> str:
    t = re.sub(r"[^0-9A-Za-z]", "", token).upper()
    if len(t) != 10 or PAN_RE.match(t):
        return t
    cls = "AAAAADDDDA"
    out = [ch.translate(_TO_DIGIT) if c == "D" else ch.translate(_TO_ALPHA) for ch, c in zip(t, cls)]
    return "".join(out)


def state_code_from_text(s: str) -> str | None:
    m = re.search(r"\b(\d{2})\b", s.translate(_TO_DIGIT) if re.search(r"\d", s) else s)
    if m and m[1] in STATE_CODES:
        return m[1]
    low = re.sub(r"[^a-z ]", " ", s.lower())
    low = re.sub(r"\s+", " ", low).strip()
    for name, code in sorted(STATE_BY_NAME.items(), key=lambda kv: -len(kv[0])):
        if name in low:
            return code
    return None


def clean_text(text: str) -> str:
    t = text.replace("\u2018", "'").replace("\u2019", "'").replace("\u201c", '"').replace("\u201d", '"')
    t = re.sub(r"[ \t]+", " ", t)
    return "\n".join(line.strip() for line in t.splitlines())
