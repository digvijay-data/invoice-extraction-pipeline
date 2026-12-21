"""Excel workbook for the accounts team: one sheet per view, formatted and filterable."""

from __future__ import annotations

import io

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from ..schema import DocType, Document

HEADER_FILL = PatternFill("solid", fgColor="1F3A5F")
STATUS_FILL = {
    "auto_approved": PatternFill("solid", fgColor="D8F0DD"),
    "needs_review": PatternFill("solid", fgColor="FFF1C9"),
    "rejected": PatternFill("solid", fgColor="F8D3D0"),
}
MONEY = "#,##,##0.00"


def _sheet(wb: Workbook, title: str, header: list[str], rows: list[list], money_cols: set[int] = frozenset(),
           status_col: int | None = None):
    ws = wb.create_sheet(title)
    ws.append(header)
    for c in ws[1]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = HEADER_FILL
        c.alignment = Alignment(vertical="center")
    for r in rows:
        ws.append(r)
    for row in ws.iter_rows(min_row=2):
        for c in row:
            if c.column - 1 in money_cols:
                c.number_format = MONEY
        if status_col is not None:
            fill = STATUS_FILL.get(row[status_col].value)
            if fill:
                row[status_col].fill = fill
    for i, h in enumerate(header, 1):
        width = max([len(str(h))] + [len(str(r[i - 1])) for r in rows if i - 1 < len(r) and r[i - 1] is not None])
        ws.column_dimensions[get_column_letter(i)].width = min(max(10, width + 2), 60)
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions
    return ws


def to_excel(docs: list[Document], po_matches: dict | None = None) -> bytes:
    wb = Workbook()
    wb.remove(wb.active)
    summary = []
    invoices, lines, issues, kyc = [], [], [], []
    for d in docs:
        dd = d.data
        name = (dd.get("supplier") or dd.get("vendor") or {}).get("name") or dd.get("name") or dd.get("account_holder")
        summary.append([d.source_file, d.doc_type.value, d.status, d.extractor, d.source_kind,
                        round(d.ocr_confidence, 3) if d.ocr_confidence is not None else None,
                        name, len(d.errors), len(d.warnings),
                        "; ".join(i.message for i in d.errors)[:250]])
        for i in d.issues:
            issues.append([d.source_file, i.severity, i.rule, i.field, i.message])
        if d.doc_type == DocType.INVOICE:
            inv = d.model_for()
            invoices.append([d.source_file, d.status, inv.invoice_no, inv.invoice_date, inv.supplier.name,
                             inv.supplier.gstin, inv.buyer.gstin, inv.place_of_supply, inv.po_number,
                             inv.taxable_total, inv.cgst, inv.sgst, inv.igst, inv.round_off, inv.grand_total])
            for n, it in enumerate(inv.items, 1):
                lines.append([d.source_file, inv.invoice_no, n, it.description, it.hsn, it.qty, it.unit,
                              it.rate, it.gst_rate, it.taxable_value,
                              round((it.taxable_value or 0) * (it.gst_rate or 0) / 100, 2)])
        elif d.doc_type == DocType.PAN_CARD:
            kyc.append([d.source_file, "PAN", dd.get("pan"), dd.get("name"), dd.get("father_name"),
                        dd.get("date_of_birth"), None, None, d.status])
        elif d.doc_type == DocType.CHEQUE:
            kyc.append([d.source_file, "Cancelled cheque", None, dd.get("account_holder"), None, None,
                        dd.get("ifsc"), dd.get("account_no"), d.status])

    _sheet(wb, "Summary", ["File", "Type", "Status", "Extractor", "Source", "OCR conf", "Party",
                           "Errors", "Warnings", "Error details"], summary, status_col=2)
    _sheet(wb, "Invoices", ["File", "Status", "Invoice No", "Date", "Supplier", "Supplier GSTIN",
                            "Buyer GSTIN", "Place of Supply", "PO No", "Taxable", "CGST", "SGST", "IGST",
                            "Round Off", "Total"], invoices, money_cols={9, 10, 11, 12, 13, 14}, status_col=1)
    _sheet(wb, "Line Items", ["File", "Invoice No", "#", "Description", "HSN/SAC", "Qty", "Unit", "Rate",
                              "GST %", "Taxable Value", "Tax"], lines, money_cols={7, 9, 10})
    _sheet(wb, "Issues", ["File", "Severity", "Rule", "Field", "Message"], issues)
    if po_matches:
        rows = []
        for m in po_matches.values():
            for ln in m["lines"]:
                rows.append([m["po_number"], ln["invoice_item"], ln["po_item"], ln["inv_qty"], ln["po_qty"],
                             ln["inv_rate"], ln["po_rate"], ln["status"]])
        _sheet(wb, "PO Match", ["PO", "Invoice item", "PO item", "Inv qty", "PO qty", "Inv rate", "PO rate",
                                "Status"], rows, money_cols={5, 6})
    if kyc:
        _sheet(wb, "Vendor KYC", ["File", "Document", "PAN", "Name", "Father's name", "DOB", "IFSC",
                                  "Account no", "Status"], kyc, status_col=8)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
