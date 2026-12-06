"""Clean parsing pipeline tests: declarative vision routing, PDF scan OCR/vision fallback, canonicalization, MinerU chain, and Web SSRF."""

from __future__ import annotations

import hashlib
import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx
from pydantic import SecretStr

from backend.adapters.llm.endpoint_policy import EndpointPolicyError
from backend.adapters.parsing.adapters.docx import DocxParser
from backend.adapters.parsing.adapters.mineru import MinerUAdapter
from backend.adapters.parsing.adapters.pdf import PdfParser
from backend.adapters.parsing.adapters.spreadsheet import SpreadsheetParser
from backend.adapters.parsing.adapters.text import TextParser
from backend.adapters.parsing.adapters.web import WebParser
from backend.adapters.parsing.registry import MaterialParserRegistry
from backend.adapters.parsing.vision_assist import create_vision_describer
from backend.adapters.parsing.visual import VisualRecognition
from backend.config.settings import load_settings
from backend.contracts.modules.materials import MaterialInput


def _make_revision(
    profile_id: str,
    *,
    family: str,
    protocol: str = "openai_chat_completions",
    vision: str = "confirmed",
    endpoint: str = "https://api.example/v1/chat/completions",
    is_default: bool = False,
):
    profile = SimpleNamespace(
        profile_id=profile_id,
        model_id=profile_id,
        family=family,
        protocol=protocol,
        configured=True,
        available=True,
        is_default=is_default,
        connectivity_status="verified",
        capabilities=SimpleNamespace(vision=vision),
    )
    return SimpleNamespace(profile=profile, endpoint=endpoint, auth_style="bearer")


