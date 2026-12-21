"""Cross-document checks: duplicate invoices and invoice-to-PO matching."""

from __future__ import annotations

import re
from difflib import SequenceMatcher

from .schema import Invoice, Issue, PurchaseOrder

PRICE_TOL = 0.02  # 2% rate variance allowed against the PO
QTY_TOL = 0.0


def _norm(s: str | None) -> str:
    return re.sub(r"[^A-Z0-9]", "", (s or "").upper())


def duplicate_key(inv: Invoice) -> str | None:
    if not inv.supplier.gstin or not inv.invoice_no:
        return None
    return f"{_norm(inv.supplier.gstin)}|{_norm(inv.invoice_no)}"


class Ledger:
    """Invoices already seen (in this batch or loaded from the ERP export)."""

    def __init__(self) -> None:
        self.seen: dict[str, str] = {}
        self.pos: dict[str, PurchaseOrder] = {}

    def add_po(self, po: PurchaseOrder) -> None:
        if po.po_number:
            self.pos[_norm(po.po_number)] = po

    def check_duplicate(self, inv: Invoice, doc_id: str) -> list[Issue]:
        key = duplicate_key(inv)
        if key is None:
            return []
        if key in self.seen and self.seen[key] != doc_id:
            return [Issue(rule="duplicate", severity="error",
                          message=f"same supplier GSTIN and invoice number as {self.seen[key]}",
                          field="invoice_no")]
        self.seen.setdefault(key, doc_id)
        return []

    def match_po(self, inv: Invoice) -> tuple[list[Issue], dict | None]:
        if not inv.po_number:
            return [], None
        po = self.pos.get(_norm(inv.po_number))
        if po is None:
            return [Issue(rule="po_not_found", severity="warning",
                          message=f"PO {inv.po_number} not found among received POs", field="po_number")], None
        return match_invoice_to_po(inv, po)


def _best_line(desc: str, po: PurchaseOrder, hsn: str | None):
    best, score = None, 0.0
    for it in po.items:
        s = SequenceMatcher(None, desc.lower(), it.description.lower()).ratio()
        if hsn and it.hsn and hsn == it.hsn:
            s += 0.3
        if s > score:
            best, score = it, s
    return best if score >= 0.6 else None


def match_invoice_to_po(inv: Invoice, po: PurchaseOrder) -> tuple[list[Issue], dict]:
    """Two-way match (invoice vs PO). Receipt quantities would make it three-way."""
    issues: list[Issue] = []
    rows = []
    if po.vendor.gstin and inv.supplier.gstin and _norm(po.vendor.gstin) != _norm(inv.supplier.gstin):
        issues.append(Issue(rule="po_vendor_mismatch", severity="error",
                            message=f"PO {po.po_number} was raised on {po.vendor.gstin}", field="supplier.gstin"))
    for it in inv.items:
        pl = _best_line(it.description, po, it.hsn)
        row = {"invoice_item": it.description, "po_item": pl.description if pl else None,
               "inv_rate": it.rate, "po_rate": pl.rate if pl else None,
               "inv_qty": it.qty, "po_qty": pl.qty if pl else None, "status": "ok"}
        if pl is None:
            row["status"] = "not on PO"
            issues.append(Issue(rule="po_item_missing", severity="error",
                                message=f"'{it.description}' is not on PO {po.po_number}", field="items"))
        else:
            if pl.rate and it.rate and abs(it.rate - pl.rate) / pl.rate > PRICE_TOL:
                pct = (it.rate - pl.rate) / pl.rate * 100
                row["status"] = f"rate {pct:+.1f}%"
                issues.append(Issue(rule="po_price_variance", severity="error",
                                    message=f"'{it.description}': rate {it.rate:,.2f} vs PO {pl.rate:,.2f} ({pct:+.1f}%)",
                                    field="items"))
            if pl.qty is not None and it.qty is not None and it.qty > pl.qty + QTY_TOL:
                row["status"] = "qty over PO"
                issues.append(Issue(rule="po_qty_exceeded", severity="error",
                                    message=f"'{it.description}': billed {it.qty:g}, ordered {pl.qty:g}",
                                    field="items"))
        rows.append(row)
    return issues, {"po_number": po.po_number, "lines": rows}
