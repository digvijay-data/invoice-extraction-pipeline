from datetime import date

from conftest import OWN, TODAY, make_invoice

from invoiceflow.schema import Cheque, PanCard
from invoiceflow.validate import validate_cheque, validate_invoice, validate_pan_card

CTX = {"today": TODAY, "own_gstins": [OWN]}


def rules(inv):
    return {i.rule for i in validate_invoice(inv, CTX) if i.severity == "error"}


def test_clean_invoice_passes():
    assert rules(make_invoice()) == set()
    assert rules(make_invoice(intra=True)) == set()


def test_tax_type_mismatch_both_ways():
    inter = make_invoice()
    assert "tax_type_mismatch" in rules(inter.model_copy(update={"igst": 0.0, "cgst": 279.5, "sgst": 279.5}))
    intra = make_invoice(intra=True)
    assert "tax_type_mismatch" in rules(intra.model_copy(update={"igst": 559.0, "cgst": 0.0, "sgst": 0.0}))


def test_line_math_and_totals():
    inv = make_invoice()
    bad_line = inv.model_copy(deep=True)
    bad_line.items[0].taxable_value = 2100.0
    assert "line_math_error" in rules(bad_line)
    assert "total_mismatch" in rules(inv.model_copy(update={"grand_total": 6109.0}))


def test_rounding_of_rate_is_tolerated():
    inv = make_invoice()
    inv.items[1].rate = 25.4999  # printed 25.50 x 100 = 2550.00
    assert rules(inv) == set()


def test_slab_date_and_words():
    inv = make_invoice()
    inv.items[0].gst_rate = 12.0
    assert "invalid_gst_slab" in rules(inv)
    assert "future_date" in rules(make_invoice(invoice_date=date(2027, 1, 5)))
    assert "words_mismatch" in rules(make_invoice(amount_in_words="Rupees Six Thousand Only"))


def test_gstin_and_buyer_checks():
    inv = make_invoice()
    inv.supplier.gstin = inv.supplier.gstin[:-1] + ("A" if inv.supplier.gstin[-1] != "A" else "B")
    assert "bad_gstin_checksum" in rules(inv)
    other = make_invoice()
    other.buyer.gstin = "27AAPFU0939F1ZV"
    assert "wrong_buyer" in rules(other)


def test_kyc_rules():
    assert validate_pan_card(PanCard(pan="ABCPV1234Z", name="Ravi Verma", date_of_birth=date(1990, 1, 1))) == []
    warn = validate_pan_card(PanCard(pan="ABCPK1234Z", name="Ravi Verma", date_of_birth=date(1990, 1, 1)))
    assert [w.rule for w in warn] == ["pan_name_initial"]
    errs = {i.rule for i in validate_cheque(Cheque(ifsc="HDFC1234567", account_no="12AB"))}
    assert {"invalid_ifsc", "invalid_account"} <= errs
