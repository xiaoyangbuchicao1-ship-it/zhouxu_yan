"""Material parser chain registry: pre-canonicalization, singleflight cache, and fallback routing."""

from __future__ import annotations

import hashlib
import logging
import tempfile
import threading
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

from backend.adapters.parsing.adapters.common import local_path
from backend.adapters.parsing.adapters.docx import DocxParser
from backend.adapters.parsing.adapters.image import ImageParser
from backend.adapters.parsing.adapters.mineru import MinerUAdapter
from backend.adapters.parsing.adapters.pdf import PdfParser
from backend.adapters.parsing.adapters.spreadsheet import SpreadsheetParser
from backend.adapters.parsing.adapters.text import TextParser
from backend.adapters.parsing.adapters.web import WebParser
from backend.adapters.parsing.canonicalize import canonicalize_for_parse
from backend.adapters.parsing.normalization import PARSER_SCHEMA, normalize
from backend.adapters.parsing.parse_cache import ParseCache
from backend.adapters.parsing.visual import VisualRecognizer
from backend.config.settings import MaterialSettings
from backend.contracts.modules.materials import MaterialInput, MaterialManifest, ParsedMaterial
from backend.contracts.schemas.core import Error, PortError

logger = logging.getLogger(__name__)


def _adapter_code_hash() -> str:
    root = Path(__file__).parent
    paths = sorted(root.glob("adapters/*.py"))
    for helper in ("vision_assist.py", "visual.py", "canonicalize.py"):
        candidate = root / helper
        if candidate.is_file():
            paths.append(candidate)
    digest = hashlib.sha256()
    for path in paths:
        digest.update(path.read_bytes())
    return digest.hexdigest()


_ADAPTER_CODE_HASH = _adapter_code_hash()
_singleflight_guard = threading.Lock()
_singleflight: dict[str, threading.RLock] = {}


def _lock_for(key: str) -> threading.RLock:
    with _singleflight_guard:
        return _singleflight.setdefault(key, threading.RLock())


