from datetime import date

from invoiceflow.gst import (
    amount_in_words,
    gstin_check_char,
    make_gstin,
    valid_slabs,
    validate_gstin,
    validate_hsn,
    validate_ifsc,
    validate_pan,
)


def test_known_gstin_checksum():
    assert gstin_check_char("27AAPFU0939F1Z") == "V"
    assert validate_gstin("27AAPFU0939F1ZV") == (True, "ok")


def test_gstin_failures():
    assert validate_gstin("27AAPFU0939F1ZX")[1] == "checksum mismatch"
    assert validate_gstin("99AAPFU0939F1ZV")[1].startswith("unknown state")
    assert validate_gstin("27AAPFU0939F1Z")[1] == "bad format"
    assert validate_gstin(None)[1] == "missing"


def test_make_gstin_roundtrip():
    g = make_gstin("09", "AAKCR2093E")
    assert validate_gstin(g)[0]


def test_pan_entity():
    assert validate_pan("ABCPK1234Z") == (True, "Individual")
    assert validate_pan("ABCCK1234Z") == (True, "Company")
    assert not validate_pan("ABCXK1234Z")[0]


def test_ifsc_and_hsn():
    assert validate_ifsc("HDFC0001234")
    assert not validate_ifsc("HDFC1001234")
    assert validate_hsn("998912") == (True, "SAC")
    assert validate_hsn("48191010") == (True, "HSN")
    assert not validate_hsn("481")[0]


def test_amount_in_words_indian_system():
    assert amount_in_words(125430.5) == (
        "Rupees One Lakh Twenty Five Thousand Four Hundred Thirty and Fifty Paise Only")
    assert amount_in_words(10_000_000) == "Rupees One Crore Only"


def test_gst_two_point_zero_slabs():
    assert 12.0 not in valid_slabs(date(2026, 1, 1))
    assert 40.0 in valid_slabs(date(2026, 1, 1))
    assert 12.0 in valid_slabs(date(2025, 6, 1))
