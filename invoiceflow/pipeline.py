"""End-to-end pipeline: ingest -> classify -> extract -> validate -> match -> route.

Routing ("rules first, LLM on exceptions"):
  1. Every document goes through OCR (if needed) and the rule extractor. It is
     free, fast and deterministic.
  2. Only documents the rules cannot clear go to the vision LLM: unknown type,
     required fields missing, line arithmetic that does not reconcile, or a low
     OCR confidence. Business-rule failures (bad GSTIN, wrong tax type ...) are
     NOT re-extracted: they are real findings for a person to look at.
  3. Status: duplicate -> rejected; any error -> needs_review; otherwise
     auto_approved when every key field is confident, else needs_review.
"""

from __future__ import annotations

import hashlib
import logging
import time
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from . import ingest
from .classify import classify
from .extract import llm, rules
from .match import Ledger
from .schema import Cheque, DocType, Document, Invoice, Issue, PanCard, PurchaseOrder
from .validate import validate_cheque, validate_invoice, validate_pan_card, validate_po

log = logging.getLogger("invoiceflow")

EXTRACTION_RULES = {"required_field", "line_incomplete"}
AUTO_APPROVE_CONF = 0.85
LOW_OCR_CONF = 0.75


@dataclass
class Settings:
    use_llm: bool | None = None  # None = use it when credentials exist
    own_gstins: list[str] = field(default_factory=list)
    today: date | None = None
    llm_client: object | None = None


@dataclass
class BatchResult:
    documents: list[Document]
    po_matches: dict[str, dict]
    seconds: float
    llm_calls: int

    def by_status(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for d in self.documents:
            out[d.status] = out.get(d.status, 0) + 1
        return out


def _doc_id(name: str, raw: bytes) -> str:
    return hashlib.sha1(name.encode() + raw[:4096]).hexdigest()[:10]


def _validate(doc: Document, ctx: dict) -> list[Issue]:
    m = doc.model_for()
    if isinstance(m, Invoice):
        return validate_invoice(m, ctx)
    if isinstance(m, PurchaseOrder):
        return validate_po(m, ctx)
    if isinstance(m, PanCard):
        return validate_pan_card(m, ctx)
    if isinstance(m, Cheque):
        return validate_cheque(m, ctx)
    return []


def _needs_llm(doc: Document) -> bool:
    if doc.doc_type == DocType.UNKNOWN:
        return True
    if any(i.rule in EXTRACTION_RULES and i.severity == "error" for i in doc.issues):
        return True
    if doc.confidence.get("items", 1.0) < 1.0:
        return True
    return doc.ocr_confidence is not None and doc.ocr_confidence < LOW_OCR_CONF


def extract_one(item: ingest.Loaded, settings: Settings, use_llm: bool) -> tuple[Document, bool]:
    doc_type, tconf, _ = classify(item.text)
    doc = Document(
        doc_id=_doc_id(item.name, item.raw), source_file=item.name, source_kind=item.source_kind,
        doc_type=doc_type, type_confidence=tconf, ocr_confidence=item.ocr_confidence,
        email_meta=item.email_meta, raw_text=item.text,
    )
    ctx = {"today": settings.today, "own_gstins": settings.own_gstins, "ocr": item.ocr_confidence is not None}
    if doc_type in rules.EXTRACTORS:
        data, conf = rules.EXTRACTORS[doc_type](item.text)
        doc.data, doc.confidence = data, conf
        if item.ocr_confidence is not None:  # scale field confidence by OCR quality
            doc.confidence = {k: round(v * min(1.0, item.ocr_confidence + 0.05), 3) for k, v in conf.items()}
        doc.issues = _validate(doc, ctx)
    called = False
    if use_llm and _needs_llm(doc) and doc.doc_type != DocType.UNKNOWN:
        try:
            data, conf = llm.extract(doc.doc_type, item.raw, item.media_type, item.images, item.text,
                                     client=settings.llm_client)
            doc.data, doc.confidence, doc.extractor = data, conf, "llm"
            doc.issues = _validate(doc, ctx)
            called = True
        except Exception as exc:  # keep the rule result; the reviewer sees the note
            log.warning("LLM extraction failed for %s: %s", item.name, exc)
            doc.issues.append(Issue(rule="llm_unavailable", severity="warning",
                                    message=f"vision LLM fallback failed: {exc}"))
    return doc, called


def _route(doc: Document) -> str:
    if doc.doc_type == DocType.UNKNOWN:
        return "needs_review"
    if any(i.rule == "duplicate" for i in doc.issues):
        return "rejected"
    if doc.errors:
        return "needs_review"
    key = [v for k, v in doc.confidence.items() if k != "po_number"]
    if key and min(key) < AUTO_APPROVE_CONF:
        return "needs_review"
    return "auto_approved"


def run_items(items: list[ingest.Loaded], settings: Settings | None = None) -> BatchResult:
    settings = settings or Settings()
    use_llm = llm.available() if settings.use_llm is None else (settings.use_llm and llm.available())
    t0 = time.time()
    docs: list[Document] = []
    calls = 0
    for it in items:
        d, called = extract_one(it, settings, use_llm)
        calls += called
        docs.append(d)

    ledger = Ledger()
    for d in docs:
        if d.doc_type == DocType.PURCHASE_ORDER:
            ledger.add_po(d.model_for())
    matches: dict[str, dict] = {}
    for d in docs:
        if d.doc_type != DocType.INVOICE:
            continue
        inv = d.model_for()
        d.issues.extend(ledger.check_duplicate(inv, d.source_file))
        issues, table = ledger.match_po(inv)
        d.issues.extend(issues)
        if table:
            matches[d.doc_id] = table
    for d in docs:
        if d.ocr_confidence is not None and d.ocr_confidence < LOW_OCR_CONF:
            d.issues.append(Issue(rule="low_ocr_confidence", severity="warning",
                                  message=f"OCR confidence {d.ocr_confidence:.0%}: compare fields with the image"))
        d.status = _route(d)
    return BatchResult(docs, matches, round(time.time() - t0, 2), calls)


def run_paths(paths: list[str | Path], settings: Settings | None = None) -> BatchResult:
    t0 = time.time()
    items: list[ingest.Loaded] = []
    for p in sorted(Path(x) for x in paths):
        try:
            items.extend(ingest.load_path(p))
        except ValueError as exc:
            log.warning("skipping %s: %s", p, exc)
    result = run_items(items, settings)
    result.seconds = round(time.time() - t0, 2)
    return result


def run_folder(folder: str | Path, settings: Settings | None = None) -> BatchResult:
    exts = ingest.IMAGE_EXT | {".pdf", ".eml"}
    return run_paths([p for p in Path(folder).iterdir() if p.suffix.lower() in exts], settings)
