import xml.etree.ElementTree as ET
from io import BytesIO

from conftest import make_invoice
from openpyxl import load_workbook

from invoiceflow.export.erp import to_bills_csv, to_json
from invoiceflow.export.excel import to_excel
from invoiceflow.export.tally import LedgerMap, to_tally_xml, voucher_balances, voucher_lines
from invoiceflow.match import Ledger, match_invoice_to_po
from invoiceflow.schema import DocType, Document, LineItem, Party, PurchaseOrder


def po_for(inv, rate_bump=1.0):
    return PurchaseOrder(po_number="RF/PO/2026/300", vendor=Party(gstin=inv.supplier.gstin),
                         items=[it.model_copy(update={"rate": it.rate / rate_bump}) for it in inv.items])


def test_po_match_flags_price_and_qty():
    inv = make_invoice(po_number="RF/PO/2026/300")
    issues, table = match_invoice_to_po(inv, po_for(inv))
    assert issues == [] and all(r["status"] == "ok" for r in table["lines"])
    issues, _ = match_invoice_to_po(inv, po_for(inv, rate_bump=1.10))
    assert {i.rule for i in issues} == {"po_price_variance"}
    short = po_for(inv)
    short.items[0].qty = 5
    assert "po_qty_exceeded" in {i.rule for i in match_invoice_to_po(inv, short)[0]}
    extra = inv.model_copy(deep=True)
    extra.items.append(LineItem(description="Gold Plated Spoon", qty=1, rate=10, taxable_value=10))
    assert "po_item_missing" in {i.rule for i in match_invoice_to_po(extra, po_for(inv))[0]}


def test_duplicate_detection_normalises_numbers():
    led = Ledger()
    inv = make_invoice()
    assert led.check_duplicate(inv, "a.pdf") == []
    again = inv.model_copy(update={"invoice_no": "inv/26-27/101 "})
    assert led.check_duplicate(again, "b.pdf")[0].rule == "duplicate"


def test_tally_voucher_balances_and_is_valid_xml():
    for intra in (True, False):
        inv = make_invoice(intra=intra)
        assert voucher_balances(inv)
        lines = dict(voucher_lines(inv, LedgerMap()))
        assert lines["Purchase GST 5%"] == -2000.0
    root = ET.fromstring(to_tally_xml([make_invoice(), make_invoice(intra=True)], "Rasoi Foods"))
    vouchers = root.findall(".//VOUCHER")
    assert len(vouchers) == 2
    for v in vouchers:
        amounts = [float(a.text) for a in v.findall("LEDGERENTRIES.LIST/AMOUNT")]
        assert abs(sum(amounts)) < 0.01
        assert v.find("LEDGERENTRIES.LIST/BILLALLOCATIONS.LIST/BILLTYPE").text == "New Ref"


def _doc(inv, status="auto_approved"):
    return Document(doc_id="x1", source_file="a.pdf", source_kind="pdf-text", doc_type=DocType.INVOICE,
                    data=inv.model_dump(mode="json"), status=status)


def test_excel_json_csv():
    docs = [_doc(make_invoice()), _doc(make_invoice(invoice_no="B2"), "needs_review")]
    wb = load_workbook(BytesIO(to_excel(docs)))
    assert {"Summary", "Invoices", "Line Items", "Issues"} <= set(wb.sheetnames)
    assert wb["Line Items"].max_row == 5
    assert '"doc_type": "invoice"' in to_json(docs)
    csv_text = to_bills_csv(docs)
    assert csv_text.count("INV/26-27/101") == 2 and "B2" not in csv_text
