import io
import sys
import tempfile
import unittest
import zipfile
from datetime import datetime, timezone
from pathlib import Path

from backend.adapters.storage.orm_models import AccountModel
from backend.config.settings import load_settings
from backend.contracts.modules.loop import ActionRequest
from backend.contracts.schemas.core import ModuleRequest
from backend.core.db import Database
from backend.domains.maritime.skill_service import MaritimeSkillService
from backend.adapters.sandbox.native import NativeProvider
from backend.adapters.tools.skills import SkillReadTool
from backend.skills.registry import default_skill_registry


def _skill_zip() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("SKILL.md", "---\nname: expense-helper\ndescription: 报销核对\n---\n按规则核对票据金额。\n")
        zf.writestr("scripts/sum.py", "print('ok')\n")
        zf.writestr("references/rules.md", "合计前先检查币种。\n")
    return buf.getvalue()


class SkillActivationPackageTests(unittest.IsolatedAsyncioTestCase):
    @unittest.skipUnless(sys.platform == "linux", "production execution runs on Linux")
    async def test_script_failure_is_an_error_receipt(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = load_settings()
            settings.execution.workspace_root = tmp
            provider = NativeProvider(settings)
            self.addAsyncCleanup(provider.close_all)
            result = await provider.execute("bash", ModuleRequest(
                run_id="failed-script", call_id="execute",
                context={"account_id": "owner", "conversation_id": "failure"},
                input=ActionRequest(action_id="execute", tool_name="bash", arguments={"command": "printf 'fixture-script-failed' >&2; exit 7"}),
            ))
            self.assertEqual(result.result["exit_code"], 7)
            self.assertEqual(result.outcome, "error")
            self.assertEqual(result.error.code, "tool_failed")
            self.assertIn("fixture-script-failed", result.result["stderr"])

    async def test_activation_reads_resources_and_stages_identical_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Database(f"sqlite:///{(Path(tmp) / 'skills.sqlite3').as_posix()}")
            db.initialize()
            try:
                now = datetime.now(timezone.utc)
                with db.session() as session:
                    session.add(
                        AccountModel(
                            id="owner",
                            email="owner@example.com",
                            display_name="Owner",
                            password_hash="not-used",
                            status="active",
                            role="user",
                            created_at=now,
                            updated_at=now,
                        )
                    )
                    session.commit()
                office = MaritimeSkillService(db)
                selected = office.import_skill_package("owner", "expense.zip", _skill_zip())
                settings = load_settings()
                settings.execution.workspace_root = str(Path(tmp) / "workspaces")
                provider = NativeProvider(settings)

                tool = SkillReadTool(
                    default_skill_registry(), settings, account_skill_loader=office.account_skill_loader,
                    package_installer=provider.install_skill_package,
                )
                context = {"account_id": "owner", "conversation_id": "conversation"}
                async def read(**arguments):
                    return await tool.execute_context(ModuleRequest(
                        run_id="run", call_id="read", context=context,
                        input=ActionRequest(action_id="read", tool_name="read_skill", arguments=arguments),
                    ))
                result = await read(skill_id=selected["id"])
                self.assertIn("scripts/sum.py", result.result["resources"])
                self.assertEqual(result.result["package_path"], f".skills/{selected['id']}/1")
                staged = provider.package_root_for(provider.workspace_root_for(run_id="run", **context)) / selected["id"] / "1"
                self.assertEqual((staged / "scripts/sum.py").read_bytes(), b"print('ok')\n")
                resource = await read(skill_id=selected["id"], resource="references/rules.md")
                self.assertEqual(resource.result["content"], "合计前先检查币种。\n")
                self.assertIn(".skills/", result.result["runtime_instructions"])
            finally:
                db.dispose()


if __name__ == "__main__":
    unittest.main()
