"""Shared visual text recognition primitive (Vision + Tesseract OCR)."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from backend.config.settings import MaterialSettings

VisionDescriber = Callable[[Path, str, str], tuple[str, str]]
_MEANINGFUL_CHAR_RE = re.compile(r"[\u4e00-\u9fffA-Za-z0-9]")
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class VisualRecognition:
    """Normalized visual recognition output shared across images and scanned PDF pages."""

    vision_text: str = ""
    vision_status: str = "vision_assist_disabled"
    ocr_text: str = ""
    ocr_status: str = "ocr_unavailable"
    metadata: dict[str, object] = field(default_factory=dict)

    @property
    def primary_text(self) -> str:
        if self.vision_text and self.ocr_text and self.ocr_text not in self.vision_text:
            return f"{self.vision_text}\n\n[OCR 提取文字]\n{self.ocr_text}"
        return self.vision_text or self.ocr_text


def _prepare_image_for_ocr(image):
    """Composite alpha onto white, upscale small images, and sharpen edges for OCR."""
    from PIL import Image, ImageFilter, ImageOps

    prepared = ImageOps.exif_transpose(image)
    if prepared.mode in ("RGBA", "LA") or (
        prepared.mode == "P" and "transparency" in prepared.info
    ):
        rgba = prepared.convert("RGBA")
        canvas = Image.new("RGB", rgba.size, (255, 255, 255))
        canvas.paste(rgba, mask=rgba.split()[-1])
        prepared = canvas
    elif prepared.mode != "RGB":
        prepared = prepared.convert("RGB")
    else:
        prepared = prepared.copy()

    w, h = prepared.size
    shorter = min(w, h)
    longer = max(w, h)
    if shorter > 0 and shorter < 1800 and longer < 3200:
        scale = min(2.0, 1800.0 / shorter, 3200.0 / longer)
        if scale > 1.05:
            prepared = prepared.resize(
                (max(1, int(round(w * scale))), max(1, int(round(h * scale)))),
                Image.Resampling.LANCZOS,
            )

    gray = ImageOps.grayscale(prepared)
    gray = ImageOps.autocontrast(gray, cutoff=1)
    return gray.filter(ImageFilter.SHARPEN)


def _is_garbage_token(token: str, conf: float) -> bool:
    stripped = token.strip()
    if not stripped:
        return True
    if not _MEANINGFUL_CHAR_RE.search(stripped):
        return conf < 70 or len(stripped) <= 2
    if len(stripped) == 1 and conf < 45:
        return True
    return conf < 30


def _ocr_pass(pytesseract, image, lang: str, psm: int) -> tuple[str, float]:
    data = pytesseract.image_to_data(
        image,
        lang=lang,
        config=f"--oem 3 --psm {psm}",
        output_type=pytesseract.Output.DICT,
    )
    n = len(data.get("text", []))
    lines: dict[tuple[int, int, int], list[str]] = {}
    weighted_score = 0.0
    for i in range(n):
        raw_text = str(data["text"][i] or "").strip()
        if not raw_text:
            continue
        try:
            conf = float(data["conf"][i])
        except (TypeError, ValueError):
            conf = -1.0
        if conf < 0 or _is_garbage_token(raw_text, conf):
            continue
        key = (int(data["block_num"][i]), int(data["par_num"][i]), int(data["line_num"][i]))
        lines.setdefault(key, []).append(raw_text)
        weighted_score += len(_MEANINGFUL_CHAR_RE.findall(raw_text)) * (conf / 100.0)

    rendered = [" ".join(lines[key]).strip() for key in sorted(lines)]
    return "\n".join(line for line in rendered if line).strip(), weighted_score


def extract_clean_ocr(path: Path, lang: str) -> tuple[str, str]:
    """Run multi-pass Tesseract OCR with preprocessing and confidence filtering."""
    import pytesseract
    from PIL import Image

    with Image.open(path) as raw:
        prepared = _prepare_image_for_ocr(raw)

    best_text = ""
    best_score = -1.0
    for psm in (11, 3):
        try:
            text, score = _ocr_pass(pytesseract, prepared, lang, psm)
            if score > best_score and text:
                best_text, best_score = text, score
        except Exception as exc:
            logger.warning("OCR pass psm=%s failed: %s", psm, exc)
            continue

    if not best_text:
        best_text = pytesseract.image_to_string(prepared, lang=lang).strip()
    return best_text, "ocr_available"


class VisualRecognizer:
    """Shared Vision + OCR extraction primitive for images and scanned document pages."""

    def __init__(self, settings: MaterialSettings, *, vision_describer: VisionDescriber | None = None):
        self.settings = settings
        self.vision_describer = vision_describer

    def recognize(
        self,
        path: Path,
        media_type: str,
        fingerprint: str,
        *,
        allow_vision: bool = True,
    ) -> VisualRecognition:
        vision_text = ""
        vision_status = "vision_assist_disabled"
        if allow_vision and self.settings.vision_assist_enabled and self.vision_describer is not None:
            vision_text, vision_status = self.vision_describer(path, media_type, fingerprint)

        ocr_text = ""
        ocr_status = "ocr_unavailable"
        if self.settings.ocr_enabled:
            try:
                ocr_text, ocr_status = extract_clean_ocr(path, self.settings.ocr_language)
            except Exception as exc:
                logger.warning("OCR extraction failed path=%s err=%s", path, exc)
                ocr_status = f"ocr_failed:{type(exc).__name__}"

        return VisualRecognition(
            vision_text=vision_text,
            vision_status=vision_status,
            ocr_text=ocr_text,
            ocr_status=ocr_status,
        )
