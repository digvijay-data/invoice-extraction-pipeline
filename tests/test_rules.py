from invoiceflow.classify import classify
from invoiceflow.extract.rules import extract_cheque, extract_invoice, extract_pan, parse_header, parse_row
from invoiceflow.schema import DocType

INVOICE_TEXT = """Kaveri Spices and Masala Co TAX INVOICE
22 KR Market Road, Bengaluru Inv #: SG-7664
GSTIN: 29AAJFK3310B1ZU Date: 29 May 2026
Place of Supply: Uttar Pradesh (09)
Billed To:
Rasoi Foods Pvt Ltd
12 Hazratganj, Lucknow
GSTIN: O9AAKCR2093E1Z8
# Item HSN Tax % Qty Price Taxable Amt
1 Kitchen Apron Cotton 62114290 5% 2 139.64 279.28
2 LDPE Pouch Roll 200g 39232990 18% 1O 170.35 1703.50
Sub Total: 1982.78
IGST: 320.59
Round Off: -0.37
Total Amount Payable: 2303.00
Amount in Words: Rupees Two Thousand Three Hundred Three Only
"""


def test_header_order_and_synonyms():
    assert parse_header("Sl Particulars HSN GST Rate Quantity Per Rate Taxable Value") == [
        "sno", "desc", "hsn", "gst", "qty", "unit", "rate", "amount"]
    # an OCR-garbled serial-number header is still a column
    assert parse_header("SI! Particulars HSN GST Rate Quantity Per Rate Taxable Value")[0] == "sno"


def test_row_recovers_garbled_quantity():
    cols = ["sno", "desc", "hsn", "gst", "qty", "rate", "amount"]
    row = parse_row("2 Label Printing Service 998912 18% q 3820.56 3820.56", cols)
    assert row["qty"] == 1 and row["inferred"] == "qty"


def test_invoice_fields_from_ocr_text():
    data, conf = extract_invoice(INVOICE_TEXT)
    assert data["invoice_no"] == "SG-7664"
    assert data["invoice_date"] == "2026-05-29"
    assert data["supplier"]["gstin"] == "29AAJFK3310B1ZU"
    assert data["buyer"]["gstin"] == "09AAKCR2093E1Z8"  # O -> 0 repaired
    assert data["place_of_supply"] == "09"
    assert data["igst"] == 320.59 and data["grand_total"] == 2303.0
    assert [i["qty"] for i in data["items"]] == [2.0, 10.0]
    assert conf["items"] == 1.0


def test_classifier():
    assert classify(INVOICE_TEXT)[0] == DocType.INVOICE
    assert classify("PURCHASE ORDER\nPO Number: X\nVendor:")[0] == DocType.PURCHASE_ORDER
    assert classify("Permanent Account Number\nFather's Name")[0] == DocType.PAN_CARD
    assert classify("hello world")[0] == DocType.UNKNOWN


def test_kyc_extractors():
    pan, _ = extract_pan("Name\nRAKESH KUMAR VERMA\nFather's Name PHOTO\nRAM PRASAD VERMA\n"
                         "Date of Birth\n26/05/1968\nPermanent Account Number\nYRAPV9632R")
    assert pan == {"name": "RAKESH KUMAR VERMA", "father_name": "RAM PRASAD VERMA",
                   "date_of_birth": "1968-05-26", "pan": "YRAPV9632R"}
    chq, _ = extract_cheque("BHARAT CO-OPERATIVE BANK Date\nBranch: Main IFSC: BHCB0618098\n"
                            "A/c No. 674374722457\nSHREE GANESH PACKAGING PVT LTD")
    assert chq["ifsc"] == "BHCB0618098" and chq["account_no"] == "674374722457"
