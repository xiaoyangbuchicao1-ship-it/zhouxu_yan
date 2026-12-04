"""Regression tests for startup case recovery, RAG retry, and config defaults."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx
from pydantic import SecretStr

from backend.bootstrap import build_harness, open_harnesses
from backend.config.settings import load_settings
from backend.contracts.model_context import RequestBudget, RequestEstimate
from backend.contracts.modules.loop import ActionRequest, ActionResult, DecisionProposal, RunInput, ToolSpec
from backend.contracts.ports import ModelContextPort
from backend.contracts.schemas.core import ModuleRequest, PortError
from backend.adapters.search.opensearch import OpenSearchRetriever
from backend.domains.workspace.stream import EventHub
from backend.domains.agent.action import RegisteredAction


class _FakeModel(ModelContextPort):
    registry = None

    async def complete(self, *args, **kwargs):
        raise NotImplementedError

    def context_budget(self, *args, **kwargs):
        return {}


class _EventRecorder:
    def __init__(self):
        self.events = []

    def emit(self, event):
        self.events.append(event)


class RetrievalResilienceTests(unittest.IsolatedAsyncioTestCase):
    def test_production_defaults_include_timeout_and_compile_memory_headroom(self):
        settings = load_settings()
        self.assertEqual(settings.rag.search_timeout_seconds, 30.0)
        self.assertEqual(settings.rag.total_timeout_seconds, 60.0)
        self.assertEqual(settings.execution.memory, "8g")
        self.assertEqual(settings.execution.cpus, "4")
        self.assertEqual(settings.execution.pids_limit, 1024)
        self.assertEqual(settings.execution.tmpfs_size, "1g")
        self.assertEqual(settings.execution.max_file_bytes, 104_857_600)
        self.assertEqual(settings.execution.command_timeout_seconds, 240.0)
        self.assertEqual(settings.runtime.compile_timeout_seconds, 300.0)

    def test_load_settings_applies_resource_env_overrides(self):
        overrides = {
            "ZHOUXU_EXECUTION_MEMORY": "16g",
            "ZHOUXU_EXECUTION_CPUS": "8",
            "ZHOUXU_EXECUTION_PIDS_LIMIT": "2048",
            "ZHOUXU_EXECUTION_TMPFS_SIZE": "2g",
            "ZHOUXU_EXECUTION_MAX_FILE_BYTES": "209715200",
            "ZHOUXU_EXECUTION_COMMAND_TIMEOUT_SECONDS": "300",
            "ZHOUXU_COMPILE_TIMEOUT_SECONDS": "420",
            "ZHOUXU_RAG_EMBEDDING_THREADS": "8",
            "ZHOUXU_RAG_SEARCH_TIMEOUT_SECONDS": "45",
            "ZHOUXU_RAG_TOTAL_TIMEOUT_SECONDS": "90",
        }
        with patch.dict(os.environ, overrides, clear=False):
            settings = load_settings()
        self.assertEqual(settings.execution.memory, "16g")
        self.assertEqual(settings.execution.cpus, "8")
        self.assertEqual(settings.execution.pids_limit, 2048)
        self.assertEqual(settings.execution.tmpfs_size, "2g")
        self.assertEqual(settings.execution.max_file_bytes, 209_715_200)
        self.assertEqual(settings.execution.command_timeout_seconds, 300.0)
        self.assertEqual(settings.runtime.compile_timeout_seconds, 420.0)
        self.assertEqual(settings.rag.embedding_threads, 8)
        self.assertEqual(settings.rag.search_timeout_seconds, 45.0)
        self.assertEqual(settings.rag.total_timeout_seconds, 90.0)

    async def test_case_service_survives_startup_opensearch_not_ready(self):
        settings = load_settings()
        settings.execution.enabled = False
        settings.web.enabled = False
        settings.research_cards.enabled = False
        settings.cases.enabled = True
        settings.rag_tool.enabled = True
        settings.model.thinking_mode = "none"

        calls = {"validate": 0}

        class _FlakyCaseRetriever:
            def __init__(self, _settings, _encoder, _client):
                pass

            async def validate_index(self):
                calls["validate"] += 1
                if calls["validate"] == 1:
                    raise httpx.ConnectError("opensearch booting")

            async def search(self, query, limit=None, case_id=None):
                await self.validate_index()
                return {
                    "status": "ok",
                    "snapshot_id": "case_eb1be2c7fa1cd1fb",
                    "source_type": "local_case_material",
                    "method": "vector_reserved",
                    "items": [
                        {
                            "case_id": "HH001",
                            "title": "测试海事案例",
                            "snapshot_id": "case_eb1be2c7fa1cd1fb",
                            "reference_id": "HH001@case_eb1be2c7fa1cd1fb:0-20",
                            "source_sha256": "0" * 64,
                            "excerpt": "船舶所有权未经登记不得对抗善意第三人。",
                            "start": 0,
                            "end": 20,
                            "chunk_end": 20,
                            "lane_ranks": {"0": 1},
                        }
                    ],
                    "exhaustive": False,
                    "law_effect": "not_verified",
                }

        @asynccontextmanager
        async def _fake_open_rag(**_kwargs):
            yield SimpleNamespace(search=SimpleNamespace(client=object(), encoder=object()))

        @asynccontextmanager
        async def _fake_open_routed_model(**_kwargs):
            yield _FakeModel()

        events = _EventRecorder()
        with (
            patch("backend.bootstrap.open_rag", _fake_open_rag),
            patch("backend.adapters.llm.router.open_routed_model", _fake_open_routed_model),
            patch("backend.adapters.parsing.vision_assist.create_vision_describer", return_value=None),
            patch("backend.adapters.search.cases.CaseRetriever", _FlakyCaseRetriever),
        ):
            async with open_harnesses(
                settings=settings,
                events=events,
                modes=("none",),
            ) as harnesses:
                harness = harnesses["none"]
                case_tool = harness.modules["action"].tools["search_cases"]
                self.assertIsNotNone(case_tool.service)
                self.assertEqual(
                    [e.error_code for e in events.events if e.module == "cases"],
                    ["case_index_not_ready"],
                )
                result = await case_tool.execute_context(
                    ModuleRequest(
                        run_id="run-1",
                        call_id="call-1",
                        input=ActionRequest(
                            action_id="a1",
                            tool_name="search_cases",
                            arguments={"query": "船舶所有权未登记", "limit": 3},
                        ),
                    )
                )
                self.assertEqual(result.outcome, "ok", result.result)
                self.assertEqual(result.result["items"][0]["case_id"], "HH001")
                self.assertEqual(calls["validate"], 2)

    async def test_opensearch_search_retries_once_on_timeout_and_503(self):
        settings = load_settings()
        settings.rag.endpoint = "https://127.0.0.1:19200"
        settings.rag.allowed_hosts = ["127.0.0.1"]
        settings.rag.local_dev_certificate = True

        # 1. ReadTimeout on first attempt -> succeeds on retry
        timeout_attempts = {"n": 0}

        def _timeout_then_ok(request: httpx.Request) -> httpx.Response:
            timeout_attempts["n"] += 1
            if timeout_attempts["n"] == 1:
                raise httpx.ReadTimeout("cold knn timeout", request=request)
            return httpx.Response(
                200,
                content=json.dumps({"timed_out": False, "_shards": {"failed": 0}, "hits": {"hits": [{"_id": "1"}]}}),
            )

        async with OpenSearchRetriever(
            settings,
            None,
            password=SecretStr("test-password"),
            transport=httpx.MockTransport(_timeout_then_ok),
        ) as retriever:
            hits = await retriever._search({"query": {"match_all": {}}})
            self.assertEqual(hits, [{"_id": "1"}])
            self.assertEqual(timeout_attempts["n"], 2)

        # 2. HTTP 503 on first attempt -> succeeds on retry
        boot_attempts = {"n": 0}

        def _503_then_ok(_request: httpx.Request) -> httpx.Response:
            boot_attempts["n"] += 1
            if boot_attempts["n"] == 1:
                return httpx.Response(503, content=b"OpenSearch not initialized")
            return httpx.Response(
                200,
                content=json.dumps({"timed_out": False, "_shards": {"failed": 0}, "hits": {"hits": [{"_id": "2"}]}}),
            )

        async with OpenSearchRetriever(
            settings,
            None,
            password=SecretStr("test-password"),
            transport=httpx.MockTransport(_503_then_ok),
        ) as retriever:
            hits = await retriever._search({"query": {"match_all": {}}})
            self.assertEqual(hits, [{"_id": "2"}])
            self.assertEqual(boot_attempts["n"], 2)

        # 3. Repeated ReadTimeout -> raises PortError(rag_search_failed)
        def _always_timeout(request: httpx.Request) -> httpx.Response:
            raise httpx.ReadTimeout("still timing out", request=request)

        async with OpenSearchRetriever(
            settings,
            None,
            password=SecretStr("test-password"),
            transport=httpx.MockTransport(_always_timeout),
        ) as retriever:
            with self.assertRaises(PortError) as ctx:
                await retriever._search({"query": {"match_all": {}}})
            self.assertEqual(ctx.exception.error.code, "rag_search_failed")
            self.assertTrue(ctx.exception.error.retryable)

    async def test_workspace_precondition_errors_are_recoverable_in_action_module(self):
        settings = load_settings()
        for code in (
            "execution_exact_match",
            "execution_conflict",
            "execution_file_not_found",
            "execution_file_too_large",
        ):
            self.assertIn(code, settings.runtime.recoverable_tool_errors)

        class _FailingWriteTool:
            def __init__(self, code: str):
                self.code = code
                self.spec = ToolSpec(
                    name="edit",
                    description="edit file",
                    kind="execution",
                    read_only=False,
                    parameters={"type": "object", "properties": {}},
                )

            async def execute(self, _request: ActionRequest):
                raise PortError(settings.error(self.code))

        for code in (
            "execution_exact_match",
            "execution_conflict",
            "execution_file_not_found",
            "execution_file_too_large",
        ):
            action = RegisteredAction({"edit": _FailingWriteTool(code)}, settings)
            resp = await action.handle(
                ModuleRequest(
                    run_id="run-1",
                    call_id="call-1",
                    input=ActionRequest(action_id="a1", tool_name="edit", arguments={}),
                )
            )
            self.assertEqual(resp.status, "ok", code)
            self.assertIsNotNone(resp.output)
            self.assertEqual(resp.output.outcome, "error", code)
            self.assertEqual(resp.output.result["error"], code)

        for fatal_code in ("execution_invalid_path", "execution_unavailable"):
            action = RegisteredAction({"edit": _FailingWriteTool(fatal_code)}, settings)
            resp = await action.handle(
                ModuleRequest(
                    run_id="run-1",
                    call_id="call-1",
                    input=ActionRequest(action_id="a2", tool_name="edit", arguments={}),
                )
            )
            self.assertEqual(resp.status, "failed", fatal_code)
            self.assertIsNotNone(resp.error)
            self.assertEqual(resp.error.code, fatal_code)

    async def test_consecutive_identical_execution_calls_break_loop_despite_duration_ms(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            settings = load_settings()
            settings.web.enabled = False
            settings.rag_tool.enabled = False
            settings.cases.enabled = False
            settings.research_cards.enabled = False
            settings.execution.provider = "native"
            settings.execution.workspace_root = str(root / "workspaces")
            settings.materials.storage_root = str(root / "materials")
            settings.materials.cache_root = str(root / "materials-cache")

            class _RepeatingLoopModel:
                def __init__(self):
                    self.calls = 0

                def context_budget(self):
                    return RequestBudget(
                        model_id="test-model", purpose="main", raw_tokens=64000,
                        effective_tokens=64000, input_limit=48000, output_reserved=8192,
                        safety_tokens=2048, hard=40000, target=28000, warning=32000,
                        low=24000, counting_method="utf8_upper_bound_estimate",
                    )

                def estimate_context(self, items, tools, *, run_id=""):
                    return RequestEstimate(tokens=500, method="utf8_upper_bound_estimate")

                def allocate_tool_context(self, used_tokens, call_count, image_count=0):
                    return {"tokens": 4000, "chars": 12000}

                def supports_images(self):
                    return False

                async def decide(self, request):
                    self.calls += 1
                    # Keep trying the identical bash command unless the harness enters finalization.
                    if request.input.purpose == "finalization":
                        return DecisionProposal(kind="answer", answer="已停止重复检查并返回现有结果。", complete=True)
                    return DecisionProposal(
                        kind="action",
                        action_requests=[
                            ActionRequest(tool_name="bash", arguments={"command": "ls -l papers/"})
                        ],
                    )

            class _FakeBashTool:
                def __init__(self):
                    self.exec_count = 0
                    self.spec = ToolSpec(
                        name="bash",
                        description="run bash",
                        kind="execution",
                        read_only=False,
                        reuse_identical_results=False,
                        parameters={"type": "object", "properties": {"command": {"type": "string"}}},
                    )

                async def execute_context(self, request: ModuleRequest[ActionRequest]) -> ActionResult:
                    self.exec_count += 1
                    return ActionResult(
                        tool_name="bash",
                        action_id=request.input.action_id,
                        outcome="ok",
                        result={"status": "ok", "stdout": "same-output", "duration_ms": self.exec_count * 111},
                    )

            model = _RepeatingLoopModel()
            events = EventHub()
            harness = build_harness(model=model, settings=settings, events=events, streams=events)
            fake_bash = _FakeBashTool()
            harness.modules["action"].tools["bash"] = fake_bash

            result = await harness.run(
                RunInput(text="检查目录", mode="work"),
                session_id="session-loop-break",
                run_id="run-loop-break",
            )
            self.assertEqual(result.status, "succeeded", result.error)
            # Executed twice (threshold=2), then 3rd attempt blocked by tool_repeated + finalizing triggered.
            self.assertEqual(fake_bash.exec_count, 2)
            repeated_errors = [
                r for r in result.execution_state["tool_results"]
                if (r.get("error") or {}).get("code") == "tool_repeated"
            ]
            self.assertGreaterEqual(len(repeated_errors), 1)
