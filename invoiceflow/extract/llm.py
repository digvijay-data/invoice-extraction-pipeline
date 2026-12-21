"""Vision-LLM extractor (Claude) with a JSON-schema-constrained answer.

Used as the second stage of the router in pipeline.py: documents the rule
extractor cannot clear (missing fields, broken arithmetic, low OCR confidence,
unknown layout) are sent here with the page image or PDF plus the OCR text.

Needs ANTHROPIC_API_KEY (or an `ant auth login` profile). Without credentials
`available()` is False and the pipeline stays fully offline.
"""

from __future__ import annotations

import base64
import io
import json
import os
from typing import Any

from ..schema import Cheque, DocType, Invoice, PanCard, PurchaseOrder

MODEL = os.getenv("INVOICEFLOW_MODEL", "claude-opus-5-5")

SCHEMAS = {
    DocType.INVOICE: Invoice,
    DocType.PURCHASE_ORDER: PurchaseOrder,
    DocType.PAN_CARD: PanCard,
    DocType.CHEQUE: Cheque,
}

SYSTEM = (
    "You extract fields from Indian business documents (GST tax invoices, purchase orders, "
    "PAN cards, cancelled cheques) for an accounts-payable team. Copy values exactly as printed; "
    "do not correct the document. If a value is not printed, return null. Amounts are plain numbers "
    "in rupees without commas. Dates are ISO yyyy-mm-dd. GST state codes are 2 digits. "
    "List in uncertain_fields every field you could not read clearly."
)


def available() -> bool:
    if os.getenv("INVOICEFLOW_DISABLE_LLM"):
        return False
    try:
        import anthropic  # noqa: F401
    except ImportError:
        return False
    return bool(os.getenv("ANTHROPIC_API_KEY") or os.getenv("ANTHROPIC_AUTH_TOKEN")
                or os.path.isdir(os.path.expanduser("~/.config/anthropic")))


def _strict(schema: dict) -> dict:
    """Structured outputs need additionalProperties:false and every key required."""
    if isinstance(schema, dict):
        schema.pop("default", None)
        schema.pop("title", None) if isinstance(schema.get("title"), str) else None
        if schema.get("type") == "object" or "properties" in schema:
            schema.get("properties", {}).pop("inferred", None)  # pipeline-internal flag
            schema["additionalProperties"] = False
            schema["required"] = list(schema.get("properties", {}).keys())
        for v in list(schema.values()):
            if isinstance(v, dict):
                _strict(v)
            elif isinstance(v, list):
                for x in v:
                    _strict(x)
    return schema


def output_schema(doc_type: DocType) -> dict:
    base = SCHEMAS[doc_type].model_json_schema()
    schema = {
        "type": "object",
        "properties": {
            "fields": {k: v for k, v in base.items() if k != "title"},
            "uncertain_fields": {"type": "array", "items": {"type": "string"}},
        },
        "$defs": base.pop("$defs", {}),
    }
    schema["properties"]["fields"].pop("$defs", None)
    return _strict(schema)


def _content_blocks(raw: bytes, media_type: str, images: list, ocr_text: str) -> list[dict]:
    blocks: list[dict] = []
    if media_type == "application/pdf" and raw:
        blocks.append({"type": "document", "source": {
            "type": "base64", "media_type": "application/pdf",
            "data": base64.standard_b64encode(raw).decode()}})
    else:
        for im in images[:3]:
            buf = io.BytesIO()
            im.convert("RGB").save(buf, "JPEG", quality=88)
            blocks.append({"type": "image", "source": {
                "type": "base64", "media_type": "image/jpeg",
                "data": base64.standard_b64encode(buf.getvalue()).decode()}})
    if ocr_text:
        blocks.append({"type": "text", "text": "OCR text (may contain misreads):\n" + ocr_text[:12000]})
    return blocks


def extract(doc_type: DocType, raw: bytes, media_type: str, images: list, ocr_text: str,
            client: Any | None = None) -> tuple[dict, dict]:
    """Return (data, confidence). Raises RuntimeError if Claude declines."""
    import anthropic

    client = client or anthropic.Anthropic()
    content = _content_blocks(raw, media_type, images, ocr_text)
    content.append({"type": "text", "text": f"Extract the {doc_type.value.replace('_', ' ')} fields."})
    response = client.beta.messages.create(
        model=MODEL,
        max_tokens=16000,
        system=SYSTEM,
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        output_config={"effort": "low", "format": {"type": "json_schema", "schema": output_schema(doc_type)}},
        messages=[{"role": "user", "content": content}],
    )
    if response.stop_reason == "refusal":
        raise RuntimeError("model declined the document")
    text = next(b.text for b in response.content if b.type == "text")
    out = json.loads(text)
    data = SCHEMAS[doc_type].model_validate(out["fields"]).model_dump(mode="json")
    uncertain = set(out.get("uncertain_fields") or [])
    conf = {k: (0.6 if k in uncertain else 0.95) for k in data}
    return data, conf
