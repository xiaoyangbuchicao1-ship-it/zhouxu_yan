"""收尾缺陷回归：先固定真实边界，再以最小改动修复。"""

from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx

from backend.adapters.llm.balance import probe_provider_balance
from backend.adapters.search.cases import CaseRetriever
from backend.adapters.search.corpus.cases import text_hash
from backend.adapters.storage.orm_models import (
    AccountModel,
    BusinessAuditModel,
    ModelProfileModel,
    SkillModel,
)
from backend.adapters.storage.run_store import SQLiteRunStore
from backend.config.settings import load_settings
from backend.contracts.events.streaming import StreamEvent
from backend.contracts.harness.lifecycle import PersistedSession, RunEnvelope, SessionSnapshot
from backend.contracts.workbench import WorkbenchSubmitRunRequest
from backend.core.db import Database
from backend.domains.admin.accounts_service import AdminAccountsService
from backend.domains.agent.scheduler import InMemoryRunScheduler
from backend.domains.models.catalog_service import ModelCatalogService
from backend.domains.models.probe_service import ModelProbeService
from backend.domains.models.provider_service import ModelProviderService
from backend.domains.workspace.run_projection import workbench_run_view
from backend.domains.workspace.stream import EventHub
from backend.domains.maritime.search_service import MaritimeSearchService
from backend.skills.registry import default_skill_registry
from start.common import ensure_indexes


