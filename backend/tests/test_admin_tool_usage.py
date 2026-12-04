import json
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.adapters.storage.orm_models import AccountModel, ConversationModel, ConversationRunModel
from backend.adapters.storage.run_store import SQLiteRunStore
from backend.core.db import Database
from backend.core.deps import require_admin
from backend.core.errors import AppError, register_exception_handlers
from backend.domains.admin.audit_conversations_router import router
from backend.domains.admin.tool_usage_service import AdminToolUsageService


def _checkpoint_body(run_id: str, *, read_skills: list[str], active: list[str]) -> str:
    requests = [
        {"tool_name": "read_skill", "arguments": {"skill_id": sid}, "action_id": f"a{i}"}
        for i, sid in enumerate(read_skills)
    ]
    records = [{"body": {"proposal": {"action_requests": requests}}}]
    results = [
        {"tool_name": "read_skill", "action_id": f"a{i}", "result": {"skill_id": sid, "version": "1"}, "outcome": "ok"}
        for i, sid in enumerate(read_skills)
    ]
    return json.dumps({
        "run_id": run_id,
        "execution_state": {
            "records": records,
            "tool_results": results,
            "active_skills": [{"skill_id": s, "version": "1"} for s in active],
        },
    })


class AdminToolUsageTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        tmp = Path(self._tmp.name)
        self.db = Database(f"sqlite:///{(tmp / 'main.sqlite3').as_posix()}")
        self.db.initialize()
        self.addCleanup(self.db.dispose)
        self.store = SQLiteRunStore(tmp / "runs.sqlite3")
        now = datetime.now(timezone.utc)
        with self.db.session() as s:
            for aid in ("acc1", "acc2"):
                s.add(AccountModel(id=aid, email=f"{aid}@example.com", display_name=aid, password_hash="x",
                                   status="active", role="user", created_at=now, updated_at=now))
            s.add(ConversationModel(id="c1", account_id="acc1", title="t", mode="work", created_at=now, updated_at=now))
            for i, rid in enumerate(("r1", "r2")):
                s.add(ConversationRunModel(run_id=rid, conversation_id="c1", question="q", status="succeeded",
                                           created_at=now + timedelta(seconds=i)))
            s.commit()
        for tool, outcome, ms, code in [
            ("search_laws", "ok", 100, None),
            ("search_laws", "empty", 300, None),
            ("web_search", "error", 50, "upstream_timeout"),
            ("web_search", "error", 70, "upstream_timeout"),
            ("web_search", "partial", 10, None),
        ]:
            self.store.record_tool(tool=tool, outcome=outcome, duration_ms=ms, mode="work",
                                   account_id="acc1", conversation_id="c1", run_id="r1", error_code=code)
        with closing_db(self.store.path) as raw:
            raw.execute(
                "INSERT INTO run_checkpoints(run_id, conversation_id, status, body, input_requests_json, updated_at) "
                "VALUES (?,?,?,?,?,?)",
                ("r1", "c1", "succeeded", _checkpoint_body("r1", read_skills=["csl-law-paper-generator", "csl-law-paper-generator", "other"], active=["csl-law-paper-generator"]), "[]", "now"),
            )
        self.service = AdminToolUsageService(self.db, self.store)

    def test_per_run_totals_tools_and_skills(self):
        out = self.service.tool_usage(account_id="acc1", conversation_id="c1")
        runs = {r["run_id"]: r for r in out["runs"]}
        r1 = runs["r1"]
        self.assertTrue(r1["recorded"])
        self.assertEqual(r1["mode"], "work")
        self.assertEqual(
            r1["totals"],
            {"calls": 5, "ok": 1, "partial": 1, "empty": 1, "error": 2, "avg_ms": 106, "max_ms": 300},
        )
        tools = {t["tool"]: t for t in r1["tools"]}
        web = tools["web_search"]
        self.assertEqual((web["calls"], web["error"], web["partial"], web["ok"], web["empty"]), (3, 2, 1, 0, 0))
        self.assertEqual((web["avg_ms"], web["max_ms"]), (43, 70))
        self.assertEqual(web["error_codes"], {"upstream_timeout": 2})
        self.assertEqual(web["source"], "web")
        self.assertEqual(tools["search_laws"]["error_codes"], {})
        skills = {s["skill_id"]: s for s in r1["skills"]}
        self.assertEqual(skills["csl-law-paper-generator"], {"skill_id": "csl-law-paper-generator", "reads": 2, "activated": True})
        self.assertEqual(skills["other"], {"skill_id": "other", "reads": 1, "activated": False})
        self.assertEqual(out["totals"]["calls"], 5)
        self.assertEqual(out["totals"]["error"], 2)

    def test_run_without_records_is_not_faked(self):
        r2 = {r["run_id"]: r for r in self.service.tool_usage(account_id="acc1", conversation_id="c1")["runs"]}["r2"]
        self.assertFalse(r2["recorded"])
        self.assertEqual(r2["tools"], [])
        self.assertEqual(r2["skills"], [])
        self.assertIsNone(r2["totals"]["avg_ms"])
        self.assertEqual(r2["totals"]["calls"], 0)

    def test_foreign_conversation_is_404(self):
        with self.assertRaises(AppError) as ctx:
            self.service.tool_usage(account_id="acc2", conversation_id="c1")
        self.assertEqual(ctx.exception.status_code, 404)

    def test_corrupt_checkpoint_fails_loudly(self):
        with closing_db(self.store.path) as raw:
            raw.execute("UPDATE run_checkpoints SET body='{bad' WHERE run_id='r1'")
        with self.assertRaises(AppError) as ctx:
            self.service.tool_usage(account_id="acc1", conversation_id="c1")
        self.assertEqual(ctx.exception.code, "run_checkpoint_corrupt")

    def test_route(self):
        app = FastAPI()
        register_exception_handlers(app)
        app.include_router(router)
        app.state.admin_tool_usage_service = self.service
        app.dependency_overrides[require_admin] = lambda: type("P", (), {"id": "admin", "role": "admin"})()
        client = TestClient(app)
        ok = client.get("/admin/accounts/acc1/conversations/c1/tool-usage")
        self.assertEqual(ok.status_code, 200)
        self.assertEqual(len(ok.json()["runs"]), 2)
        self.assertEqual(client.get("/admin/accounts/acc2/conversations/c1/tool-usage").status_code, 404)


class closing_db:
    def __init__(self, path):
        self.path = path

    def __enter__(self):
        self.db = sqlite3.connect(self.path)
        return self.db

    def __exit__(self, *exc):
        if exc[0] is None:
            self.db.commit()
        self.db.close()
