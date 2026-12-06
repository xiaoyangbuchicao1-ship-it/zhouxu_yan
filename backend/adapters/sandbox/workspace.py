"""统一工作区工具与 Run 产物生命周期契约（所有隔离执行运行时共用）。"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import sqlite3
import tempfile
from pathlib import Path
from time import monotonic

from backend.adapters.sandbox.files import (
    CommandRuntime,
    _RunWorkspace,
    _decode,
    _port_error,
    _safe_part,
    build_artifact_metadata,
    resolve_relative_path,
    snapshot_deliverables,
    stage_run_inputs,
)
from backend.config.settings import BACKEND_ROOT, Settings
from backend.contracts.modules.loop import ActionRequest, ActionResult, ToolSpec
from backend.contracts.ports import ContextualToolExecutor
from backend.contracts.schemas.core import ModuleRequest, PortError

logger = logging.getLogger(__name__)


class _WorkspaceTool(ContextualToolExecutor):
    def __init__(self, owner: "WorkspaceExecutionProvider", name: str, spec: ToolSpec):
        self.owner, self.name, self.spec = owner, name, spec

    async def execute_context(self, request: ModuleRequest[ActionRequest]) -> ActionResult:
        return await self.owner.execute(self.name, request)


class WorkspaceExecutionProvider:
    def __init__(self, settings: Settings):
        self.settings = settings
        self._runs: dict[str, _RunWorkspace] = {}
        self._lock = asyncio.Lock()
        root = Path(settings.execution.workspace_root)
        self.root = (BACKEND_ROOT.parent / root).resolve() if not root.is_absolute() else root.resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self._specs = self._make_specs()

    def _make_specs(self) -> dict[str, ToolSpec]:
        return {
            "read": ToolSpec(
                name="read",
                description="读取当前工作区内的文本文件或目录（含 inputs/ 下挂载的绑定材料原文）。path只能是相对当前工作区的路径。",
                kind="execution",
                read_only=True,
                parameters={
                    "type": "object",
                    "properties": {
                        "path": {"type": "string"},
                        "max_chars": {"type": "integer", "minimum": 1, "maximum": 120000},
                    },
                    "required": ["path"],
                    "additionalProperties": False,
                },
            ),
            "write": ToolSpec(
                name="write",
                description="在当前工作区创建或分段追加文本文件。禁止覆写只读 inputs/ 目录；长文件可传 append=true 分章追加写入，局部修改请用 edit。",
                kind="execution",
                parameters={
                    "type": "object",
                    "properties": {
                        "path": {"type": "string"},
                        "content": {"type": "string"},
                        "overwrite": {"type": "boolean"},
                        "append": {"type": "boolean"},
                        "expected_sha256": {"type": "string"},
                    },
                    "required": ["path", "content"],
                    "additionalProperties": False,
                },
            ),
            "edit": ToolSpec(
                name="edit",
                description="按精确唯一文本替换修改文件（禁止修改只读 inputs/）。",
                kind="execution",
                parameters={
                    "type": "object",
                    "properties": {
                        "path": {"type": "string"},
                        "old": {"type": "string"},
                        "new": {"type": "string"},
                        "expected_sha256": {"type": "string"},
                    },
                    "required": ["path", "old", "new"],
                    "additionalProperties": False,
                },
            ),
            "bash": ToolSpec(
                name="bash",
                description="在当前工作区的隔离执行环境内运行 bash 命令（timeout_seconds 1~120 秒）。",
                kind="execution",
                parameters={
                    "type": "object",
                    "properties": {
                        "command": {"type": "string", "minLength": 1, "maxLength": 16000},
                        "timeout_seconds": {"type": "integer", "minimum": 1, "maximum": 120},
                    },
                    "required": ["command"],
                    "additionalProperties": False,
                },
            ),
        }

    def registrations(self) -> dict[str, tuple[ToolSpec, _WorkspaceTool]]:
        return {name: (spec, _WorkspaceTool(self, name, spec)) for name, spec in self._specs.items()}

    def workspace_root_for(
        self,
        *,
        account_id: str | None = None,
        conversation_id: str | None = None,
        run_id: str,
    ) -> Path:
        account = _safe_part(str(account_id or "anonymous"))
        conversation = _safe_part(str(conversation_id or run_id))
        return self.root / account / conversation

    def stage_inputs(
        self,
        *,
        run_id: str,
        account_id: str | None,
        conversation_id: str | None,
        inputs: list[dict],
    ) -> Path:
        root = self.workspace_root_for(
            account_id=account_id, conversation_id=conversation_id, run_id=run_id
        )
        root.mkdir(parents=True, exist_ok=True)
        stage_run_inputs(root, inputs)
        return root

    @staticmethod
    def collect_deliverable_candidates(root: Path) -> list[str]:
        return sorted(snapshot_deliverables(root))

    def snapshot_baseline(
        self,
        run_id: str,
        *,
        account_id: str | None = None,
        conversation_id: str | None = None,
    ) -> dict[str, str]:
        return snapshot_deliverables(
            self.workspace_root_for(account_id=account_id, conversation_id=conversation_id, run_id=run_id)
        )

    def _workspace_for(self, run_id: str, context: dict | None = None) -> _RunWorkspace:
        existing = self._runs.get(run_id)
        if existing is not None:
            return existing
        context = context or {}
        root = self.workspace_root_for(
            account_id=context.get("account_id"),
            conversation_id=context.get("conversation_id"),
            run_id=run_id,
        )
        value = _RunWorkspace(
            run_id=run_id,
            root=root,
            runtime=self._create_runtime(run_id, root),
            before=snapshot_deliverables(root),
        )
        self._runs[run_id] = value
        return value

    def _create_runtime(self, run_id: str, root: Path) -> CommandRuntime:
        raise NotImplementedError

    def package_root_for(self, workspace_root: Path) -> Path:
        relative = workspace_root.relative_to(self.root)
        return self.root / ".skill-packages" / relative

    async def install_skill_package(
        self, request: ModuleRequest, skill_id: str, version: int, files: dict[str, bytes]
    ) -> str:
        from backend.skills.packages import safe_resource_path

        if not re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", skill_id) or type(version) is not int or version < 1:
            raise ValueError("invalid_package_identity")
        async with self._lock:
            workspace = self._workspace_for(request.run_id, request.context)
            package_root = self.package_root_for(workspace.root)
            target = package_root / skill_id / str(version)

            def install():
                target.parent.mkdir(parents=True, exist_ok=True)
                if target.exists():
                    existing = {p.relative_to(target).as_posix(): p.read_bytes() for p in target.rglob("*") if p.is_file()}
                    if existing != files:
                        raise RuntimeError("skill_package_identity_changed")
                    return
                with tempfile.TemporaryDirectory(prefix=".install-", dir=target.parent) as temp:
                    staging = Path(temp) / "package"
                    staging.mkdir()
                    for relative, content in files.items():
                        safe_resource_path(relative)
                        output = staging / relative
                        output.parent.mkdir(parents=True, exist_ok=True)
                        output.write_bytes(content)
                        output.chmod(0o444)
                    os.replace(staging, target)

            await asyncio.to_thread(install)
        return f".skills/{skill_id}/{version}"

    async def _abort_workspace(self, run_id: str, workspace: _RunWorkspace) -> None:
        async with self._lock:
            if self._runs.get(run_id) is workspace:
                self._runs.pop(run_id, None)
        await asyncio.to_thread(workspace.runtime.close)

    async def _run_cancellable(self, run_id: str, workspace: _RunWorkspace, fn, *args):
        task = asyncio.create_task(asyncio.to_thread(fn, workspace, *args))
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            await self._abort_workspace(run_id, workspace)
            await asyncio.gather(task, return_exceptions=True)
            raise

    async def execute(self, name: str, request: ModuleRequest[ActionRequest]) -> ActionResult:
        try:
            arguments = request.input.arguments or {}
            async with self._lock:
                workspace = self._workspace_for(request.run_id, request.context)
            if name == "read":
                result = await self._run_cancellable(request.run_id, workspace, self._read, arguments)
            elif name == "write":
                result = await asyncio.to_thread(self._write, workspace, arguments, request.input.action_id)
            elif name == "edit":
                result = await asyncio.to_thread(self._edit, workspace, arguments)
            elif name == "bash":
                result = await self._run_cancellable(request.run_id, workspace, self._bash, arguments)
            else:
                raise ValueError("tool")
            failed = result.get("status") == "failed"
            return ActionResult(
                tool_name=request.input.tool_name,
                action_id=request.input.action_id,
                result=result,
                outcome="error" if failed else "ok",
                error=self.settings.error("tool_failed") if failed else None,
                session_summary={"status": "failed" if failed else "ok", "tool": name, "path": result.get("path")},
            )
        except PortError:
            raise
        except ValueError:
            raise _port_error(self.settings, "execution_invalid_path") from None
        except TimeoutError:
            raise _port_error(self.settings, "execution_timeout", retryable=True) from None
        except FileNotFoundError:
            raise _port_error(self.settings, "execution_file_not_found") from None
        except RuntimeError as exc:
            msg = str(exc)
            mapping = {
                "execution_unavailable": ("execution_unavailable", True),
                "file_too_large": ("execution_file_too_large", False),
                "conflict": ("execution_conflict", False),
                "exact_match_required": ("execution_exact_match", False),
            }
            if msg in mapping:
                code, retryable = mapping[msg]
                raise _port_error(self.settings, code, retryable=retryable) from None
            raise _port_error(self.settings, "tool_failed", retryable=True) from None

    @staticmethod
    def _file_command(workspace: _RunWorkspace, code: str, args: list[str], *, input: bytes | None = None) -> str:
        result = workspace.runtime.python(code, args, check=False, input=input)
        if result.returncode == 0:
            return _decode(result.stdout)
        message = _decode(result.stderr)
        if "outside_workspace" in message:
            raise ValueError("path")
        if "FileNotFoundError" in message or "No such file" in message:
            raise FileNotFoundError
        for marker in ("conflict", "exact_match_required", "file_too_large"):
            if marker in message:
                raise RuntimeError(marker)
        raise RuntimeError("file_command_failed")

    def _read(self, workspace: _RunWorkspace, arguments: dict) -> dict:
        relative = resolve_relative_path(arguments)
        max_chars = min(int(arguments.get("max_chars", self.settings.execution.max_read_chars)), self.settings.execution.max_read_chars)
        code = (
            "import hashlib,json,pathlib,sys\n"
            "root=pathlib.Path.cwd().resolve()\n"
            "p=(root/sys.argv[1]).resolve()\n"
            "if root != p and root not in p.parents: raise SystemExit('outside_workspace')\n"
            "if p.is_dir():\n"
            "    print(json.dumps({'status':'ok','path':sys.argv[1],'kind':'directory','entries':sorted(x.name for x in p.iterdir())[:500]},ensure_ascii=False))\n"
            "    raise SystemExit\n"
            "data=p.read_bytes()\n"
            "print(json.dumps({'status':'ok','path':sys.argv[1],'kind':'file','bytes':len(data),'sha256':hashlib.sha256(data).hexdigest(),'text':data.decode('utf-8',errors='replace')[:int(sys.argv[2])]},ensure_ascii=False))"
        )
        return json.loads(self._file_command(workspace, code, [relative, str(max_chars)]))

    def _write(self, workspace: _RunWorkspace, arguments: dict, action_id: str) -> dict:
        relative = resolve_relative_path(arguments, forbid_inputs_write=True)
        content = arguments.get("content")
        if not isinstance(content, str):
            raise ValueError("content")
        data = content.encode("utf-8")
        max_bytes = self.settings.execution.max_file_bytes
        if len(data) > max_bytes:
            raise RuntimeError("file_too_large")
        expected = str(arguments.get("expected_sha256") or "")
        overwrite = bool(arguments.get("overwrite", False))
        append = bool(arguments.get("append", False))
        code = (
            "import hashlib,json,os,pathlib,sqlite3,sys\n"
            "root=pathlib.Path.cwd().resolve()\n"
            "p=root/sys.argv[1]\n"
            "resolved=p.resolve(strict=False)\n"
            "if root != resolved and root not in resolved.parents: raise SystemExit('outside_workspace')\n"
            "expected,overwrite,append,max_bytes=sys.argv[2],sys.argv[3]=='true',sys.argv[4]=='true',int(sys.argv[5])\n"
            "incoming=sys.stdin.buffer.read()\n"
            "identity=sys.argv[6]\n"
            "fp=hashlib.sha256(json.dumps(sys.argv[1:6]).encode()+incoming).hexdigest()\n"
            "db=sqlite3.connect(root/'.zhouxu-writes.sqlite3')\n"
            "db.execute('CREATE TABLE IF NOT EXISTS writes (id TEXT PRIMARY KEY, fingerprint TEXT, before_hash TEXT, after_hash TEXT, result TEXT, done INTEGER)')\n"
            "db.execute('BEGIN IMMEDIATE')\n"
            "prior=db.execute('SELECT fingerprint,before_hash,after_hash,result,done FROM writes WHERE id=?',(identity,)).fetchone()\n"
            "existing=p.read_bytes() if p.exists() else None\n"
            "ch=hashlib.sha256(existing).hexdigest() if existing is not None else None\n"
            "if prior:\n"
            "    if prior[0]!=fp: raise SystemExit('conflict')\n"
            "    if prior[4] or ch==prior[2]:\n"
            "        db.execute('UPDATE writes SET done=1 WHERE id=?',(identity,)); db.commit()\n"
            "        print(prior[3]); raise SystemExit\n"
            "    if ch!=prior[1]: raise SystemExit('conflict')\n"
            "if existing is not None and expected and ch!=expected: raise SystemExit('conflict')\n"
            "if existing is not None and not overwrite and not append: raise SystemExit('conflict')\n"
            "final=(existing+incoming) if (existing is not None and append) else incoming\n"
            "if len(final)>max_bytes: raise SystemExit('file_too_large')\n"
            "res=json.dumps({'bytes':len(final),'sha256':hashlib.sha256(final).hexdigest()},ensure_ascii=False)\n"
            "if not prior: db.execute('INSERT INTO writes VALUES (?,?,?,?,?,0)',(identity,fp,ch,hashlib.sha256(final).hexdigest(),res))\n"
            "db.commit(); p.parent.mkdir(parents=True,exist_ok=True)\n"
            "tmp=p.with_name('.'+p.name+'.tmp')\n"
            "with tmp.open('wb') as f:\n"
            "    f.write(final); f.flush(); os.fsync(f.fileno())\n"
            "tmp.replace(p)\n"
            "d=os.open(str(p.parent),os.O_RDONLY)\n"
            "try: os.fsync(d)\n"
            "finally: os.close(d)\n"
            "db.execute('UPDATE writes SET done=1 WHERE id=?',(identity,)); db.commit(); db.close()\n"
            "print(res)"
        )
        raw = self._file_command(
            workspace,
            code,
            [relative, expected, str(overwrite).lower(), str(append).lower(), str(max_bytes), f"{workspace.run_id}:{action_id}"],
            input=data,
        )
        written = json.loads(raw)
        return {
            "status": "ok",
            "path": relative,
            "mode": "append" if append else "write",
            "bytes": written["bytes"],
            "appended_bytes": len(data) if append else None,
            "sha256": written["sha256"],
        }

    async def recover_write(self, request: ModuleRequest[ActionRequest]) -> ActionResult | None:
        context = request.context or {}
        root = self.workspace_root_for(account_id=context.get("account_id"), conversation_id=context.get("conversation_id"), run_id=request.run_id)
        journal = root / ".zhouxu-writes.sqlite3"
        if journal.is_symlink():
            raise PortError(self.settings.error("execution_invalid_path"))
        if not journal.is_file():
            return None
        with sqlite3.connect(journal.as_uri() + "?mode=ro", uri=True) as db:
            exists = db.execute("SELECT 1 FROM writes WHERE id=?", (f"{request.run_id}:{request.input.action_id}",)).fetchone()
        return await self.execute("write", request) if exists is not None else None

    def _edit(self, workspace: _RunWorkspace, arguments: dict) -> dict:
        relative = resolve_relative_path(arguments, forbid_inputs_write=True)
        old, new = arguments.get("old"), arguments.get("new")
        if not isinstance(old, str) or not isinstance(new, str) or not old:
            raise ValueError("edit")
        if len(new.encode("utf-8")) > self.settings.execution.max_file_bytes:
            raise RuntimeError("file_too_large")
        expected = str(arguments.get("expected_sha256") or "")
        code = (
            "import hashlib,json,pathlib,sys\n"
            "root=pathlib.Path.cwd().resolve()\n"
            "p=(root/sys.argv[1]).resolve()\n"
            "if root != p and root not in p.parents: raise SystemExit('outside_workspace')\n"
            "data=p.read_bytes()\n"
            "if sys.argv[2] and hashlib.sha256(data).hexdigest()!=sys.argv[2]: raise SystemExit('conflict')\n"
            "text=data.decode('utf-8')\n"
            "patch=json.loads(sys.stdin.buffer.read())\n"
            "old,new=patch['old'],patch['new']\n"
            "if text.count(old)!=1: raise SystemExit('exact_match_required')\n"
            "value=text.replace(old,new,1).encode('utf-8')\n"
            "tmp=p.with_name('.'+p.name+'.tmp'); tmp.write_bytes(value); tmp.replace(p)\n"
            "print(hashlib.sha256(value).hexdigest())"
        )
        digest = self._file_command(workspace, code, [relative, expected], input=json.dumps({"old": old, "new": new}).encode("utf-8"))
        return {"status": "ok", "path": relative, "replacements": 1, "sha256": digest.strip()}

    def _bash(self, workspace: _RunWorkspace, arguments: dict) -> dict:
        command = arguments.get("command")
        if not isinstance(command, str) or not command.strip() or len(command) > 16000:
            raise ValueError("command")
        raw_timeout = arguments.get("timeout_seconds") or self.settings.execution.command_timeout_seconds
        if not isinstance(raw_timeout, (int, float)) or isinstance(raw_timeout, bool) or raw_timeout < 1:
            raise _port_error(self.settings, "invalid_arguments")
        timeout = max(1, min(int(raw_timeout), 120))
        began = monotonic()
        result = workspace.runtime.bash(command, timeout=timeout, check=False)
        return {
            "status": "ok" if result.returncode == 0 else "failed",
            "exit_code": result.returncode,
            "stdout": _decode(result.stdout)[: self.settings.execution.max_output_chars],
            "stderr": _decode(result.stderr)[: self.settings.execution.max_output_chars],
            "duration_ms": round((monotonic() - began) * 1000),
        }

    def _ensure_preview(self, workspace: _RunWorkspace, relative: str) -> None:
        target = Path(relative).with_suffix(".pdf").as_posix()
        target_host = workspace.root / target
        if target_host.is_file() and target_host.stat().st_size >= 5:
            with target_host.open("rb") as stream:
                if stream.read(5) == b"%PDF-":
                    return
        code = (
            "import pathlib,shutil,subprocess,sys,tempfile\n"
            "root=pathlib.Path.cwd().resolve(); source=(root/sys.argv[1]).resolve()\n"
            "target=source.with_suffix('.pdf'); render=(root/'.zhouxu-render').resolve()\n"
            "if any(root not in p.parents for p in (source,target,render)): raise SystemExit('outside_workspace')\n"
            "render.mkdir(parents=True,exist_ok=True)\n"
            "profile=pathlib.Path(tempfile.gettempdir())/('lo-profile-'+sys.argv[2]); profile.mkdir(parents=True,exist_ok=True)\n"
            "pathlib.Path.home().mkdir(parents=True,exist_ok=True)\n"
            "subprocess.run(['soffice','--headless','-env:UserInstallation='+profile.as_uri(),'--convert-to','pdf','--outdir',str(render),str(source)],check=True)\n"
            "res=(render/(source.stem+'.pdf')).resolve()\n"
            "if root not in res.parents or not res.is_file() or res.stat().st_size<=0: raise SystemExit('preview_missing')\n"
            "shutil.copyfile(res,target)"
        )
        result = workspace.runtime.python(code, [relative, _safe_part(workspace.run_id)], timeout=120, check=False)
        if result.returncode != 0 or not target_host.exists():
            raise RuntimeError("preview_failed")

    def _render_previews(self, workspace: _RunWorkspace) -> None:
        for rel_str in snapshot_deliverables(workspace.root):
            path = workspace.root / rel_str
            if path.suffix.lower() in {".docx", ".docm"}:
                try:
                    check = workspace.runtime.python("from docx import Document; import sys; Document(sys.argv[1])", [rel_str], check=False)
                    if check.returncode == 0:
                        self._ensure_preview(workspace, rel_str)
                except (OSError, RuntimeError, TimeoutError) as exc:
                    logger.warning("Preview rendering skipped for %s: %s", rel_str, exc)

    def collect_artifacts(
        self,
        run_id: str,
        *,
        completed: bool,
        account_id: str | None = None,
        conversation_id: str | None = None,
        baseline: dict[str, str] | None = None,
        owned_paths: tuple[str, ...] = (),
    ) -> list[dict]:
        workspace = self._runs.get(run_id)
        if workspace is not None:
            if completed:
                self._render_previews(workspace)
            return build_artifact_metadata(workspace.root, baseline if baseline is not None else workspace.before, owned_paths)
        if baseline is None and account_id is None and conversation_id is None:
            return []
        root = self.workspace_root_for(account_id=account_id, conversation_id=conversation_id, run_id=run_id)
        return build_artifact_metadata(root, baseline or {}, owned_paths) if root.exists() else []

    async def close_run(self, run_id: str) -> None:
        async with self._lock:
            workspace = self._runs.pop(run_id, None)
        if workspace is not None:
            await asyncio.to_thread(workspace.runtime.close)

    async def close_all(self) -> None:
        async with self._lock:
            ids = list(self._runs)
        for run_id in ids:
            await self.close_run(run_id)
