"""B-15..B-29 回归边界：先固定安全与并发合同，再实现。"""

from __future__ import annotations

import inspect
import io
import os
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
from pydantic import SecretStr

from backend.adapters.llm.probe import probe_relay_models
from backend.adapters.llm.relay_config import RelayConfig
from backend.adapters.parsing.adapters.common import ZipByteBudget, read_zip_member_limited
from backend.adapters.parsing.registry import MaterialParserRegistry
from backend.adapters.sandbox.docker import DockerProvider
from backend.adapters.tools.material_read import MaterialReadTool
from backend.adapters.tools.paper_compile import PaperCompileTool
from backend.config.settings import load_settings
from backend.contracts.modules.loop import ActionRequest
from backend.contracts.modules.materials import MaterialInput
from backend.contracts.schemas.core import ModuleRequest, PortError
from backend.core.errors import AppError
from backend.core.deps import client_ip
from backend.domains.auth.captcha import CaptchaService
from backend.domains.auth.preferences import AccountPreferenceService
from backend.domains.workspace import router as workspace_router
from backend.adapters.search.corpus_reader import CorpusSourceRepository


class ZipStreamingTests(unittest.TestCase):
    def test_real_uncompressed_bytes_are_counted_even_when_header_lies(self):
        class Member:
            filename = "payload.bin"

        class Archive:
            def open(self, _member):
                return io.BytesIO(b"0123456789abcdef")

        budget = ZipByteBudget(total_limit=8, member_limit=64)
        with self.assertRaises(ValueError):
            read_zip_member_limited(Archive(), Member(), budget)

    def test_package_reader_uses_streaming_member_reads(self):
        source = inspect.getsource(__import__("backend.skills.packages", fromlist=["read_package"]))
        self.assertIn("read_zip_member_limited", source)
        self.assertNotIn("raw_files[path] = archive.read(member)", source)


class ProxyAndInlineBoundaryTests(unittest.IsolatedAsyncioTestCase):
    async def test_direct_api_does_not_accept_forged_cloudflare_ip(self):
        request = SimpleNamespace(
            client=SimpleNamespace(host="127.0.0.1"),
            headers={"cf-connecting-ip": "203.0.113.20"},
        )
        with patch.dict(os.environ, {"ZHOUXU_TRUST_CLOUDFLARE": "0"}, clear=False):
            self.assertEqual(client_ip(request), "127.0.0.1")

    async def test_inline_download_rejects_active_content_and_sets_headers(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "unsafe.svg"
            path.write_text("<svg/>", encoding="utf-8")
            record = SimpleNamespace(media_type="image/svg+xml", filename="unsafe.svg")
            material = SimpleNamespace(uri=str(path))
            request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace()))
            with patch.object(workspace_router, "require_state", return_value=SimpleNamespace(resolve_for_account=lambda **_: (record, material))):
                response = await workspace_router.download_workspace_material("m", request, inline=True, principal=SimpleNamespace(id="u"))
            self.assertEqual(response.headers["x-content-type-options"], "nosniff")
            self.assertIn("sandbox", response.headers["content-security-policy"])
            self.assertIn("attachment", response.headers["content-disposition"])


class EndpointIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_relay_probe_validates_and_uses_pinned_transport_by_default(self):
        async def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path.endswith("/models"):
                return httpx.Response(200, json={"data": [{"id": "m"}]})
            return httpx.Response(200, json={"model": "m", "choices": [{"message": {"content": "ok"}}]})

        with patch("backend.adapters.llm.probe.validate_model_endpoint") as validate:
            await probe_relay_models(
                RelayConfig("https://relay.example/v1", SecretStr("k"), "test"),
                ["m"],
                transport=httpx.MockTransport(handler),
            )
        validate.assert_called_once()

    def test_vision_assist_declares_endpoint_policy_and_no_redirects(self):
        source = Path("backend/adapters/parsing/vision_assist.py").read_text(encoding="utf-8")
        self.assertIn("validate_model_endpoint", source)
        self.assertIn("follow_redirects=False", source)
        self.assertIn("pinned_transport", source)

    def test_vision_assist_returns_successful_upstream_text(self):
        from backend.adapters.parsing.vision_assist import create_vision_describer

        class FakeClient:
            def __init__(self, **kwargs):
                self.kwargs = kwargs

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def post(self, *_args, **_kwargs):
                return httpx.Response(
                    200,
                    json={"choices": [{"message": {"content": "图中是海事流程图。"}}]},
                )

        profile = SimpleNamespace(
            profile_id="vision-test",
            model_id="vision-model",
            configured=True,
            available=True,
            capabilities=SimpleNamespace(vision="confirmed"),
            protocol="openai_chat_completions",
        )
        revision = SimpleNamespace(
            profile=profile,
            endpoint="https://vision.example/v1/chat/completions",
            auth_style="bearer",
        )
        registry = SimpleNamespace(
            directory=SimpleNamespace(list_current=lambda: [revision]),
            credential=lambda _revision: SecretStr("secret"),
        )
        settings = load_settings()
        settings.materials.vision_assist_enabled = True
        settings.materials.max_inline_image_bytes = 1000
        with tempfile.TemporaryDirectory() as tmp:
            settings.materials.cache_root = tmp
            image_path = Path(tmp) / "diagram.png"
            image_path.write_bytes(b"not-a-real-png-but-small")
            with (
                patch("backend.adapters.parsing.vision_assist.httpx.Client", FakeClient),
                patch("backend.adapters.parsing.vision_assist.pinned_transport", return_value=object()),
                patch("backend.adapters.parsing.vision_assist.validate_model_endpoint"),
            ):
                describer = create_vision_describer(settings, registry)
                text, status = describer(image_path, "image/png", "fingerprint")
        self.assertEqual(text, "图中是海事流程图。")
        self.assertEqual(status, "vision_assist_ok:vision-test")


