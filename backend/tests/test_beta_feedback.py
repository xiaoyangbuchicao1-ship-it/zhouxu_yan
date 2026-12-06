"""Beta regressions: retrieval preflight, catalog safety, quota/cache and artifact progress."""

import hashlib
import json
import os
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx

from backend.adapters.llm.sqlite_directory import SqliteModelDirectory
from backend.adapters.search.research_cards import InformationCardRetriever
from backend.adapters.storage.orm_models import AccountModel, MaterialModel, ModelProfileModel, ModelProfileRevisionModel
from backend.config.settings import load_settings
from backend.contracts.events.streaming import StreamEvent
from backend.contracts.harness.lifecycle import RunEnvelope
from backend.contracts.modules.research_cards import InformationCardSearchInput
from backend.core.db import Database
from backend.core.errors import AppError
from backend.domains.admin.maintenance_service import RuntimeMaintenanceService
from backend.domains.agent.policies.delivery_gate import delivery_tool_gaps
from backend.domains.agent.policies.progress import _STAGE_BY_TOOL
from backend.domains.auth.preferences import DEFAULT_STARTER_COMMANDS
from backend.domains.maritime.router import task_file, task_file_preview
from backend.domains.models.catalog_service import ModelCatalogService
from backend.domains.models.provider_service import ModelProviderService
from backend.domains.workspace.router import _prepare_upload_quota
from backend.domains.workspace.run_projection import project_run_stages
from backend.domains.workspace.runs_router import download_artifact
from backend.domains.workspace.stream import ndjson_event_stream
from backend.skills.registry import default_skill_registry


class ResearchPreflightTests(unittest.IsolatedAsyncioTestCase):
    async def test_optional_filters_relax_only_after_empty_and_record_all_relaxations(self):
        for filters in ({"evidence_type": "论文"}, {"topics": ["bad"], "evidence_type": "case"}, {"evidence_type": "paper_excerpt"}):
            with self.subTest(filters=filters):
                async with httpx.AsyncClient() as client:
                    retriever = InformationCardRetriever(client, load_settings())
                    calls = []

                    async def search(query, **kwargs):
                        calls.append(kwargs)
                        empty = kwargs.get("topics") or kwargs.get("evidence_type") not in (None, "paper_excerpt")
                        return {"items": [] if empty else [{"card_id": "real-card"}]}

                    retriever._search = search
                    result = await retriever.search("海事论文", limit=6, **filters)
                self.assertEqual(result["items"], [{"card_id": "real-card"}])
                expected = [key for key in ("topics", "evidence_type") if key in filters] if filters["evidence_type"] != "paper_excerpt" else []
                self.assertEqual(result.get("filters_relaxed", []), expected)
                self.assertEqual(len(calls), 1 + len(expected))

    def test_schema_and_entrypoints_explicitly_name_filters_and_three_libraries(self):
        fields = InformationCardSearchInput.model_json_schema()["properties"]
        self.assertIn("paper_excerpt", fields["evidence_type"].get("description", ""))
        topics = fields["topics"].get("description", "")
        for topic in ("shipping_trade", "ship_seafarer", "liability_compensation", "contract_cargo", "jurisdiction_arbitration", "safety_emergency", "maritime_law_general", "pollution_environment"):
            self.assertIn(topic, topics)
        command = next(c for c in DEFAULT_STARTER_COMMANDS if c["trigger"] == "paper")
        skill = default_skill_registry().descriptor("csl-law-paper-generator")
        for tool in ("information_card_search", "dynamic_rag_search", "search_cases"):
            self.assertIn(tool, command["content"])
            self.assertIn(tool, skill.runtime_instructions)

    def test_gate_checks_only_available_uncalled_research_tools(self):
        research = {"information_card_search", "dynamic_rag_search", "search_cases"}
        active = [{"skill_id": "csl-law-paper-generator"}]
        receipts = [{"tool_name": "write", "outcome": "ok"}, {"tool_name": "paper_compile", "outcome": "ok"}]
        self.assertEqual(set(delivery_tool_gaps(None, active, receipts, available_tools=research)), research)
        not_executed = receipts + [{"tool_name": "information_card_search", "outcome": "error", "result": {"status": "not_executed"}}]
        self.assertEqual(set(delivery_tool_gaps(None, active, not_executed, available_tools=research)), research)
        for name, outcome in zip(sorted(research), ("empty", "error", "partial")):
            receipts.append({"tool_name": name, "outcome": outcome})
            research.remove(name)
            self.assertEqual(set(delivery_tool_gaps(None, active, receipts, available_tools=research | {name})), research)
        self.assertEqual(delivery_tool_gaps(None, active, receipts[:2], available_tools=set()), [])
        self.assertEqual(delivery_tool_gaps(None, [], [], available_tools=research), [])
        self.assertIn("paper_compile", delivery_tool_gaps(None, active, [], available_tools=set()))