class MaterialParserRegistry:
    """Ordered engine registry with pre-canonicalization and per-content singleflight cache."""

    def __init__(self, settings: MaterialSettings, *, vision_describer=None):
        self.settings = settings
        self.vision_describer = vision_describer
        self.visual_recognizer = VisualRecognizer(settings, vision_describer=vision_describer)
        self.cache = ParseCache(settings.cache_root)
        self.parsers = [
            WebParser(settings),
            MinerUAdapter(settings),
            PdfParser(settings, visual_recognizer=self.visual_recognizer),
            DocxParser(settings),
            SpreadsheetParser(settings),
            ImageParser(settings, visual_recognizer=self.visual_recognizer),
            TextParser(settings),
        ]

    def parse(self, material: MaterialInput) -> ParsedMaterial:
        remote = material.uri.lower().startswith(("http://", "https://"))
        if remote:
            return self._dispatch_chain(material, remote=True)
        with tempfile.TemporaryDirectory(prefix="zhouxu-canon-") as tmp:
            try:
                canonical, canon_meta = canonicalize_for_parse(
                    material,
                    Path(tmp),
                    max_file_bytes=self.settings.max_file_bytes,
                )
            except Exception as exc:
                raise PortError(
                    Error(code="material_type_unsupported", message=f"无法转换此材料格式：{type(exc).__name__}", retryable=False)
                ) from None
            parsed = self._dispatch_chain(canonical, original=material, remote=False)
            if canon_meta:
                parsed.manifest.metadata.update(canon_meta)
            return parsed

    def _dispatch_chain(
        self,
        material: MaterialInput,
        *,
        original: MaterialInput | None = None,
        remote: bool,
    ) -> ParsedMaterial:
        matching = [parser for parser in self.parsers if parser.can_handle(material)]
        if not matching:
            raise PortError(Error(code="material_type_unsupported", message="暂不支持此材料类型。", retryable=False))
        source_material = original or material
        last_result: ParsedMaterial | None = None
        for idx, parser in enumerate(matching):
            result = self._run_with_cache(parser, material, source_material=source_material, remote=remote)
            if result.manifest.status not in {"unavailable", "failed"} or idx == len(matching) - 1:
                return result
            logger.warning("parser_fallback from=%s status=%s next=%s", parser.name, result.manifest.status, matching[idx + 1].name)
            last_result = result
        return last_result  # pragma: no cover

    def _run_with_cache(self, parser, material: MaterialInput, *, source_material: MaterialInput, remote: bool) -> ParsedMaterial:
        fingerprint, packages, config, key, reusable = self._parse_context(parser, source_material, remote=remote)
        if reusable:
            cached = self.cache.load(key)
            if cached is not None:
                return normalize(cached, source_material, fingerprint=fingerprint, version=key, engine_config=config)
        with _lock_for(key):
            if reusable:
                cached = self.cache.load(key)
                if cached is not None:
                    return normalize(cached, source_material, fingerprint=fingerprint, version=key, engine_config=config)
            return self._parse_locked(
                parser,
                material,
                source_material=source_material,
                remote=remote,
                fingerprint=fingerprint,
                config=config,
                key=key,
                packages=packages,
            )

    def _parse_context(self, parser, source_material: MaterialInput, *, remote: bool):
        if remote:
            fingerprint = ""
        else:
            try:
                path = local_path(source_material)
                if path.stat().st_size > self.settings.max_file_bytes:
                    raise PortError(Error(code="material_resource_limit", message="材料超过配置的解析文件资源上限。"))
                fingerprint = hashlib.sha256(path.read_bytes()).hexdigest()
            except OSError:
                raise PortError(Error(code="material_source_unavailable", message="材料原件当前不可用。")) from None

        packages = {}
        for name in ("python-docx", "openpyxl", "pypdf", "Pillow", "pytesseract", "beautifulsoup4", "mineru", "docvortex"):
            try:
                packages[name] = version(name)
            except PackageNotFoundError:
                packages[name] = "unavailable"
        config = {
            "schema": PARSER_SCHEMA,
            "parser": parser.name,
            "packages": packages,
            "ocr_enabled": self.settings.ocr_enabled,
            "ocr_language": self.settings.ocr_language,
            "vision_assist_enabled": self.settings.vision_assist_enabled,
            "vision_assist_allowed_families": list(self.settings.vision_assist_allowed_families),
            "mineru_enabled": self.settings.mineru_enabled,
            "mineru_mode": self.settings.mineru_mode,
            "mineru_tier": self.settings.mineru_tier,
            "mineru_runtime_ready": self.settings.mineru_runtime_ready,
            "mineru_runtime_revision": self.settings.mineru_runtime_revision,
            "ocr_runtime_revision": self.settings.ocr_runtime_revision,
            "preview_chars": self.settings.preview_chars,
            "adapter_code": _ADAPTER_CODE_HASH,
        }
        key = self.cache.key(fingerprint, config)
        reusable = (not remote) and getattr(parser, "reusable_cache", lambda: True)()
        return fingerprint, packages, config, key, reusable

    def _parse_locked(
        self,
        parser,
        material: MaterialInput,
        *,
        source_material: MaterialInput,
        remote: bool,
        fingerprint: str,
        config: dict,
        key: str,
        packages: dict[str, str],
    ) -> ParsedMaterial:
        selected = material.model_copy(deep=True)
        selected.metadata["_artifact_root"] = str(self.cache.artifact_root(key))
        required_package = {
            "python-docx": "python-docx",
            "spreadsheet": "openpyxl",
            "pdf-native-visual": "pypdf",
            "httpx-beautifulsoup": "beautifulsoup4",
        }.get(parser.name)
        if required_package and packages[required_package] == "unavailable":
            from backend.adapters.parsing.adapters.common import infer_media_type, material_id, material_name

            parsed = ParsedMaterial(
                manifest=MaterialManifest(
                    material_id=material_id(source_material),
                    name=material_name(source_material),
                    uri=source_material.uri,
                    media_type=infer_media_type(source_material),
                    status="unavailable",
                    parser=parser.name,
                    errors=[f"dependency_missing:{required_package}"],
                )
            )
        else:
            parsed = parser.parse(selected)
        if remote:
            fingerprint = parsed.manifest.content_fingerprint or hashlib.sha256(
                "".join(u.text for u in parsed.units).encode()
            ).hexdigest()
            key = self.cache.key(fingerprint, config)
        parsed = normalize(parsed, source_material, fingerprint=fingerprint, version=key, engine_config=config)
        self.cache.save(key, parsed)
        return parsed
