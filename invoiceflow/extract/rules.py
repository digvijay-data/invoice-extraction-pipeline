"""Deterministic, layout-tolerant extractor.

It works on the reading-order text that the PDF text layer or OCR produces and
relies on label synonyms seen on Indian GST invoices, not on fixed coordinates,
so a new vendor layout usually works without a new template.
"""

from __future__ import annotations

import re
from typing import Any

from ..gst import GSTIN_SEARCH_RE, IFSC_RE
from ..schema import DocType
from ..textutil import (
    MONEY_RE,
    clean_text,
    last_amount,
    parse_date,
    repair_gstin,
    repair_pan,
    state_code_from_text,
)

TITLE_WORDS = re.compile(
    r"\b(tax invoice|gst invoice|invoice \(original for recipient\)|original for recipient|invoice|"
    r"purchase order)\b", re.I)

INV_NO_RE = re.compile(
    r"(?:invoice\s*no|invoice\s*number|inv\s*#|inv\s*no|bill\s*no|document\s*no|voucher\s*no)"
    r"\.?\s*[:#.\-]?\s*([A-Za-z0-9][A-Za-z0-9/\-]{1,19})", re.I)
INV_DATE_RE = re.compile(r"(?:invoice\s*date|bill\s*date|dated|(?<![a-z])date)\s*[:.]?\s*(.{6,20})", re.I)
PO_RE = re.compile(
    r"(?:p\.?o\.?\s*(?:no|number|ref)|your\s*order\s*ref|buyer'?s\s*order\s*no|order\s*no)"
    r"\.?\s*[:.]?\s*([A-Za-z0-9][A-Za-z0-9/\-]{2,24})", re.I)
IRN_RE = re.compile(r"IRN\s*[:.]?\s*([0-9a-fA-F ]{60,80})")
POS_RE = re.compile(r"place\s*of\s*supply\s*[:.]?\s*(.+)", re.I)
WORDS_RE = re.compile(r"(rupees\s.+?only)", re.I)
GSTIN_LINE_RE = re.compile(r"GSTIN\s*(?:/UIN)?\s*(?:no\.?)?\s*[:.]?\s*([0-9A-Za-z|]{14,17})", re.I)

BUYER_LABELS = re.compile(r"^(bill(?:ed)?\s*to|buyer|consignee[^:]*|ship\s*to|customer|recipient)\s*:?", re.I)
SUPPLIER_LABELS = re.compile(r"^(supplier|seller|from|consignor|vendor)\s*:?\s*$", re.I)

TOTAL_LABELS = [
    ("taxable_total", re.compile(r"^(total\s*taxable(\s*value)?|taxable\s*(value|amount|amt)|sub\s*-?\s*total|total\s*\(before\s*tax\))", re.I)),
    ("cgst", re.compile(r"^cgst", re.I)),
    ("sgst", re.compile(r"^(sgst|utgst)", re.I)),
    ("igst", re.compile(r"^igst", re.I)),
    ("round_off", re.compile(r"^round(ing)?\s*(off|-off)", re.I)),
    ("grand_total", re.compile(
        r"^(grand\s*total|total\s*amount\s*payable|net\s*amount|invoice\s*(value|total)|"
        r"total\s*payable|amount\s*payable|total\s*invoice\s*value)", re.I)),
]

# header phrase -> column; longer phrases first so "GST Rate" is not read as "Rate"
HEADER_PHRASES = [
    (r"description\s*of\s*goods", "desc"), (r"taxable\s*value", "amount"), (r"taxable\s*amt", "amount"),
    (r"gst\s*rate", "gst"), (r"gst\s*%", "gst"), (r"tax\s*%", "gst"), (r"hsn\s*/\s*sac", "hsn"),
    (r"hsn\s*code", "hsn"), (r"s\.?\s*no\.?", "sno"), (r"sl\.?\s*no\.?", "sno"), (r"sr\.?\s*no\.?", "sno"),
    (r"particulars", "desc"), (r"description", "desc"), (r"quantity", "qty"), (r"item", "desc"),
    (r"hsn", "hsn"), (r"sac", "hsn"), (r"qty", "qty"), (r"uom", "unit"), (r"unit", "unit"),
    (r"rate", "rate"), (r"price", "rate"), (r"amount", "amount"), (r"value", "amount"),
    (r"gst", "gst"), (r"per", "unit"), (r"sl", "sno"), (r"sr", "sno"), (r"#", "sno"),
]
_HEADER_RX = re.compile("|".join(f"(?P<c{i}>(?<![A-Za-z]){p}(?![A-Za-z]))" for i, (p, _) in enumerate(HEADER_PHRASES)), re.I)
UNITS = {"nos", "no", "kg", "kgs", "ltr", "l", "tin", "trip", "job", "pcs", "box", "set", "mtr", "bag", "pkt", "hrs"}