class StartupPublishTests(unittest.TestCase):
    def test_law_publish_run_dir_is_writable_temp_and_success_cleans_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            script = root / "opensearch" / "opensearch_delivery" / "scripts" / "maritime_index.py"
            script.parent.mkdir(parents=True)
            script.write_text("# test", encoding="utf-8")
            with patch.object(ensure_indexes, "run_checked") as run_checked:
                ensure_indexes.publish_law(root, Path("python"), "http://opensearch")
            commands = [call.args[0] for call in run_checked.call_args_list]
            run_dirs = [Path(command[command.index("--run-dir") + 1]) for command in commands]
            self.assertTrue(run_dirs)
            self.assertTrue(all(".ai-tmp" not in path.parts for path in run_dirs))
            self.assertFalse(run_dirs[0].exists())
            self.assertTrue(all(command[command.index("--root") + 1] == str(root / "opensearch") for command in commands))

    def test_law_publish_failure_keeps_temp_dir_for_diagnostics(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            script = root / "opensearch" / "opensearch_delivery" / "scripts" / "maritime_index.py"
            script.parent.mkdir(parents=True)
            script.write_text("# test", encoding="utf-8")
            with patch.object(ensure_indexes, "run_checked", side_effect=RuntimeError("boom")) as run_checked:
                with self.assertRaises(RuntimeError):
                    ensure_indexes.publish_law(root, Path("python"), "http://opensearch")
            run_dir = Path(run_checked.call_args.args[0][run_checked.call_args.args[0].index("--run-dir") + 1])
            self.assertTrue(run_dir.exists())
            self.assertTrue(".ai-tmp" not in run_dir.parts)
            shutil.rmtree(run_dir)


class MaritimeRetrievalTests(unittest.IsolatedAsyncioTestCase):
    async def test_laws_filter_articles_and_normalize_list_locator(self):
        settings = load_settings()
        retriever = SimpleNamespace()

        async def search(body):
            retriever.body = body
            return [{
                "_id": "chunk-1",
                "_score": 2.0,
                "_source": {
                    "chunk_id": "chunk-1",
                    "document_id": "law-1",
                    "document_name": "海商法",
                    "article_no": "",
                    "section_path": ["第一章 总则", "第一条"],
                    "chunk_text": "内容",
                    "is_current": True,
                },
            }]

        retriever._search = search
        service = MaritimeSearchService(settings, law_retriever=retriever, source_repo=SimpleNamespace())
        result = await service._search_laws("碰撞", current_only=True, limit=8)
        filters = retriever.body["query"]["bool"]["filter"]
        self.assertIn({"term": {"kind": "article"}}, filters)
        self.assertIsInstance(result["items"][0]["locator"], str)
        self.assertIn("第一章 总则", result["items"][0]["locator"])


class CaseRetrievalTests(unittest.IsolatedAsyncioTestCase):
    async def test_mapping_is_cached_and_missing_encoder_uses_bm25(self):
        retriever = CaseRetriever.__new__(CaseRetriever)
        retriever.cfg = SimpleNamespace(default_results=6, max_results=8, candidates=2, excerpt_chars=200)
        retriever.encoder = None
        retriever._validated = False
        row = {
            "chunk_id": "chunk-1", "case_id": "HH123", "title": "测试案例", "snapshot_id": "case_0123456789abcdef",
            "source_sha256": "source", "start": 0, "end": 4, "text": "海事案例", "text_sha256": text_hash("海事案例"),
        }
        retriever.source = SimpleNamespace(
            version="case_0123456789abcdef", manifest={"snapshot_id": "case_0123456789abcdef"},
            chunks=[row], by_id={row["chunk_id"]: row}, validate_chunk=lambda value: None,
        )
        retriever.index = "cases"
        calls = []

        class Response:
            def __init__(self, payload):
                self.payload = payload

            def raise_for_status(self):
                return None

            def json(self):
                return self.payload

        async def request(method, path, **kwargs):
            calls.append((method, path, kwargs))
            if path.endswith("/_mapping"):
                return Response({"cases": {"mappings": {"_meta": {
                    "snapshot_id": retriever.source.version,
                    "manifest_sha256": text_hash(json.dumps(retriever.source.manifest, sort_keys=True)),
                }}}})
            return Response({"hits": {"hits": [{"_source": row}], "total": {"value": 1}}})

        retriever.client = SimpleNamespace(request=request)
        first = await retriever.search("海事", limit=2)
        second = await retriever.search("法律", limit=2)
        self.assertEqual(first["method"], "bm25")
        self.assertEqual(second["method"], "bm25")
        self.assertEqual(sum(path.endswith("/_mapping") for _, path, _ in calls), 1)
        search_calls = [item for item in calls if item[1].endswith("/_search")]
        self.assertEqual(len(search_calls), 2)
        self.assertTrue(search_calls[0][2]["json"]["query"]["bool"]["filter"])


class ModelProbeClosingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.db = Database("sqlite:///:memory:")
        self.db.initialize()
        now = datetime.now(timezone.utc)
        with self.db.session() as session:
            session.add(AccountModel(id="admin", email="admin@example.test", password_hash="unused", role="admin", status="active", created_at=now, updated_at=now))
            session.commit()
        self.provider = ModelProviderService(self.db).create_provider(
            actor_id="admin",
            data={"name": "测试服务商", "base_url": "https://example.test/v1", "default_protocol": "openai_chat_completions", "auth_style": "none"},
        )

    async def asyncTearDown(self):
        self.db.dispose()

    async def test_unsupported_discovery_has_stable_error_code(self):
        from backend.adapters.llm.probe import ProviderDiscoveryResult

        service = ModelProbeService(self.db)
        with patch("backend.domains.models.probe_service.discover_provider_models", new=AsyncMock(return_value=ProviderDiscoveryResult(False, [], "服务商不支持模型发现"))):
            result = await service.test_provider(actor_id="admin", provider_id=self.provider["id"])
        self.assertEqual(result["error_code"], "provider_probe_requires_model")
        self.assertRegex(result["error_code"], r"^[a-z0-9_]+$")

    async def test_profile_probe_does_not_write_after_profile_revision_advances(self):
        catalog = ModelCatalogService(self.db, load_settings(), SimpleNamespace())
        profile = catalog.create_profile(actor_id="admin", data={"provider_id": self.provider["id"], "upstream_model_id": "test-model", "label": "测试模型"})
        service = ModelProbeService(self.db)

        async def probe_and_advance(*_args):
            with self.db.session() as session:
                row = session.get(ModelProfileModel, profile["profile_id"])
                row.current_revision = 2
                session.commit()
            from backend.adapters.llm.session_probe import SessionProbeResult
            return SessionProbeResult(ok=True, latency_ms=1, stage="stream")

        with patch.object(service, "_session_probe", new=probe_and_advance):
            result = await service.test_profile(actor_id="admin", profile_id=profile["profile_id"])
        self.assertTrue(result["ok"])
        with self.db.session() as session:
            row = session.get(ModelProfileModel, profile["profile_id"])
            self.assertEqual(row.current_revision, 2)
            verification = json.loads(row.verification_json or "{}")
            self.assertEqual(verification.get("connectivity", {}).get("status"), "unverified")


class BalanceClosingTests(unittest.IsolatedAsyncioTestCase):
    async def test_oneapi_usage_failure_is_unknown_and_unlimited_stays_unlimited(self):
        usage_calls = 0

        async def failed_usage(request):
            nonlocal usage_calls
            if request.url.path.endswith("/subscription"):
                return httpx.Response(200, json={"hard_limit_usd": 100.0})
            if request.url.path.endswith("/usage"):
                usage_calls += 1
                return httpx.Response(200, headers={"content-type": "text/html"}, text="gateway error")
            return httpx.Response(404, json={})

        res = await probe_provider_balance("https://relay.example.test/v1", "custom", "bearer", "sk", transport=httpx.MockTransport(failed_usage))
        self.assertEqual(res.status, "unknown")
        self.assertTrue(res.supported)
        self.assertIsNone(res.total_balance)
        self.assertIsNone(res.used_amount)
        self.assertGreater(usage_calls, 0)

        async def unlimited(request):
            self.assertTrue(request.url.path.endswith("/subscription"))
            return httpx.Response(200, json={"hard_limit_usd": 100_000_000})

        unlimited_result = await probe_provider_balance("https://relay.example.test/v1", "custom", "bearer", "sk", transport=httpx.MockTransport(unlimited))
        self.assertEqual(unlimited_result.status, "ok")
        self.assertEqual(unlimited_result.display, "无限额度")


class AdminClosingTests(unittest.TestCase):
    def setUp(self):
        self.db = Database("sqlite:///:memory:")
        self.db.initialize()
        now = datetime.now(timezone.utc)
        with self.db.session() as session:
            session.add_all([
                AccountModel(id="admin", email="admin@example.test", password_hash="unused", role="admin", status="active", created_at=now, updated_at=now),
                AccountModel(id="user", email="user@example.test", password_hash="unused", role="user", status="active", created_at=now, updated_at=now),
                BusinessAuditModel(id="old", actor_id="admin", action="old", target_account_id=None, resource_type="system", created_at=now - timedelta(days=2)),
                BusinessAuditModel(id="new", actor_id="admin", action="new", target_account_id=None, resource_type="system", created_at=now - timedelta(hours=2)),
                SkillModel(id="skill-1", owner_id="user", name="一", summary="", instructions="", created_at=now.isoformat(), updated_at=now.isoformat()),
                SkillModel(id="skill-2", owner_id="user", name="二", summary="", instructions="", created_at=now.isoformat(), updated_at=now.isoformat()),
            ])
            session.commit()

    def tearDown(self):
        self.db.dispose()

    def test_overview_counts_only_recent_audit_events(self):
        self.assertEqual(AdminAccountsService(self.db).overview_counts()["audit_events"], 1)

    def test_delete_account_returns_skill_count_before_cascade(self):
        result = AdminAccountsService(self.db).delete_account(actor_id="admin", account_id="user", force=True)
        self.assertEqual(result["skills_deleted"], 2)


class WorkspaceClosingTests(unittest.IsolatedAsyncioTestCase):
    async def test_steer_validates_attached_material_ids(self):
        from backend.domains.workspace import runs_router

        run = RunEnvelope(session_id="conv", conversation_id="conv", account_id="user", payload={"text": "旧问题", "mode": "work"}, status="running")
        coordinator = SimpleNamespace(steer=AsyncMock(return_value=(None, run)))
        ws = SimpleNamespace(list_conversation_material_ids=lambda **_: [])
        state = SimpleNamespace(run_coordinator=coordinator, workspace_service=ws)
        request = SimpleNamespace(app=SimpleNamespace(state=state))
        body = WorkbenchSubmitRunRequest(conversation_id="conv", text="补充", dispatch_mode="steer", target_run_id=run.run_id, attached_material_ids=["m-attached"])
        principal = SimpleNamespace(id="user", role="user")
        with (
            patch.object(runs_router, "_require_conv_owner", return_value=SimpleNamespace(mode="work")),
            patch.object(runs_router, "_resolve_run_facts", return_value={}),
            patch.object(runs_router, "_resolve_model_for_run", return_value=("model", "none", None)),
            patch.object(runs_router, "_resolve_material_ids") as resolve_material_ids,
            patch.object(runs_router, "_sync"),
            patch.object(runs_router, "workbench_run_view", return_value=workbench_run_view(run)),
        ):
            await runs_router.submit_run("conv", body, request, principal)
        resolve_material_ids.assert_any_call(request, principal, "conv", ["m-attached"])

    async def test_progress_sequence_reaches_hot_store_and_scheduler_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = SQLiteRunStore(Path(tmp) / "runs.sqlite3")
            run = RunEnvelope(session_id="conv", conversation_id="conv", account_id="user", payload={"text": "x"}, status="paused")
            await store.save(PersistedSession(snapshot=SessionSnapshot(session_id="conv", active_run_id=None, runs=[run]), input_requests=[]))
            hub = EventHub(store)
            hub.emit_stream(StreamEvent(run_id=run.run_id, type="progress", stage="paper_searching", detail="命中"))
            loaded = await store.load(session_id="conv")
            self.assertEqual(loaded.snapshot.runs[0].last_sequence, 1)
            scheduler = InMemoryRunScheduler(SimpleNamespace(), store=store)
            await scheduler.recover()
            snapshot = await scheduler.snapshot(session_id="conv")
            self.assertEqual(snapshot.runs[0].last_sequence, 1)
            store.close()

    async def test_scheduler_emits_server_busy_when_global_slots_full(self):
        import asyncio
        from backend.contracts.modules.loop import RunInput, RunResult
        from backend.domains.workspace.coordinator import RunCoordinator
        from backend.domains.workspace.run_projection import project_run_stages

        started = asyncio.Event()
        release = asyncio.Event()

        class BlockingExecutor:
            async def execute(self, run, control):
                if run.conversation_id == "conv-1":
                    started.set()
                    await release.wait()
                return RunResult(run_id=run.run_id, status="succeeded", answer="ok", elapsed_seconds=0.01)

        hub = EventHub()
        coordinator = RunCoordinator(
            BlockingExecutor(),
            run_store=None,
            max_concurrent_runs=1,
            event_hub=hub,
        )
        try:
            await coordinator.submit(session_id="conv-1", conversation_id="conv-1", account_id="u1", payload=RunInput(text="one", mode="chat"))
            await started.wait()
            _, run2 = await coordinator.submit(session_id="conv-2", conversation_id="conv-2", account_id="u2", payload=RunInput(text="two", mode="chat"))
            await asyncio.sleep(0.05)
            events = hub.stream_events_since(run_id=run2.run_id, after_sequence=0)
            busy_events = [ev for ev in events if ev.stage == "server_busy"]
            self.assertTrue(busy_events, f"expected server_busy progress event, got {events}")
            self.assertEqual(busy_events[0].label, "服务器繁忙，请稍后再试")
            projected = project_run_stages([ev.model_dump(mode="json") for ev in events], status="running")
            self.assertEqual(projected[0].label, "服务器繁忙，请稍后再试")
        finally:
            release.set()
            await coordinator.shutdown()

    async def test_continue_run_clears_stale_steer_and_avoids_delivered_stage_duplication(self):
        from backend.contracts.modules.loop import RunInput, RunResult
        from backend.domains.agent.executor import HarnessRunExecutor
        from backend.domains.workspace.coordinator import RunCoordinator

        captured = {}

        class FakeHarness:
            settings = SimpleNamespace(
                model=SimpleNamespace(thinking_mode="none"),
                prompts={"continue_visible": "已展示前文"},
            )
            streams = None

            async def run(self, value, control, *, recovery=None, **kwargs):
                captured["facts"] = dict(value.facts)
                captured["recovery"] = dict(recovery or {})
                return RunResult(run_id=kwargs["run_id"], status="succeeded", answer="全新撰写完成", elapsed_seconds=0.01)

        store = None
        harness = FakeHarness()
        executor = HarnessRunExecutor(harness)
        coordinator = RunCoordinator(executor, run_store=store)
        try:
            _, created = await coordinator.submit(
                session_id="conv-c",
                conversation_id="conv-c",
                account_id="u1",
                payload=RunInput(
                    text="写论文",
                    mode="work",
                    facts={"user_answers": {"req-up": "升级工作模式", "steer:old": "先汇报进展然后停下"}},
                ),
            )
            # Wait for initial run completion then pause/fail state simulation via checkpointed run envelope
            for _ in range(40):
                cur = await coordinator.run(session_id="conv-c", run_id=created.run_id)
                if cur.status == "succeeded":
                    break
                await __import__("asyncio").sleep(0.01)
            # Re-test directly against scheduler session envelope with partial_output & paused status
            async with coordinator.scheduler._lock:
                s = coordinator.scheduler._require_session("conv-c")
                r = s.runs[created.run_id]
                r.status = "paused"
                r.partial_output = "进展：还没有写，请回复继续。"
                r.execution_state = {"schema_version": 2, "has_checkpoint": True}
            captured.clear()
            await coordinator.continue_run(session_id="conv-c", run_id=created.run_id)
            for _ in range(40):
                cur = await coordinator.run(session_id="conv-c", run_id=created.run_id)
                if cur.status == "succeeded":
                    break
                await __import__("asyncio").sleep(0.01)
            answers = captured["facts"].get("user_answers") or {}
            self.assertNotIn("steer:old", answers)
            self.assertEqual(answers.get("req-up"), "升级工作模式")
            self.assertEqual(captured["recovery"].get("delivered_stages", []), [])
            self.assertTrue(captured["recovery"].get("continuation_guidance"))
        finally:
            await coordinator.shutdown()

    def test_anthropic_truncated_tool_json_at_max_tokens_normalizes_to_length(self):
        from backend.adapters.llm.anthropic import AnthropicMessagesModel
        from backend.config.settings import load_settings

        settings = load_settings()
        model = AnthropicMessagesModel.__new__(AnthropicMessagesModel)
        model.settings = settings
        req = SimpleNamespace(input=SimpleNamespace(purpose="main"))
        state = model._stream_state(req)
        model._consume_event(state, {"type": "message_start", "message": {"usage": {"input_tokens": 100}}})
        model._consume_event(state, {"type": "content_block_start", "index": 0, "content_block": {"type": "tool_use", "id": "tu_1", "name": "write", "input": {}}})
        model._consume_event(state, {"type": "content_block_delta", "index": 0, "delta": {"type": "input_json_delta", "partial_json": '{"path":"paper.typ","content":"长文未闭合'}})
        model._consume_event(state, {"type": "content_block_stop", "index": 0})
        model._consume_event(state, {"type": "message_delta", "delta": {"stop_reason": "max_tokens"}, "usage": {"output_tokens": 16384}})
        model._consume_event(state, {"type": "message_stop"})
        data = model._stream_response(state)
        message, finish, tokens = model._normalize_response(req, data)
        self.assertEqual(finish, "length")
        self.assertNotIn("tool_calls", message)
        self.assertEqual(tokens, 16484)

    async def test_anthropic_sse_api_error_after_preamble_raises_retryable_model_unavailable(self):
        from backend.adapters.llm.anthropic import AnthropicMessagesModel
        from backend.adapters.storage.memory_events import MemoryEventSink
        from backend.contracts.schemas.core import PortError
        from backend.tests.test_anthropic_gemini import EventStream, request_with, settings_for
        from pydantic import SecretStr

        events = [
            {"type": "message_start", "message": {"usage": {"input_tokens": 50}}},
            {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
            {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "我先读取规范与原稿。"}},
            {"type": "error", "error": {"type": "api_error", "message": "Upstream response stream failed"}},
        ]
        deltas = []

        async def on_delta(chunk):
            deltas.append(chunk)

        transport = httpx.MockTransport(
            lambda _: httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=EventStream(events))
        )
        async with AnthropicMessagesModel(settings_for("anthropic_messages"), SecretStr("k"), MemoryEventSink(), transport=transport) as model:
            with self.assertRaises(PortError) as ctx:
                await model.decide_stream(request_with(), on_delta)
        self.assertEqual(ctx.exception.error.code, "model_unavailable")
        self.assertTrue(ctx.exception.error.retryable)
        self.assertIn("Upstream response stream failed", ctx.exception.detail.get("upstream_message", ""))

    async def test_openai_responses_stream_error_raises_retryable_model_unavailable_with_detail(self):
        from backend.adapters.llm.protocols import OpenAIResponsesModel
        from backend.adapters.storage.memory_events import MemoryEventSink
        from backend.contracts.schemas.core import PortError
        from backend.tests.test_responses import request as resp_request, settings as resp_settings, sse
        from pydantic import SecretStr

        body = sse({"type": "response.failed", "response": {"status": "failed", "error": {"code": "server_error", "message": "Upstream stream dropped"}}})
        transport = httpx.MockTransport(lambda _: httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body))

        async def on_delta(_chunk):
            pass

        async with OpenAIResponsesModel(resp_settings(), SecretStr("k"), MemoryEventSink(), transport=transport) as model:
            with self.assertRaises(PortError) as ctx:
                await model.decide_stream(resp_request(), on_delta)
        self.assertEqual(ctx.exception.error.code, "model_unavailable")
        self.assertTrue(ctx.exception.error.retryable)
        self.assertIn("Upstream stream dropped", ctx.exception.detail.get("upstream_message", ""))

    def test_dynamic_runtime_state_items_stay_at_tail_for_prefix_cache(self):
        from backend.adapters.llm.deepseek import DeepSeekModel
        from backend.adapters.storage.memory_events import MemoryEventSink
        from backend.contracts.modules.loop import PerceivedContext, ReasoningInput, RunInput
        from backend.contracts.modules.memory import MemoryRecord, TaskState, TaskStep
        from backend.contracts.modules.perception import ContextAssembly, ContextItem
        from backend.contracts.schemas.core import ModuleRequest
        from backend.domains.agent.perception.inventory import organize_context
        from backend.domains.agent.perception.normalize import normalize_context
        from pydantic import SecretStr

        settings = load_settings().model_copy(deep=True)
        model = DeepSeekModel(settings, SecretStr("k"), MemoryEventSink())
        run_input = RunInput(text="海商法第22条", mode="chat")
        rec_call = MemoryRecord(
            record_id="rec-call-1", session_id="s1", run_id="r1", task_id="t1", source="reasoning", kind="decision",
            body={"proposal": {"kind": "action", "action_requests": [{"action_id": "a1", "tool_name": "dynamic_rag_search", "arguments": {"query": "海商法第22条"}}]}},
        )
        rec_act = MemoryRecord(
            record_id="rec-act-1", session_id="s1", run_id="r1", task_id="t1", source="action", kind="tool_reference",
            body={"action": {"tool_name": "dynamic_rag_search", "action_id": "a1", "outcome": "ok", "result": {"hits": [{"text": "第二十二条 船舶优先权"}]}}},
        )
        task1 = TaskState(session_id="s1", task_id="t1", goal="海商法第22条", steps=[TaskStep(step_id="a1", title="检索法规", status="completed")])
        items1 = organize_context(normalize_context(run_input, [rec_call, rec_act], [], run_id="r1", task_state=task1), settings.context_policy)
        req1 = ModuleRequest(run_id="r1", call_id="c1", input=ReasoningInput(perceived=PerceivedContext(run_id="r1", items=items1, assembly=ContextAssembly()), tools=[]))
        msgs1 = model._messages(req1)

        rec_call2 = MemoryRecord(
            record_id="rec-call-2", session_id="s1", run_id="r1", task_id="t1", source="reasoning", kind="decision",
            body={"proposal": {"kind": "action", "action_requests": [{"action_id": "a2", "tool_name": "search_cases", "arguments": {"query": "船舶优先权"}}]}},
        )
        rec_act2 = MemoryRecord(
            record_id="rec-act-2", session_id="s1", run_id="r1", task_id="t1", source="action", kind="tool_reference",
            body={"action": {"tool_name": "search_cases", "action_id": "a2", "outcome": "ok", "result": {"cases": [{"title": "案例1"}]}}},
        )
        task2 = TaskState(
            session_id="s1", task_id="t1", goal="海商法第22条",
            steps=[TaskStep(step_id="a1", title="检索法规", status="completed"), TaskStep(step_id="a2", title="检索案例", status="completed")],
        )
        skill_cand = ContextItem(id="active-skill-state", type="message", source="harness", role="user", kind="skill.activation", body={"skills": [{"skill_id": "maritime-legal-research", "version": "1"}]})
        items2 = organize_context(normalize_context(run_input, [rec_call, rec_act, rec_call2, rec_act2], [skill_cand], run_id="r1", task_state=task2), settings.context_policy)
        req2 = ModuleRequest(run_id="r1", call_id="c2", input=ReasoningInput(perceived=PerceivedContext(run_id="r1", items=items2, assembly=ContextAssembly()), tools=[]))
        msgs2 = model._messages(req2)

        # Prefix covering system + current_user_request + round-1 tool_call + round-1 tool_result must be byte-identical.
        prefix_end = next(i for i, m in enumerate(msgs1) if m.get("role") == "tool") + 1
        self.assertGreaterEqual(prefix_end, 4)
        self.assertEqual(msgs1[:prefix_end], msgs2[:prefix_end])

    async def test_read_skill_accepts_v_prefixed_version_and_default_skill_md_resource(self):
        from backend.adapters.tools.skills import SkillReadTool
        from backend.contracts.modules.loop import ActionRequest
        from backend.contracts.schemas.core import ModuleRequest

        tool = SkillReadTool(default_skill_registry(), load_settings())
        for args in [
            {"skill_id": "maritime-legal-research", "version": "v1"},
            {"skill_id": "maritime-legal-research", "version": "V1", "resource": ""},
            {"skill_id": "maritime-legal-research", "resource": "SKILL.md"},
        ]:
            res = await tool.execute_context(
                ModuleRequest(run_id="r1", call_id="c1", input=ActionRequest(action_id="a1", tool_name="read_skill", arguments=args), context={"mode": "chat"})
            )
            self.assertEqual(res.outcome, "ok", args)
            self.assertEqual(res.result["skill_id"], "maritime-legal-research")
        from backend.domains.agent.helpers import REQUEST_WORK_MODE_TOOL
        self.assertNotIn("需要读取 Skill", REQUEST_WORK_MODE_TOOL.description)
        self.assertIn("只读检索类 Skill", REQUEST_WORK_MODE_TOOL.description)

    def test_round_limit_message_and_context_records_summary_without_answer(self):
        from backend.domains.agent.recovery import recovery_for_state
        from backend.domains.workspace.conversations import WorkspaceService

        rec = recovery_for_state(status="failed", error_code="round_limit", execution_state={"has_checkpoint": True})
        self.assertEqual(
            rec.message,
            "已达到单轮步数上限，为节省额度已自动停下；当前内容与工作区文件已保留。点击“继续”即可继续完成。",
        )
        self.assertTrue(rec.can_continue)

        db = Database("sqlite:///:memory:")
        db.initialize()
        now = datetime.now(timezone.utc)
        try:
            with db.session() as session:
                session.add(AccountModel(id="u1", email="u1@example.test", password_hash="x", role="user", status="active", created_at=now, updated_at=now))
                session.commit()
            ws = WorkspaceService(db)
            conv = ws.create(account_id="u1", title="测试", mode="work")
            ws.record_run(
                account_id="u1",
                conversation_id=conv.id,
                run_id="r1",
                question="写论文",
                status="failed",
                error_code="round_limit",
                progress={"stages": [{"stage": "paper_searching", "label": "检索论文", "detail": "命中 6 条"}]},
            )
            records = ws.context_records(account_id="u1", conversation_id=conv.id, exclude_run_id="r2")
            assistant_notes = [r for r in records if r.source == "history"]
            self.assertEqual(len(assistant_notes), 1)
            self.assertIn("检索论文", assistant_notes[0].body.get("text", ""))
        finally:
            db.dispose()


class StaticContractTests(unittest.TestCase):
    def test_skill_registry_keeps_three_library_preflight(self):
        instructions = default_skill_registry().descriptor("csl-law-paper-generator").runtime_instructions
        self.assertTrue(all(tool in instructions for tool in ("information_card_search", "dynamic_rag_search", "search_cases")))

    def test_scheduler_defaults_max_concurrent_runs_to_24(self):
        import os
        from unittest.mock import patch

        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("ZHOUXU_MAX_CONCURRENT_RUNS", None)
            scheduler = InMemoryRunScheduler(SimpleNamespace())
        self.assertEqual(scheduler.runtime_stats()["max_concurrent_runs"], 24)


if __name__ == "__main__":
    unittest.main()
