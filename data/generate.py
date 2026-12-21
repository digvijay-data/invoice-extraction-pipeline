"""Generate the synthetic document corpus with ground truth.

Every document is fictional: vendors, buyers, PANs and bank accounts are made up
(GSTINs carry valid checksums so the validator has something real to check).
PAN cards and cheques are simplified layouts stamped SPECIMEN.

Output (default data/corpus):
    docs/<doc_id>.pdf|.jpg|.eml   the input files
    truth/<doc_id>.json           expected fields, expected issues, split
    manifest.csv                  one row per document

Splits: templates A-C are the dev split (rules were tuned on them). Template D is
a layout the extractor never saw while it was written, plus a separate seed of
A-C documents: that is the held-out split reported in the README.

    python data/generate.py --out data/corpus --seed 7
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import random
import shutil
import sys
from dataclasses import dataclass, field
from datetime import date, timedelta
from email.message import EmailMessage
from pathlib import Path

import pypdfium2 as pdfium
from PIL import Image, ImageDraw, ImageFilter, ImageFont
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from invoiceflow.gst import amount_in_words, gstin_check_char, make_gstin  # noqa: E402

W, H = A4

VENDORS = [
    ("Shree Ganesh Packaging Pvt Ltd", "24", "Plot 14, GIDC Vatva, Ahmedabad", "AAKCS4821M"),
    ("Kaveri Spices and Masala Co", "29", "22 KR Market Road, Bengaluru", "AAJFK3310B"),
    ("Deccan Agro Foods LLP", "36", "Survey 88, Medchal, Hyderabad", "AAHFD7742Q"),
    ("Narmada Chemicals Pvt Ltd", "23", "Sector 3, Pithampur, Indore", "AAECN5519L"),
    ("Gomti Dairy Equipments", "09", "B-41 Talkatora Industrial Area, Lucknow", "ABRPG6620K"),
    ("Lakshmi Textiles and Linen", "33", "7 Avinashi Road, Tiruppur", "AADFL2287C"),
    ("Awadh Cold Chain Logistics", "09", "Kursi Road, Lucknow", "AAICA9904H"),
    ("Malabar Coconut Products", "32", "Willingdon Island, Kochi", "AAHCM1376D"),
]
HELDOUT_VENDORS = [
    ("Sahyadri Steel Utensils", "27", "MIDC Bhosari, Pune", "AAPCS8102R"),
    ("Doon Valley Basmati Exports", "05", "Selaqui Industrial Area, Dehradun", "AAFCD4417N"),
]
BUYER = ("Rasoi Foods Pvt Ltd", "09", "12 Hazratganj, Lucknow", "AAKCR2093E")

CATALOG = [
    ("Corrugated Box 5-ply 12x10x8", "48191010", "Nos", 18.0, (14, 32)),
    ("LDPE Pouch Roll 200g", "39232990", "Kg", 18.0, (160, 240)),
    ("Turmeric Powder Premium", "09103030", "Kg", 5.0, (180, 260)),
    ("Red Chilli Powder Teja", "09042211", "Kg", 5.0, (210, 330)),
    ("Basmati Rice Sella", "10063020", "Kg", 5.0, (78, 118)),
    ("Refined Sunflower Oil Tin", "15121910", "Tin", 5.0, (1850, 2350)),
    ("Desiccated Coconut Fine", "08011100", "Kg", 5.0, (190, 260)),
    ("Food Grade Cleaning Liquid", "34022090", "Ltr", 18.0, (95, 160)),
    ("SS Storage Container 20L", "73239310", "Nos", 5.0, (950, 1600)),
    ("Kitchen Apron Cotton", "62114290", "Nos", 5.0, (120, 210)),
    ("Reefer Transport Lucknow Kanpur", "996511", "Trip", 18.0, (5200, 7800)),
    ("Label Printing Service", "998912", "Job", 18.0, (2400, 4200)),
    ("Milk Can Aluminium 40L", "76151030", "Nos", 18.0, (2600, 3400)),
]

ANOMALIES = [
    "bad_gstin_checksum",   # supplier GSTIN check character wrong
    "tax_type_mismatch",    # IGST charged on an intra-state supply (or vice versa)
    "line_math_error",      # qty x rate != line amount
    "total_mismatch",       # grand total does not add up
    "invalid_gst_slab",     # 12% / 28% used after GST 2.0
    "future_date",          # invoice dated after it was received
    "words_mismatch",       # amount in words disagrees with the figure
    "po_price_variance",    # invoice rate differs from the PO rate by > 2%
    "duplicate",            # same supplier + invoice number sent twice
]

RECEIVED_ON = date(2026, 12, 1)


def fmt_indian(x: float) -> str:
    neg = x < 0
    s = f"{abs(x):.2f}"
    whole, frac = s.split(".")
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        groups = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        whole = ",".join(groups) + "," + tail
    return ("-" if neg else "") + whole + "." + frac


def fmt_western(x: float) -> str:
    return f"{x:,.2f}"


def fmt_plain(x: float) -> str:
    return f"{x:.2f}"


@dataclass
class Template:
    name: str
    title: str
    no_label: str
    date_label: str
    date_fmt: str
    money: callable
    columns: list[str]
    header_names: dict[str, str]
    supplier_label: str
    buyer_label: str
    subtotal_label: str
    total_label: str
    pos_style: str
    po_label: str
    has_irn: bool = False
    rs_prefix: str = ""


TEMPLATES = {
    "A": Template(
        "A", "TAX INVOICE", "Invoice No", "Invoice Date", "%d-%m-%Y", fmt_indian,
        ["sno", "desc", "hsn", "qty", "unit", "rate", "gst", "amount"],
        {"sno": "S.No", "desc": "Description of Goods", "hsn": "HSN/SAC", "qty": "Qty",
         "unit": "Unit", "rate": "Rate", "gst": "GST %", "amount": "Amount"},
        "Supplier", "Bill To", "Taxable Value", "Grand Total", "code-name", "PO No",
        has_irn=True,
    ),
    "B": Template(
        "B", "TAX INVOICE", "Inv #", "Date", "%d %b %Y", fmt_plain,
        ["sno", "desc", "hsn", "gst", "qty", "rate", "amount"],
        {"sno": "#", "desc": "Item", "hsn": "HSN", "gst": "Tax %", "qty": "Qty",
         "rate": "Price", "amount": "Taxable Amt"},
        "From", "Billed To", "Sub Total", "Total Amount Payable", "name-code", "Your Order Ref",
    ),
    "C": Template(
        "C", "GST INVOICE", "Bill No", "Bill Date", "%d/%m/%Y", fmt_indian,
        ["sno", "desc", "hsn", "qty", "unit", "rate", "amount", "gst"],
        {"sno": "Sr", "desc": "Particulars", "hsn": "HSN Code", "qty": "Quantity",
         "unit": "UOM", "rate": "Rate", "amount": "Value", "gst": "GST"},
        "Seller", "Buyer", "Total Taxable", "Net Amount", "name", "PO Ref",
        rs_prefix="Rs. ",
    ),
    # Held-out layout: different labels, column order, date and number formats.
    "D": Template(
        "D", "INVOICE (ORIGINAL FOR RECIPIENT)", "Document No", "Dated", "%d.%m.%Y", fmt_western,
        ["sno", "desc", "hsn", "gst", "qty", "unit", "rate", "amount"],
        {"sno": "Sl", "desc": "Particulars", "hsn": "HSN", "gst": "GST Rate", "qty": "Quantity",
         "unit": "Per", "rate": "Rate", "amount": "Taxable Value"},
        "Consignor", "Consignee (Ship To / Bill To)", "Total Taxable Value", "Invoice Value",
        "code-name", "Buyer's Order No",
    ),
}


@dataclass
class Doc:
    doc_id: str
    doc_type: str
    split: str
    source_kind: str
    template: str
    truth: dict
    expected_issues: list[str] = field(default_factory=list)
    file: str = ""
    email_of: str | None = None


def party(v):
    name, sc, addr, pan = v
    return {"name": name, "gstin": make_gstin(sc, pan), "address": addr, "state_code": sc}


def build_invoice(rng: random.Random, inv_no: str, vendor, tpl: Template, anomaly: str | None,
                  po_items=None) -> dict:
    sup = party(vendor)
    buy = party(BUYER)
    d = RECEIVED_ON - timedelta(days=rng.randint(5, 330))
    if anomaly == "invalid_gst_slab" and d < date(2025, 9, 22):
        d = date(2026, rng.randint(1, 10), rng.randint(1, 28))
    if anomaly == "future_date":
        d = RECEIVED_ON + timedelta(days=rng.randint(20, 60))
    intra = sup["state_code"] == buy["state_code"]
    if po_items:
        items = [dict(i) for i in po_items]
    else:
        picks = rng.sample(CATALOG, rng.randint(2, 5))
        items = []
        for desc, hsn, unit, gst, (lo, hi) in picks:
            qty = rng.choice([2, 4, 5, 8, 10, 12, 20, 25, 40, 50, 100]) if unit != "Trip" else rng.randint(1, 4)
            if unit == "Job":
                qty = 1
            rate = round(rng.uniform(lo, hi), 2)
            items.append({"description": desc, "hsn": hsn, "qty": float(qty), "unit": unit,
                          "rate": rate, "gst_rate": gst})
    for it in items:
        it["taxable_value"] = round(it["qty"] * it["rate"], 2)
    if anomaly == "invalid_gst_slab":
        items[0]["gst_rate"] = rng.choice([12.0, 28.0])
    if anomaly == "po_price_variance":
        items[0]["rate"] = round(items[0]["rate"] * rng.uniform(1.06, 1.15), 2)
        items[0]["taxable_value"] = round(items[0]["qty"] * items[0]["rate"], 2)
    printed_amounts = [it["taxable_value"] for it in items]
    if anomaly == "line_math_error":
        printed_amounts[0] = round(printed_amounts[0] + rng.choice([100, 250, 1000]), 2)
    taxable = round(sum(printed_amounts), 2)
    tax = round(sum(a * it["gst_rate"] / 100 for a, it in zip(printed_amounts, items)), 2)
    use_igst = not intra
    if anomaly == "tax_type_mismatch":
        use_igst = not use_igst
    cgst = sgst = igst = 0.0
    if use_igst:
        igst = tax
    else:
        cgst = round(tax / 2, 2)
        sgst = round(tax - cgst, 2)
    raw_total = taxable + cgst + sgst + igst
    grand = float(round(raw_total))
    round_off = round(grand - raw_total, 2)
    printed_grand = grand
    if anomaly == "total_mismatch":
        printed_grand = grand + rng.choice([500.0, 1000.0, 90.0])
    words = amount_in_words(printed_grand)
    if anomaly == "words_mismatch":
        words = amount_in_words(printed_grand + rng.choice([1000, 10000]))
    if anomaly == "bad_gstin_checksum":
        good = sup["gstin"][-1]
        bad = rng.choice([c for c in "ACDEFHJKLMNPQRTUVWXY3479" if c != good])
        sup["gstin"] = sup["gstin"][:-1] + bad
    irn = None
    if tpl.has_irn:
        irn = "".join(rng.choice("0123456789abcdef") for _ in range(64))
    for it, amt in zip(items, printed_amounts):
        it["taxable_value"] = amt
    return {
        "invoice_no": inv_no,
        "invoice_date": d.isoformat(),
        "supplier": sup,
        "buyer": buy,
        "place_of_supply": buy["state_code"],
        "po_number": None,
        "irn": irn,
        "items": items,
        "taxable_total": taxable,
        "cgst": cgst,
        "sgst": sgst,
        "igst": igst,
        "round_off": round_off,
        "grand_total": printed_grand,
        "amount_in_words": words,
    }


# ---------------------------------------------------------------- PDF rendering
def _pos_text(code: str, style: str) -> str:
    from invoiceflow.gst import STATE_CODES

    name = STATE_CODES[code]
    return {"code-name": f"{code}-{name}", "name-code": f"{name} ({code})", "name": name}[style]


def render_invoice_pdf(path: Path, inv: dict, tpl: Template) -> None:
    c = canvas.Canvas(str(path), pagesize=A4)
    m = tpl.money
    rs = tpl.rs_prefix
    sup, buy = inv["supplier"], inv["buyer"]
    d = date.fromisoformat(inv["invoice_date"]).strftime(tpl.date_fmt)
    y = H - 50
    if tpl.name in ("A", "D"):
        c.setFont("Helvetica-Bold", 13)
        c.drawCentredString(W / 2, y, tpl.title)
        y -= 26
        c.setFont("Helvetica-Bold", 15)
        c.drawString(40, y, sup["name"])
        y -= 16
        c.setFont("Helvetica", 9.5)
        c.drawString(40, y, sup["address"])
        y -= 13
        c.drawString(40, y, f"GSTIN: {sup['gstin']}")
        y -= 24
        c.setFont("Helvetica", 10)
        c.drawString(40, y, f"{tpl.no_label}: {inv['invoice_no']}")
        c.drawString(330, y, f"{tpl.date_label}: {d}")
        y -= 14
        c.drawString(40, y, f"Place of Supply: {_pos_text(inv['place_of_supply'], tpl.pos_style)}")
        if inv["po_number"]:
            c.drawString(330, y, f"{tpl.po_label}: {inv['po_number']}")
        y -= 14
        if inv["irn"]:
            c.setFont("Helvetica", 7.5)
            c.drawString(40, y, f"IRN: {inv['irn']}")
            y -= 14
    else:
        c.setFont("Helvetica-Bold", 15)
        c.drawString(40, y, sup["name"])
        c.setFont("Helvetica-Bold", 13)
        c.drawRightString(W - 40, y, tpl.title)
        y -= 16
        c.setFont("Helvetica", 9.5)
        c.drawString(40, y, sup["address"])
        c.setFont("Helvetica", 10)
        c.drawRightString(W - 40, y, f"{tpl.no_label}: {inv['invoice_no']}")
        y -= 13
        c.setFont("Helvetica", 9.5)
        c.drawString(40, y, f"GSTIN: {sup['gstin']}")
        c.setFont("Helvetica", 10)
        c.drawRightString(W - 40, y, f"{tpl.date_label}: {d}")
        y -= 13
        if inv["po_number"]:
            c.drawRightString(W - 40, y, f"{tpl.po_label}: {inv['po_number']}")
        y -= 13
        c.drawString(40, y, f"Place of Supply: {_pos_text(inv['place_of_supply'], tpl.pos_style)}")
        y -= 14
    y -= 8
    c.line(40, y, W - 40, y)
    y -= 16
    c.setFont("Helvetica-Bold", 10)
    c.drawString(40, y, f"{tpl.buyer_label}:")
    y -= 14
    c.setFont("Helvetica-Bold", 11)
    c.drawString(40, y, buy["name"])
    y -= 13
    c.setFont("Helvetica", 9.5)
    c.drawString(40, y, buy["address"])
    y -= 13
    c.drawString(40, y, f"GSTIN: {buy['gstin']}")
    y -= 22

    # line items
    widths = {"sno": 26, "desc": 170, "hsn": 62, "qty": 46, "unit": 36, "rate": 62, "gst": 44, "amount": 74}
    total_w = sum(widths[k] for k in tpl.columns)
    scale = (W - 80) / total_w
    xs, x = [], 40
    for k in tpl.columns:
        xs.append(x)
        x += widths[k] * scale
    c.setFillGray(0.9)
    c.rect(40, y - 5, W - 80, 17, fill=1, stroke=0)
    c.setFillGray(0)
    c.setFont("Helvetica-Bold", 9)
    for k, xx in zip(tpl.columns, xs):
        c.drawString(xx + 2, y, tpl.header_names[k])
    y -= 18
    c.setFont("Helvetica", 9)
    for n, it in enumerate(inv["items"], 1):
        vals = {
            "sno": str(n), "desc": it["description"], "hsn": it["hsn"],
            "qty": (f"{it['qty']:.0f}" if it["qty"] == int(it["qty"]) else f"{it['qty']:.2f}"),
            "unit": it["unit"], "rate": m(it["rate"]),
            "gst": f"{it['gst_rate']:g}%", "amount": m(it["taxable_value"]),
        }
        for k, xx in zip(tpl.columns, xs):
            c.drawString(xx + 2, y, vals[k])
        y -= 16
    c.line(40, y + 6, W - 40, y + 6)
    y -= 12

    # totals block
    def row(label, val, bold=False):
        nonlocal y
        c.setFont("Helvetica-Bold" if bold else "Helvetica", 10)
        c.drawString(330, y, label)
        c.drawRightString(W - 40, y, rs + m(val))
        y -= 15

    row(f"{tpl.subtotal_label}:", inv["taxable_total"])
    rates = sorted({it["gst_rate"] for it in inv["items"]})
    if inv["igst"]:
        if len(rates) == 1:
            row(f"IGST @ {rates[0]:g}%:", inv["igst"])
        else:
            row("IGST:", inv["igst"])
    else:
        if inv["cgst"] or inv["sgst"]:
            row("CGST:", inv["cgst"])
            row("SGST:", inv["sgst"])
    if inv["round_off"]:
        row("Round Off:", inv["round_off"])
    row(f"{tpl.total_label}:", inv["grand_total"], bold=True)
    y -= 8
    c.setFont("Helvetica-Oblique", 9)
    c.drawString(40, y, f"Amount in Words: {inv['amount_in_words']}")
    y -= 40
    c.setFont("Helvetica", 9)
    c.drawString(40, y, "Bank: Fictional Bank of Bharat, A/c 0000 1111 2222")
    c.drawRightString(W - 40, y, f"For {sup['name']}")
    y -= 30
    c.drawRightString(W - 40, y, "Authorised Signatory")
    c.setFont("Helvetica", 7)
    c.drawString(40, 30, "Synthetic document generated for testing. Not a real invoice.")
    c.save()


def render_po_pdf(path: Path, po: dict) -> None:
    c = canvas.Canvas(str(path), pagesize=A4)
    y = H - 50
    c.setFont("Helvetica-Bold", 14)
    c.drawCentredString(W / 2, y, "PURCHASE ORDER")
    y -= 28
    c.setFont("Helvetica-Bold", 13)
    c.drawString(40, y, po["buyer"]["name"])
    y -= 15
    c.setFont("Helvetica", 9.5)
    c.drawString(40, y, po["buyer"]["address"])
    y -= 13
    c.drawString(40, y, f"GSTIN: {po['buyer']['gstin']}")
    y -= 22
    c.setFont("Helvetica", 10)
    c.drawString(40, y, f"PO Number: {po['po_number']}")
    c.drawString(330, y, f"PO Date: {date.fromisoformat(po['po_date']).strftime('%d-%m-%Y')}")
    y -= 20
    c.setFont("Helvetica-Bold", 10)
    c.drawString(40, y, "Vendor:")
    y -= 14
    c.setFont("Helvetica", 10)
    c.drawString(40, y, po["vendor"]["name"])
    y -= 13
    c.drawString(40, y, f"GSTIN: {po['vendor']['gstin']}")
    y -= 24
    cols = [("S.No", 40), ("Description", 70), ("HSN", 260), ("Qty", 325), ("Unit", 370),
            ("Rate", 410), ("GST %", 470), ("Amount", 515)]
    c.setFont("Helvetica-Bold", 9)
    for name, x in cols:
        c.drawString(x, y, name)
    y -= 16
    c.setFont("Helvetica", 9)
    for n, it in enumerate(po["items"], 1):
        vals = [str(n), it["description"], it["hsn"], f"{it['qty']:.0f}", it["unit"],
                fmt_indian(it["rate"]), f"{it['gst_rate']:g}%", fmt_indian(it["taxable_value"])]
        for v, (_, x) in zip(vals, cols):
            c.drawString(x, y, v)
        y -= 15
    y -= 8
    c.setFont("Helvetica-Bold", 10)
    c.drawString(330, y, "Total (before tax):")
    c.drawRightString(W - 40, y, fmt_indian(po["taxable_total"]))
    c.setFont("Helvetica", 7)
    c.drawString(40, 30, "Synthetic document generated for testing.")
    c.save()


# ---------------------------------------------------------------- images
def _font(size: int, bold: bool = False):
    names = ["DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf"]
    for n in names:
        for base in ("/usr/share/fonts/truetype/dejavu/", ""):
            try:
                return ImageFont.truetype(base + n, size)
            except OSError:
                continue
    return ImageFont.load_default(size)


def degrade(img: Image.Image, rng: random.Random, strength: float = 1.0) -> Image.Image:
    """Make a clean render look like a phone scan / office scanner output."""
    g = img.convert("L")
    angle = rng.uniform(-1.6, 1.6) * strength
    g = g.rotate(angle, resample=Image.BICUBIC, expand=True, fillcolor=255)
    g = g.filter(ImageFilter.GaussianBlur(radius=0.6 * strength))
    # paper tone + speckle noise
    import numpy as np

    arr = np.asarray(g, dtype=np.int16)
    noise = np.random.default_rng(rng.randint(0, 10**6)).integers(-18, 18, arr.shape, dtype=np.int16)
    arr = np.clip(arr * 0.93 + 10 + noise * strength, 0, 255).astype(np.uint8)
    g = Image.fromarray(arr, "L")
    buf = io.BytesIO()
    g.save(buf, "JPEG", quality=int(70 - 15 * strength))
    return Image.open(io.BytesIO(buf.getvalue())).convert("L")


def pdf_to_image(pdf: Path, dpi: int = 200) -> Image.Image:
    doc = pdfium.PdfDocument(str(pdf))
    page = doc[0]
    img = page.render(scale=dpi / 72).to_pil()
    doc.close()
    return img


def render_pan(path: Path, truth: dict, rng: random.Random) -> None:
    img = Image.new("RGB", (1012, 638), (226, 236, 246))
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, 1011, 70], fill=(40, 70, 130))
    d.text((30, 18), "PAN CARD  (SPECIMEN)", font=_font(32, True), fill="white")
    d.text((40, 110), "Name", font=_font(22), fill=(60, 60, 60))
    d.text((40, 140), truth["name"].upper(), font=_font(34, True), fill="black")
    d.text((40, 205), "Father's Name", font=_font(22), fill=(60, 60, 60))
    d.text((40, 235), truth["father_name"].upper(), font=_font(34, True), fill="black")
    d.text((40, 300), "Date of Birth", font=_font(22), fill=(60, 60, 60))
    dob = date.fromisoformat(truth["date_of_birth"]).strftime("%d/%m/%Y")
    d.text((40, 330), dob, font=_font(34, True), fill="black")
    d.text((40, 400), "Permanent Account Number", font=_font(22), fill=(60, 60, 60))
    d.text((40, 432), truth["pan"], font=_font(46, True), fill="black")
    d.rectangle([780, 110, 960, 330], outline=(90, 90, 90), width=3)
    d.text((812, 205), "PHOTO", font=_font(28), fill=(120, 120, 120))
    d.text((40, 560), "SYNTHETIC TEST DATA - NOT A VALID DOCUMENT", font=_font(20), fill=(170, 30, 30))
    degrade(img, rng, 0.8).save(path, "JPEG", quality=80)


def render_cheque(path: Path, truth: dict, rng: random.Random) -> None:
    img = Image.new("RGB", (1400, 640), (246, 242, 230))
    d = ImageDraw.Draw(img)
    d.text((40, 30), truth["bank_name"].upper(), font=_font(40, True), fill=(20, 50, 110))
    d.text((40, 90), "Branch: Main Branch   IFSC: " + truth["ifsc"], font=_font(28), fill="black")
    d.text((1000, 40), "Date ____________", font=_font(28), fill="black")
    d.text((40, 180), "Pay ______________________________________________", font=_font(28), fill="black")
    d.text((40, 250), "Rupees ___________________________________________", font=_font(28), fill="black")
    d.text((40, 330), "A/c No. " + truth["account_no"], font=_font(32, True), fill="black")
    d.text((40, 400), truth["account_holder"].upper(), font=_font(30, True), fill="black")
    d.text((900, 470), "Authorised Signatory", font=_font(24), fill="black")
    d.text((40, 560), "SPECIMEN - SYNTHETIC TEST DATA", font=_font(22), fill=(170, 30, 30))
    over = Image.new("RGBA", img.size, (0, 0, 0, 0))
    od = ImageDraw.Draw(over)
    od.text((380, 230), "CANCELLED", font=_font(120, True), fill=(200, 30, 30, 110))
    over = over.rotate(12, resample=Image.BICUBIC)
    img = Image.alpha_composite(img.convert("RGBA"), over).convert("RGB")
    degrade(img, rng, 0.7).save(path, "JPEG", quality=80)


# ---------------------------------------------------------------- email
def write_eml(path: Path, vendor_name: str, inv_no: str, attachment: Path) -> dict:
    slug = "".join(ch for ch in vendor_name.lower() if ch.isalnum())[:18]
    msg = EmailMessage()
    meta = {
        "from": f"accounts@{slug}.example",
        "to": "ap@rasoifoods.example",
        "subject": f"Invoice {inv_no} from {vendor_name}",
    }
    msg["From"] = meta["from"]
    msg["To"] = meta["to"]
    msg["Subject"] = meta["subject"]
    msg["Date"] = "Mon, 01 Dec 2026 10:15:00 +0530"
    msg.set_content(
        f"Dear Sir/Madam,\n\nPlease find attached invoice {inv_no}. "
        "Kindly process the payment as per agreed terms.\n\nRegards,\nAccounts Team\n"
    )
    ctype = ("application", "pdf") if attachment.suffix == ".pdf" else ("image", "jpeg")
    msg.add_attachment(attachment.read_bytes(), maintype=ctype[0], subtype=ctype[1],
                       filename=attachment.name)
    path.write_bytes(bytes(msg))
    return meta


# ---------------------------------------------------------------- driver
NAMES = ["Rakesh Kumar Verma", "Sunita Devi Sharma", "Mohammed Arif Khan", "Priya Nair",
         "Harpreet Singh Gill", "Anjali Deshmukh", "Venkatesh Iyer", "Farah Siddiqui"]
FATHERS = ["Ram Prasad Verma", "Om Prakash Sharma", "Abdul Rashid Khan", "Gopinath Nair",
           "Gurdev Singh Gill", "Vasant Deshmukh", "Subramaniam Iyer", "Iqbal Siddiqui"]
BANKS = [("Bharat Co-operative Bank", "BHCB"), ("Sahyadri Urban Bank", "SHUB"),
         ("Gangetic Gramin Bank", "GGGB"), ("Konkan Mercantile Bank", "KNMB")]


def make_pan(rng: random.Random, entity: str = "P", surname: str = "K") -> str:
    letters = "ABCDEFGHJKLMNPQRSTUVWXYZ"
    return ("".join(rng.choice(letters) for _ in range(3)) + entity + surname[0].upper()
            + f"{rng.randint(1000, 9999)}" + rng.choice(letters))


def generate(out: Path, seed: int = 7) -> list[Doc]:
    if out.exists():
        shutil.rmtree(out)
    (out / "docs").mkdir(parents=True)
    (out / "truth").mkdir()
    docs: list[Doc] = []

    def add_invoice(split, tpl_key, vendor, kind, anomaly, rng, idx, po=None, inv_no=None):
        tpl = TEMPLATES[tpl_key]
        prefix = {"A": "INV/26-27/", "B": "SG-", "C": "B", "D": "DN/"}[tpl_key]
        inv_no = inv_no or f"{prefix}{rng.randint(100, 9999)}"
        po_items = None
        if po:
            po_items = [{k: v for k, v in it.items() if k != "taxable_value"} for it in po["items"]]
        inv = build_invoice(rng, inv_no, vendor, tpl, anomaly, po_items)
        if po:
            inv["po_number"] = po["po_number"]
        doc_id = f"{split[:3]}-inv-{idx:03d}"
        pdf = out / "docs" / f"{doc_id}.pdf"
        render_invoice_pdf(pdf, inv, tpl)
        if kind in ("image", "pdf-scan"):
            img = degrade(pdf_to_image(pdf, 200), rng)
            pdf.unlink()
            if kind == "image":
                pdf = out / "docs" / f"{doc_id}.jpg"
                img.save(pdf, "JPEG", quality=82)
            else:
                img.save(pdf, "PDF", resolution=200)
        expected = []
        if anomaly == "tax_type_mismatch":
            expected = ["tax_type_mismatch"]
        elif anomaly:
            expected = [anomaly]
        d = Doc(doc_id, "invoice", split, kind, tpl_key, inv, expected, pdf.name)
        docs.append(d)
        return d

    plan_rng = random.Random(seed)
    idx = 0
    # ---- invoices: dev (templates A-C) and held-out (template D + fresh seed)
    for split, tpls, vendors, n, s in (
        ("dev", "ABC", VENDORS, 42, seed),
        ("heldout", "ABCD", VENDORS[:4] + HELDOUT_VENDORS, 30, seed + 1000),
    ):
        rng = random.Random(s)
        for i in range(n):
            tpl_key = tpls[i % len(tpls)] if split == "dev" else ("D" if i % 2 == 0 else tpls[i % 3])
            vendor = vendors[i % len(vendors)]
            kind = ["pdf-text", "pdf-text", "image", "pdf-scan"][i % 4]
            anomaly = None
            if i % 5 in (1, 3):  # spread defects over templates and source kinds
                anomaly = ANOMALIES[(i // 2) % 7]  # PO variance + duplicate are made below
            idx += 1
            add_invoice(split, tpl_key, vendor, kind, anomaly, rng, idx)

    # ---- purchase orders with matching invoices (3-way match), some with price variance
    po_rng = random.Random(seed + 7)
    for j in range(12):
        split = "dev" if j < 8 else "heldout"
        vendor = VENDORS[j % len(VENDORS)]
        picks = po_rng.sample(CATALOG, po_rng.randint(2, 4))
        items = []
        for desc, hsn, unit, gst, (lo, hi) in picks:
            qty = float(po_rng.choice([10, 20, 25, 50, 100])) if unit not in ("Trip", "Job") else 1.0
            rate = round(po_rng.uniform(lo, hi), 2)
            items.append({"description": desc, "hsn": hsn, "qty": qty, "unit": unit, "rate": rate,
                          "gst_rate": gst, "taxable_value": round(qty * rate, 2)})
        po = {
            "po_number": f"RF/PO/{2026}/{300 + j}",
            "po_date": (RECEIVED_ON - timedelta(days=po_rng.randint(40, 120))).isoformat(),
            "buyer": party(BUYER), "vendor": party(vendor), "items": items,
            "taxable_total": round(sum(i["taxable_value"] for i in items), 2),
        }
        po_id = f"{split[:3]}-po-{j + 1:03d}"
        render_po_pdf(out / "docs" / f"{po_id}.pdf", po)
        docs.append(Doc(po_id, "purchase_order", split, "pdf-text", "PO", po, [], f"{po_id}.pdf"))
        idx += 1
        anomaly = "po_price_variance" if j % 3 == 0 else None
        tpl_key = "ABCD"[j % 4] if split == "heldout" else "ABC"[j % 3]
        kind = "pdf-text" if j % 2 == 0 else "pdf-scan"
        add_invoice(split, tpl_key, vendor, kind, anomaly, po_rng, idx, po=po)

    # ---- duplicates: re-send two existing invoices under a new file name
    for src in [d for d in docs if d.doc_type == "invoice" and not d.expected_issues][:3]:
        idx += 1
        dup_id = f"{src.split[:3]}-inv-{idx:03d}"
        suffix = Path(src.file).suffix
        shutil.copy(out / "docs" / src.file, out / "docs" / f"{dup_id}{suffix}")
        docs.append(Doc(dup_id, "invoice", src.split, src.source_kind, src.template,
                        json.loads(json.dumps(src.truth)), ["duplicate"], f"{dup_id}{suffix}"))

    # ---- KYC: PAN cards and cancelled cheques (vendor onboarding)
    kyc_rng = random.Random(seed + 99)
    for k in range(8):
        split = "dev" if k < 5 else "heldout"
        surname = NAMES[k].split()[-1]
        pan = make_pan(kyc_rng, "P", surname)
        dob = date(kyc_rng.randint(1965, 1998), kyc_rng.randint(1, 12), kyc_rng.randint(1, 28))
        truth = {"pan": pan, "name": NAMES[k], "father_name": FATHERS[k], "date_of_birth": dob.isoformat()}
        did = f"{split[:3]}-pan-{k + 1:03d}"
        render_pan(out / "docs" / f"{did}.jpg", truth, kyc_rng)
        docs.append(Doc(did, "pan_card", split, "image", "PAN", truth, [], f"{did}.jpg"))

        bank, code = BANKS[k % len(BANKS)]
        ifsc = f"{code}0{kyc_rng.randint(100000, 999999)}"
        acct = "".join(str(kyc_rng.randint(0, 9)) for _ in range(kyc_rng.choice([11, 12, 14])))
        truth = {"bank_name": bank, "ifsc": ifsc, "account_no": acct, "account_holder": VENDORS[k][0]}
        did = f"{split[:3]}-chq-{k + 1:03d}"
        render_cheque(out / "docs" / f"{did}.jpg", truth, kyc_rng)
        docs.append(Doc(did, "cancelled_cheque", split, "image", "CHQ", truth, [], f"{did}.jpg"))

    # ---- emails: wrap a few invoices as .eml with the file attached
    inv_docs = [d for d in docs if d.doc_type == "invoice" and "duplicate" not in d.expected_issues]
    for src in plan_rng.sample(inv_docs, 10):
        eml = out / "docs" / f"{src.doc_id}.eml"
        meta = write_eml(eml, src.truth["supplier"]["name"], src.truth["invoice_no"], out / "docs" / src.file)
        (out / "docs" / src.file).unlink()
        src.file = eml.name
        src.email_of = json.dumps(meta)
        src.source_kind = "email+" + src.source_kind

    with open(out / "manifest.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["doc_id", "file", "doc_type", "split", "source_kind", "template", "expected_issues"])
        for d in docs:
            w.writerow([d.doc_id, d.file, d.doc_type, d.split, d.source_kind, d.template,
                        ";".join(d.expected_issues)])
            (out / "truth" / f"{d.doc_id}.json").write_text(json.dumps({
                "doc_id": d.doc_id, "doc_type": d.doc_type, "split": d.split,
                "source_kind": d.source_kind, "template": d.template, "file": d.file,
                "expected_issues": d.expected_issues, "fields": d.truth,
            }, indent=2))
    return docs


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="data/corpus")
    ap.add_argument("--seed", type=int, default=7)
    a = ap.parse_args()
    ds = generate(Path(a.out), a.seed)
    from collections import Counter

    print(f"{len(ds)} documents ->", a.out)
    print(Counter((d.split, d.doc_type) for d in ds))
    print(Counter(i for d in ds for i in d.expected_issues))
    # keep gstin_check_char imported for doctest-style sanity
    assert gstin_check_char("27AAPFU0939F1Z") == "V"
