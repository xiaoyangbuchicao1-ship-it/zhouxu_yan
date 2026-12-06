"""Native PDF parser with layout text extraction and scanned-page visual fallback."""

from __future__ import annotations

import hashlib
import logging
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from backend.adapters.parsing.adapters.common import (
    infer_media_type,
    local_path,
    material_id,
    material_name,
    unit_id,
)
from backend.adapters.parsing.visual import VisualRecognizer
from backend.config.settings import MaterialSettings
from backend.contracts.modules.materials import (
    MaterialInput,
    MaterialLocator,
    MaterialManifest,
    MaterialUnit,
    ParsedMaterial,
)

logger = logging.getLogger(__name__)


def _extract_pdftotext_pages(path: Path, expected_pages: int) -> list[str] | None:
    if not shutil.which("pdftotext"):
        return None
    try:
        proc = subprocess.run(
            ["pdftotext", "-layout", "-enc", "UTF-8", str(path), "-"],
            capture_output=True,
            timeout=30,
            check=True,
        )
        raw = proc.stdout.decode("utf-8", errors="replace")
        pages = raw.split("\f")
        if pages and pages[-1] == "":
            pages = pages[:-1]
        if len(pages) == expected_pages:
            return pages
    except (OSError, subprocess.SubprocessError) as exc:
        logger.debug("pdftotext_fallback_to_pypdf path=%s err=%s", path, exc)
    return None


def _render_pdf_pages(path: Path, out_dir: Path, *, max_pages: int) -> dict[int, Path]:
    if not shutil.which("pdftoppm") or max_pages <= 0:
        return {}
    prefix = out_dir / "page"
    subprocess.run(
        ["pdftoppm", "-png", "-r", "180", "-f", "1", "-l", str(max_pages), str(path), str(prefix)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=90,
        check=True,
    )
    rendered: dict[int, Path] = {}
    for file in sorted(out_dir.glob("page-*.png")):
        match = re.search(r"(\d+)$", file.stem)
        if match:
            rendered[int(match.group(1))] = file
    return rendered


class PdfParser:
    """Native PDF baseline with automatic rasterized OCR/Vision recovery on scanned pages."""

    name = "pdf-native-visual"

    def __init__(self, settings: MaterialSettings, *, visual_recognizer: VisualRecognizer | None = None):
        self.settings = settings
        self.visual_recognizer = visual_recognizer or VisualRecognizer(settings)

    def can_handle(self, material: MaterialInput) -> bool:
        return (
            infer_media_type(material) == "application/pdf"
            or local_path(material).suffix.lower() == ".pdf"
        )

    def parse(self, material: MaterialInput) -> ParsedMaterial:
        key = material_id(material)
        try:
            from pypdf import PdfReader

            path = local_path(material)
            if path.stat().st_size > self.settings.max_file_bytes:
                raise ValueError("file_too_large")
            reader = PdfReader(str(path))
            page_count = len(reader.pages)
            layout_pages = _extract_pdftotext_pages(path, page_count)
            raw_texts = [
                (layout_pages[idx] if layout_pages is not None else (page.extract_text() or ""))
                for idx, page in enumerate(reader.pages)
            ]

            min_chars = self.settings.pdf_ocr_min_page_chars
            sparse_pages = [
                idx + 1
                for idx, txt in enumerate(raw_texts)
                if len(re.sub(r"\s+", "", txt)) < min_chars
            ]

            scanned_texts: dict[int, str] = {}
            missing: list[str] = []
            if sparse_pages:
                budget = self.settings.pdf_ocr_max_pages
                target_pages = [p for p in sparse_pages if p <= budget] if budget > 0 else []
                with tempfile.TemporaryDirectory(prefix="zhouxu-pdf-scan-") as tmp:
                    try:
                        rendered = _render_pdf_pages(path, Path(tmp), max_pages=max(target_pages or [0]))
                    except (OSError, subprocess.SubprocessError) as exc:
                        logger.warning("pdf_rasterize_failed err=%s", exc)
                        rendered = {}
                    for page_no in target_pages:
                        img_path = rendered.get(page_no)
                        if img_path and img_path.is_file():
                            fp = hashlib.sha256(img_path.read_bytes()).hexdigest()
                            rec = self.visual_recognizer.recognize(img_path, "image/png", fp)
                            if rec.primary_text.strip():
                                scanned_texts[page_no] = rec.primary_text.strip()

            units: list[MaterialUnit] = []
            for index, raw_text in enumerate(raw_texts, start=1):
                final_text = raw_text
                unit_meta: dict[str, object] = {"characters": len(raw_text)}
                if index in sparse_pages:
                    if index in scanned_texts:
                        final_text = scanned_texts[index]
                        unit_meta = {"characters": len(final_text), "source": "scanned_visual"}
                    elif not final_text.strip():
                        missing.append(f"第{index}页：扫描页面暂未提取出有效文字")
                units.append(
                    MaterialUnit(
                        unit_id=unit_id(key, "page", str(index)),
                        material_id=key,
                        kind="page",
                        locator=MaterialLocator(kind="page", value=str(index), label=f"第{index}页"),
                        text=final_text,
                        metadata=unit_meta,
                    )
                )

            readable = [unit for unit in units if unit.text.strip()]
            status = "available" if readable and not missing else "partial"
            return ParsedMaterial(
                manifest=MaterialManifest(
                    material_id=key,
                    name=material_name(material),
                    uri=material.uri,
                    media_type="application/pdf",
                    status=status,
                    parser=self.name,
                    summary="\n".join(unit.text for unit in readable)[: self.settings.preview_chars],
                    unit_count=len(units),
                    available_units=[unit.unit_id for unit in units],
                    errors=[] if not missing else ["pdf_visual_content_unavailable"],
                    missing_ranges=missing,
                    metadata={
                        "pages": len(units),
                        "layout": "pdftotext_and_visual" if layout_pages is not None else "native_and_visual",
                        "scanned_pages_recognized": len(scanned_texts),
                    },
                ),
                units=units,
            )
        except Exception as exc:
            return ParsedMaterial(
                manifest=MaterialManifest(
                    material_id=key,
                    name=material_name(material),
                    uri=material.uri,
                    media_type="application/pdf",
                    status="failed",
                    parser=self.name,
                    errors=["parse_failed:" + type(exc).__name__],
                )
            )
