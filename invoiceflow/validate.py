"""Business validation rules.

Each rule returns zero or more Issues. Errors block auto-posting and send the
document to the review queue; warnings are shown but do not block.

Invoice rules follow CGST Rule 46 (what a tax invoice must carry) and the
place-of-supply logic of the IGST Act (intra-state -> CGST+SGST, inter-state -> IGST).
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date

from .gst import (
    GST_REFORM_DATE,
    INVOICE_NO_RE,
    amount_in_words,
    normalise_words,
    valid_slabs,
    validate_gstin,
    validate_hsn,
    validate_ifsc,
    validate_pan,
)
from .schema import Cheque, Invoice, Issue, PanCard, PurchaseOrder

TOL = 1.0  # rupees: printed figures are rounded to paise per line


def _err(rule, msg, field=None):
    return Issue(rule=rule, severity="error", message=msg, field=field)


def _warn(rule, msg, field=None):
    return Issue(rule=rule, severity="warning", message=msg, field=field)


# ---------------------------------------------------------------- invoice rules
def r_required(inv: Invoice, ctx) -> list[Issue]:
    out = []
    for name, val in [("invoice_no", inv.invoice_no), ("invoice_date", inv.invoice_date),
                      ("supplier.gstin", inv.supplier.gstin), ("grand_total", inv.grand_total)]:
        if val in (None, ""):
            out.append(_err("required_field", f"{name} not found", name))
    if not inv.items:
        out.append(_err("required_field", "no line items found", "items"))
    if not inv.place_of_supply:
        out.append(_warn("required_field", "place of supply not printed", "place_of_supply"))
    return out


def r_gstin(inv: Invoice, ctx) -> list[Issue]:
    out = []
    for side, p in (("supplier", inv.supplier), ("buyer", inv.buyer)):
        if not p.gstin:
            continue
        ok, why = validate_gstin(p.gstin)
        if not ok:
            hint = " (could be an OCR misread: check the scan)" if ctx.get("ocr") else ""
            out.append(_err("bad_gstin_checksum" if why == "checksum mismatch" else "invalid_gstin",
                             f"{side} GSTIN {p.gstin}: {why}{hint}", f"{side}.gstin"))
    own = ctx.get("own_gstins") or []
    if own and inv.buyer.gstin and inv.buyer.gstin not in own:
        out.append(_err("wrong_buyer", f"billed to {inv.buyer.gstin}, which is not one of our GSTINs",
                        "buyer.gstin"))
    return out


def r_invoice_no(inv: Invoice, ctx) -> list[Issue]:
    if inv.invoice_no and not INVOICE_NO_RE.match(inv.invoice_no):
        return [_warn("invoice_no_format",
                      "invoice number must be at most 16 characters of letters, digits, '-' or '/' (Rule 46)",
                      "invoice_no")]
    return []


def r_date(inv: Invoice, ctx) -> list[Issue]:
    if not inv.invoice_date:
        return []
    today: date = ctx.get("today") or date.today()
    if inv.invoice_date > today:
        return [_err("future_date", f"invoice dated {inv.invoice_date}, after it was received", "invoice_date")]
    if (today - inv.invoice_date).days > 365:
        return [_warn("stale_invoice", "invoice is more than a year old: check ITC time limit", "invoice_date")]
    return []


def r_tax_type(inv: Invoice, ctx) -> list[Issue]:
    sup = inv.supplier.gstin[:2] if inv.supplier.gstin else None
    pos = inv.place_of_supply or (inv.buyer.gstin[:2] if inv.buyer.gstin else None)
    if not sup or not pos:
        return []
    intra = sup == pos
    has_igst = (inv.igst or 0) > 0
    has_cs = (inv.cgst or 0) > 0 or (inv.sgst or 0) > 0
    if intra and has_igst:
        return [_err("tax_type_mismatch", f"intra-state supply ({sup} -> {pos}) but IGST charged", "igst")]
    if not intra and has_cs:
        return [_err("tax_type_mismatch", f"inter-state supply ({sup} -> {pos}) but CGST/SGST charged", "cgst")]
    if has_cs and abs((inv.cgst or 0) - (inv.sgst or 0)) > TOL:
        return [_err("cgst_sgst_unequal", "CGST and SGST should be equal halves", "sgst")]
    return []


def r_line_math(inv: Invoice, ctx) -> list[Issue]:
    out = []
    for n, it in enumerate(inv.items, 1):
        if getattr(it, "inferred", None):
            out.append(_warn("value_inferred", f"line {n}: {it.inferred} was unreadable and was "
                             "derived from amount and the other column: please glance at the scan", "items"))
        if it.qty is None or it.rate is None or it.taxable_value is None:
            out.append(_warn("line_incomplete", f"line {n}: quantity, rate or amount missing", "items"))
            continue
        expected = it.qty * it.rate
        # the rate is printed to the paisa, so rounding can explain at most qty x 0.5 paise
        if abs(expected - it.taxable_value) > max(TOL, 0.005 * abs(it.qty)):
            out.append(_err("line_math_error",
                            f"line {n} '{it.description}': {it.qty:g} x {it.rate:,.2f} = {expected:,.2f}, "
                            f"printed {it.taxable_value:,.2f}", "items"))
    return out


def r_slab_hsn(inv: Invoice, ctx) -> list[Issue]:
    out = []
    slabs = valid_slabs(inv.invoice_date)
    for n, it in enumerate(inv.items, 1):
        if it.gst_rate is not None and it.gst_rate not in slabs:
            when = "after" if inv.invoice_date and inv.invoice_date >= GST_REFORM_DATE else "on"
            out.append(_err("invalid_gst_slab",
                            f"line {n}: {it.gst_rate:g}% is not a GST rate {when} 22-Sep-2025 "
                            f"(valid: {', '.join(f'{s:g}%' for s in sorted(slabs))})", "items"))
        if it.hsn is not None:
            ok, why = validate_hsn(it.hsn)
            if not ok:
                out.append(_warn("hsn_format", f"line {n}: HSN {it.hsn} {why}", "items"))
        else:
            out.append(_warn("hsn_missing", f"line {n}: no HSN/SAC code", "items"))
    return out


def r_totals(inv: Invoice, ctx) -> list[Issue]:
    out = []
    if inv.items and inv.taxable_total is not None:
        s = sum(it.taxable_value or 0 for it in inv.items)
        if abs(s - inv.taxable_total) > TOL:
            out.append(_err("subtotal_mismatch",
                            f"line items add up to {s:,.2f}, taxable total printed {inv.taxable_total:,.2f}",
                            "taxable_total"))
    if inv.items and all(it.gst_rate is not None and it.taxable_value is not None for it in inv.items):
        tax_expected = sum(it.taxable_value * it.gst_rate / 100 for it in inv.items)
        tax_printed = (inv.cgst or 0) + (inv.sgst or 0) + (inv.igst or 0)
        if abs(tax_expected - tax_printed) > max(TOL, 0.002 * tax_expected):
            out.append(_err("tax_amount_mismatch",
                            f"tax should be {tax_expected:,.2f} from line rates, printed {tax_printed:,.2f}",
                            "igst" if inv.igst else "cgst"))
    if inv.taxable_total is not None and inv.grand_total is not None:
        calc = inv.taxable_total + (inv.cgst or 0) + (inv.sgst or 0) + (inv.igst or 0) + (inv.round_off or 0)
        if abs(calc - inv.grand_total) > TOL:
            out.append(_err("total_mismatch",
                            f"taxable + tax + round-off = {calc:,.2f}, grand total printed {inv.grand_total:,.2f}",
                            "grand_total"))
    if inv.round_off is not None and abs(inv.round_off) > 1.0:
        out.append(_warn("round_off_large", f"round-off of {inv.round_off:.2f} is more than one rupee",
                         "round_off"))
    return out


def r_words(inv: Invoice, ctx) -> list[Issue]:
    if not inv.amount_in_words or inv.grand_total is None:
        return []
    if normalise_words(inv.amount_in_words) != normalise_words(amount_in_words(inv.grand_total)):
        return [_err("words_mismatch",
                     f"amount in words does not match {inv.grand_total:,.2f}", "amount_in_words")]
    return []


def r_irn(inv: Invoice, ctx) -> list[Issue]:
    if inv.irn and (len(inv.irn) != 64 or any(c not in "0123456789abcdef" for c in inv.irn.lower())):
        return [_warn("irn_format", "IRN should be a 64-character hex hash", "irn")]
    return []


INVOICE_RULES: list[Callable] = [r_required, r_gstin, r_invoice_no, r_date, r_tax_type, r_line_math,
                                 r_slab_hsn, r_totals, r_words, r_irn]


def validate_invoice(inv: Invoice, ctx: dict | None = None) -> list[Issue]:
    ctx = ctx or {}
    return [i for rule in INVOICE_RULES for i in rule(inv, ctx)]


# ---------------------------------------------------------------- other doc types
def validate_po(po: PurchaseOrder, ctx: dict | None = None) -> list[Issue]:
    out = []
    if not po.po_number:
        out.append(_err("required_field", "PO number not found", "po_number"))
    if po.vendor.gstin:
        ok, why = validate_gstin(po.vendor.gstin)
        if not ok:
            out.append(_err("invalid_gstin", f"vendor GSTIN {why}", "vendor.gstin"))
    for n, it in enumerate(po.items, 1):
        if it.qty and it.rate and it.taxable_value and abs(it.qty * it.rate - it.taxable_value) > TOL:
            out.append(_err("line_math_error", f"PO line {n} does not multiply out", "items"))
    return out


def validate_pan_card(p: PanCard, ctx: dict | None = None) -> list[Issue]:
    out = []
    ok, why = validate_pan(p.pan)
    if not ok:
        out.append(_err("invalid_pan", f"PAN {p.pan}: {why}", "pan"))
    elif p.name and p.pan and p.pan[3] == "P":
        surname = p.name.split()[-1].upper()
        if p.pan[4] != surname[0]:
            out.append(_warn("pan_name_initial",
                             f"5th PAN character '{p.pan[4]}' usually equals the surname initial '{surname[0]}'",
                             "pan"))
    for f in ("name", "date_of_birth"):
        if not getattr(p, f):
            out.append(_err("required_field", f"{f} not found", f))
    return out


def validate_cheque(c: Cheque, ctx: dict | None = None) -> list[Issue]:
    out = []
    if not validate_ifsc(c.ifsc):
        out.append(_err("invalid_ifsc", f"IFSC {c.ifsc}: expected 4 letters, 0, 6 characters", "ifsc"))
    if not c.account_no or not c.account_no.isdigit() or not 9 <= len(c.account_no) <= 18:
        out.append(_err("invalid_account", "bank account number should be 9-18 digits", "account_no"))
    if not c.account_holder:
        out.append(_warn("required_field", "account holder name not found", "account_holder"))
    return out
