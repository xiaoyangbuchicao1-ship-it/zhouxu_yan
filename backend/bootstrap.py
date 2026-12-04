"""Composition root: binds agent cognitive modules, tools, sandbox, and OpenSearch retrievers."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AsyncExitStack, asynccontextmanager
from typing import Any

from backend.adapters.parsing.catalog import MaterialCatalog
from backend.adapters.tools.material_read import MaterialReadTool
from backend.adapters.tools.material_search import MaterialSearchTool
from backend.adapters.tools.rag import RagSearchTool
from backend.adapters.tools.skills import SkillReadTool
from backend.config.settings import Settings, load_key
from backend.contracts.events.runtime import RunEvent
from backend.contracts.modules.loop import ToolSpec
from backend.contracts.ports import (
    ContextualToolExecutor,
    EventSink,
    ExecutionProvider,
    ModelContextPort,
    ModelPort,
    Module,
    StreamSink,
    ToolExecutor,
)
from backend.contracts.schemas.core import ModuleResponse, PortError
from backend.domains.agent.action import RegisteredAction
from backend.domains.agent.context_recovery import ContextRecovery
from backend.domains.agent.kernel import Harness
from backend.domains.agent.memory.service import InMemoryMemory
from backend.domains.agent.perception.service import TextPerception
from backend.domains.agent.reasoning import ModelReasoning
from backend.domains.agent.reflection import RuleReflection
from backend.skills.registry import default_skill_registry


def build_harness(
    *,
    model: ModelPort,
    settings: Settings,
    events: EventSink,
    streams: StreamSink | None = None,
    tools: dict[str, tuple[ToolSpec, ToolExecutor | ContextualToolExecutor]] | None = None,
    rag: Module | None = None,
    model_context: ModelContextPort | None = None,
    execution_tools: ExecutionProvider | None = None,
    research_card_tools: dict[str, tuple[ToolSpec, ToolExecutor | ContextualToolExecutor]] | None = None,
    account_skill_loader: Callable[[str, str, int | None], dict[str, Any]] | None = None,
    skill_permission_checker: Callable[[str, str, bool], bool] | None = None,
    web_client=None,
    vision_describer=None,
) -> Harness:
    context_model = model_context or model
    if not isinstance(context_model, ModelContextPort):
        raise PortError(settings.error("context_configuration"))
    registered = dict(tools or {})
    if execution_tools is not None:
        for name, pair in execution_tools.registrations().items():
            if name in registered:
                raise ValueError("duplicate_tool_registration")
            registered[name] = pair
    for name, pair in (research_card_tools or {}).items():
        if name in registered:
            raise ValueError("duplicate_tool_registration")
        registered[name] = pair
    if rag is not None:
        bridge = RagSearchTool(rag, settings)
        if bridge.spec.name in registered:
            raise ValueError("duplicate_tool_registration")
        registered[bridge.spec.name] = (bridge.spec, bridge)

    catalog = MaterialCatalog(settings, vision_describer=vision_describer)
    material_tool = MaterialReadTool(catalog, settings)
    material_search_tool = MaterialSearchTool(catalog, settings)
    for mtool in (material_tool, material_search_tool):
        if mtool.spec.name in registered:
            raise ValueError("duplicate_tool_registration")
        registered[mtool.spec.name] = (mtool.spec, mtool)

    if settings.web.enabled:
        from backend.adapters.search.deepseek_web import DeepSeekWebClient
        from backend.adapters.tools.web_read import WebReadTool
        from backend.adapters.tools.web_search import WebSearchTool

        active_web = web_client or DeepSeekWebClient(settings, load_key(settings))
        for web_tool in (WebSearchTool(active_web, settings), WebReadTool(active_web, settings)):
            if web_tool.spec.name in registered:
                raise ValueError("duplicate_tool_registration")
            registered[web_tool.spec.name] = (web_tool.spec, web_tool)

    skill_tool = SkillReadTool(
        default_skill_registry(),
        settings,
        account_skill_loader=account_skill_loader,
        package_installer=execution_tools.install_skill_package if execution_tools is not None else None,
        skill_permission_checker=skill_permission_checker,
    )
    if skill_tool.spec.name in registered:
        raise ValueError("duplicate_tool_registration")
    registered[skill_tool.spec.name] = (skill_tool.spec, skill_tool)

    for name, (spec, _) in registered.items():
        if name != spec.name or name == settings.model.clarification_tool:
            raise ValueError("invalid_tool_registration")

    return Harness(
        perception=TextPerception(settings, model_context=context_model, streams=streams),
        memory=InMemoryMemory(max_items=settings.memory.max_recall_items, unified_budget=True),
        reasoning=ModelReasoning(model, settings, streams=streams),
        action=RegisteredAction({name: pair[1] for name, pair in registered.items()}, settings),
        reflection=RuleReflection(settings),
        settings=settings,
        tools=[
            pair[0]
            for name, pair in registered.items()
            if name not in {material_tool.spec.name, material_search_tool.spec.name}
        ],
        events=events,
        streams=streams,
        material_catalog=catalog,
        material_tool=material_tool,
        material_search_tool=material_search_tool,
        model_context=context_model,
        context_recovery=ContextRecovery(model, context_model, settings, catalog),
        execution_tools=execution_tools,
    )


@asynccontextmanager
async def open_rag(*, settings: Settings, events: EventSink, dynamic: bool | None = None):
    from backend.adapters.llm.factory import open_model
    from backend.adapters.search.bge_m3 import BgeM3Encoder
    from backend.adapters.search.deepseek_review import DeepSeekEvidenceReviewer
    from backend.adapters.search.dynamic_rag.service import DynamicRag
    from backend.adapters.search.opensearch import OpenSearchRetriever

    encoder = BgeM3Encoder(settings)
    try:
        active_encoder = encoder
        try:
            await encoder.encode(settings.rag.warmup_text)
        except PortError:
            if not settings.rag.allow_bm25_fallback:
                raise
            active_encoder = None
        async with AsyncExitStack() as stack:
            search = await stack.enter_async_context(OpenSearchRetriever(settings, active_encoder))
            reviewer = None
            review_enabled = settings.rag.review_enabled if dynamic is None else dynamic
            if review_enabled:
                model = await stack.enter_async_context(open_model(settings=settings, events=events, role="review"))
                reviewer = DeepSeekEvidenceReviewer(model)
            yield DynamicRag(search, settings, reviewer)
    finally:
        encoder.close()


def _case_tools(settings: Settings, service):
    if not settings.cases.enabled:
        return {}
    from backend.adapters.tools.cases import CaseTool

    tools = [CaseTool(service, settings), CaseTool(service, settings, read=True)]
    return {tool.spec.name: (tool.spec, tool) for tool in tools}


def _research_card_tools(settings: Settings, information_client, information_encoder=None):
    if not settings.research_cards.enabled:
        return {}
    from backend.adapters.search.research_cards import InformationCardRetriever, UnavailableInformationCardRetriever
    from backend.adapters.tools.paper_compile import PaperCompileTool
    from backend.adapters.tools.research_cards import (
        CapabilityCardReadTool,
        CapabilityCardSelectTool,
        CapabilityCardStore,
        InformationCardReadTool,
        InformationCardSearchTool,
    )

    info_ret = (
        InformationCardRetriever(information_client, settings, information_encoder)
        if information_client is not None
        else UnavailableInformationCardRetriever(settings)
    )
    cap_store = CapabilityCardStore(settings)
    tools = [
        InformationCardSearchTool(info_ret, settings),
        InformationCardReadTool(info_ret, settings),
        CapabilityCardSelectTool(cap_store, settings),
        CapabilityCardReadTool(cap_store, settings),
        PaperCompileTool(settings),
    ]
    return {tool.spec.name: (tool.spec, tool) for tool in tools}


@asynccontextmanager
async def open_harnesses(
    *,
    settings: Settings,
    events: EventSink,
    modes: tuple[str, ...],
    account_skill_loader: Callable[[str, str, int | None], dict[str, Any]] | None = None,
    skill_permission_checker: Callable[[str, str, bool], bool] | None = None,
    model_directory=None,
    enable_rag: bool = True,
):
    from backend.adapters.llm.router import open_routed_model
    from backend.adapters.parsing.vision_assist import create_vision_describer

    async with AsyncExitStack() as stack:
        web_client = None
        if enable_rag and settings.web.enabled:
            from backend.adapters.search.deepseek_web import DeepSeekWebClient

            web_client = DeepSeekWebClient(settings, load_key(settings))

        execution_tools = None
        if settings.execution.enabled:
            if settings.execution.provider == "native":
                from backend.adapters.sandbox.native import NativeProvider

                execution_tools = NativeProvider(settings)
            else:
                from backend.adapters.sandbox.docker import DockerProvider

                execution_tools = DockerProvider(settings)
            stack.push_async_callback(execution_tools.close_all)

        rag = retrieval = case_service = info_client = info_encoder = None
        if enable_rag and (settings.rag_tool.enabled or settings.cases.enabled):
            try:
                retrieval = await stack.enter_async_context(open_rag(settings=settings, events=events))
            except PortError as exc:
                class UnavailableRetrieval:
                    def __init__(self, error):
                        self.error = error

                    async def handle(self, request):
                        return ModuleResponse(status="failed", error=self.error)

                retrieval = UnavailableRetrieval(exc.error)
        if settings.rag_tool.enabled and retrieval is not None:
            rag = retrieval
        if enable_rag and settings.cases.enabled:
            import httpx
            from backend.adapters.search.cases import CaseRetriever
            from backend.adapters.search.corpus.cases import CaseSourceError

            try:
                if retrieval is not None and hasattr(getattr(retrieval, "search", None), "client"):
                    case_service = CaseRetriever(settings, retrieval.search.encoder, retrieval.search.client)
            except (OSError, ValueError, KeyError, AttributeError):
                case_service = None
            if case_service is None:
                events.emit(RunEvent(run_id="startup", module="cases", phase="finished", status="failed", error_code="case_service_unavailable"))
            else:
                try:
                    await case_service.validate_index()
                except (OSError, ValueError, KeyError, AttributeError, CaseSourceError, httpx.HTTPError):
                    events.emit(RunEvent(run_id="startup", module="cases", phase="finished", status="failed", error_code="case_index_not_ready"))

        info_client = getattr(getattr(retrieval, "search", None), "client", None)
        info_encoder = getattr(getattr(retrieval, "search", None), "encoder", None)
        if enable_rag and settings.research_cards.enabled and info_client is None:
            from backend.adapters.search.opensearch import OpenSearchRetriever

            try:
                info_search = await stack.enter_async_context(OpenSearchRetriever(settings, None))
                info_client = info_search.client
            except PortError as exc:
                events.emit(RunEvent(run_id="startup", module="research_cards", phase="finished", status="failed", error_code=exc.error.code))

        rc_tools = _research_card_tools(settings, info_client, info_encoder)
        harnesses: dict[str, Any] = {}
        for mode in dict.fromkeys(modes):
            if mode not in settings.model.modes:
                raise ValueError("unsupported_thinking_mode")
            selected = settings.model_copy(deep=True)
            selected.model.thinking_mode = mode
            model = await stack.enter_async_context(open_routed_model(settings=selected, events=events, directory=model_directory))
            vision_describer = create_vision_describer(selected, model.registry)
            harnesses[mode] = build_harness(
                model=model,
                settings=selected,
                events=events,
                streams=events if hasattr(events, "emit_stream") else None,
                rag=rag,
                tools=_case_tools(settings, case_service),
                execution_tools=execution_tools,
                research_card_tools=rc_tools,
                account_skill_loader=account_skill_loader,
                skill_permission_checker=skill_permission_checker,
                web_client=web_client,
                vision_describer=vision_describer,
            )
        harnesses["_law_search"] = getattr(retrieval, "search", None)
        harnesses["_case_retriever"] = case_service
        yield harnesses