def parse_header(line: str) -> list[str] | None:
    cols = []
    first = _HEADER_RX.search(line)
    if first and first.lastgroup and HEADER_PHRASES[int(first.lastgroup[1:])][1] != "sno":
        # a short unreadable token before the first known column is the serial-number column
        prefix = line[: first.start()].strip()
        if 0 < len(prefix) <= 4:
            cols.append("sno")
    for m in _HEADER_RX.finditer(line):
        idx = int(m.lastgroup[1:])
        col = HEADER_PHRASES[idx][1]
        if col not in cols:
            cols.append(col)
    needed = {"desc", "qty", "rate", "amount"}
    if len(needed & set(cols)) >= 3 and "desc" in cols:
        return cols
    return None


_OCR_DIGITS = str.maketrans({"O": "0", "o": "0", "\u00a7": "5", "S": "5", "$": "5", "l": "1", "I": "1"})


def _num(tok: str) -> float | None:
    t = tok.replace("%", "").replace(",", "").translate(_OCR_DIGITS)
    try:
        return float(t)
    except ValueError:
        return None


def parse_row(line: str, cols: list[str]) -> dict[str, Any] | None:
    toks = line.replace("Rs.", "").split()
    if not toks:
        return None
    row: dict[str, Any] = {}
    if cols[0] == "sno":
        # serial number; tolerate OCR noise on it ("v4", "l.") as long as it is short
        if not (re.fullmatch(r"\d{1,3}\.?", toks[0]) or (len(toks[0]) <= 2 and re.search(r"\d|^[lI|]", toks[0]))):
            return None
        toks = toks[1:]
    after = cols[cols.index("desc") + 1:]
    for col in reversed(after):
        if not toks:
            return None
        tok = toks[-1]
        if col == "unit":
            if tok.lower().strip(".") in UNITS or (tok.isalpha() and len(tok) <= 4):
                row["unit"] = tok.title() if tok.lower() != "nos" else "Nos"
                toks.pop()
            else:
                row["unit"] = None
            continue
        if col == "hsn":
            digits = tok.translate(str.maketrans({"O": "0", "o": "0", "I": "1", "l": "1"}))
            if re.fullmatch(r"\d{4,8}", digits):
                row["hsn"] = digits
                toks.pop()
            else:
                row["hsn"] = None
            continue
        val = _num(tok)
        if val is None:
            # one unreadable short token (OCR noise such as 'q' for '1') is tolerated
            # and inferred from the other two numbers below
            if len(tok) <= 3 and col in ("qty", "rate") and "_garbled" not in row:
                row["_garbled"] = col
                toks.pop()
                continue
            return None
        row[{"qty": "qty", "rate": "rate", "gst": "gst_rate", "amount": "taxable_value"}.get(col, col)] = val
        toks.pop()
    desc = " ".join(toks).strip(" |'\"")
    if not desc or not re.search(r"[A-Za-z]{2}", desc):
        return None
    row["description"] = desc
    _infer_missing(row)
    return row


def _infer_missing(row: dict) -> None:
    """Recover a qty/rate that OCR garbled or truncated, using amount = qty x rate.

    Only done when the derived quantity is a whole number, and for a truncated
    quantity only when the printed digits are a suffix of the derived ones
    (OCR dropping the leading '1' of '12'). Injected arithmetic errors do not
    pass these tests, so they are still reported by the validator.
    """
    garbled = row.pop("_garbled", None)
    qty, rate, amt = row.get("qty"), row.get("rate"), row.get("taxable_value")
    if garbled == "qty" and rate and amt:
        q = amt / rate
        if abs(q - round(q)) < 0.005:
            row["qty"] = float(round(q))
            row["inferred"] = "qty"
    elif garbled == "rate" and qty and amt:
        row["rate"] = round(amt / qty, 2)
        row["inferred"] = "rate"
    elif qty and rate and amt and abs(qty * rate - amt) > 1.0:
        q = amt / rate
        # OCR dropped a leading digit ("12" read as "2") or misread a lone digit ("1" as "4")
        plausible = str(int(round(q))).endswith(f"{qty:g}") or (qty < 10 and round(q) < 10)
        if abs(q - round(q)) < 0.005 and round(q) >= 1 and plausible and round(q) != qty:
            row["qty"] = float(round(q))
            row["inferred"] = "qty"


