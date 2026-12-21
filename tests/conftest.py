import shutil
from datetime import date
from pathlib import Path

import pytest

from invoiceflow.gst import make_gstin
from invoiceflow.schema import Invoice, LineItem, Party

ROOT = Path(__file__).resolve().parents[1]
SAMPLES = ROOT / "data" / "samples"
OWN = "09AAKCR2093E1Z8"
TODAY = date(2026, 12, 1)

needs_tesseract = pytest.mark.skipif(shutil.which("tesseract") is None, reason="tesseract not installed")


def make_invoice(intra: bool = False, **over) -> Invoice:
    sup_state = "09" if intra else "29"
    items = [
        LineItem(description="Turmeric Powder Premium", hsn="09103030", qty=10, unit="Kg", rate=200.0,
                 taxable_value=2000.0, gst_rate=5.0),
        LineItem(description="Corrugated Box 5-ply", hsn="48191010", qty=100, unit="Nos", rate=25.5,
                 taxable_value=2550.0, gst_rate=18.0),
    ]
    tax = 2000 * 0.05 + 2550 * 0.18  # 559.00
    inv = Invoice(
        invoice_no="INV/26-27/101", invoice_date=date(2026, 10, 5),
        supplier=Party(name="Kaveri Spices and Masala Co", gstin=make_gstin(sup_state, "AAJFK3310B")),
        buyer=Party(name="Rasoi Foods Pvt Ltd", gstin=OWN), place_of_supply="09", items=items,
        taxable_total=4550.0, cgst=tax / 2 if intra else 0.0, sgst=tax / 2 if intra else 0.0,
        igst=0.0 if intra else tax, round_off=0.0, grand_total=5109.0,
        amount_in_words="Rupees Five Thousand One Hundred Nine Only",
    )
    return inv.model_copy(update=over)