class AuthAndSandboxBoundaryTests(unittest.TestCase):
    def test_preferences_use_atomic_conflict_safe_initialization(self):
        source = inspect.getsource(AccountPreferenceService._ensure_pref_row)
        self.assertIn("on_conflict_do_nothing", source)

    def test_paper_compile_honors_configured_execution_provider(self):
        settings = load_settings()
        settings.execution.provider = "docker"
        tool = PaperCompileTool(settings)
        self.assertIsInstance(tool.execution, DockerProvider)

    def test_recovery_rejects_symlink_journal(self):
        source = Path("backend/adapters/sandbox/workspace.py").read_text(encoding="utf-8")
        self.assertIn("journal.is_symlink()", source)


class CorpusAndMaterialBoundaryTests(unittest.TestCase):
    def test_explicit_information_cards_directory_wins_over_default(self):
        settings = load_settings()
        with tempfile.TemporaryDirectory() as tmp:
            configured = Path(tmp) / "configured"
            configured.mkdir()
            (configured / "cards.jsonl").write_text("{}\n", encoding="utf-8")
            settings.research_cards.information_cards_dir = str(configured)
            repo = CorpusSourceRepository(settings)
            self.assertEqual(repo._information_release_dir(), configured.resolve())

    def test_missing_material_is_a_recoverable_continuation_notice(self):
        source = Path("backend/domains/agent/executor.py").read_text(encoding="utf-8")
        self.assertIn("material_unavailable", source)
        self.assertIn("continuation_guidance", source)


class CaptchaAndToolErrorTests(unittest.TestCase):
    def test_empty_or_short_captcha_trail_is_rejected(self):
        service = CaptchaService()
        service._challenges["c"] = {"target_x": 10, "expires_at": time.time() + 30, "client_ip": ""}
        ok, _token, code = service.verify_challenge(challenge_id="c", x=10, duration_ms=300, trail=[])
        self.assertFalse(ok)
        self.assertEqual(code, "trajectory_invalid")

    def test_material_read_internal_failure_keeps_system_error_code(self):
        settings = load_settings()

        class Catalog:
            def read(self, *_args, **_kwargs):
                raise RuntimeError("disk exploded")

        tool = MaterialReadTool(Catalog(), settings)
        request = ModuleRequest(
            run_id="r",
            call_id="c",
            input=ActionRequest(tool_name="read_material", arguments={"material_id": "m"}),
        )
        with self.assertRaises(PortError) as ctx:
            import asyncio

            asyncio.run(tool.execute_context(request))
        self.assertEqual(ctx.exception.error.code, "material_processing_failed")


class PerformanceContractTests(unittest.TestCase):
    def test_run_store_read_only_connections_have_busy_timeout(self):
        source = Path("backend/adapters/storage/run_store.py").read_text(encoding="utf-8")
        for line in source.splitlines():
            if "sqlite3.connect(" in line:
                self.assertTrue("timeout=30" in line or "_connection" in line, line)

    def test_registry_uses_precomputed_hash_and_per_key_singleflight(self):
        source = Path("backend/adapters/parsing/registry.py").read_text(encoding="utf-8")
        self.assertIn("_ADAPTER_CODE_HASH", source)
        self.assertIn("_singleflight", source)
        self.assertNotIn("with _artifact_lock:", source)

    def test_stream_uses_eventhub_wait_and_keeps_after_sequence(self):
        source = Path("backend/domains/workspace/stream.py").read_text(encoding="utf-8")
        self.assertIn("hub.subscribe", source)
        self.assertIn("queue.get", source)
        self.assertIn("after_sequence", source)


if __name__ == "__main__":
    unittest.main()
