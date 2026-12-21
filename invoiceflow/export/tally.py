"""TallyPrime XML import (Gateway of Tally > Import > Transactions).

Each approved invoice becomes a Purchase voucher in accounting-invoice mode:
  * party ledger credited with the invoice total, with a New Ref bill allocation
    so the payable shows up in the supplier's outstanding bills
  * one purchase ledger per GST rate debited with the taxable value
  * Input CGST / SGST / IGST ledgers debited with the tax
  * a Round Off ledger for the rounding line

Tally's sign convention: debit lines carry ISDEEMEDPOSITIVE=Yes and a negative
AMOUNT, credit lines ISDEEMEDPOSITIVE=No and a positive AMOUNT. The lines of a
voucher must sum to zero; `voucher_balances()` checks that before export.
Ledger names are configurable to match the company's chart of accounts.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from collections import defaultdict
from dataclasses import dataclass

from ..gst import STATE_CODES
from ..schema import Invoice


@dataclass
class LedgerMap:
    purchase: str = "Purchase GST {rate}%"
    cgst: str = "Input CGST"
    sgst: str = "Input SGST"
    igst: str = "Input IGST"
    round_off: str = "Round Off"


def _amt(x: float) -> str:
    return f"{x:.2f}"


def voucher_lines(inv: Invoice, ledgers: LedgerMap) -> list[tuple[str, float]]:
    """(ledger, signed amount) with debit negative, credit positive."""
    lines: list[tuple[str, float]] = []
    by_rate: dict[float, float] = defaultdict(float)
    for it in inv.items:
        by_rate[it.gst_rate or 0.0] += it.taxable_value or 0.0
    for rate, value in sorted(by_rate.items()):
        lines.append((ledgers.purchase.format(rate=f"{rate:g}"), -round(value, 2)))
    for name, val in ((ledgers.cgst, inv.cgst), (ledgers.sgst, inv.sgst), (ledgers.igst, inv.igst)):
        if val:
            lines.append((name, -round(val, 2)))
    if inv.round_off:
        lines.append((ledgers.round_off, -round(inv.round_off, 2)))
    lines.insert(0, (inv.supplier.name or "Unknown Supplier", round(inv.grand_total or 0.0, 2)))
    return lines


def voucher_balances(inv: Invoice, ledgers: LedgerMap | None = None) -> bool:
    return abs(sum(a for _, a in voucher_lines(inv, ledgers or LedgerMap()))) < 0.01


def to_tally_xml(invoices: list[Invoice], company: str = "", ledgers: LedgerMap | None = None) -> str:
    ledgers = ledgers or LedgerMap()
    env = ET.Element("ENVELOPE")
    header = ET.SubElement(env, "HEADER")
    ET.SubElement(header, "TALLYREQUEST").text = "Import Data"
    body = ET.SubElement(ET.SubElement(env, "BODY"), "IMPORTDATA")
    desc = ET.SubElement(body, "REQUESTDESC")
    ET.SubElement(desc, "REPORTNAME").text = "Vouchers"
    if company:
        ET.SubElement(ET.SubElement(desc, "STATICVARIABLES"), "SVCURRENTCOMPANY").text = company
    data = ET.SubElement(body, "REQUESTDATA")
    for inv in invoices:
        msg = ET.SubElement(data, "TALLYMESSAGE", {"xmlns:UDF": "TallyUDF"})
        v = ET.SubElement(msg, "VOUCHER", {"VCHTYPE": "Purchase", "ACTION": "Create",
                                           "OBJVIEW": "Accounting Voucher View"})
        d = inv.invoice_date.strftime("%Y%m%d") if inv.invoice_date else ""
        ET.SubElement(v, "DATE").text = d
        ET.SubElement(v, "VOUCHERTYPENAME").text = "Purchase"
        ET.SubElement(v, "REFERENCE").text = inv.invoice_no or ""
        ET.SubElement(v, "REFERENCEDATE").text = d
        ET.SubElement(v, "PARTYLEDGERNAME").text = inv.supplier.name or ""
        ET.SubElement(v, "PARTYGSTIN").text = inv.supplier.gstin or ""
        if inv.place_of_supply:
            ET.SubElement(v, "PLACEOFSUPPLY").text = STATE_CODES.get(inv.place_of_supply, inv.place_of_supply)
        ET.SubElement(v, "ISINVOICE").text = "No"
        narration = f"Supplier invoice {inv.invoice_no}"
        if inv.po_number:
            narration += f" against PO {inv.po_number}"
        ET.SubElement(v, "NARRATION").text = narration
        for i, (ledger, amount) in enumerate(voucher_lines(inv, ledgers)):
            le = ET.SubElement(v, "LEDGERENTRIES.LIST")
            ET.SubElement(le, "LEDGERNAME").text = ledger
            ET.SubElement(le, "ISDEEMEDPOSITIVE").text = "Yes" if amount < 0 else "No"
            ET.SubElement(le, "ISPARTYLEDGER").text = "Yes" if i == 0 else "No"
            ET.SubElement(le, "AMOUNT").text = _amt(amount)
            if i == 0:
                bill = ET.SubElement(le, "BILLALLOCATIONS.LIST")
                ET.SubElement(bill, "NAME").text = inv.invoice_no or ""
                ET.SubElement(bill, "BILLTYPE").text = "New Ref"
                ET.SubElement(bill, "AMOUNT").text = _amt(amount)
    ET.indent(env, space="  ")
    return ET.tostring(env, encoding="unicode")
