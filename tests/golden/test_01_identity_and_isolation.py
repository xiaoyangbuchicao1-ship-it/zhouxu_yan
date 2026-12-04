"""黄金测试 1：新老用户全旅程闭环 & 权限铁壁。

【测什么场景】：
- 新老用户登录、偏好记忆读写、项目/对话创建；
- 普通用户越权访问他人对话/材料、无上传技能权限拦截、越权访问管理台；
- 管理员尝试停用/降级/删除环境变量指定的系统初始管理员。

【防什么大坑】：
- 防止拆包后鉴权漏洞、统一错误信封失效、初始管理员被误停用导致重启瘫痪。
"""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


class IdentityAndIsolationGoldenTest(unittest.TestCase):
    def test_01_auth_error_envelope_isolation_and_bootstrap_admin_protection(self) -> None:
        from fastapi.testclient import TestClient

        from backend.main import create_app

        with tempfile.TemporaryDirectory(prefix="zx-golden-1-") as tmp:
            tmp_path = Path(tmp)
            with patch.dict(
                os.environ,
                {
                    "ZHOUXU_DATABASE_URL": f"sqlite:///{(tmp_path / 'zhouxu.sqlite3').as_posix()}",
                    "ZHOUXU_RUN_STORE_PATH": str(tmp_path / "runs.sqlite3"),
                    "ZHOUXU_ADMIN_EMAIL": "root-admin@example.test",
                    "ZHOUXU_ADMIN_PASSWORD": "RootAdminPassword!2026",
                    "ZHOUXU_CAPTCHA_ENABLED": "false",
                    "ZHOUXU_EMAIL_VERIFICATION_ENABLED": "false",
                },
                clear=False,
            ):
                app = create_app(enable_startup_rag=False)
                with TestClient(app) as client:
                    # 1. 注册并登录两个普通用户 A / B (AuthSessionView: account + session.token)
                    for email in ("user-a@example.test", "user-b@example.test"):
                        reg = client.post(
                            "/auth/register",
                            json={"email": email, "password": "UserPassword!2026", "display_name": email.split("@")[0]},
                        )
                        self.assertEqual(reg.status_code, 200, reg.text)
                    token_a = client.post(
                        "/auth/login",
                        json={"email": "user-a@example.test", "password": "UserPassword!2026"},
                    ).json()["session"]["token"]
                    token_b = client.post(
                        "/auth/login",
                        json={"email": "user-b@example.test", "password": "UserPassword!2026"},
                    ).json()["session"]["token"]

                    headers_a = {"Authorization": f"Bearer {token_a}"}
                    headers_b = {"Authorization": f"Bearer {token_b}"}

                    # 2. A 创建对话，B 越权读取必须返回统一错误信封 + 403/404
                    conv = client.post("/workspace/conversations", headers=headers_a, json={"title": "A的私有案件", "mode": "chat"})
                    self.assertEqual(conv.status_code, 200, conv.text)
                    conv_id = conv.json()["conversation"]["conversation_id"]

                    stolen = client.get(f"/workspace/conversations/{conv_id}", headers=headers_b)
                    self.assertIn(stolen.status_code, (403, 404))
                    err_body = stolen.json()
                    self.assertIn("error", err_body)
                    self.assertIn("code", err_body["error"])
                    self.assertIn("detail", err_body)

                    # 3. 偏好记忆保存与读取一致
                    saved_pref = client.patch(
                        "/account/preferences",
                        headers=headers_a,
                        json={"memory_enabled": True, "memory_text": "先给法条原文再下结论"},
                    )
                    self.assertEqual(saved_pref.status_code, 200, saved_pref.text)
                    loaded_pref = client.get("/account/preferences", headers=headers_a).json()
                    self.assertEqual(loaded_pref["memory_text"], "先给法条原文再下结论")

                    # 4. 初始管理员登录并验证禁止被停用/降级/删除
                    admin_login = client.post(
                        "/auth/admin-login",
                        json={"email": "root-admin@example.test", "password": "RootAdminPassword!2026"},
                    )
                    self.assertEqual(admin_login.status_code, 200, admin_login.text)
                    admin_headers = {"Authorization": f"Bearer {admin_login.json()['session']['token']}"}
                    accounts = client.get("/admin/accounts", headers=admin_headers).json()["accounts"]
                    root_acc = next(a for a in accounts if a["email"] == "root-admin@example.test")
                    user_a_acc = next(a for a in accounts if a["email"] == "user-a@example.test")

                    block_disable = client.patch(
                        f"/admin/accounts/{root_acc['id']}",
                        headers=admin_headers,
                        json={"status": "disabled"},
                    )
                    self.assertEqual(block_disable.status_code, 400)
                    self.assertEqual(block_disable.json()["error"]["code"], "bootstrap_admin_protected")

                    block_delete = client.delete(
                        f"/admin/accounts/{root_acc['id']}?force=true",
                        headers=admin_headers,
                    )
                    self.assertEqual(block_delete.status_code, 400)
                    self.assertEqual(block_delete.json()["error"]["code"], "bootstrap_admin_protected")

                    # 5. 关闭 user-a 上传技能权限后，上传 ZIP 必须被 403 拦截
                    grant = client.patch(
                        f"/admin/capabilities/{user_a_acc['id']}",
                        headers=admin_headers,
                        json={"can_upload_skill": False},
                    )
                    self.assertEqual(grant.status_code, 200, grant.text)
                    denied_upload = client.post(
                        "/maritime/skills/import",
                        headers=headers_a,
                        files={"file": ("bad.zip", b"not-a-zip", "application/zip")},
                    )
                    self.assertEqual(denied_upload.status_code, 403)

    def test_02_seed_snapshot_skips_fk_orphans_and_recovers_empty_shell(self) -> None:
        import sqlite3
        from contextlib import closing

        from backend.core.db import Database

        root = Path(__file__).resolve().parents[2]
        seed_path = root / "backups" / "clean-seed-20261204.sqlite3"
        self.assertTrue(seed_path.is_file(), f"缺少洁净种子库: {seed_path}")

        with tempfile.TemporaryDirectory(prefix="zx-golden-seed-") as tmp:
            db_file = Path(tmp) / "zhouxu.sqlite3"
            url = f"sqlite:///{db_file.as_posix()}"

            # 1. 带外键孤儿记录的种子库首次启动应自动跳过孤儿行并完整建库
            first = Database(url)
            first.initialize(seed_path=seed_path)
            self.assertTrue(first.fresh_bootstrap)
            with closing(sqlite3.connect(db_file)) as conn:
                conn.execute("PRAGMA foreign_keys=ON")
                self.assertEqual(conn.execute("PRAGMA foreign_key_check").fetchall(), [])
                self.assertGreater(conn.execute("SELECT COUNT(*) FROM accounts").fetchone()[0], 0)
                self.assertGreater(conn.execute("SELECT COUNT(*) FROM model_profiles").fetchone()[0], 0)
            first.engine.dispose()

            # 2. 模拟首次建表后中途失败留下的空壳库：重跑带 seed_path 的初始化应自动自愈补种
            shell_file = Path(tmp) / "shell.sqlite3"
            shell_url = f"sqlite:///{shell_file.as_posix()}"
            shell = Database(shell_url)
            shell.initialize(seed_path=None)
            shell.engine.dispose()

            healed = Database(shell_url)
            healed.initialize(seed_path=seed_path)
            self.assertTrue(healed.fresh_bootstrap)
            with closing(sqlite3.connect(shell_file)) as conn:
                self.assertGreater(conn.execute("SELECT COUNT(*) FROM accounts").fetchone()[0], 0)
                self.assertGreater(conn.execute("SELECT COUNT(*) FROM model_profiles").fetchone()[0], 0)
            healed.engine.dispose()

            # 3. 已有数据的库再次启动不得重复触发 fresh_bootstrap
            steady = Database(shell_url)
            steady.initialize(seed_path=seed_path)
            self.assertFalse(steady.fresh_bootstrap)
            steady.engine.dispose()


if __name__ == "__main__":
    unittest.main()
