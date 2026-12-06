"""Image material parser delegating OCR + Vision transcription to shared VisualRecognizer."""

from __future__ import annotations

import hashlib

from backend.adapters.parsing.adapters.common import (
    infer_media_type,
    local_path,
    material_id,
    material_name,
    unit_id,
)
from backend.adapters.parsing.visual import VisionDescriber, VisualRecognizer
from backend.config.settings import MaterialSettings
from backend.contracts.modules.materials import (
    MaterialInput,
    MaterialLocator,
    MaterialManifest,
    MaterialUnit,
    ParsedMaterial,
)


class ImageParser:
    name = "pillow-optional-ocr"
    _suffixes = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tiff", ".tif"}

    def __init__(
        self,
        settings: MaterialSettings,
        *,
        vision_describer: VisionDescriber | None = None,
        visual_recognizer: VisualRecognizer | None = None,
    ):
        self.settings = settings
        self.recognizer = visual_recognizer or VisualRecognizer(settings, vision_describer=vision_describer)

    def reusable_cache(self) -> bool:
        return not (self.settings.ocr_enabled and not self.settings.ocr_runtime_revision)

    def can_handle(self, material: MaterialInput) -> bool:
        return (
            infer_media_type(material).startswith("image/")
            or local_path(material).suffix.lower() in self._suffixes
        )

    def parse(self, material: MaterialInput) -> ParsedMaterial:
        key = material_id(material)
        path = local_path(material)
        media_type = infer_media_type(material)
        try:
            from PIL import Image

            with Image.open(path) as image:
                metadata = {
                    "width": image.width,
                    "height": image.height,
                    "format": image.format,
                }
            fingerprint = hashlib.sha256(path.read_bytes()).hexdigest()
            rec = self.recognizer.recognize(path, media_type, fingerprint)

            units: list[MaterialUnit] = []
            if rec.vision_text:
                units.append(
                    MaterialUnit(
                        unit_id=unit_id(key, "vision", "视觉解析"),
                        material_id=key,
                        kind="image",
                        locator=MaterialLocator(kind="image", value="视觉解析", label="视觉内容解析（AI 看图）"),
                        text=rec.vision_text,
                        metadata={**metadata, "vision_assist_status": rec.vision_status, "ocr_status": rec.ocr_status},
                    )
                )
            if rec.ocr_text or not units:
                units.append(
                    MaterialUnit(
                        unit_id=unit_id(key, "image", "原图"),
                        material_id=key,
                        kind="image",
                        locator=MaterialLocator(
                            kind="image",
                            value="原图",
                            label="OCR 识别参考" if rec.vision_text else "原始图片",
                        ),
                        text=rec.ocr_text,
                        metadata={**metadata, "ocr_status": rec.ocr_status, "vision_assist_status": rec.vision_status},
                    )
                )

            primary_text = rec.vision_text or rec.ocr_text
            errors = [] if primary_text else ["image_text_requires_visual_model_or_ocr"]
            return ParsedMaterial(
                manifest=MaterialManifest(
                    material_id=key,
                    name=material_name(material),
                    uri=material.uri,
                    media_type=media_type,
                    status="partial",
                    parser=self.name,
                    summary=primary_text[: self.settings.preview_chars],
                    unit_count=len(units),
                    available_units=[u.unit_id for u in units],
                    errors=errors,
                    missing_ranges=[
                        "原图已附带视觉/文字解析，支持视觉的模型仍可按需直看原图细节"
                        if rec.vision_text
                        else "原图的非文字视觉信息尚需按需读取"
                    ],
                    metadata={
                        **metadata,
                        "visual_readable": True,
                        "visual_read_mode": "on_demand",
                        "vision_assist_status": rec.vision_status,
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
                    media_type=media_type,
                    status="failed",
                    parser=self.name,
                    errors=["parse_failed:" + type(exc).__name__],
                )
            )
