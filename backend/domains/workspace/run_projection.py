"""Run 公开视图投影、阶段摘要映射及请求图合法性检查。"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import TYPE_CHECKING

from backend.adapters.search.sources import annotate_used_sources
from backend.contracts.harness.artifacts import ArtifactReference
from backend.contracts.harness.lifecycle import RunEnvelope
from backend.contracts.modules.sources import SourceReference
from backend.contracts.workbench import (
    WorkbenchErrorView,
    WorkbenchRunPayload,
    WorkbenchRunView,
    WorkbenchStageView,
    WorkspaceConversationView,
    WorkspaceMaterialView,
    WorkspaceProjectView,
)
from backend.core.errors import AppError
from backend.domains.agent.recovery import recovery_for_run
from backend.domains.workspace.stream import sanitize_public_text

if TYPE_CHECKING:
    from backend.domains.workspace.conversations import WorkspaceService

_STAGE_LABELS = {
    "skill_reading": "加载专业技能",
    "material_reading": "读取材料",
    "material_searching": "检索材料",
    "case_searching": "检索案例",
    "case_reading": "读取案例",
    "law_searching": "检索法规",
    "paper_searching": "检索论文",
    "paper_reading": "读取论文",
    "web_searching": "联网检索",
    "source_reading": "核对来源原文",
    "file_writing": "撰写与修改文稿",
    "file_compiling": "编译生成 PDF 与 Word",
    "execution": "执行工作步骤",
    "action": "执行工具步骤",
    "material_parsing": "解析资料",
    "model_processing": "理解与规划",
    "legal_research": "海事检索",
    "web_research": "联网核查",
    "synthesizing": "综合分析",
    "generating_output": "生成文稿与附件",
    "waiting_user": "待你补充",
    "server_busy": "服务器繁忙，请稍后再试",
    "stage_delivered": "阶段成果",
    "finalizing": "整理最终交付",
}


def project_run_stages(events: list[dict] | None, *, status: str) -> list[WorkbenchStageView]:
    if not events:
        return []
    ordered: list[dict] = []
    by_id: dict[str, dict] = {}
    for ev in events:
        if not isinstance(ev, dict):
            continue
        stage_id = ev.get("stage")
        if not isinstance(stage_id, str) or stage_id not in _STAGE_LABELS:
            continue
        label = ev.get("label") or _STAGE_LABELS[stage_id]
        detail = ev.get("detail")
        entry = by_id.get(stage_id)
        if entry is None:
            entry = {"id": stage_id, "label": label, "elapsed_ms": None, "active": False, "details": []}
            by_id[stage_id] = entry
            ordered.append(entry)
        else:
            entry["label"] = label
        if isinstance(detail, str) and detail.strip() and detail.strip() not in entry["details"]:
            entry["details"].append(detail.strip())
    if status in {"queued", "preparing", "running", "pausing", "resuming", "retrying"} and ordered:
        ordered[-1]["active"] = True
    return [WorkbenchStageView(**item) for item in ordered]


def live_active_elapsed_ms(run: RunEnvelope) -> int:
    """Settled total plus the segment still executing, measured on the server clock."""
    if run.status not in {"running", "pausing"} or run.segment_started_at is None:
        return run.active_elapsed_ms
    running = (datetime.now(timezone.utc) - run.segment_started_at).total_seconds()
    return run.active_elapsed_ms + max(0, int(running * 1000))


def _payload_dict(raw) -> dict:
    if isinstance(raw, dict):
        return dict(raw)
    if hasattr(raw, "model_dump"):
        return raw.model_dump(mode="json")
    return {}


def workbench_run_view(run: RunEnvelope, *, stream_events: list[dict] | None = None) -> WorkbenchRunView:
    payload_dict = _payload_dict(run.payload)
    state = run.execution_state if isinstance(run.execution_state, dict) else {}
    raw_sources = state.get("source_refs", [])
    visible_out = run.output if run.output is not None else run.partial_output
    annotated = annotate_used_sources(raw_sources, visible_out) if isinstance(raw_sources, list) else []
    sources: list[SourceReference] = []
    for item in annotated:
        try:
            sources.append(SourceReference.model_validate(item))
        except Exception:  # cleanup: ignore single invalid projection ref
            continue
    artifacts: list[ArtifactReference] = []
    for item in state.get("artifacts", []) if isinstance(state.get("artifacts"), list) else []:
        try:
            artifacts.append(ArtifactReference.model_validate(item))
        except Exception:  # cleanup: ignore single invalid artifact ref
            continue
    err_view = WorkbenchErrorView(message="这次处理没有完成。") if run.error else None
    compaction_count = state.get("context_compaction_count", 0)
    guidance = [g for g in (state.get("continuation_guidance") or []) if isinstance(g, str)]
    return WorkbenchRunView(
        run_id=run.run_id,
        conversation_id=run.conversation_id or run.session_id,
        status=run.status,
        revision=run.revision,
        payload=WorkbenchRunPayload(
            text=str(payload_dict.get("text") or ""),
            mode=payload_dict.get("mode") or "chat",
            thinking_mode=payload_dict.get("thinking_mode"),
            model_profile_id=payload_dict.get("model_profile_id"),
            model_snapshot=payload_dict.get("model_snapshot"),
            facts=payload_dict.get("facts") or {},
            constraints=payload_dict.get("constraints") or [],
            material_ids=payload_dict.get("material_ids") or [],
            attached_material_ids=payload_dict.get("attached_material_ids") or [],
        ),
        pending_request_ids=list(run.pending_request_ids),
        answers=dict(run.answers),
        output=sanitize_public_text(run.output) if run.output else run.output,
        partial_output=sanitize_public_text(run.partial_output) if run.partial_output else run.partial_output,
        error=err_view,
        recovery=recovery_for_run(run),
        retry_of_run_id=run.retry_of_run_id,
        completed_units=run.completed_units,
        total_units=run.total_units,
        current_unit=run.current_unit,
        sources=sources,
        artifacts=artifacts,
        created_at=run.created_at,
        started_at=run.started_at,
        first_event_at=run.first_event_at,
        first_delta_at=run.first_delta_at,
        completed_at=run.completed_at,
        last_sequence=run.last_sequence,
        paused_at=run.paused_at,
        continuation_guidance=guidance,
        active_elapsed_ms=live_active_elapsed_ms(run),
        wall_elapsed_ms=run.wall_elapsed_ms,
        context_compaction_count=compaction_count if isinstance(compaction_count, int) and compaction_count >= 0 else 0,
        stages=project_run_stages(stream_events, status=run.status),
    )


def conversation_view(conv, stats: dict | int = 0) -> WorkspaceConversationView:
    if isinstance(stats, int):
        run_count, active_count, latest_id, latest_status, latest_at = stats, 0, None, None, None
    else:
        run_count = stats.get("run_count", 0)
        active_count = stats.get("active_run_count", 0)
        latest_id = stats.get("latest_run_id")
        latest_status = stats.get("latest_run_status")
        latest_at = stats.get("latest_run_updated_at")
    return WorkspaceConversationView(
        conversation_id=conv.id, project_id=conv.project_id, title=conv.title,
        mode=getattr(conv, "mode", "chat") or "chat", pinned=conv.pinned,
        archived_at=conv.archived_at, created_at=conv.created_at, updated_at=conv.updated_at,
        run_count=run_count, active_run_count=active_count, latest_run_id=latest_id,
        latest_run_status=latest_status, latest_run_updated_at=latest_at,
    )


def project_view(proj) -> WorkspaceProjectView:
    active_cnt = sum(1 for c in getattr(proj, "conversations", []) if c.archived_at is None)
    return WorkspaceProjectView(
        project_id=proj.id, name=proj.name, conversation_count=active_cnt,
        created_at=proj.created_at, updated_at=proj.updated_at,
    )


def material_view(mat, conversation_count: int = 0) -> WorkspaceMaterialView:
    return WorkspaceMaterialView(
        material_id=mat.id, name=mat.filename, media_type=mat.media_type,
        size_bytes=mat.size_bytes, status=mat.status, checksum=mat.checksum,
        created_at=mat.created_at, conversation_count=conversation_count,
    )


def sync_run_to_ledger(workspace_svc: WorkspaceService, *, account_id: str, run: RunEnvelope) -> None:
    """保持 steady ledger (`conversation_runs`) 与 hot ledger (`run_checkpoints`) 1:1 严格一致。"""
    payload = _payload_dict(run.payload)
    state = dict(run.execution_state) if isinstance(run.execution_state, dict) else {}
    snap = payload.get("model_snapshot") if isinstance(payload.get("model_snapshot"), dict) else None
    conv_id = run.conversation_id or run.session_id
    try:
        workspace_svc.record_run(
            account_id=account_id,
            conversation_id=conv_id,
            run_id=run.run_id,
            question=str(payload.get("text") or ""),
            status=run.status,
            answer=sanitize_public_text(run.output) if run.output else run.output,
            partial_output=sanitize_public_text(run.partial_output) if run.partial_output else run.partial_output,
            error=run.error.message if run.error else None,
            error_code=run.error.code if run.error else None,
            revision=run.revision,
            client_request_id=run.client_request_id,
            retry_of_run_id=run.retry_of_run_id,
            payload=payload,
            material_ids=payload.get("material_ids") or [],
            last_sequence=run.last_sequence,
            first_event_at=run.first_event_at,
            first_delta_at=run.first_delta_at,
            last_event_at=run.completed_at or datetime.now(timezone.utc),
            progress={
                "current_unit": run.current_unit,
                "context_compaction_count": state.get("context_compaction_count", 0),
                "continuation_guidance": state.get("continuation_guidance", []),
                "source_refs": state.get("source_refs", []),
                "artifacts": state.get("artifacts", []),
            },
            model_profile_id=payload.get("model_profile_id"),
            model_profile_revision_id=(snap or {}).get("profile_revision_id"),
            provider_revision_id=(snap or {}).get("provider_revision_id"),
            model_snapshot=snap,
            created_at=run.created_at,
            completed_at=run.completed_at,
            include_archived=True,
        )
    except AppError as exc:
        if exc.code == "conversation_not_found":
            return
        raise
