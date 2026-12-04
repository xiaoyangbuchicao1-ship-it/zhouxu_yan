# Spec 04: 统一海事检索与技能管理合同

## 行为规范（WHEN / THEN）

### Requirement: 唯一检索客户端（消除 411 MB 重复 SQLite）
- **WHEN** 智能体工具或用户端 `POST /maritime/search` 发起法规、案例或论文信息卡检索
- **THEN** 共用 `adapters/search/` 下的唯一 OpenSearch 异步检索实现与本地只读原文读取器 `corpus_reader.py`，不再维护 `maritime-corpus.sqlite3`。

### Requirement: 法规按法典聚合、原文句柄与明确故障提示
- **WHEN** `POST /maritime/search` 检索 `kind == "laws"`、`kind == "cases"` 或 `kind == "information_cards"`
- **THEN** `laws` 按 `document_id` / `document_name` 聚合同一部法规的多条命中条文，并在同时具备 `document_name` 与 `article_no` 时通过 `law_source_id(document_name, article_no, version_date)` 生成与 `CorpusSourceRepository` 同源的 `source_id`；`cases` 通过 `case_source_id(case_id, title, snapshot_id)` 生成同源 `source_id` 并将 `excerpt` 同步映射至 `text`；各分支不可用时按真实类别报错（`law_search_unavailable` / `case_search_unavailable` / `paper_search_unavailable`）；前端 `maritimeApi.downloadPaper` 请求 `/workspace/sources/{id}/original?sha256={sha256}` 读取论文原件 PDF。

### Requirement: 技能前后端同源与管理台治理
- **WHEN** 前端首页能力卡或工作台技能中心展示内置技能
- **THEN** 名称、标签与引导词统一取自后端目录，不再两套文案硬编码；无 `can_upload_skill` 权限时隐藏“上传 ZIP”按钮且服务端拦截 HTTP 403；删除虚构的 `coming_soon` 占位技能卡。
- **WHEN** 管理员查看或治理技能
- **THEN** `GET /admin/skills` 列出内置技能与全部用户上传技能（含上传者、时间、体积与可见性），`DELETE /admin/skills/{id}` 可下架删除任何用户上传技能。
