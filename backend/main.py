"""舟序（Zhouxu）模块化单体唯一 ASGI 组合根与生命周期入口。"""

from __future__ import annotations

import asyncio
import os
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path
from time import perf_counter

from fastapi import FastAPI, Request

from backend.adapters.llm.registry import ModelRegistry
from backend.adapters.llm.sqlite_directory import SqliteModelDirectory
from backend.adapters.parsing.registry import MaterialParserRegistry
from backend.adapters.parsing.vision_assist import create_vision_describer
from backend.adapters.search.corpus_reader import CorpusSourceRepository
from backend.adapters.storage import metrics_proxy
from backend.adapters.storage.run_store import SQLiteRunStore
from backend.bootstrap import open_harnesses
from backend.config.settings import BACKEND_ROOT, load_settings
from backend.contracts.schemas.core import PortError
from backend.core.db import Database
from backend.core.errors import AppError, register_exception_handlers
from backend.domains.admin.accounts_service import AdminAccountsService
from backend.domains.admin.audit_conversations_router import router as admin_audit_conversations_router
from backend.domains.admin.conversations_service import AdminConversationService
from backend.domains.admin.observability_router import router as admin_observability_router
from backend.domains.admin.observability_service import AdminObservabilityService
from backend.domains.admin.tool_usage_service import AdminToolUsageService
from backend.domains.admin.maintenance_service import RuntimeMaintenanceService
from backend.domains.admin.metrics_service import HttpLatencyTracker, SystemMetricsService
from backend.domains.admin.ops_service import AdminOpsService
from backend.domains.admin.router import router as admin_router
from backend.domains.agent.executor import HarnessRunExecutor
from backend.domains.auth.preferences import AccountPreferenceService
from backend.domains.auth.router import router as auth_router
from backend.domains.auth.service import AccountService
from backend.domains.maritime.router import router as maritime_router
from backend.domains.maritime.search_service import MaritimeSearchService
from backend.domains.maritime.skill_service import MaritimeSkillService
from backend.domains.models.catalog_service import ModelCatalogService
from backend.domains.models.probe_service import ModelProbeService
from backend.domains.models.provider_service import ModelProviderService
from backend.domains.models.router import router as models_router
from backend.domains.workspace.conversations import WorkspaceService
from backend.domains.workspace.coordinator import RunCoordinator, UnavailableRunExecutor
from backend.domains.workspace.materials import MaterialService
from backend.domains.workspace.router import router as workspace_router
from backend.domains.workspace.runs_router import router as workspace_runs_router
from backend.domains.workspace.stream import EventHub


class _HttpLatencyAsgiMiddleware:
    def __init__(self, app, tracker: HttpLatencyTracker):
        self.app, self.tracker = app, tracker

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        path = scope.get("path") or ""
        if path.endswith("/events") or path == "/healthz":
            await self.app(scope, receive, send)
            return
        status_code = 500
        started = perf_counter()
        self.tracker.enter()

        async def send_wrapper(message):
            nonlocal status_code
            if message.get("type") == "http.response.start":
                status_code = int(message.get("status", 200))
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            self.tracker.leave()
            self.tracker.record((perf_counter() - started) * 1000.0, status_code)


def _resolve_path(raw: str) -> Path:
    p = Path(raw)
    return p.resolve() if p.is_absolute() else (BACKEND_ROOT.parent / p).resolve()


