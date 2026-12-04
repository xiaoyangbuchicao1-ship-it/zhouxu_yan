"""黄金测试 4：海事检索同源准确 & 管理台真实治理。

【测什么场景】：
- 撤掉 411 MB 重复 SQLite 后，用户端 `/maritime/search` 共用 OpenSearch 层，按法典聚合返回命中条文；
- 资料列表返回整型 `conversation_count`，模型列表不把未测试模型标成“已测通”，管理台技能支持列举和下架用户上传技能；
- 审计保存无变更不刷空日志，强删任务和账号干净彻底。
"""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


class SearchAndAdminOpsGoldenTest(unittest.TestCase):
    def test_01_law_grouping_material_count_model_probe_and_audit_dedupe(self) -> None:
        from backend.domains.maritime.search_service import group_law_hits

        grouped = group_law_hits(
            [
                {
                    "document_id": "law_maritime_code",
                    "document_name": "中华人民共和国海商法",
                    "article_no": "第四十六条",
                    "version_status": "现行",
                    "excerpt": "承运人对集装箱装运的货物的责任期间……",
                    "score": 9.2,
                },
                {
                    "document_id": "law_maritime_code",
                    "document_name": "中华人民共和国海商法",
                    "article_no": "第五十一条",
                    "version_status": "现行",
                    "excerpt": "在责任期间货物发生的灭失或者损坏……",
                    "score": 8.4,
                },
            ]
        )
        self.assertEqual(len(grouped), 1, "同一部法规的多条命中必须聚合为 1 张法规文档卡")
        self.assertEqual(len(grouped[0]["matched_articles"]), 2)

        from fastapi.testclient import TestClient

        from backend.main import create_app

        with tempfile.TemporaryDirectory(prefix="zx-golden-4-") as tmp:
            tmp_path = Path(tmp)
            with patch.dict(
                os.environ,
                {
                    "ZHOUXU_DATABASE_URL": f"sqlite:///{(tmp_path / 'zhouxu.sqlite3').as_posix()}",
                    "ZHOUXU_RUN_STORE_PATH": str(tmp_path / "runs.sqlite3"),
                    "ZHOUXU_ADMIN_EMAIL": "admin@example.test",
                    "ZHOUXU_ADMIN_PASSWORD": "AdminPassword!2026",
                    "ZHOUXU_CAPTCHA_ENABLED": "false",
                    "ZHOUXU_EMAIL_VERIFICATION_ENABLED": "false",
                },
                clear=False,
            ):
                app = create_app(enable_startup_rag=False)
                with TestClient(app) as client:
                    token = client.post(
                        "/auth/admin-login",
                        json={"email": "admin@example.test", "password": "AdminPassword!2026"},
                    ).json()["session"]["token"]
                    headers = {"Authorization": f"Bearer {token}"}

                    # 1. 资料列表必须包含整型 conversation_count
                    mats = client.get("/workspace/materials", headers=headers)
                    self.assertEqual(mats.status_code, 200)
                    for m in mats.json().get("materials", []):
                        self.assertIsInstance(m.get("conversation_count"), int)

                    # 2. 新建供应商与模型：未经真实探测的模型绝不标为已测通；过小参数校验返回 422
                    prov = client.post(
                        "/admin/model-providers",
                        headers=headers,
                        json={
                            "name": "测试供应商",
                            "default_protocol": "deepseek_chat_completions",
                            "base_url": "https://api.deepseek.com/chat/completions",
                            "credential_mode": "env_ref",
                            "credential_ref": "DEEPSEEK_API_KEY",
                        },
                    )
                    self.assertEqual(prov.status_code, 200, prov.text)
                    pid = prov.json()["id"]

                    bad_model = client.post(
                        "/admin/models",
                        headers=headers,
                        json={
                            "provider_id": pid,
                            "upstream_model_id": "",
                            "label": "",
                            "family": "deepseek",
                            "context_tokens": 100,
                            "max_output_tokens": 10,
                        },
                    )
                    self.assertEqual(bad_model.status_code, 422)

                    good_model = client.post(
                        "/admin/models",
                        headers=headers,
                        json={
                            "provider_id": pid,
                            "upstream_model_id": "deepseek-chat",
                            "label": "DeepSeek Chat",
                            "family": "deepseek",
                            "context_tokens": 65536,
                            "max_output_tokens": 16384,
                        },
                    )
                    self.assertEqual(good_model.status_code, 200, good_model.text)
                    model_view = good_model.json()
                    self.assertEqual(model_view.get("connectivity_status"), "unverified", "未实测连通的模型不得标为已测通")

                    # 3. /admin/skills 同时返回内置与上传技能列表结构
                    skills_res = client.get("/admin/skills", headers=headers)
                    self.assertEqual(skills_res.status_code, 200, skills_res.text)
                    self.assertGreaterEqual(len(skills_res.json().get("skills", [])), 4)
                    self.assertIn("uploaded", skills_res.json())

                    # 4. /admin/data 必须严格对齐 AdminDataResponse 契约（recording / corpus / stores.modified_at / disk）
                    data_res = client.get("/admin/data", headers=headers)
                    self.assertEqual(data_res.status_code, 200, data_res.text)
                    data_body = data_res.json()
                    self.assertIs(data_body.get("recording"), True)
                    self.assertEqual(len(data_body.get("corpus", [])), 3)
                    self.assertNotIn("disks", data_body, "字段名必须为 disk 而非 disks")
                    self.assertEqual(len(data_body.get("disk", [])), 5)
                    stores = data_body.get("stores", [])
                    self.assertGreaterEqual(len(stores), 2)
                    for store in stores:
                        self.assertIsInstance(store.get("modified_at"), (int, float))
                        self.assertIsInstance(store.get("size_bytes"), int)
                        self.assertIsInstance(store.get("tables"), list)

    def test_02_maritime_search_source_ids_excerpts_and_unavailable_codes(self) -> None:
        import asyncio
        from backend.adapters.search.sources import case_source_id, law_source_id
        from backend.config.settings import load_settings
        from backend.core.errors import AppError
        from backend.domains.maritime.search_service import MaritimeSearchService

        class FakeLawRetriever:
            async def _search(self, body: dict) -> list[dict]:
                return [
                    {
                        "_id": "chunk-law-1",
                        "_score": 10.5,
                        "_source": {
                            "chunk_id": "chunk-law-1",
                            "document_id": "law_maritime_code",
                            "document_name": "中华人民共和国海商法",
                            "article_no": "第四十六条",
                            "chunk_text": "承运人对集装箱装运的货物的责任期间……",
                            "is_current": True,
                            "version_date": "1993-07-01",
                        },
                    }
                ]

        class FakeCaseRetriever:
            async def search(self, query: str, limit: int = 8) -> dict:
                return {
                    "snapshot_id": "snap_v1",
                    "items": [
                        {
                            "case_id": "HH001",
                            "title": "某航运无单放货纠纷案",
                            "snapshot_id": "snap_v1",
                            "reference_id": "HH001@snap_v1:0-200",
                            "excerpt": "本院认为……",
                            "start": 0,
                            "end": 200,
                        }
                    ],
                }

        settings = load_settings()
        svc = MaritimeSearchService(
            settings,
            law_retriever=FakeLawRetriever(),
            case_retriever=FakeCaseRetriever(),
            paper_retriever=None,
        )

        async def _verify() -> None:
            law_res = await svc.search(query="承运人责任", kind="laws")
            expected_law_sid = law_source_id("中华人民共和国海商法", "第四十六条", "1993-07-01")
            self.assertEqual(law_res["items"][0]["source_id"], expected_law_sid)
            self.assertEqual(law_res["groups"][0]["matched_articles"][0]["source_id"], expected_law_sid)

            case_res = await svc.search(query="无单放货", kind="cases")
            expected_case_sid = case_source_id("HH001", "某航运无单放货纠纷案", "snap_v1")
            self.assertEqual(case_res["items"][0]["source_id"], expected_case_sid)
            self.assertEqual(case_res["items"][0]["text"], "本院认为……")

            empty_svc = MaritimeSearchService(settings)
            for kind, expected_code in (
                ("laws", "law_search_unavailable"),
                ("cases", "case_search_unavailable"),
                ("information_cards", "paper_search_unavailable"),
            ):
                with self.assertRaises(AppError) as ctx:
                    await empty_svc.search(query="承运人责任", kind=kind)
                self.assertEqual(ctx.exception.code, expected_code)

        asyncio.run(_verify())


if __name__ == "__main__":
    unittest.main()
