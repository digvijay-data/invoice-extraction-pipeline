"""OCR for scans and photos: clean-up, deskew, then Tesseract.

Tesseract is called with --psm 6 (one uniform block) so that a label on the left
and a value on the right of the same printed line stay on one text line, which
is what the rule extractor expects.
"""

from __future__ import annotations

import os
import shutil
from dataclasses import dataclass

import numpy as np
from PIL import Image, ImageFilter, ImageOps

# Tesseract's OpenMP threads thrash when several pages are OCR'd at once (API workers,
# Streamlit sessions): one thread per process is faster overall.
os.environ.setdefault("OMP_THREAD_LIMIT", "1")
OCR_TIMEOUT_S = 90


@dataclass
class OcrResult:
    text: str
    mean_confidence: float  # 0-1, mean of Tesseract word confidences
    angle: float


def available() -> bool:
    return shutil.which("tesseract") is not None


def estimate_skew(gray: Image.Image, max_angle: float = 3.0, step: float = 0.25) -> float:
    """Projection-profile deskew: the angle whose horizontal row sums are the
    most peaked is the one where text lines are level."""
    small = gray.copy()
    small.thumbnail((900, 900))
    arr = 255 - np.asarray(small, dtype=np.uint8)
    img = Image.fromarray(arr)
    best, best_score = 0.0, -1.0
    for a in np.arange(-max_angle, max_angle + 1e-9, step):
        rows = np.asarray(img.rotate(float(a), resample=Image.NEAREST), dtype=np.float32).sum(axis=1)
        score = float(np.var(rows))
        if score > best_score:
            best, best_score = float(a), score
    return best


def preprocess(img: Image.Image) -> tuple[Image.Image, float]:
    g = ImageOps.exif_transpose(img).convert("L")
    if g.width < 1600:  # Tesseract likes ~300 dpi text; upscale small photos
        f = 1600 / g.width
        g = g.resize((int(g.width * f), int(g.height * f)), Image.LANCZOS)
    g = ImageOps.autocontrast(g, cutoff=1)
    angle = estimate_skew(g)
    if abs(angle) > 0.1:
        g = g.rotate(angle, resample=Image.BICUBIC, expand=True, fillcolor=255)
    g = g.filter(ImageFilter.MedianFilter(3))
    return g, angle


def ocr_image(img: Image.Image) -> OcrResult:
    import pytesseract

    g, angle = preprocess(img)
    cfg = "--oem 1 --psm 6 -c preserve_interword_spaces=1"
    data = pytesseract.image_to_data(g, config=cfg, output_type=pytesseract.Output.DICT,
                                     timeout=OCR_TIMEOUT_S)
    confs = [float(c) for c, t in zip(data["conf"], data["text"]) if t.strip() and float(c) >= 0]
    # rebuild lines from the word boxes so we keep Tesseract's line grouping
    lines: dict[tuple[int, int, int], list[tuple[int, str]]] = {}
    for i, word in enumerate(data["text"]):
        if not word.strip():
            continue
        key = (data["block_num"][i], data["par_num"][i], data["line_num"][i])
        lines.setdefault(key, []).append((data["left"][i], word))
    text_lines = [" ".join(w for _, w in sorted(ws)) for _, ws in sorted(lines.items())]
    mean = (sum(confs) / len(confs) / 100) if confs else 0.0
    return OcrResult("\n".join(text_lines), round(mean, 3), angle)
