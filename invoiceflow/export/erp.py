"""Generic ERP payloads: a JSON document feed and a flat CSV for bulk bill import
(the shape Zoho Books / Odoo / SAP B1 bill importers accept after column mapping)."""

from __future__ import annotations

import csv
import io
import json

from ..schema import DocType, Document


def to_json(docs: list[Document]) -> str:
    out = []
    for d in docs:
        out.append({
            "doc_id": d.doc_id, "source_file": d.source_file, "source_kind": d.source_kind,
            "doc_type": d.doc_type.value, "status": d.status, "extractor": d.extractor,
            "fields": d.model_for().model_dump(mode="json") if d.doc_type != DocType.UNKNOWN else {},
            "confidence": d.confidence,
            "issues": [i.model_dump() for i in d.issues],
            "email": d.email_meta,
        })
    return json.dumps(out, indent=2, default=str)


BILL_COLUMNS = ["Bill Number", "Bill Date", "Vendor Name", "Vendor GSTIN", "Place of Supply",
                "PO Number", "Item Name", "HSN/SAC", "Quantity", "Rate", "Tax %", "Item Total",
                "Tax Type", "Bill Total"]


def to_bills_csv(docs: list[Document], only_approved: bool = True) -> str:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(BILL_COLUMNS)
    for d in docs:
        if d.doc_type != DocType.INVOICE or (only_approved and d.status != "auto_approved"):
            continue
        inv = d.model_for()
        tax_type = "IGST" if (inv.igst or 0) > 0 else "CGST+SGST"
        for it in inv.items:
            w.writerow([inv.invoice_no, inv.invoice_date, inv.supplier.name, inv.supplier.gstin,
                        inv.place_of_supply, inv.po_number, it.description, it.hsn, it.qty, it.rate,
                        it.gst_rate, it.taxable_value, tax_type, inv.grand_total])
    return buf.getvalue()
