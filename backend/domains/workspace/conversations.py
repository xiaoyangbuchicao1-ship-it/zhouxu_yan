"""用户工作区对话、项目、关联材料与 Run 投影仓储服务。"""

from __future__ import annotations

import json
import logging
import secrets
from datetime import datetime, timezone

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import selectinload

from backend.adapters.storage.orm_models import (
    ConversationMaterialModel,
    ConversationModel,
    ConversationRunModel,
    MaterialModel,
    ProjectModel,
)
from backend.contracts.modules.loop import ConversationMode
from backend.core.db import Database
from backend.core.errors import AppError

logger = logging.getLogger(__name__)
_ACTIVE_RUN_STATUSES = frozenset({"queued", "preparing", "running", "waiting_user", "pausing", "resuming", "retrying"})


def _json_dict(raw: str | None) -> dict:
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except json.JSONDecodeError as exc:
        logger.warning("malformed conversation JSON dict: %s", exc)
        return {}


class WorkspaceService:
    def __init__(self, database: Database):
        self.database = database

    @staticmethod
    def _now() -> datetime:
        return datetime.now(timezone.utc)

    @staticmethod
    def _title(title: str | None) -> str:
        value = (title or "").strip()
        return value[:200] if value else "新对话"

    @staticmethod
    def _require_conv(session, account_id: str, conversation_id: str, *, include_archived: bool = False) -> ConversationModel:
        filters = [ConversationModel.id == conversation_id, ConversationModel.account_id == account_id]
        if not include_archived:
            filters.append(ConversationModel.archived_at.is_(None))
        conv = session.scalar(select(ConversationModel).where(*filters))
        if conv is None:
            raise AppError("conversation_not_found", status_code=404)
        return conv

    def create(self, *, account_id: str, title: str | None = None, project_id: str | None = None, mode: ConversationMode = "chat") -> ConversationModel:
        now = self._now()
        conv = ConversationModel(
            id=secrets.token_hex(16), account_id=account_id, project_id=project_id,
            title=self._title(title), mode=mode, pinned=False, created_at=now, updated_at=now,
        )
        with self.database.session() as session:
            if project_id is not None:
                proj = session.scalar(select(ProjectModel).where(ProjectModel.id == project_id, ProjectModel.account_id == account_id))
                if proj is None:
                    raise AppError("project_not_found", status_code=404)
            session.add(conv)
            session.commit()
            session.refresh(conv)
            return conv

    def get(self, *, account_id: str, conversation_id: str, include_archived: bool = False) -> ConversationModel:
        with self.database.session() as session:
            conv = self._require_conv(session, account_id, conversation_id, include_archived=include_archived)
            return ConversationModel(
                id=conv.id, account_id=conv.account_id, project_id=conv.project_id, title=conv.title,
                mode=conv.mode or "chat", pinned=conv.pinned, archived_at=conv.archived_at,
                created_at=conv.created_at, updated_at=conv.updated_at,
            )

    def list(self, *, account_id: str) -> list[tuple[ConversationModel, int]]:
        with self.database.session() as session:
            rows = session.execute(
                select(ConversationModel, func.count(ConversationRunModel.run_id))
                .outerjoin(ConversationRunModel, ConversationRunModel.conversation_id == ConversationModel.id)
                .where(ConversationModel.account_id == account_id, ConversationModel.archived_at.is_(None))
                .group_by(ConversationModel.id)
                .order_by(ConversationModel.pinned.desc(), ConversationModel.updated_at.desc())
            ).all()
            return [(c, int(cnt)) for c, cnt in rows]

    def list_with_activity(self, *, account_id: str) -> list[tuple[ConversationModel, dict]]:
        rows = self.list(account_id=account_id)
        if not rows:
            return []
        conv_ids = [c.id for c, _ in rows]
        with self.database.session() as session:
            runs = session.scalars(
                select(ConversationRunModel)
                .where(ConversationRunModel.conversation_id.in_(conv_ids))
                .order_by(ConversationRunModel.created_at.desc(), ConversationRunModel.run_id.desc())
            ).all()
            stats: dict[str, dict] = {}
            for run in runs:
                entry = stats.get(run.conversation_id)
                if entry is None:
                    entry = {
                        "run_count": 0, "active_run_count": 0, "latest_run_id": run.run_id,
                        "latest_run_status": run.status, "latest_run_updated_at": run.completed_at or run.created_at,
                    }
                    stats[run.conversation_id] = entry
                entry["run_count"] += 1
                if run.status in _ACTIVE_RUN_STATUSES:
                    entry["active_run_count"] += 1
            return [
                (c, stats.get(c.id, {"run_count": cnt, "active_run_count": 0, "latest_run_id": None, "latest_run_status": None, "latest_run_updated_at": None}))
                for c, cnt in rows
            ]

    def update(self, *, account_id: str, conversation_id: str, title: str | None = None, pinned: bool | None = None, mode: ConversationMode | None = None) -> ConversationModel:
        with self.database.session() as session:
            conv = self._require_conv(session, account_id, conversation_id)
            if mode is not None and mode != (conv.mode or "chat"):
                raise AppError("conversation_mode_immutable", status_code=409)
            if title is not None:
                conv.title = self._title(title)
            if pinned is not None:
                conv.pinned = pinned
            conv.updated_at = self._now()
            session.commit()
            session.refresh(conv)
            return conv

    def upgrade_mode(self, *, account_id: str, conversation_id: str, mode: ConversationMode = "work") -> ConversationModel:
        with self.database.session() as session:
            conv = self._require_conv(session, account_id, conversation_id)
            conv.mode, conv.updated_at = mode, self._now()
            session.commit()
            session.refresh(conv)
            return conv

    def list_projects(self, *, account_id: str) -> list[ProjectModel]:
        with self.database.session() as session:
            return list(
                session.scalars(
                    select(ProjectModel).options(selectinload(ProjectModel.conversations))
                    .where(ProjectModel.account_id == account_id)
                    .order_by(ProjectModel.updated_at.desc(), ProjectModel.created_at.asc())
                )
            )

    def create_project(self, *, account_id: str, name: str) -> ProjectModel:
        value = name.strip()[:120]
        if not value:
            raise AppError("project_name_invalid", status_code=400)
        now = self._now()
        proj = ProjectModel(id=secrets.token_hex(16), account_id=account_id, name=value, created_at=now, updated_at=now)
        with self.database.session() as session:
            session.add(proj)
            session.commit()
            session.refresh(proj)
            _ = proj.conversations
            return proj

    def update_project(self, *, account_id: str, project_id: str, name: str) -> ProjectModel:
        value = name.strip()[:120]
        if not value:
            raise AppError("project_name_invalid", status_code=400)
        with self.database.session() as session:
            proj = session.scalar(select(ProjectModel).where(ProjectModel.id == project_id, ProjectModel.account_id == account_id))
            if proj is None:
                raise AppError("project_not_found", status_code=404)
            proj.name, proj.updated_at = value, self._now()
            session.commit()
            _ = proj.conversations
            return proj

    def delete_project(self, *, account_id: str, project_id: str) -> None:
        with self.database.session() as session:
            proj = session.scalar(select(ProjectModel).where(ProjectModel.id == project_id, ProjectModel.account_id == account_id))
            if proj is None:
                raise AppError("project_not_found", status_code=404)
            now = self._now()
            for conv in proj.conversations:
                conv.project_id, conv.updated_at = None, now
            session.delete(proj)
            session.commit()

    def move_project(self, *, account_id: str, conversation_id: str, project_id: str | None) -> ConversationModel:
        with self.database.session() as session:
            conv = self._require_conv(session, account_id, conversation_id)
            if project_id is not None and session.scalar(select(ProjectModel).where(ProjectModel.id == project_id, ProjectModel.account_id == account_id)) is None:
                raise AppError("project_not_found", status_code=404)
            conv.project_id, conv.updated_at = project_id, self._now()
            session.commit()
            session.refresh(conv)
            return conv

    def archive(self, *, account_id: str, conversation_id: str) -> None:
        with self.database.session() as session:
            conv = self._require_conv(session, account_id, conversation_id)
            conv.archived_at = self._now()
            conv.updated_at = conv.archived_at
            session.commit()

    def delete(self, *, account_id: str, conversation_id: str) -> None:
        with self.database.session() as session:
            conv = self._require_conv(session, account_id, conversation_id, include_archived=True)
            active = session.scalar(
                select(ConversationRunModel.run_id).where(
                    ConversationRunModel.conversation_id == conversation_id,
                    ConversationRunModel.status.in_({"queued", "running", "pausing", "waiting_user"}),
                )
            )
            if active is not None:
                raise AppError("conversation_has_active_runs", status_code=409)
            session.delete(conv)
            session.commit()

    def restore(self, *, account_id: str, conversation_id: str) -> ConversationModel:
        with self.database.session() as session:
            conv = session.scalar(select(ConversationModel).where(ConversationModel.id == conversation_id, ConversationModel.account_id == account_id, ConversationModel.archived_at.is_not(None)))
            if conv is None:
                raise AppError("conversation_not_found", status_code=404)
            conv.archived_at, conv.updated_at = None, self._now()
            session.commit()
            session.refresh(conv)
            return conv

    def bind_material(self, *, account_id: str, conversation_id: str, material_id: str) -> None:
        with self.database.session() as session:
            conv = self._require_conv(session, account_id, conversation_id)
            mat = session.scalar(select(MaterialModel).where(MaterialModel.id == material_id, MaterialModel.account_id == account_id))
            if mat is None:
                raise AppError("material_not_found", status_code=404)
            existing = session.scalar(select(ConversationMaterialModel).where(ConversationMaterialModel.conversation_id == conversation_id, ConversationMaterialModel.material_id == material_id))
            if existing is None:
                session.add(ConversationMaterialModel(conversation_id=conversation_id, material_id=material_id))
                conv.updated_at = self._now()
                session.commit()

    def unbind_material(self, *, account_id: str, conversation_id: str, material_id: str) -> None:
        with self.database.session() as session:
            link = session.scalar(
                select(ConversationMaterialModel).join(ConversationModel)
                .where(ConversationMaterialModel.conversation_id == conversation_id, ConversationMaterialModel.material_id == material_id, ConversationModel.account_id == account_id)
            )
            if link is None:
                raise AppError("material_not_found", status_code=404)
            session.delete(link)
            session.commit()

    def list_materials(self, *, account_id: str) -> list[MaterialModel]:
        with self.database.session() as session:
            return list(session.scalars(select(MaterialModel).where(MaterialModel.account_id == account_id).order_by(MaterialModel.created_at.desc())))

    def material_conversation_counts(self, *, account_id: str) -> dict[str, int]:
        with self.database.session() as session:
            rows = session.execute(
                select(ConversationMaterialModel.material_id, func.count(ConversationMaterialModel.conversation_id))
                .join(MaterialModel, MaterialModel.id == ConversationMaterialModel.material_id)
                .where(MaterialModel.account_id == account_id)
                .group_by(ConversationMaterialModel.material_id)
            ).all()
            return {str(mid): int(cnt) for mid, cnt in rows}

    def list_conversation_materials(self, *, account_id: str, conversation_id: str, include_archived: bool = False) -> list[MaterialModel]:
        with self.database.session() as session:
            self._require_conv(session, account_id, conversation_id, include_archived=include_archived)
            return list(
                session.scalars(
                    select(MaterialModel)
                    .join(ConversationMaterialModel, ConversationMaterialModel.material_id == MaterialModel.id)
                    .where(ConversationMaterialModel.conversation_id == conversation_id, MaterialModel.account_id == account_id)
                    .order_by(MaterialModel.created_at.asc())
                )
            )

    def list_conversation_material_ids(self, *, account_id: str, conversation_id: str) -> list[str]:
        with self.database.session() as session:
            self._require_conv(session, account_id, conversation_id)
            return list(session.scalars(select(ConversationMaterialModel.material_id).where(ConversationMaterialModel.conversation_id == conversation_id).order_by(ConversationMaterialModel.material_id.asc())))

    def list_runs(self, *, account_id: str, conversation_id: str, include_archived: bool = False) -> list[ConversationRunModel]:
        with self.database.session() as session:
            self._require_conv(session, account_id, conversation_id, include_archived=include_archived)
            return list(session.scalars(select(ConversationRunModel).where(ConversationRunModel.conversation_id == conversation_id).order_by(ConversationRunModel.created_at.asc())))

    def context_records(self, *, account_id: str, conversation_id: str, exclude_run_id: str):
        from backend.contracts.modules.memory import MemoryRecord

        records = []
        for run in self.list_runs(account_id=account_id, conversation_id=conversation_id):
            if run.run_id == exclude_run_id or run.status in {"queued", "running", "waiting_user"}:
                continue
            payload = _json_dict(run.payload_json)
            progress = _json_dict(run.progress_json)
            extras = {k: payload[k] for k in ("facts", "constraints") if payload.get(k)}
            guidance = progress.get("continuation_guidance")
            if isinstance(guidance, list) and guidance:
                extras["continuation_guidance"] = [i for i in guidance if isinstance(i, str)]
            records.append(MemoryRecord(record_id=f"history:{run.run_id}:user", session_id=conversation_id, run_id=run.run_id, source="user", retention="session", body={"text": run.question, **extras}, created_at=run.created_at.replace(tzinfo=timezone.utc)))
            if run.answer or run.partial_output:
                records.append(MemoryRecord(record_id=f"history:{run.run_id}:assistant", session_id=conversation_id, run_id=run.run_id, source="history", retention="session", body={"text": run.answer or run.partial_output, "status": run.status, "notice": "历史回答，不是本轮已核验的证据。"}, created_at=(run.completed_at or run.created_at).replace(tzinfo=timezone.utc)))
            elif run.status in {"failed", "paused"}:
                items = progress.get("activity") or progress.get("stages") or []
                steps = [
                    f"{i.get('label', '')}{('（' + str(i['detail']) + '）') if i.get('detail') else ''}"
                    for i in items
                    if isinstance(i, dict) and i.get("label")
                ]
                unique_steps = list(dict.fromkeys(steps))[-12:]
                if unique_steps:
                    summary = f"上一轮因 {run.error_code or run.status} 停下且尚未输出正文，已完成步骤：{'；'.join(unique_steps)}。请先检查工作区已有文件，再直接推进未完成工作。"
                    records.append(MemoryRecord(record_id=f"history:{run.run_id}:assistant", session_id=conversation_id, run_id=run.run_id, source="history", retention="session", body={"text": summary, "status": run.status, "notice": "上一轮中断前的步骤线索，非已交付正文。"}, created_at=(run.completed_at or run.created_at).replace(tzinfo=timezone.utc)))
        return records

    def record_run(
        self, *, account_id: str, conversation_id: str, run_id: str, question: str, status: str,
        answer: str | None = None, partial_output: str | None = None, error: str | None = None,
        error_code: str | None = None, revision: int = 0, client_request_id: str | None = None,
        retry_of_run_id: str | None = None, payload: dict | None = None, material_ids: list[str] | None = None,
        last_sequence: int = 0, first_event_at: datetime | None = None, first_delta_at: datetime | None = None,
        last_event_at: datetime | None = None, progress: dict | None = None, model_profile_id: str | None = None,
        model_profile_revision_id: str | None = None, provider_revision_id: str | None = None,
        model_snapshot: dict | None = None, created_at: datetime | None = None, completed_at: datetime | None = None,
        include_archived: bool = False,
    ) -> None:
        with self.database.session() as session:
            conv = self._require_conv(session, account_id, conversation_id, include_archived=include_archived)
            record = session.scalar(select(ConversationRunModel).where(ConversationRunModel.run_id == run_id, ConversationRunModel.conversation_id == conversation_id))
            if record is None and client_request_id:
                record = session.scalar(select(ConversationRunModel).where(ConversationRunModel.conversation_id == conversation_id, ConversationRunModel.client_request_id == client_request_id))
            now = self._now()
            touched = record is None
            if record is None:
                record = ConversationRunModel(
                    run_id=run_id, conversation_id=conv.id, question=question, answer=answer, partial_output=partial_output,
                    status=status, revision=revision, client_request_id=client_request_id, retry_of_run_id=retry_of_run_id,
                    payload_json=json.dumps(payload or {}, ensure_ascii=False), material_ids_json=json.dumps(material_ids or [], ensure_ascii=False),
                    last_sequence=last_sequence, first_event_at=first_event_at, first_delta_at=first_delta_at, last_event_at=last_event_at,
                    progress_json=json.dumps(progress or {}, ensure_ascii=False), error=error, error_code=error_code,
                    model_profile_id=model_profile_id, model_profile_revision_id=model_profile_revision_id,
                    provider_revision_id=provider_revision_id,
                    model_snapshot_json=json.dumps(model_snapshot, ensure_ascii=False) if model_snapshot is not None else None,
                    created_at=created_at or now, completed_at=completed_at or (now if status in {"succeeded", "failed", "cancelled"} else None),
                )
                session.add(record)
            else:
                before = (record.status, record.revision, record.answer, record.partial_output, record.error_code)
                record.status = status
                if answer is not None:
                    record.answer = answer
                if partial_output is not None:
                    record.partial_output = partial_output
                elif status == "succeeded":
                    record.partial_output = None
                record.error, record.error_code = error, error_code
                record.revision = max(record.revision or 0, revision)
                if payload is not None:
                    record.payload_json = json.dumps(payload, ensure_ascii=False)
                if record.material_ids_json is None and material_ids is not None:
                    record.material_ids_json = json.dumps(material_ids, ensure_ascii=False)
                record.last_sequence = max(record.last_sequence or 0, last_sequence)
                record.first_event_at = record.first_event_at or first_event_at
                record.first_delta_at = record.first_delta_at or first_delta_at
                record.last_event_at = last_event_at or record.last_event_at
                if progress is not None:
                    record.progress_json = json.dumps(progress, ensure_ascii=False)
                if model_profile_id is not None:
                    record.model_profile_id = model_profile_id
                if model_profile_revision_id is not None:
                    record.model_profile_revision_id = model_profile_revision_id
                if provider_revision_id is not None:
                    record.provider_revision_id = provider_revision_id
                if model_snapshot is not None:
                    record.model_snapshot_json = json.dumps(model_snapshot, ensure_ascii=False)
                if record.client_request_id is None:
                    record.client_request_id = client_request_id
                if record.retry_of_run_id is None:
                    record.retry_of_run_id = retry_of_run_id
                if status in {"succeeded", "failed", "cancelled"}:
                    record.completed_at = record.completed_at or completed_at or now
                touched = before != (record.status, record.revision, record.answer, record.partial_output, record.error_code)
            if payload is not None and payload.get("mode") == "work":
                conv.mode = "work"
            if touched:
                conv.updated_at = now
            try:
                session.commit()
            except IntegrityError:
                session.rollback()
                if client_request_id and session.scalar(select(ConversationRunModel.run_id).where(ConversationRunModel.conversation_id == conversation_id, ConversationRunModel.client_request_id == client_request_id)) is not None:
                    return
                raise