def extract_items(lines: list[str]) -> tuple[list[dict], float]:
    """Return (items, arithmetic-consistency score 0-1)."""
    items: list[dict] = []
    cols = None
    for line in lines:
        if cols is None:
            cols = parse_header(line)
            continue
        if any(rx.match(line) for _, rx in TOTAL_LABELS):
            break
        row = parse_row(line, cols)
        if row:
            items.append(row)
        elif items and not re.match(r"^\d", line):
            # wrapped description continuation or end of table
            if len(line) < 40 and not MONEY_RE.search(line):
                items[-1]["description"] += " " + line
            else:
                break
    if not items:
        return [], 0.0
    inferred = sum(1 for it in items if it.get("inferred"))
    ok = sum(
        1 for it in items
        if it.get("qty") is not None and it.get("rate") is not None and it.get("taxable_value") is not None
        and abs(it["qty"] * it["rate"] - it["taxable_value"]) <= 1.0
    )
    return items, (ok - 0.1 * inferred) / len(items)


def _first_party_name(lines: list[str]) -> str | None:
    for line in lines[:6]:
        s = TITLE_WORDS.sub("", line).strip(" :-|")
        if len(s) < 4 or ":" in s or re.search(r"\d{3,}", s):
            continue
        return s
    return None


def _block_after(lines: list[str], label_rx: re.Pattern) -> tuple[str | None, str | None, int | None]:
    for i, line in enumerate(lines):
        m = label_rx.match(line)
        if not m:
            continue
        rest = line[m.end():].strip(" :")
        name_idx = i if rest else i + 1
        name = rest or (lines[i + 1] if i + 1 < len(lines) else None)
        addr = lines[name_idx + 1] if name_idx + 1 < len(lines) else None
        if addr and addr.upper().startswith("GSTIN"):
            addr = None
        return name, addr, i
    return None, None, None


def _gstins(lines: list[str]) -> list[tuple[int, str, bool]]:
    out = []
    for i, line in enumerate(lines):
        for m in GSTIN_LINE_RE.finditer(line):
            g, repaired = repair_gstin(m.group(1)[:16])
            out.append((i, g, repaired))
        if "GSTIN" not in line.upper():
            for m in GSTIN_SEARCH_RE.finditer(line):
                out.append((i, m.group(0), False))
    return out


def extract_invoice(text: str) -> tuple[dict, dict]:
    lines = [ln for ln in clean_text(text).splitlines() if ln]
    joined = "\n".join(lines)
    data: dict[str, Any] = {"supplier": {}, "buyer": {}}
    conf: dict[str, float] = {}

    if m := INV_NO_RE.search(joined):
        data["invoice_no"] = m.group(1).rstrip(".-")
    for m in INV_DATE_RE.finditer(joined):
        d = parse_date(m.group(1))
        if d:
            data["invoice_date"] = d.isoformat()
            break
    if m := PO_RE.search(joined):
        data["po_number"] = m.group(1)
    if m := IRN_RE.search(joined):
        data["irn"] = m.group(1).replace(" ", "").lower()
    if m := POS_RE.search(joined):
        data["place_of_supply"] = state_code_from_text(m.group(1))
    if m := WORDS_RE.search(joined):
        data["amount_in_words"] = re.sub(r"\s+", " ", m.group(1)).strip()

    data["supplier"]["name"] = _first_party_name(lines)
    sup_name, sup_addr, _ = _block_after(lines, SUPPLIER_LABELS)
    if sup_name:
        data["supplier"]["name"] = sup_name
    if not sup_addr and len(lines) > 1:
        for line in lines[1:4]:
            if TITLE_WORDS.sub("", line).strip() and not line.upper().startswith("GSTIN") and "," in line:
                sup_addr = re.split(r"\s{1,}(?:inv|bill|invoice|document)\b", line, flags=re.I)[0]
                break
    data["supplier"]["address"] = sup_addr
    b_name, b_addr, b_idx = _block_after(lines, BUYER_LABELS)
    data["buyer"]["name"] = b_name
    data["buyer"]["address"] = b_addr

    gst_hits = _gstins(lines)
    repaired = {"supplier": False, "buyer": False}
    if gst_hits:
        before = [g for g in gst_hits if b_idx is None or g[0] < b_idx]
        after = [g for g in gst_hits if b_idx is not None and g[0] > b_idx]
        sup = before[0] if before else gst_hits[0]
        data["supplier"]["gstin"] = sup[1]
        repaired["supplier"] = sup[2]
        buyer_hit = after[0] if after else (gst_hits[1] if len(gst_hits) > 1 else None)
        if buyer_hit:
            data["buyer"]["gstin"] = buyer_hit[1]
            repaired["buyer"] = buyer_hit[2]
    for p in ("supplier", "buyer"):
        g = data[p].get("gstin")
        data[p]["state_code"] = g[:2] if g else None

    totals: dict[str, float] = {}
    for line in lines:
        for key, rx in TOTAL_LABELS:
            if rx.match(line):
                amt = last_amount(line.split(":", 1)[-1] if ":" in line else line)
                if amt is None:
                    continue
                if key in ("cgst", "sgst", "igst"):
                    totals[key] = round(totals.get(key, 0.0) + amt, 2)
                elif key not in totals:
                    totals[key] = amt
                break
    for k in ("cgst", "sgst", "igst", "round_off"):
        totals.setdefault(k, 0.0)
    data.update(totals)

    items, consistency = extract_items(lines)
    data["items"] = items

    for k in ("invoice_no", "invoice_date", "place_of_supply", "po_number", "grand_total", "taxable_total"):
        conf[k] = 1.0 if data.get(k) not in (None, "") else 0.0
    for p in ("supplier", "buyer"):
        # a repaired GSTIN that passes the checksum is still very likely right
        conf[f"{p}.gstin"] = 0.0 if not data[p].get("gstin") else (0.95 if repaired[p] else 1.0)
    conf["supplier.name"] = 1.0 if data["supplier"].get("name") else 0.0
    conf["buyer.name"] = 1.0 if data["buyer"].get("name") else 0.0
    conf["items"] = consistency
    return data, conf


