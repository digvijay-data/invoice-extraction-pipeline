import json
from types import SimpleNamespace

import pytest
from conftest import OWN, SAMPLES, TODAY, needs_tesseract
from fastapi.testclient import TestClient

from invoiceflow.extract import llm
from invoiceflow.pipeline import Settings, run_paths
from invoiceflow.schema import DocType


def test_digital_pdfs_end_to_end():
    paths = [SAMPLES / f for f in ("dev-inv-001.pdf", "dev-inv-085.pdf", "dev-inv-073.pdf", "dev-po-001.pdf",
                                   "dev-inv-002.pdf")]
    r = run_paths(paths, Settings(use_llm=False, own_gstins=[OWN], today=TODAY))
    by = {d.source_file: d for d in r.documents}
    assert by["dev-inv-001.pdf"].status == "auto_approved"
    assert by["dev-inv-085.pdf"].status == "rejected"  # duplicate of 001
    assert "po_price_variance" in {i.rule for i in by["dev-inv-073.pdf"].issues}
    assert by["dev-po-001.pdf"].doc_type == DocType.PURCHASE_ORDER
    assert "bad_gstin_checksum" in {i.rule for i in by["dev-inv-002.pdf"].issues}
    assert r.llm_calls == 0


@needs_tesseract
def test_scans_photos_and_email():
    paths = [SAMPLES / f for f in ("dev-inv-003.jpg", "dev-inv-010.eml", "dev-pan-001.jpg")]
    r = run_paths(paths, Settings(use_llm=False, own_gstins=[OWN], today=TODAY))
    by = {d.source_file.split("::")[0]: d for d in r.documents}
    assert by["dev-inv-003.jpg"].source_kind == "image" and by["dev-inv-003.jpg"].status == "auto_approved"
    assert by["dev-inv-010.eml"].email_meta["subject"].startswith("Invoice")
    assert by["dev-pan-001.jpg"].doc_type == DocType.PAN_CARD


class FakeMessages:
    def __init__(self, payload):
        self.payload = payload
        self.kwargs = None

    def create(self, **kwargs):
        self.kwargs = kwargs
        return SimpleNamespace(stop_reason="end_turn",
                               content=[SimpleNamespace(type="text", text=json.dumps(self.payload))])


def test_llm_extractor_with_stub_client():
    payload = {"fields": {"pan": "ABCPV1234Z", "name": "Ravi Verma", "father_name": None,
                          "date_of_birth": "1990-01-01"}, "uncertain_fields": ["father_name"]}
    msgs = FakeMessages(payload)
    client = SimpleNamespace(beta=SimpleNamespace(messages=msgs))
    data, conf = llm.extract(DocType.PAN_CARD, b"", "image/jpeg", [], "OCR TEXT", client=client)
    assert data["pan"] == "ABCPV1234Z" and conf["father_name"] < conf["pan"]
    schema = msgs.kwargs["output_config"]["format"]["schema"]
    assert schema["additionalProperties"] is False
    assert msgs.kwargs["model"] == llm.MODEL


def test_output_schema_is_strict_everywhere():
    def walk(s):
        if isinstance(s, dict):
            if "properties" in s:
                assert s["additionalProperties"] is False
                assert set(s["required"]) == set(s["properties"])
                assert "inferred" not in s["properties"]
            assert "default" not in s
            for v in s.values():
                walk(v)
        elif isinstance(s, list):
            for v in s:
                walk(v)

    for dt in (DocType.INVOICE, DocType.PURCHASE_ORDER, DocType.PAN_CARD, DocType.CHEQUE):
        walk(llm.output_schema(dt))


@pytest.fixture
def api():
    from api.main import app

    return TestClient(app)


def test_api_extract_and_tally(api):
    assert api.get("/health").json()["status"] == "ok"
    pdf = (SAMPLES / "dev-inv-001.pdf").read_bytes()
    r = api.post("/extract", files=[("files", ("dev-inv-001.pdf", pdf, "application/pdf"))])
    assert r.status_code == 200
    doc = r.json()["documents"][0]
    assert doc["doc_type"] == "invoice" and doc["fields"]["invoice_no"]
    bad = api.post("/extract", files=[("files", ("notes.txt", b"hello", "text/plain"))])
    assert bad.status_code == 415
