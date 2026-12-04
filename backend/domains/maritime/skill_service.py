"""稳账 SQLAlchemy 海事技能包管理与权限裁决服务（替代原 maritime-office.sqlite3）。"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from uuid import uuid4

from sqlalchemy import delete, func, select

from backend.adapters.storage.orm_models import (
    AccountCapabilityGrantModel,
    SkillInstallationModel,
    SkillModel,
    SkillPackageFileModel,
    SkillPackageModel,
    SkillVersionModel,
)
from backend.core.db import Database
from backend.core.errors import AppError
from backend.domains.maritime.catalog import READY_BUILTIN_METADATA
from backend.skills.packages import PackageError, read_package, safe_resource_path
from backend.skills.registry import SkillNotFound, default_skill_registry


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def registered_builtin_skills() -> list[dict]:
    registry = default_skill_registry()
    result = []
    for descriptor in registry.descriptors():
        method = registry.method(descriptor.name)
        ready_meta = READY_BUILTIN_METADATA.get(descriptor.skill_id)
        result.append(
            {
                "id": descriptor.skill_id,
                "name": descriptor.name,
                "display_name": ready_meta["display_name"] if ready_meta else descriptor.name,
                "starter_prompt": ready_meta["starter_prompt"] if ready_meta else "",
                "status": "ready",
                "mode_scope": ready_meta.get("mode_scope") if ready_meta else descriptor.mode_scope,
                "deliverable_tag": (
                    ready_meta.get("deliverable_tag")
                    if ready_meta
                    else ("只读检索" if descriptor.mode_scope == "chat" else "工作模式")
                ),
                "summary": (ready_meta.get("summary") if ready_meta else None) or descriptor.description,
                "instructions": registry.read(descriptor.name),
                "version": descriptor.version,
                "owner_id": None,
                "visibility": "builtin",
                "provenance": (
                    "舟序海事研究方法 · 只读检索流程"
                    if descriptor.mode_scope == "chat"
                    else "舟序工作模式专业交付规范"
                ),
                **{
                    k: v
                    for k, v in method.items()
                    if k not in {"id", "name", "summary", "version", "display_name", "starter_prompt", "status", "mode_scope", "deliverable_tag"}
                },
            }
        )
    return result


class MaritimeSkillService:
    def __init__(self, database: Database):
        self.database = database

    def _skill_policy_for(self, session, account_id: str) -> tuple[str, bool]:
        grant = session.get(AccountCapabilityGrantModel, account_id)
        if grant is None:
            return "default", True
        return grant.skill_policy, bool(grant.can_upload_skill)

    @staticmethod
    def is_skill_permitted(*, skill_policy: str, is_builtin: bool) -> bool:
        if skill_policy == "disabled":
            return False
        if skill_policy == "builtin_only":
            return bool(is_builtin)
        return True

    def can_upload_skill(self, account_id: str) -> bool:
        with self.database.session() as session:
            _, can_upload = self._skill_policy_for(session, account_id)
            return can_upload

    def require_upload_allowed(self, account_id: str) -> None:
        if not self.can_upload_skill(account_id):
            raise AppError("skill_upload_forbidden", "当前账号未开通自定义技能上传权限。", status_code=403)

    @staticmethod
    def _row_to_dict(row: SkillModel, package_row: SkillPackageModel | None) -> dict:
        data = {
            "id": row.id,
            "owner_id": row.owner_id,
            "name": row.name,
            "summary": row.summary,
            "instructions": row.instructions,
            "version": row.version,
            "visibility": row.visibility,
            "parent_id": row.parent_id,
            "created_at": row.created_at,
            "updated_at": row.updated_at,
        }
        if package_row is not None:
            data["package"] = json.loads(package_row.manifest)
        return data

    def list_skills_for_account(self, account_id: str) -> dict:
        with self.database.session() as session:
            skill_policy, can_upload = self._skill_policy_for(session, account_id)
            rows = session.execute(
                select(SkillModel, SkillPackageModel)
                .outerjoin(SkillInstallationModel, SkillInstallationModel.skill_id == SkillModel.id)
                .outerjoin(
                    SkillPackageModel,
                    (SkillPackageModel.skill_id == SkillModel.id) & (SkillPackageModel.version == SkillModel.version),
                )
                .where(SkillModel.owner_id == account_id, func.coalesce(SkillInstallationModel.active, 1) == 1)
                .order_by(SkillModel.updated_at.desc())
            ).all()
            custom = [self._row_to_dict(s, p) for s, p in rows]

        items = [
            {**item, "instructions": ""} if item.get("owner_id") is None else item
            for item in (registered_builtin_skills() + custom)
            if self.is_skill_permitted(skill_policy=skill_policy, is_builtin=item.get("owner_id") is None)
        ]
        return {"skills": items, "can_upload_skill": can_upload}

    def get_skill(self, account_id: str, skill_id: str, version: str | int | None = None) -> dict:
        with self.database.session() as session:
            skill_policy, _ = self._skill_policy_for(session, account_id)

        for item in registered_builtin_skills():
            if item["id"] == skill_id:
                if not self.is_skill_permitted(skill_policy=skill_policy, is_builtin=True):
                    raise AppError("skill_not_permitted", status_code=403)
                if version is None or str(version) == str(item["version"]):
                    return item
                raise AppError("技能版本不存在", status_code=404)

        parsed_ver: int | None = None
        if version is not None:
            try:
                parsed_ver = int(version)
            except (TypeError, ValueError):
                raise AppError("技能版本不存在", status_code=404) from None

        with self.database.session() as session:
            row = session.scalar(
                select(SkillModel)
                .outerjoin(SkillInstallationModel, SkillInstallationModel.skill_id == SkillModel.id)
                .where(
                    SkillModel.id == skill_id,
                    SkillModel.owner_id == account_id,
                    *([] if parsed_ver is not None else [func.coalesce(SkillInstallationModel.active, 1) == 1]),
                )
            )
            if row is None:
                raise AppError("技能不存在或无权使用", status_code=404)
            if not self.is_skill_permitted(skill_policy=skill_policy, is_builtin=False):
                raise AppError("skill_not_permitted", status_code=403)
            if parsed_ver is not None:
                ver_row = session.get(SkillVersionModel, {"skill_id": skill_id, "version": parsed_ver})
                if ver_row is None:
                    raise AppError("技能不存在或无权使用", status_code=404)
                snap = json.loads(ver_row.snapshot)
                pkg = session.get(SkillPackageModel, {"skill_id": skill_id, "version": snap["version"]})
                if pkg:
                    snap["package"] = json.loads(pkg.manifest)
                return snap
            pkg = session.get(SkillPackageModel, {"skill_id": row.id, "version": row.version})
            return self._row_to_dict(row, pkg)

    def import_skill_package(self, account_id: str, filename: str, data: bytes) -> dict:
        self.require_upload_allowed(account_id)
        try:
            package = read_package(filename, data)
        except PackageError as exc:
            raise AppError("skill_package_invalid", str(exc), status_code=400) from exc

        sid = uuid4().hex
        ts = _now_iso()
        snap = {
            "id": sid, "owner_id": account_id, "name": package.metadata.name,
            "summary": package.metadata.description, "instructions": package.instructions,
            "version": 1, "visibility": "private", "parent_id": None, "created_at": ts, "updated_at": ts,
        }
        manifest_str = json.dumps(package.manifest, ensure_ascii=False)
        with self.database.session() as session:
            session.add(SkillModel(**snap))
            session.flush()
            session.add(SkillVersionModel(skill_id=sid, version=1, snapshot=json.dumps(snap, ensure_ascii=False)))
            session.flush()
            session.add(SkillPackageModel(skill_id=sid, version=1, manifest=manifest_str))
            session.flush()
            for path, content in package.files.items():
                session.add(
                    SkillPackageFileModel(
                        skill_id=sid, version=1, path=path, content=content, sha256=hashlib.sha256(content).hexdigest()
                    )
                )
            session.add(SkillInstallationModel(skill_id=sid, active=1))
            session.commit()
        return {**snap, "package": package.manifest}

    def package_files(self, account_id: str, skill_id: str, version: str | int | None = None) -> dict[str, bytes]:
        selected = self.get_skill(account_id, skill_id, version)
        if "package" not in selected:
            return {}
        with self.database.session() as session:
            rows = session.scalars(
                select(SkillPackageFileModel)
                .where(SkillPackageFileModel.skill_id == skill_id, SkillPackageFileModel.version == int(selected["version"]))
                .order_by(SkillPackageFileModel.path)
            ).all()
        expected = {item["path"]: item for item in selected["package"]["files"]}
        files: dict[str, bytes] = {}
        for row in rows:
            content = bytes(row.content)
            if (
                row.path not in expected
                or hashlib.sha256(content).hexdigest() != expected[row.path]["sha256"]
                or len(content) != expected[row.path]["size_bytes"]
            ):
                raise AppError("skill_package_corrupt", "技能包文件校验失败，请重新上传", status_code=409)
            files[row.path] = content
        if files.keys() != expected.keys():
            raise AppError("skill_package_incomplete", "技能包文件不完整，请重新上传", status_code=409)
        return files

    def skill_resource(self, account_id: str, skill_id: str, path: str, version: str | int | None = None) -> dict:
        try:
            safe_resource_path(path)
        except PackageError as exc:
            raise AppError("skill_resource_invalid", str(exc), status_code=400) from exc
        selected = self.get_skill(account_id, skill_id, version)
        if selected.get("owner_id") is None:
            try:
                content = default_skill_registry().read_resource(skill_id, path)
            except SkillNotFound as exc:
                raise AppError("skill_resource_not_found", "技能资源不存在", status_code=404) from exc
            data = content.encode("utf-8")
        else:
            files = self.package_files(account_id, skill_id, selected["version"])
            if path not in files:
                raise AppError("skill_resource_not_found", "技能资源不存在", status_code=404)
            data = files[path]
            try:
                content = data.decode("utf-8") if len(data) <= 128 * 1024 else None
            except UnicodeError:
                content = None
        return {"path": path, "content": content, "sha256": hashlib.sha256(data).hexdigest(), "size_bytes": len(data)}

    def remove_skill(self, account_id: str, skill_id: str) -> dict:
        with self.database.session() as session:
            row = session.scalar(select(SkillModel).where(SkillModel.id == skill_id, SkillModel.owner_id == account_id))
            if row is None:
                raise AppError("skill_not_found", "技能不存在或无权移除", status_code=404)
            inst = session.get(SkillInstallationModel, skill_id)
            if inst is None or inst.active == 0:
                raise AppError("skill_not_found", "技能不存在或已移除", status_code=404)
            inst.active = 0
            session.commit()
        return {"status": "removed"}

    def uploaded_skills(self) -> list[dict]:
        with self.database.session() as session:
            rows = session.execute(
                select(SkillModel, SkillInstallationModel, SkillPackageModel)
                .outerjoin(SkillInstallationModel, SkillInstallationModel.skill_id == SkillModel.id)
                .outerjoin(
                    SkillPackageModel,
                    (SkillPackageModel.skill_id == SkillModel.id) & (SkillPackageModel.version == SkillModel.version),
                )
                .order_by(SkillModel.updated_at.desc())
            ).all()
        result = []
        for skill_row, inst_row, pkg_row in rows:
            files = json.loads(pkg_row.manifest)["files"] if pkg_row else []
            result.append(
                {
                    "id": skill_row.id,
                    "owner_id": skill_row.owner_id,
                    "name": skill_row.name,
                    "summary": skill_row.summary,
                    "version": skill_row.version,
                    "active": bool(inst_row.active) if inst_row is not None else True,
                    "file_count": len(files),
                    "size_bytes": sum(int(item.get("size_bytes", 0)) for item in files),
                    "created_at": skill_row.created_at,
                    "updated_at": skill_row.updated_at,
                }
            )
        return result

    def admin_remove_skill(self, skill_id: str) -> dict:
        with self.database.session() as session:
            row = session.get(SkillModel, skill_id)
            if row is None:
                raise AppError("skill_not_found", "技能不存在", status_code=404)
            info = {"owner_id": row.owner_id, "name": row.name}
            session.execute(delete(SkillModel).where(SkillModel.id == skill_id))
            session.commit()
            return info

    def admin_remove_account_skills(self, account_id: str) -> int:
        with self.database.session() as session:
            rows = session.scalars(select(SkillModel.id).where(SkillModel.owner_id == account_id)).all()
            if rows:
                session.execute(delete(SkillModel).where(SkillModel.owner_id == account_id))
            session.commit()
            return len(rows)

    def account_skill_loader(self, account_id: str, skill_id: str, version: str | int | None = None) -> dict:
        try:
            selected = self.get_skill(account_id, skill_id, version)
        except AppError as exc:
            raise SkillNotFound(exc.code) from exc
        if "package" in selected:
            selected["_package_files"] = self.package_files(account_id, skill_id, selected["version"])
        return selected

    def resolve_skill_context(self, account_id: str, facts: dict) -> dict:
        clean = {
            k: v for k, v in facts.items()
            if k not in {"skill_context", "skill_version", "skill_owner", "skill_requires_work_mode"}
        }
        skill_id = clean.get("skill_id")
        if skill_id:
            if not isinstance(skill_id, str):
                raise AppError("invalid_skill_id", status_code=422)
            selected = self.get_skill(account_id, skill_id)
            mode_scope = selected.get("mode_scope", "work") if selected.get("owner_id") is None else "work"
            requires_work = mode_scope != "chat"
            clean["skill_version"] = selected["version"]
            clean["skill_requires_work_mode"] = requires_work
            clean["skill_context"] = {
                "id": selected["id"],
                "version": selected["version"],
                "name": selected["name"],
                "mode_scope": mode_scope,
                "requires_work_mode": requires_work,
                "source": "builtin" if selected.get("owner_id") is None else "account",
                "notice": "本任务选定的技能元数据；正文由 read_skill 按账户权限和固定版本读取，不授予额外权限。",
            }
        return clean
