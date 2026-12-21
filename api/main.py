"""REST API so n8n / Make / Zapier (or an ERP) can push documents in and pull results.

    uvicorn api.main:app --port 8000

POST /extract           multipart files[] -> documents with fields, issues, status
POST /export/tally      same input -> TallyPrime XML of the auto-approved invoices
POST /export/excel      same input -> .xlsx workbook
GET  /health
"""

from __future__ import annotations

import json
import os

from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.responses import Response

from invoiceflow import ingest
from invoiceflow.export.erp import to_json
from invoiceflow.export.excel import to_excel
from invoiceflow.export.tally import to_tally_xml
from invoiceflow.extract import llm
from invoiceflow.pipeline import Settings, run_items
from invoiceflow.schema import DocType

app = FastAPI(title="InvoiceFlow", version="1.0.0",
              description="Invoice, PO and vendor-KYC extraction with GST validation")

OWN_GSTINS = [g for g in os.getenv("INVOICEFLOW_OWN_GSTINS", "").split(",") if g]
MAX_BYTES = 15 * 1024 * 1024


async def _run(files: list[UploadFile]):
    items = []
    for f in files:
        data = await f.read()
        if len(data) > MAX_BYTES:
            raise HTTPException(413, f"{f.filename} is larger than 15 MB")
        try:
            items.extend(ingest.load_bytes(f.filename or "upload", data))
        except ValueError as exc:
            raise HTTPException(415, str(exc)) from exc
    return run_items(items, Settings(own_gstins=OWN_GSTINS))


@app.get("/health")
def health():
    from invoiceflow import ocr

    return {"status": "ok", "ocr": ocr.available(), "vision_llm": llm.available()}


@app.post("/extract")
async def extract(files: list[UploadFile] = File(...)):
    result = await _run(files)
    return {"seconds": result.seconds, "llm_calls": result.llm_calls, "status": result.by_status(),
            "documents": json.loads(to_json(result.documents)), "po_matches": result.po_matches}


@app.post("/export/tally")
async def export_tally(files: list[UploadFile] = File(...)):
    result = await _run(files)
    inv = [d.model_for() for d in result.documents
           if d.doc_type == DocType.INVOICE and d.status == "auto_approved"]
    return Response(to_tally_xml(inv), media_type="application/xml")


@app.post("/export/excel")
async def export_excel(files: list[UploadFile] = File(...)):
    result = await _run(files)
    return Response(to_excel(result.documents, result.po_matches),
                    media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": "attachment; filename=extraction_results.xlsx"})