class DatabaseFixture(unittest.TestCase):
    def setUp(self):
        self.db = Database("sqlite:///:memory:")
        self.db.initialize()
        self.addCleanup(self.db.dispose)
        now = datetime.now(timezone.utc)
        with self.db.session() as session:
            session.add(AccountModel(id="admin", email="admin@example.test", password_hash="unused", role="admin", status="active", created_at=now, updated_at=now))
            session.commit()
        self.settings = load_settings()


class ModelCatalogSafetyTests(DatabaseFixture):
    def setUp(self):
        super().setUp()
        self.providers = ModelProviderService(self.db)
        self.provider = self.providers.create_provider(actor_id="admin", data={"name": "Test", "base_url": "https://example.com/v1", "default_protocol": "openai_chat_completions", "auth_style": "none"})
        self.directory = SqliteModelDirectory(self.db, self.settings)
        self.catalog = ModelCatalogService(self.db, self.settings, self.directory)

    def create(self, **extra):
        return self.catalog.create_profile(actor_id="admin", data={"provider_id": self.provider["id"], "upstream_model_id": "test-model", "label": "Test", **extra})

    def test_legacy_vision_normalized_on_create_update_and_historical_read(self):
        for raw, expected in (("true", "confirmed"), ("false", "unsupported")):
            with self.subTest(raw=raw):
                model = self.create(capabilities={"vision": raw})
                self.assertEqual(model["capabilities"]["vision"], expected)
                model = self.catalog.update_profile(actor_id="admin", profile_id=model["profile_id"], data={"capabilities": {"vision": raw}})
                self.assertEqual(model["capabilities"]["vision"], expected)
                with self.db.session() as session:
                    revision = session.get(ModelProfileRevisionModel, f'{model["profile_id"]}:r2')
                    facts = json.loads(revision.facts_json)
                    facts["capabilities"]["vision"] = raw
                    revision.facts_json = json.dumps(facts)
                    session.commit()
                self.assertEqual(self.directory.resolve(model["profile_id"]).profile.capabilities.vision, expected)
                self.assertEqual(self.directory.resolve(model["profile_id"], profile_revision_id=f'{model["profile_id"]}:r2').profile.capabilities.vision, expected)

    def test_default_routing_changes_disable_and_unverify_even_if_form_sends_old_flags(self):
        for changes in ({"upstream_model_id": "new-model"}, {"protocol_override": "deepseek_chat_completions"}):
            with self.subTest(changes=changes):
                model = self.create()
                self.assertFalse(model["enabled"])
                with self.db.session() as session:
                    row = session.get(ModelProfileModel, model["profile_id"])
                    row.enabled = row.is_default = True
                    row.verification_json = json.dumps({"connectivity": {"status": "verified"}})
                    session.commit()
                saved = self.catalog.update_profile(actor_id="admin", profile_id=model["profile_id"], data={**changes, "enabled": True, "is_default": True})
                self.assertFalse(saved["enabled"])
                self.assertFalse(saved["is_default"])
                self.assertEqual(saved["connectivity_status"], "unverified")
                with self.assertRaises(AppError) as caught:
                    self.catalog.update_profile(actor_id="admin", profile_id=model["profile_id"], data={"enabled": True})
                self.assertEqual(caught.exception.code, "model_connectivity_unverified")

    def test_new_models_cannot_bypass_connectivity_gate(self):
        with self.assertRaises(AppError) as caught:
            self.create(enabled=True)
        self.assertEqual(caught.exception.code, "model_connectivity_unverified")