def extract_po(text: str) -> tuple[dict, dict]:
    lines = [ln for ln in clean_text(text).splitlines() if ln]
    joined = "\n".join(lines)
    data: dict[str, Any] = {"buyer": {}, "vendor": {}}
    if m := re.search(r"PO\s*(?:Number|No\.?)\s*[:.]?\s*([A-Za-z0-9/\-]+)", joined, re.I):
        data["po_number"] = m.group(1)
    if m := re.search(r"PO\s*Date\s*[:.]?\s*(.{6,20})", joined, re.I):
        d = parse_date(m.group(1))
        data["po_date"] = d.isoformat() if d else None
    data["buyer"]["name"] = _first_party_name(lines)
    v_name, _, v_idx = _block_after(lines, re.compile(r"^(vendor|supplier)\s*:?", re.I))
    data["vendor"]["name"] = v_name
    hits = _gstins(lines)
    for i, g, _ in hits:
        side = "vendor" if v_idx is not None and i > v_idx else "buyer"
        data[side].setdefault("gstin", g)
    items, consistency = extract_items(lines)
    data["items"] = items
    for line in lines:
        if re.match(r"^total", line, re.I):
            data["taxable_total"] = last_amount(line)
    conf = {"po_number": 1.0 if data.get("po_number") else 0.0, "items": consistency,
            "vendor.gstin": 1.0 if data["vendor"].get("gstin") else 0.0}
    return data, conf


def extract_pan(text: str) -> tuple[dict, dict]:
    lines = [ln for ln in clean_text(text).splitlines() if ln]
    data: dict[str, Any] = {}

    def after(label: str) -> str | None:
        for i, line in enumerate(lines):
            if re.match(label, line, re.I) and i + 1 < len(lines):
                return re.sub(r"\bPHOTO\b", "", lines[i + 1]).strip()
        return None

    data["name"] = after(r"^name\b")
    data["father_name"] = after(r"^father'?s?\s*name")
    dob_line = after(r"^date\s*of\s*birth")
    d = parse_date(dob_line or "") or parse_date(" ".join(lines))
    data["date_of_birth"] = d.isoformat() if d else None
    pan = None
    for tok in re.findall(r"\b[0-9A-Z]{10}\b", " ".join(lines)):
        cand = repair_pan(tok)
        if re.fullmatch(r"[A-Z]{5}[0-9]{4}[A-Z]", cand):
            pan = cand
            break
    data["pan"] = pan
    conf = {k: 1.0 if v else 0.0 for k, v in data.items()}
    return data, conf


def extract_cheque(text: str) -> tuple[dict, dict]:
    lines = [ln for ln in clean_text(text).splitlines() if ln]
    joined = "\n".join(lines)
    data: dict[str, Any] = {}
    if m := re.search(r"IFSC\s*(?:code)?\s*[:.]?\s*([A-Z0-9]{11})", joined, re.I):
        raw = m.group(1).upper()
        fixed = raw[:4].translate(str.maketrans("01582", "OISBZ")) + "0" + raw[5:]
        data["ifsc"] = fixed if IFSC_RE.match(fixed) else raw
    acct_idx = None
    for i, line in enumerate(lines):
        if m := re.search(r"A/?c\.?\s*No\.?\s*[:.]?\s*([0-9 ]{9,22})", line, re.I):
            data["account_no"] = m.group(1).replace(" ", "")
            acct_idx = i
            break
    if acct_idx is not None and acct_idx + 1 < len(lines):
        data["account_holder"] = lines[acct_idx + 1]
    first = re.sub(r"\bDate\b.*$", "", lines[0]).strip() if lines else None
    data["bank_name"] = first
    conf = {k: 1.0 if v else 0.0 for k, v in data.items()}
    return data, conf


EXTRACTORS = {
    DocType.INVOICE: extract_invoice,
    DocType.PURCHASE_ORDER: extract_po,
    DocType.PAN_CARD: extract_pan,
    DocType.CHEQUE: extract_cheque,
}
