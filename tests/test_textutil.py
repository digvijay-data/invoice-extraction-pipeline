from datetime import date

from invoiceflow.textutil import last_amount, parse_amount, parse_date, repair_gstin, repair_pan, state_code_from_text


def test_amounts_in_every_format():
    assert parse_amount("Rs. 1,25,430.50") == 125430.5
    assert parse_amount("125,430.50") == 125430.5
    assert parse_amount("-0.29") == -0.29
    assert last_amount("Grand Total: Rs. 44,663.00") == 44663.0


def test_dates():
    assert parse_date("29-01-2026") == date(2026, 1, 29)
    assert parse_date("29 May 2026") == date(2026, 5, 29)
    assert parse_date("12.06.2026") == date(2026, 6, 12)
    assert parse_date("2026-06-12") == date(2026, 6, 12)
    assert parse_date("31-02-2026") is None


def test_gstin_ocr_repair_only_when_checksum_agrees():
    assert repair_gstin("O9AAKCR2093E1Z8") == ("09AAKCR2093E1Z8", True)
    # a wrong check character is a real defect and must not be "repaired"
    g, repaired = repair_gstin("29AAJFK3310B1ZX")
    assert g == "29AAJFK3310B1ZX" and not repaired


def test_pan_repair_and_state():
    assert repair_pan("ABCPK12B4Z") == "ABCPK1284Z"
    assert state_code_from_text("09-Uttar Pradesh") == "09"
    assert state_code_from_text("Uttar Pradesh (09)") == "09"
    assert state_code_from_text("Maharashtra") == "27"
