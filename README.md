# InvoiceFlow: Invoice & Document Data Extraction Pipeline

[![CI](https://github.com/digvijay-data/invoice-extraction-pipeline/actions/workflows/ci.yml/badge.svg)](https://github.com/digvijay-data/invoice-extraction-pipeline/actions/workflows/ci.yml)
[![Live demo](https://img.shields.io/badge/Live%20demo-Streamlit-FF4B4B?logo=streamlit&logoColor=white)](https://invoice-extraction-pipeline.streamlit.app)
![Python](https://img.shields.io/badge/python-3.12%20%7C%203.13-3776AB?logo=python&logoColor=white)
![OCR](https://img.shields.io/badge/OCR-Tesseract%205-5C6BC0)
![LLM](https://img.shields.io/badge/vision%20LLM-Claude-D97757)
![License](https://img.shields.io/badge/license-MIT-green)

**Turn supplier invoices, purchase orders and vendor KYC documents (digital PDFs, scans, phone photos and email attachments) into validated, ERP-ready data, with Indian GST checks built in.**

![Demo](docs/screenshots/demo.gif)

---

## The business problem

A mid-sized Indian distributor receives **hundreds of supplier invoices a month** by email, as PDFs, scans or WhatsApp photos. An accounts executive types each one into Tally or the ERP: invoice number, GSTIN, every line item, HSN code, CGST/SGST/IGST. That costs **3 to 5 minutes per invoice**, and the typing is the easy part. The expensive mistakes are the ones nobody checks:

- a supplier GSTIN with a typo, so **input tax credit (ITC) is lost** at GSTR-2B reconciliation
- **IGST charged on an intra-state purchase**, or CGST+SGST on an inter-state one
- line items that do not multiply out, totals that do not add up, amount-in-words that disagrees with the figure
- **12% or 28% GST after the GST 2.0 rate change** (22 Sep 2025)
- a supplier billing more than the **purchase-order rate**, or **the same invoice sent twice**

## How InvoiceFlow solves it

| Step | What happens |
|---|---|
| **1. Ingest** | Digital PDFs are read from the text layer (instant). Scans and photos are cleaned, deskewed and OCR'd with Tesseract. `.eml` emails are unpacked and every attachment keeps its sender and subject. |
| **2. Classify + extract** | A keyword classifier routes each page (tax invoice, purchase order, PAN card, cancelled cheque). A **layout-tolerant rule extractor** reads fields by label synonyms and table-column headers, not fixed coordinates, so a new supplier layout usually works on day one. OCR confusions in GSTINs (`O` vs `0`, a stray character) are repaired **only when the GSTIN checksum confirms the repair**. |
| **3. LLM on exceptions only** | Documents the rules cannot clear (missing fields, arithmetic that doesn't reconcile, low OCR confidence) go to a **Claude vision model** with a strict JSON schema. Clean documents never touch the LLM, so cost stays near zero. |
| **4. Validate** | 15+ business rules: GSTIN format + checksum + state code, CGST Rule 46 invoice-number format, intra vs inter-state tax type, GST 2.0 slabs by invoice date, HSN/SAC format, line maths, subtotal, tax and grand-total maths, amount-in-words, future/stale dates, buyer GSTIN is ours, PAN and IFSC formats. |
| **5. Match** | Invoice-to-PO matching (rate variance > 2%, quantity over PO, items not on the PO) and duplicate detection on supplier GSTIN + normalised invoice number. |
| **6. Route + export** | Clean documents are **auto-approved**; anything with an error goes to a **review queue** where a person sees the scan next to editable fields. Approved data exports to an **Excel workbook**, **TallyPrime XML** (purchase vouchers with bill allocations), **ERP JSON** and a **bills CSV** for Zoho Books / Odoo / SAP B1 import. |

## Results

Measured on a synthetic corpus with ground truth for every field (`data/generate.py`): 115 documents across 4 invoice layouts, digital and scanned PDFs, degraded phone photos, emails, POs, PAN cards and cancelled cheques, with 36 deliberately injected defects. All numbers are from the offline path (OCR + rules, **no LLM**).

| Metric | Dev split | Held-out split | Never-seen corpus (seed 23) |
|---|---|---|---|
| Document-type accuracy | 100% (71) | 100% (44) | 100% (115) |
| **Field accuracy** (exact match) | 99.9% (822 fields) | 100% (520) | **100% (1,342)** |
| **Line items fully correct** (all 6 columns) | 99.5% (211) | 100% (128) | **99.4% (335)** |
| **Defect detection** precision / recall | | | **1.00 / 1.00 (36 of 36)** |
| Clean invoices auto-approved (straight-through) | | | **98%** |

| Input type | Field accuracy | Line items | Time per document |
|---|---|---|---|
| Digital PDF | 100% | 100% | ~0.03 s |
| Scanned PDF | 99.7% | 100% | ~2 s |
| Phone photo / JPG | 100% | 98.4% | ~2 s |
| Email attachment | 100% | 100% | as above |

Defects caught: bad GSTIN checksum 4/4, wrong tax type 5/5, invalid GST slab 5/5, amount-in-words mismatch 5/5, total mismatch 4/4, PO price variance 4/4, line maths 3/3, future date 3/3, duplicate 3/3.

**How the numbers were kept honest**

- The rules were written against the **dev split** (layouts A-C). Layout **D** (different labels, column order, date and number formats) was kept aside as the held-out split.
- The first held-out run scored only **77.4% on line items**: Tesseract read the `Sl` column header as `SI!`, so every row was mis-split. The fix (treat a short unreadable token before the first known column as the serial-number column) is general, not template-specific, but after it the held-out split is no longer untouched.
- So the final check is a **brand-new corpus generated with a different seed** that no rule was tuned on: 100% fields, 99.4% line items, 36/36 defects.
- The remaining misses are genuine OCR misreads, for example a buyer GSTIN read as `O8SAAKCR...` instead of `09AAKCR...`. Those documents are **not** silently passed: the checksum fails and they land in the review queue with the message "could be an OCR misread: check the scan".
- The data is synthetic, so real-world accuracy on messy supplier PDFs will be lower; that is what the LLM fallback and the review queue are for. The **vision LLM path is implemented and unit-tested with a stubbed client but was not benchmarked** (no API key in the build environment).

## Screenshots

**Inputs it handles**: digital invoice, degraded scan, PAN card, cancelled cheque (all synthetic, fictional companies)

![Inputs](docs/screenshots/00_inputs.png)

| Batch overview | Review queue: line maths error on a scanned photo |
|---|---|
| ![Overview](docs/screenshots/01_overview.png) | ![Review](docs/screenshots/02_review_line_math.png) |
| **Review queue: IGST vs CGST+SGST mismatch** | **Review queue: email attachment, totals don't add up** |
| ![Tax type](docs/screenshots/03_review_tax_type.png) | ![Email](docs/screenshots/05_review_email_total.png) |
| **PO match: supplier billed +11.9% over PO rate** | **Export: Tally voucher preview (Dr = Cr)** |
| ![PO](docs/screenshots/06_po_match.png) | ![Export](docs/screenshots/07_export_tally.png) |

![Accuracy](docs/screenshots/08_accuracy.png)

## Architecture

![Architecture](docs/architecture.png)

```mermaid
flowchart LR
    A["PDF / scan / photo / email"] --> B["Ingest<br/>text layer or Tesseract OCR"]
    B --> C["Classify + rule extractor"]
    C -->|clean| D["GST validation rules"]
    C -->|missing fields, maths off, low OCR| L["Claude vision<br/>JSON schema"] --> D
    D --> E["PO match + duplicates"]
    E -->|no errors| F["Auto-approved"]
    E -->|errors| G["Review queue"] -->|approved| F
    F --> H["Excel · TallyPrime XML · ERP JSON / CSV"]
```

## Tech stack

| Layer | Tools |
|---|---|
| Ingestion | pdfplumber (text layer), pypdfium2 (rendering), Pillow + NumPy (clean-up, projection-profile deskew), Python `email` (.eml) |
| OCR | Tesseract 5 (LSTM) via pytesseract |
| Extraction | Rule engine (regex label synonyms, header-driven table parsing, checksum-guided GSTIN repair); Claude vision via the Anthropic SDK with structured JSON-schema output |
| Validation | Pydantic models, GST rule set, invoice-to-PO matcher, duplicate ledger |
| Export | openpyxl (formatted workbook), TallyPrime XML, JSON, CSV |
| Interfaces | Streamlit review desk, FastAPI REST API, CLI, n8n workflow template |
| Quality | pytest (32 tests), ruff, GitHub Actions: tests on 3.12/3.13, **accuracy gate** on a generated corpus, Docker build + API smoke test |

## Quick start

```bash
git clone https://github.com/digvijay-data/invoice-extraction-pipeline.git
cd invoice-extraction-pipeline
sudo apt-get install tesseract-ocr        # macOS: brew install tesseract
pip install -r requirements.txt

# review desk with the 19-document sample inbox
streamlit run app/streamlit_app.py
```

Optional: set `ANTHROPIC_API_KEY` to send exceptions to the vision LLM (the default model is `claude-opus-5-5`; override with `INVOICEFLOW_MODEL`). Everything else runs offline.

### Command line

```bash
python -m invoiceflow run data/samples --out out \
    --own-gstin 09AAKCR2093E1Z8 --company "Rasoi Foods Pvt Ltd" --today 2026-12-01
```

```
19 documents in 19.5s (vision LLM calls: 0)
  auto_approved  9
  needs_review   9
  rejected       1
  [REV] dev-inv-002.pdf          invoice   supplier GSTIN 29AAJFK3310B1ZU: checksum mismatch
  [REV] dev-inv-009.pdf          invoice   line 1: 12% is not a GST rate after 22-Sep-2025 ...
  [REV] dev-inv-073.pdf          invoice   'Kitchen Apron Cotton': rate 229.03 vs PO 204.63 (+11.9%)
  [REJ] dev-inv-085.pdf          invoice   same supplier GSTIN and invoice number as dev-inv-001.pdf
  ...
  wrote excel -> out/extraction_results.xlsx
  wrote tally -> out/tally_purchase_vouchers.xml
  wrote json  -> out/documents.json
  wrote csv   -> out/bills_import.csv
```

### REST API (for n8n, Make, Zapier or an ERP)

```bash
uvicorn api.main:app --port 8000
curl -F "files=@data/samples/dev-inv-001.pdf" -F "files=@data/samples/dev-inv-010.eml" localhost:8000/extract
curl -F "files=@data/samples/dev-inv-001.pdf" localhost:8000/export/tally > vouchers.xml
```

| Endpoint | Returns |
|---|---|
| `POST /extract` | every document with fields, per-field confidence, issues and status, plus PO match tables |
| `POST /export/tally` | TallyPrime XML for the auto-approved invoices |
| `POST /export/excel` | the `.xlsx` workbook |
| `GET /health` | OCR and LLM availability |

Set `INVOICEFLOW_OWN_GSTINS=09AAKCR2093E1Z8,...` so the API flags invoices billed to someone else.

### n8n automation

`integrations/n8n_invoice_inbox.json` is an importable workflow: **AP mailbox (IMAP) → InvoiceFlow `/extract` → auto-approved? → Google Sheet log + TallyPrime (port 9000)**, and anything that needs review goes to a Slack channel with the list of issues. It is a template: the node wiring follows n8n's export format but it has not been run against a live n8n instance, so set your credentials and test it once.

### Importing into TallyPrime

Gateway of Tally → Import → Transactions → choose `tally_purchase_vouchers.xml`. Each invoice becomes a Purchase voucher: the supplier ledger is credited with a **New Ref** bill allocation (so it shows in outstanding payables), one purchase ledger per GST rate is debited, plus Input CGST/SGST/IGST and Round Off. Ledger names are configurable (`LedgerMap`) to match your chart of accounts, and every voucher is checked to balance (Dr = Cr) before export.

### Docker

```bash
docker build -t invoiceflow .
docker run -p 8000:8000 invoiceflow                                          # API
docker run -p 8501:8501 invoiceflow streamlit run app/streamlit_app.py --server.address 0.0.0.0
```

## Reproduce the evaluation

```bash
python data/generate.py --out data/corpus --seed 7     # 115 documents + ground truth (~15 s)
python eval/evaluate.py --corpus data/corpus --json eval/results.json
python data/generate.py --out /tmp/fresh --seed 23 && python eval/evaluate.py --corpus /tmp/fresh
pytest -q
```

CI regenerates the corpus on every push and **fails the build if field accuracy drops below 98% or defect recall below 0.95**.

## Project structure

```
invoiceflow/
  ingest.py          PDF text layer, scanned PDF / image OCR, .eml attachments
  ocr.py             clean-up, projection-profile deskew, Tesseract
  classify.py        document-type classifier
  extract/rules.py   label + table extractor, OCR repair
  extract/llm.py     Claude vision extractor (JSON schema, used on exceptions)
  validate.py        GST and KYC business rules
  match.py           invoice-to-PO matching, duplicate ledger
  pipeline.py        orchestration and routing (auto-approve / review / reject)
  export/            excel.py, tally.py, erp.py
  gst.py             GSTIN checksum, PAN, IFSC, HSN, state codes, amount in words
api/main.py          FastAPI service
app/streamlit_app.py review desk
data/generate.py     synthetic corpus generator (4 layouts, scans, emails, KYC, defects)
data/samples/        19-document sample inbox
eval/evaluate.py     field / line / defect scoring with quality gate
integrations/        n8n workflow template
tests/               32 tests
```

## Deploying the live demo

[share.streamlit.io](https://share.streamlit.io) → New app → this repo, main file `app/streamlit_app.py`, Python 3.12. `packages.txt` installs Tesseract on Streamlit Cloud. Add `ANTHROPIC_API_KEY` under Secrets to enable the LLM fallback.

## Limitations and next steps

- Accuracy is measured on synthetic documents; a pilot on a client's real supplier invoices is the next step, and the review queue's corrections are the natural training set for new label synonyms.
- Multi-page invoices with tables that continue across pages are read but not specially stitched.
- Two-way match (invoice vs PO); adding goods-receipt notes would make it a full three-way match.
- GSTIN checks are offline (format + checksum). A GST portal / GSP API lookup for active registration and GSTR-2B reconciliation would be a natural add-on.

## License

MIT. All companies, people, GSTINs, PANs and bank accounts in the sample data are fictional.
