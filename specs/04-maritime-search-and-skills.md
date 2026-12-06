# Spec 04: 统一海事检索与技能管理合同

## 行为规范（WHEN / THEN）

### Requirement: 唯一检索客户端（消除 411 MB 重复 SQLite）
- **WHEN** 智能体工具或用户端 `POST /maritime/search` 发起法规、案例或论文信息卡检索
- **THEN** 共用 `adapters/search/` 下的唯一 OpenSearch 异步检索实现与本地只读原文读取器 `corpus_reader.py`，不再维护 `maritime-corpus.sqlite3`。

### Requirement: 法规按法典聚合、原文句柄与明确故障提示
- **WHEN** `POST /maritime/search` 检索 `kind == "laws"`、`kind == "cases"` 或 `kind == "information_cards"`
- **THEN** `laws` 按 `document_id` / `document_name` 聚合同一部法规的多条命中条文，并在同时具备 `document_name` 与 `article_no` 时通过 `law_source_id(document_name, article_no, version_date)` 生成与 `CorpusSourceRepository` 同源的 `source_id`；`cases` 通过 `case_source_id(case_id, title, snapshot_id)` 生成同源 `source_id` 并将 `excerpt` 同步映射至 `text`；各分支不可用时按真实类别报错（`law_search_unavailable` / `case_search_unavailable` / `paper_search_unavailable`）；前端 `maritimeApi.downloadPaper` 请求 `/workspace/sources/{id}/original?sha256={sha256}` 读取论文原件 PDF。

### Requirement: 案例索引校验与 BM25 降级
- **WHEN** 案例快照在当前 `CaseRetriever` 生命周期内已完成 `_mapping` 元数据校验
- **THEN** 后续搜索不得重复读取 `_mapping`；当 embedding encoder 不可用时，仍使用同一快照过滤执行 BM25 `multi_match`，不得直接抛出 `case_encoder_unavailable`。

### Requirement: 技能前后端同源与管理台治理
- **WHEN** 前端首页能力卡或工作台技能中心展示内置技能
- **THEN** 名称、标签与引导词统一取自后端目录，不再两套文案硬编码；无 `can_upload_skill` 权限时隐藏“上传 ZIP”按钮且服务端拦截 HTTP 403；删除虚构的 `coming_soon` 占位技能卡。
- **WHEN** 管理员查看或治理技能
- **THEN** `GET /admin/skills` 列出内置技能与全部用户上传技能（含上传者、时间、体积与可见性），`DELETE /admin/skills/{id}` 可下架删除任何用户上传技能。

### Requirement: 语料懒加载线程安全与配置优先级
- **WHEN** 多个请求首次读取法规、论文目录或论文原件哈希
- **THEN** 每类惰性索引只构建一次并可并发安全复用；大文件哈希在工作线程执行；显式信息卡目录优先于默认发布目录，且相对路径基于项目根解析。

### Requirement: 声明式附件摄入管线（零模型名硬编码）
- **WHEN** `vision_assist` 为上传图片或扫描 PDF 页面挑选视觉辅助模型
- **THEN** 仅依据强类型 `ModelFamily` 白名单（默认 `vision_assist_allowed_families = ["deepseek", "gpt"]`）与实测 `capabilities.vision == "confirmed"` 过滤，绝不按模型名称字符串硬编码排序或选择，彻底排除白名单外家族（如 Claude/Gemini）；排在前面的候选返回错误、超时或空内容时自动顺位切换下一个候选，全部失败后再回退本地 OCR。
- **WHEN** `MaterialParserRegistry` 解析 PDF、老式 `.doc`/`.xls` 或纯文本材料
- **THEN** `.doc`/`.xls` 在隔离临时目录规范化转为 OpenXML 后复用标准解析器；文本解析支持 UTF-8 与中文 `gb18030` 解码；PDF 支持可插拔 `MinerU`（`remote` API 或 `local` 隔离 SDK，不可用时自动无缝降级到原生 `PdfParser`）；原生 `PdfParser` 对有效字符稀疏的扫描页通过 `pdftoppm` 栅格化并复用统一 `VisualRecognizer`（共享图片缓存与识图/OCR 链路）。