class StorageSafetyTests(DatabaseFixture):
    def test_unlimited_quota_and_positive_quota(self):
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(database=self.db)))
        for mb, expected in ((0, None), (-1, None), (3, 3 * 1024 * 1024)):
            with self.subTest(mb=mb), patch("backend.domains.workspace.router.load_ops_config", return_value=SimpleNamespace(material_quota_mb=mb)):
                self.assertEqual(_prepare_upload_quota(request, SimpleNamespace(id="admin")), expected)

    def test_cleanup_preserves_active_and_unidentified_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.settings.materials.cache_root = str(root / "cache")
            self.settings.materials.storage_root = str(root / "originals")
            self.settings.execution.workspace_root = str(root / "work")
            now = datetime.now(timezone.utc)
            with self.db.session() as session:
                session.add(MaterialModel(id="a" * 32, account_id="admin", session_id="s", filename="paper.txt", media_type="text/plain", size_bytes=10, checksum="same", storage_key="k", created_at=now, updated_at=now))
                session.commit()
            dirs = []
            for i, body in enumerate(({"manifest": {"material_id": "a" * 32}}, {"manifest": {"material_id": "deleted"}}, None, "broken", {"manifest": {"material_id": "deleted-original", "content_fingerprint": "same"}})):
                folder = root / "cache" / hashlib.sha256(str(i).encode()).hexdigest()
                folder.mkdir(parents=True)
                if body is not None:
                    (folder / "material.json").write_text(body if isinstance(body, str) else json.dumps(body), encoding="utf-8")
                os.utime(folder, (time.time() - 7200,) * 2)
                dirs.append(folder)
            service = RuntimeMaintenanceService(database=self.db, settings=self.settings, database_path=None, run_store_path=None, backups_dir=root / "backups")
            targets, _ = service._safe_cleanup_targets()
            self.assertEqual({p for _, p, _, _ in targets}, {dirs[1]})
            service.run_cleanup()
            self.assertEqual([p.exists() for p in dirs], [True, False, True, True, True])


class ArtifactAndProgressTests(unittest.IsolatedAsyncioTestCase):
    async def test_downloads_allow_three_terminal_states_and_preserve_checks(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = load_settings()
            settings.execution.workspace_root = tmp
            path = Path(tmp) / "u" / "c" / "paper.pdf"
            path.parent.mkdir(parents=True)
            path.write_bytes(b"test-pdf")
            meta = {"artifact_id": "a", "relative_path": "paper.pdf", "name": "paper.pdf", "size_bytes": 8, "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
            run = SimpleNamespace(account_id="u", conversation_id="c", status="succeeded", execution_state={"artifacts": [meta]})
            coordinator = SimpleNamespace(run=AsyncMock(return_value=run), scheduler=SimpleNamespace(get_run=AsyncMock(return_value=run)))
            request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(settings=settings, run_coordinator=coordinator)))
            user = SimpleNamespace(id="u")
            with patch("backend.domains.workspace.runs_router._require_conv_owner"):
                for handler, kwargs in ((task_file, {"user": user}), (task_file_preview, {"user": user}), (download_artifact, {"principal": user})):
                    for status in ("succeeded", "paused", "failed", "running", "queued", "pausing", "waiting_user"):
                        with self.subTest(handler=handler.__name__, status=status):
                            run.status = status
                            call = handler("r", "a", request=request, conversation_id="c", **kwargs)
                            if status in {"succeeded", "paused", "failed"}:
                                self.assertEqual(Path((await call).path), path)
                            else:
                                with self.assertRaises(AppError):
                                    await call
                    run.status = "paused"
                    run.account_id = "another"
                    with self.assertRaises(AppError):
                        await handler("r", "a", request=request, conversation_id="c", **kwargs)
                    run.account_id = "u"
                    meta["sha256"] = "tampered"
                    with self.assertRaises(AppError):
                        await handler("r", "a", request=request, conversation_id="c", **kwargs)
                    meta["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()

    async def test_stream_and_snapshot_keep_all_tool_stages_and_detail(self):
        stages = set(_STAGE_BY_TOOL.values()) | {"action"}
        events = [{"stage": stage, "label": stage, "round": 4, "detail": "命中 2 条"} for stage in sorted(stages)]
        projected = project_run_stages(events, status="paused")
        self.assertEqual({s.id for s in projected}, stages)
        self.assertTrue(all(s.details == ["命中 2 条"] for s in projected))
        event = StreamEvent(type="progress", run_id="r", sequence=1, stage="paper_searching", label="检索论文", round=4, detail="命中 2 条")
        run = RunEnvelope(run_id="r", session_id="c", status="paused", payload={"text": "x"})
        hub = SimpleNamespace(stream_events_since=lambda **kw: [event] if kw["after_sequence"] == 0 else [])
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace()), is_disconnected=AsyncMock(return_value=False))
        lines = [json.loads(line) async for line in ndjson_event_stream(request=request, run_id="r", after_sequence=0, timeout_seconds=1, heartbeat_seconds=0, hub=hub, get_run=AsyncMock(return_value=run), sync_run=lambda _: None, to_run_view=lambda _: {}, is_authorized=lambda: True)]
        self.assertEqual(lines[0]["round"], 4)
        self.assertEqual(lines[0]["detail"], "命中 2 条")