class DeclarativeVisionRoutingTests(unittest.TestCase):
    def test_vision_assist_filters_by_allowed_families_and_falls_back_in_order(self):
        settings = load_settings()
        settings.materials.vision_assist_enabled = True
        settings.materials.vision_assist_allowed_families = ["deepseek", "gpt"]
        settings.materials.max_inline_image_bytes = 1000
        self.assertEqual(settings.materials.vision_assist_allowed_families, ["deepseek", "gpt"])

        revisions = [
            _make_revision("claude-opus", family="claude", protocol="anthropic_messages", is_default=True),
            _make_revision("gemini-pro", family="gemini", protocol="google_generative_language"),
            _make_revision("ds-chat", family="deepseek", protocol="deepseek_chat_completions", is_default=True, endpoint="https://ds.example/v1/chat/completions"),
            _make_revision("gpt-vision", family="gpt", protocol="openai_chat_completions", endpoint="https://gpt.example/v1/chat/completions"),
        ]
        registry = SimpleNamespace(
            directory=SimpleNamespace(list_current=lambda: revisions),
            credential=lambda _rev: SecretStr("secret"),
        )
        called_urls: list[str] = []

        class FakeClient:
            def __init__(self, **_kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def post(self, url, **_kwargs):
                called_urls.append(url)
                if "ds.example" in url:
                    return httpx.Response(400, json={"error": {"message": "image_url unsupported"}})
                return httpx.Response(200, json={"choices": [{"message": {"content": "海事提单示意图：收货人字段在右上角。"}}]})

        with tempfile.TemporaryDirectory() as tmp:
            settings.materials.cache_root = tmp
            image_path = Path(tmp) / "bill.png"
            image_path.write_bytes(b"png-bytes-small")
            with (
                patch("backend.adapters.parsing.vision_assist.httpx.Client", FakeClient),
                patch("backend.adapters.parsing.vision_assist.pinned_transport", return_value=object()),
                patch("backend.adapters.parsing.vision_assist.validate_model_endpoint"),
            ):
                describer = create_vision_describer(settings, registry)
                text, status = describer(image_path, "image/png", "fp-123")

        self.assertEqual(called_urls, ["https://ds.example/v1/chat/completions", "https://gpt.example/v1/chat/completions"])
        self.assertIn("海事提单示意图", text)
        self.assertEqual(status, "vision_assist_ok:gpt-vision")

    def test_vision_assist_source_has_no_hardcoded_model_names(self):
        source = Path("backend/adapters/parsing/vision_assist.py").read_text(encoding="utf-8")
        for forbidden in ("deepseek-flash", "gpt-4o", "haiku", "gemini"):
            self.assertNotIn(forbidden, source)


class ScannedPdfAndMinerUFallbackTests(unittest.TestCase):
    def test_sparse_pdf_page_uses_shared_visual_recognizer_after_pdftoppm(self):
        settings = load_settings()
        with tempfile.TemporaryDirectory() as tmp:
            pdf_path = Path(tmp) / "scan.pdf"
            pdf_path.write_bytes(b"%PDF-1.4\n")
            fake_reader = SimpleNamespace(pages=[SimpleNamespace(extract_text=lambda: "")])

            def fake_render(pdf: Path, out_dir: Path, *, max_pages: int):
                self.assertEqual(pdf, pdf_path)
                self.assertGreaterEqual(max_pages, 1)
                page_png = out_dir / "page-1.png"
                page_png.write_bytes(b"fake-page-png")
                return {1: page_png}

            fake_recognizer = SimpleNamespace(
                recognize=lambda p, media, fp: VisualRecognition(
                    vision_text="第1页扫描件转写：仲裁条款约定伦敦仲裁。",
                    vision_status="vision_assist_ok:gpt-vision",
                    ocr_text="仲裁条款",
                    ocr_status="ocr_available",
                )
            )
            parser = PdfParser(settings.materials, visual_recognizer=fake_recognizer)
            with (
                patch("pypdf.PdfReader", return_value=fake_reader),
                patch("backend.adapters.parsing.adapters.pdf._extract_pdftotext_pages", return_value=None),
                patch("backend.adapters.parsing.adapters.pdf._render_pdf_pages", side_effect=fake_render),
            ):
                parsed = parser.parse(MaterialInput(uri=str(pdf_path), material_id="m-pdf", name="scan.pdf", media_type="application/pdf"))

        self.assertEqual(parsed.manifest.status, "available")
        self.assertIn("仲裁条款约定伦敦仲裁", parsed.units[0].text)
        self.assertEqual(parsed.manifest.metadata.get("scanned_pages_recognized"), 1)

    def test_registry_falls_back_from_unavailable_mineru_to_native_pdf_parser(self):
        settings = load_settings()
        settings.materials.mineru_enabled = True
        settings.materials.mineru_mode = "local"
        settings.materials.mineru_runtime_ready = False
        with tempfile.TemporaryDirectory() as tmp:
            settings.materials.cache_root = str(Path(tmp) / "cache")
            pdf_path = Path(tmp) / "contract.pdf"
            pdf_path.write_bytes(b"%PDF-1.4\n")
            fake_reader = SimpleNamespace(pages=[SimpleNamespace(extract_text=lambda: "提单背面条款第一条：承运人责任期间。")])
            registry = MaterialParserRegistry(settings.materials)
            self.assertIsInstance(registry.parsers[1], MinerUAdapter)
            with (
                patch("pypdf.PdfReader", return_value=fake_reader),
                patch("backend.adapters.parsing.adapters.pdf._extract_pdftotext_pages", return_value=None),
            ):
                parsed = registry.parse(MaterialInput(uri=str(pdf_path), material_id="m-fallback", name="contract.pdf", media_type="application/pdf"))

        self.assertEqual(parsed.manifest.status, "available")
        self.assertEqual(parsed.manifest.parser, PdfParser.name)
        self.assertIn("承运人责任期间", parsed.units[0].text)

    def test_mineru_remote_succeeds_and_falls_back_on_error(self):
        settings = load_settings()
        settings.materials.mineru_enabled = True
        settings.materials.mineru_mode = "remote"
        settings.materials.mineru_endpoint = "https://mineru.example/file_parse"
        with tempfile.TemporaryDirectory() as tmp:
            settings.materials.cache_root = str(Path(tmp) / "cache")
            pdf_path = Path(tmp) / "academic.pdf"
            pdf_path.write_bytes(b"%PDF-1.4\n")

            class OkClient:
                def __init__(self, **_kwargs):
                    pass

                def __enter__(self):
                    return self

                def __exit__(self, *_args):
                    return False

                def post(self, *_args, **_kwargs):
                    return httpx.Response(200, json={"results": {"academic": {"md_content": "# 船舶碰撞责任\n表1 过失比例..."}}})

            registry = MaterialParserRegistry(settings.materials)
            with (
                patch("backend.adapters.parsing.adapters.mineru.validate_model_endpoint") as validate,
                patch("backend.adapters.parsing.adapters.mineru.pinned_transport", return_value=object()),
                patch("backend.adapters.parsing.adapters.mineru.httpx.Client", OkClient),
            ):
                parsed = registry.parse(MaterialInput(uri=str(pdf_path), material_id="m-mr-ok", name="academic.pdf"))
            validate.assert_called_once()
            self.assertEqual(parsed.manifest.status, "available")
            self.assertEqual(parsed.manifest.parser, MinerUAdapter.name)
            self.assertIn("船舶碰撞责任", parsed.units[0].text)

            class FailClient(OkClient):
                def post(self, *_args, **_kwargs):
                    return httpx.Response(503, json={"detail": "busy"})

            pdf_path2 = Path(tmp) / "academic_fail.pdf"
            pdf_path2.write_bytes(b"%PDF-1.4\nfallback")
            fake_reader = SimpleNamespace(pages=[SimpleNamespace(extract_text=lambda: "原生兜底提取：海商法第九章。")])
            with (
                patch("backend.adapters.parsing.adapters.mineru.validate_model_endpoint"),
                patch("backend.adapters.parsing.adapters.mineru.pinned_transport", return_value=object()),
                patch("backend.adapters.parsing.adapters.mineru.httpx.Client", FailClient),
                patch("pypdf.PdfReader", return_value=fake_reader),
                patch("backend.adapters.parsing.adapters.pdf._extract_pdftotext_pages", return_value=None),
            ):
                fallback = registry.parse(MaterialInput(uri=str(pdf_path2), material_id="m-mr-fb", name="academic_fail.pdf"))
            self.assertEqual(fallback.manifest.status, "available")
            self.assertEqual(fallback.manifest.parser, PdfParser.name)
            self.assertIn("海商法第九章", fallback.units[0].text)


class CanonicalizationAndBoundaryTests(unittest.TestCase):
    def test_docx_and_xlsx_use_max_uncompressed_bytes_above_30mb(self):
        settings = load_settings()
        self.assertGreater(settings.materials.max_uncompressed_bytes, settings.materials.max_file_bytes)
        self.assertEqual(settings.materials.max_uncompressed_bytes, 128 * 1024 * 1024)
        with tempfile.TemporaryDirectory() as tmp:
            settings.materials.max_file_bytes = 200
            settings.materials.max_uncompressed_bytes = 2000
            xlsx_path = Path(tmp) / "big_xml.xlsx"
            from openpyxl import Workbook

            wb = Workbook()
            ws = wb.active
            for i in range(40):
                ws.append([f"单元格文本内容{i:04d}", i, "海商法条文校验"])
            wb.save(xlsx_path)
            # Confirm compressed size <= 200 is tight or simulate file_size within max_file_bytes:
            settings.materials.max_file_bytes = xlsx_path.stat().st_size + 100
            with zipfile.ZipFile(xlsx_path) as zf:
                uncompressed = sum(m.file_size for m in zf.infolist())
            self.assertGreater(uncompressed, settings.materials.max_file_bytes)
            settings.materials.max_uncompressed_bytes = uncompressed + 4096
            parsed = SpreadsheetParser(settings.materials).parse(
                MaterialInput(uri=str(xlsx_path), material_id="m-xlsx", name="big_xml.xlsx")
            )
            self.assertEqual(parsed.manifest.status, "available")

    def test_text_parser_decodes_gb18030_chinese_without_mojibake(self):
        settings = load_settings()
        with tempfile.TemporaryDirectory() as tmp:
            gbk_path = Path(tmp) / "contract_gbk.txt"
            gbk_path.write_bytes("海商法第四十六条：承运人对集装箱装运货物的责任期间。".encode("gb18030"))
            parsed = TextParser(settings.materials).parse(
                MaterialInput(uri=str(gbk_path), material_id="m-gbk", name="contract_gbk.txt", media_type="text/plain")
            )
        self.assertEqual(parsed.manifest.status, "available")
        self.assertIn("承运人对集装箱装运货物的责任期间", parsed.units[0].text)

    def test_registry_canonicalizes_legacy_doc_via_soffice_into_docx_parser(self):
        settings = load_settings()
        with tempfile.TemporaryDirectory() as tmp:
            settings.materials.cache_root = str(Path(tmp) / "cache")
            legacy_doc = Path(tmp) / "legacy.doc"
            legacy_doc.write_bytes(b"legacy-doc-binary")
            fake_docx = Path(tmp) / "converted.docx"
            from docx import Document

            doc = Document()
            doc.add_paragraph("老版本 Word 合同正文：装卸时间与滞期费。")
            doc.save(fake_docx)

            def fake_convert(path: Path, out_dir: Path, *, timeout_seconds: float):
                target = out_dir / "legacy.docx"
                target.write_bytes(fake_docx.read_bytes())
                return target, "application/vnd.openxmlformats-officedocument.wordprocessingml.document"

            registry = MaterialParserRegistry(settings.materials)
            with patch("backend.adapters.parsing.canonicalize._convert_with_libreoffice", side_effect=fake_convert):
                parsed = registry.parse(MaterialInput(uri=str(legacy_doc), material_id="m-doc", name="legacy.doc"))

        self.assertEqual(parsed.manifest.status, "available")
        self.assertEqual(parsed.manifest.parser, DocxParser.name)
        self.assertIn("装卸时间与滞期费", parsed.units[0].text)

    def test_web_parser_enforces_endpoint_policy_ssrf_and_redirects(self):
        settings = load_settings()
        parser = WebParser(settings.materials)
        with patch("backend.adapters.parsing.adapters.web.validate_model_endpoint", side_effect=EndpointPolicyError("private_ip_blocked")):
            parsed = parser.parse(MaterialInput(uri="http://169.254.169.254/latest/meta-data/", material_id="m-web", name="meta"))
        self.assertEqual(parsed.manifest.status, "failed")
        self.assertIn("EndpointPolicyError", parsed.manifest.errors[0])


if __name__ == "__main__":
    unittest.main()
