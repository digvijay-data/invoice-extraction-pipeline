"""Keyword-scored document-type classifier (fast, explainable, no model needed)."""

from __future__ import annotations

import re

from .schema import DocType

SIGNALS: dict[DocType, list[tuple[str, float]]] = {
    DocType.INVOICE: [
        (r"tax\s*invoice|gst\s*invoice", 4), (r"\binvoice\b", 2), (r"\b(c|s|i)gst\b", 2),
        (r"grand\s*total|net\s*amount|invoice\s*value|amount\s*payable", 2),
        (r"place\s*of\s*supply", 2), (r"hsn", 1), (r"bill\s*no|inv\s*#", 2),
    ],
    DocType.PURCHASE_ORDER: [
        (r"purchase\s*order", 6), (r"po\s*(number|date)", 3), (r"\bvendor\s*:", 2),
        (r"delivery\s*(date|schedule)", 1),
    ],
    DocType.PAN_CARD: [
        (r"permanent\s*account\s*number", 6), (r"pan\s*card", 4), (r"father'?s\s*name", 3),
        (r"date\s*of\s*birth", 2),
    ],
    DocType.CHEQUE: [
        (r"cancel+ed", 3), (r"\bifsc\b", 3), (r"\bpay\b", 2), (r"a/?c\.?\s*no", 2),
        (r"authori[sz]ed\s*signatory", 1), (r"\bbank\b", 1),
    ],
}


def classify(text: str) -> tuple[DocType, float, dict[str, float]]:
    low = text.lower()
    scores = {}
    for dt, sigs in SIGNALS.items():
        scores[dt] = sum(w for rx, w in sigs if re.search(rx, low))
    # an invoice prints bank details too; a cheque never mentions GST tax lines
    if scores[DocType.INVOICE] >= 6:
        scores[DocType.CHEQUE] *= 0.3
    best = max(scores, key=scores.get)
    total = sum(scores.values())
    if scores[best] < 3:
        return DocType.UNKNOWN, 0.0, {k.value: v for k, v in scores.items()}
    return best, round(scores[best] / total, 3), {k.value: v for k, v in scores.items()}
