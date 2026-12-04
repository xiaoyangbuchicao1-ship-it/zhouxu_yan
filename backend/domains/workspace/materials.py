"""用户材料上传、配额检验与安全落盘服务。"""

from __future__ import annotations

import hashlib
import mimetypes
import secrets
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import func, or_, select

from backend.adapters.storage.orm_models import ConversationMaterialModel, MaterialModel
from backend.config.settings import BACKEND_ROOT, Settings
from backend.contracts.modules.materials import MaterialInput, StoredMaterialRef
from backend.core.db import Database
from backend.core.errors import AppError

_ALLOWED_TRANSITIONS = {
    "uploaded": {"parsing"},
    "parsing": {"ready", "failed", "unsupported"},
    "ready": {"parsing"},
    "failed": {"parsing"},
    "unsupported": {"parsing"},
}


class MaterialService:
    def __init__(self, database: Database, settings: Settings):
        self.database = database
        self.settings = settings

    def _storage_root(self) -> Path:
        root = Path(self.settings.materials.storage_root)
        return root.resolve() if root.is_absolute() else (BACKEND_ROOT.parent / root).resolve()

    def upload(self, *, account_id: str, session_id: str, filename: str, media_type: str | None, content: bytes, quota_bytes: int | None = None) -> StoredMaterialRef:
        safe_name = Path(filename or "").name.strip()
        if not safe_name or safe_name in {".", ".."}:
            raise AppError("material_filename_invalid", status_code=400)
        if len(content) > self.settings.materials.max_file_bytes:
            raise AppError("material_too_large", status_code=413)
        if quota_bytes is not None and quota_bytes > 0:
            with self.database.session() as session:
                used = session.scalar(select(func.coalesce(func.sum(MaterialModel.size_bytes), 0)).where(MaterialModel.account_id == account_id)) or 0
            if int(used) + len(content) > quota_bytes:
                raise AppError("material_quota_exceeded", status_code=413)

        material_id = secrets.token_hex(16)
        checksum = hashlib.sha256(content).hexdigest()
        normalized_type = (media_type or mimetypes.guess_type(safe_name)[0] or "application/octet-stream").split(";", 1)[0].lower()
        storage_key = f"{account_id}/{material_id}/{safe_name}"
        path = self._storage_root() / account_id / material_id / safe_name
        path.parent.mkdir(parents=True, exist_ok=False)
        try:
            path.write_bytes(content)
            now = datetime.now(timezone.utc)
            with self.database.session() as session:
                session.add(
                    MaterialModel(
                        id=material_id, account_id=account_id, session_id=session_id, filename=safe_name,
                        media_type=normalized_type, size_bytes=len(content), checksum=checksum,
                        storage_key=storage_key, status="uploaded", created_at=now, updated_at=now,
                    )
                )
                session.commit()
        except Exception:
            path.unlink(missing_ok=True)
            try:
                path.parent.rmdir()
                path.parent.parent.rmdir()
            except OSError:  # cleanup: partial upload dir rollback
                pass
            raise
        return StoredMaterialRef(
            material_id=material_id, name=safe_name, media_type=normalized_type,
            size_bytes=len(content), status="uploaded", checksum=checksum,
        )

    def resolve(self, *, account_id: str, session_id: str, material_ids: list[str], conversation_id: str | None = None) -> list[MaterialInput]:
        if not material_ids:
            return []
        unique_ids = list(dict.fromkeys(material_ids))
        with self.database.session() as session:
            query = select(MaterialModel).where(MaterialModel.account_id == account_id, MaterialModel.id.in_(unique_ids))
            if conversation_id is not None:
                query = query.join(ConversationMaterialModel, ConversationMaterialModel.material_id == MaterialModel.id).where(ConversationMaterialModel.conversation_id == conversation_id)
            else:
                query = query.outerjoin(ConversationMaterialModel, ConversationMaterialModel.material_id == MaterialModel.id).where(
                    or_(MaterialModel.session_id == session_id, ConversationMaterialModel.conversation_id == session_id)
                )
            records = list(session.scalars(query))
        by_id = {r.id: r for r in records}
        if len(by_id) != len(unique_ids):
            raise AppError("material_unavailable", status_code=404)
        root = self._storage_root()
        result: list[MaterialInput] = []
        for mid in unique_ids:
            rec = by_id[mid]
            path = (root / rec.storage_key).resolve()
            if root not in path.parents or not path.is_file():
                raise AppError("material_unavailable", status_code=404)
            result.append(MaterialInput(uri=str(path), material_id=rec.id, name=rec.filename, media_type=rec.media_type))
        return result

    def set_status(self, *, account_id: str, material_id: str, status: str) -> None:
        if status not in _ALLOWED_TRANSITIONS:
            raise AppError("material_status_invalid", status_code=422)
        with self.database.session() as session:
            rec = session.scalar(select(MaterialModel).where(MaterialModel.id == material_id, MaterialModel.account_id == account_id))
            if rec is None:
                raise AppError("material_unavailable", status_code=404)
            if status != rec.status and status not in _ALLOWED_TRANSITIONS.get(rec.status, set()):
                raise AppError("material_status_transition_invalid", status_code=409)
            rec.status, rec.updated_at = status, datetime.now(timezone.utc)
            session.commit()

    def _delete_record_and_file(self, record: MaterialModel | None, session) -> None:
        if record is None:
            raise AppError("material_unavailable", status_code=404)
        root = self._storage_root()
        path = (root / record.storage_key).resolve()
        if root not in path.parents:
            raise AppError("material_unavailable", status_code=404)
        session.delete(record)
        session.commit()
        path.unlink(missing_ok=True)
        for parent in (path.parent, path.parent.parent):
            try:
                parent.rmdir()
            except OSError:  # cleanup: directory not empty or missing
                break

    def delete(self, *, account_id: str, session_id: str, material_id: str) -> None:
        with self.database.session() as session:
            rec = session.scalar(select(MaterialModel).where(MaterialModel.id == material_id, MaterialModel.account_id == account_id, MaterialModel.session_id == session_id))
            self._delete_record_and_file(rec, session)

    def delete_account_material(self, *, account_id: str, material_id: str) -> None:
        with self.database.session() as session:
            rec = session.scalar(select(MaterialModel).where(MaterialModel.id == material_id, MaterialModel.account_id == account_id))
            self._delete_record_and_file(rec, session)

    def _resolve_input(self, record: MaterialModel | None) -> tuple[MaterialModel, MaterialInput]:
        if record is None:
            raise AppError("material_unavailable", status_code=404)
        root = self._storage_root()
        path = (root / record.storage_key).resolve()
        if root not in path.parents or not path.is_file():
            raise AppError("material_unavailable", status_code=404)
        return record, MaterialInput(uri=str(path), material_id=record.id, name=record.filename, media_type=record.media_type)

    def resolve_for_admin(self, *, material_id: str) -> tuple[MaterialModel, MaterialInput]:
        with self.database.session() as session:
            return self._resolve_input(session.get(MaterialModel, material_id))

    def resolve_for_account(self, *, account_id: str, material_id: str) -> tuple[MaterialModel, MaterialInput]:
        with self.database.session() as session:
            rec = session.scalar(select(MaterialModel).where(MaterialModel.id == material_id, MaterialModel.account_id == account_id))
            return self._resolve_input(rec)
