"""Turn any input file into page text (and page images for the vision LLM).

Supported: digital PDFs (text layer), scanned PDFs (no text layer -> OCR),
JPG/PNG/TIFF photos and scans (OCR), and .eml emails, whose PDF/image
attachments are unpacked into separate documents that keep the email's
sender and subject.
"""

from __future__ import annotations

import email
import io
from dataclasses import dataclass, field
from email import policy
from pathlib import Path

import pdfplumber
import pypdfium2 as pdfium
from PIL import Image

from . import ocr

IMAGE_EXT = {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".webp", ".bmp"}
MIN_TEXT_CHARS = 40  # fewer characters than this on a page means "scanned"


@dataclass
class Loaded:
    name: str
    source_kind: str  # pdf-text | pdf-scan | image (prefixed with email+ when unpacked)
    text: str
    images: list[Image.Image] = field(default_factory=list)
    ocr_confidence: float | None = None
    email_meta: dict[str, str] | None = None
    raw: bytes = b""
    media_type: str = ""


def _pdf_images(data: bytes, dpi: int = 200, max_pages: int = 5) -> list[Image.Image]:
    doc = pdfium.PdfDocument(data)
    out = [doc[i].render(scale=dpi / 72).to_pil() for i in range(min(len(doc), max_pages))]
    doc.close()
    return out


def _pdf_text(data: bytes) -> str:
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        return "\n".join((p.extract_text(x_tolerance=2, y_tolerance=3) or "") for p in pdf.pages)


def load_pdf(name: str, data: bytes) -> Loaded:
    text = _pdf_text(data)
    if len(text.strip()) >= MIN_TEXT_CHARS:
        return Loaded(name, "pdf-text", text, raw=data, media_type="application/pdf")
    images = _pdf_images(data, dpi=300)
    results = [ocr.ocr_image(im) for im in images]
    conf = sum(r.mean_confidence for r in results) / len(results) if results else 0.0
    return Loaded(name, "pdf-scan", "\n".join(r.text for r in results), images,
                  round(conf, 3), raw=data, media_type="application/pdf")


def load_image(name: str, data: bytes) -> Loaded:
    img = Image.open(io.BytesIO(data))
    img.load()
    r = ocr.ocr_image(img)
    mt = "image/png" if name.lower().endswith(".png") else "image/jpeg"
    return Loaded(name, "image", r.text, [img], r.mean_confidence, raw=data, media_type=mt)


def load_email(name: str, data: bytes) -> list[Loaded]:
    msg = email.message_from_bytes(data, policy=policy.default)
    meta = {"from": str(msg.get("From", "")), "subject": str(msg.get("Subject", "")),
            "date": str(msg.get("Date", ""))}
    out: list[Loaded] = []
    for part in msg.iter_attachments():
        fname = part.get_filename() or "attachment"
        payload = part.get_content()
        if isinstance(payload, str):
            continue
        for item in load_bytes(f"{name}::{fname}", payload):
            item.source_kind = "email+" + item.source_kind
            item.email_meta = meta
            out.append(item)
    return out


def load_bytes(name: str, data: bytes) -> list[Loaded]:
    suffix = Path(name.split("::")[-1]).suffix.lower()
    if suffix == ".pdf" or data[:5] == b"%PDF-":
        return [load_pdf(name, data)]
    if suffix in IMAGE_EXT:
        return [load_image(name, data)]
    if suffix == ".eml":
        return load_email(name, data)
    raise ValueError(f"unsupported file type: {name}")


def load_path(path: str | Path) -> list[Loaded]:
    p = Path(path)
    return load_bytes(p.name, p.read_bytes())