def create_app(enable_startup_rag: bool = True) -> FastAPI:
    settings = load_settings()
    db_url = os.environ.get("ZHOUXU_DATABASE_URL", "").strip() or settings.database.url
    database = Database(db_url)
    seed_raw = os.environ.get("ZHOUXU_SEED_DB_PATH", "").strip()
    seed_path = Path(seed_raw) if seed_raw else None
    database.initialize(seed_path=seed_path if seed_path and seed_path.is_file() else None)

    run_store_raw = os.environ.get("ZHOUXU_RUN_STORE_PATH", "").strip() or settings.runtime.run_store_path
    run_store_path = _resolve_path(run_store_raw)
    run_store = SQLiteRunStore(run_store_path)
    metrics_proxy.configure(run_store)

    account_service = AccountService(database, settings.database, settings.auth)
    bootstrap_email = os.environ.get("ZHOUXU_ADMIN_EMAIL", "").strip()
    bootstrap_pw = os.environ.get("ZHOUXU_ADMIN_PASSWORD", "").strip()
    if bootstrap_email and bootstrap_pw:
        account_service.ensure_admin(email=bootstrap_email, password=bootstrap_pw)

    runtime_dir = SqliteModelDirectory(database, settings)
    runtime_dir.ensure_seed()

    skill_service = MaritimeSkillService(database)
    workspace_service = WorkspaceService(database)
    material_service = MaterialService(database, settings)
    source_repo = CorpusSourceRepository(settings)
    event_hub = EventHub(store=run_store)
    max_concurrent = int(os.environ.get("ZHOUXU_MAX_CONCURRENT_RUNS", "0") or 0) or None

    maintenance_svc = RuntimeMaintenanceService(
        database=database,
        settings=settings,
        database_path=database.sqlite_path(),
        run_store_path=run_store_path,
        backups_dir=run_store_path.parent / "backups",
    )

    def _skill_perm(acct_id: str, _sid: str, is_builtin: bool) -> bool:
        with database.session() as s:
            pol, _ = skill_service._skill_policy_for(s, acct_id)
        return skill_service.is_skill_permitted(skill_policy=pol, is_builtin=is_builtin)

    @asynccontextmanager
    async def lifespan(app_instance: FastAPI):
        maint_stop = asyncio.Event()
        maint_task: asyncio.Task | None = None
        async with AsyncExitStack() as stack:
            stack.enter_context(run_store.owner())
            if enable_startup_rag:
                maint_task = asyncio.create_task(maintenance_svc.background_loop(maint_stop))
            try:
                harnesses = await stack.enter_async_context(
                    open_harnesses(
                        settings=settings,
                        events=event_hub,
                        modes=("none", "low", "medium", "high", "xhigh", "max"),
                        model_directory=runtime_dir,
                        account_skill_loader=skill_service.account_skill_loader,
                        skill_permission_checker=_skill_perm,
                        enable_rag=enable_startup_rag,
                    )
                )
                law_ret = harnesses.pop("_law_search", None)
                case_ret = harnesses.pop("_case_retriever", None)
                harness = harnesses[settings.model.thinking_mode]
                app_instance.state.harness = harness
                paper_ret = None
                if enable_startup_rag and settings.research_cards.enabled:
                    action_tools = getattr(getattr(harness, "action", None), "tools", {})
                    if "information_card_search" in action_tools:
                        paper_ret = getattr(action_tools["information_card_search"], "retriever", None)
                app_instance.state.search_service = MaritimeSearchService(
                    settings, law_retriever=law_ret, case_retriever=case_ret, paper_retriever=paper_ret, source_repo=source_repo
                )
                coordinator = RunCoordinator(
                    HarnessRunExecutor(harness, material_service=material_service, history_service=workspace_service, harnesses=harnesses),
                    run_store=run_store,
                    workspace_service=workspace_service,
                    max_concurrent_runs=max_concurrent,
                    event_hub=event_hub,
                )
                app_instance.state.runtime_ready = True
            except PortError as exc:
                coordinator = RunCoordinator(
                    UnavailableRunExecutor(exc.error),
                    run_store=run_store,
                    workspace_service=workspace_service,
                    max_concurrent_runs=max_concurrent,
                )
                app_instance.state.runtime_ready = False

            app_instance.state.run_coordinator = coordinator
            await coordinator.recover()
            try:
                yield
            finally:
                maint_stop.set()
                if maint_task is not None:
                    maint_task.cancel()
                    try:
                        await maint_task
                    except asyncio.CancelledError:  # cleanup: cancel maintenance loop on shutdown
                        pass
                await coordinator.shutdown()
                database.dispose()

    app = FastAPI(title=settings.application["title"], docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    register_exception_handlers(app)
    tracker = HttpLatencyTracker()
    app.add_middleware(_HttpLatencyAsgiMiddleware, tracker=tracker)

    # Re-bind clean skill permission checker onto state
    model_registry = ModelRegistry(settings, directory=runtime_dir)
    app.state.settings = settings
    app.state.database = database
    app.state.run_store = run_store
    app.state.event_hub = event_hub
    app.state.http_latency_tracker = tracker
    app.state.active_sse_streams = 0
    app.state.runtime_ready = False
    app.state.account_service = account_service
    app.state.account_preference_service = AccountPreferenceService(database)
    app.state.model_provider_service = ModelProviderService(database)
    app.state.model_catalog_service = ModelCatalogService(database, settings, runtime_dir)
    app.state.model_probe_service = ModelProbeService(database, model_registry)
    app.state.skill_service = skill_service
    app.state.search_service = MaritimeSearchService(settings, source_repo=source_repo)
    app.state.workspace_service = workspace_service
    app.state.material_service = material_service
    app.state.source_repository = source_repo
    app.state.material_parser_registry = MaterialParserRegistry(settings.materials, vision_describer=create_vision_describer(settings, model_registry))
    app.state.admin_accounts_service = AdminAccountsService(database, bootstrap_admin_email=bootstrap_email)
    app.state.admin_conversation_service = AdminConversationService(database)
    app.state.admin_tool_usage_service = AdminToolUsageService(database, run_store)
    app.state.admin_observability_service = AdminObservabilityService(database, run_store)
    app.state.admin_ops_service = AdminOpsService(database, settings)
    app.state.maintenance_service = maintenance_svc
    app.state.system_metrics_service = SystemMetricsService(settings=settings, database=database)
    app.state.run_coordinator = RunCoordinator(
        UnavailableRunExecutor(settings.error("model_unavailable")),
        run_store=run_store,
        workspace_service=workspace_service,
        max_concurrent_runs=max_concurrent,
    )
    app.state.check_skill_permission = _skill_perm

    @app.get(settings.application["health_path"])
    async def healthz(request: Request):
        steady_ok = request.app.state.database.health_check()
        hot_ok = request.app.state.run_store.health_check()
        if not (steady_ok and hot_ok):
            raise AppError("storage_unavailable", "数据库连接不可用", status_code=503, recoverable=True)
        return {"status": "ok", "steady_db": True, "hot_db": True}

    for router in (
        auth_router,
        models_router,
        maritime_router,
        workspace_router,
        workspace_runs_router,
        admin_router,
        admin_audit_conversations_router,
        admin_observability_router,
    ):
        app.include_router(router)
    return app
