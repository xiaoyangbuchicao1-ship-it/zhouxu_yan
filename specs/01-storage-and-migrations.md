# Spec 01: 数据治理、双账收口与唯一版本化迁移

## 1. 存储物理分层（冷热彻底分家）

- **活数据库卷（纯 Linux Docker 命名卷 `zhouxu-db`，挂载 `/var/lib/zhouxu/db`）**：
  - `zhouxu.sqlite3`（稳账）：账户、会话令牌哈希、项目、对话、绑定材料元数据、Run 权威生命周期摘要与产物清单、模型供应商与目录、技能包元数据、业务审计、`schema_migrations`。
  - `runs.sqlite3`（热流与可观测统计账）：`run_schema_migrations`、`run_checkpoints`（执行断点检查点与控制指令）、`run_events`（递增 `sequence` 公开事件流）、`run_visible`（流式最新可见快照）、`tool_calls`（工具调用微观遥测）、`model_calls`（每轮/每次重试/每次压缩 `purpose` 模型调用、Token/缓存/TTFT/前缀稳定与压缩事件）、`run_telemetry_summary`（Run 级汇总指标）。
- **实物文件柜（宿主机 `data/files/` 挂载 `/app/data/files`）**：
  - `originals/`（上传原件，只以随机 `storage_key` 命名，严禁拼接原始文件名）；
  - `derived/`（解析缓存与结构化全文 Markdown）；
  - `generated/run-workspaces/`（受控沙箱工作区与交付产物 PDF/DOCX）。
- **公共只读语料与模型（`:ro` 只读挂载）**：
  - 法规、案例、论文 PDF/MD、能力卡/信息卡、BGE-M3、排版字体，统一只读，运行时严禁修改。
- **退役与禁止项**：
  - 彻底移除 `maritime-corpus.sqlite3`、`maritime-corpus-citations.sqlite3`、`maritime-office.sqlite3`、`telemetry.sqlite3`、`runtime.sqlite3`，以及废弃目录 `backend/.runtime/`、`data/runtime/`、`/app/legacy-runtime`。

## 2. 行为规范（WHEN / THEN）

### Requirement: 唯一有序迁移引擎
- **WHEN** `zhouxu-init`、应用数据库初始化或 `SQLiteRunStore` 初始化启动时
- **THEN** 由 `backend/core/migrations.py` 统一检查并执行双库迁移：稳账 `zhouxu.sqlite3` 检查 `schema_migrations`（含 `0001_clean_baseline` 与 `0002_v2_status_cleanup` 彻底删除历史 `paused`/`pausing` 运行记录），热账 `runs.sqlite3` 检查 `run_schema_migrations`（含 `0001_v2_observability_tables` 创建 `model_calls`/`run_telemetry_summary`、扩展 `tool_calls` 并删除历史 `paused`/`pausing` 运行记录与孤立事件，历史行新增列保持 `NULL` 不伪造 `0`，以及 `0002_model_calls_purpose` 为 `model_calls` 增加 `purpose` 列区分 `"main"` 与 `"compaction"`）；若遇到非空旧库且无合法版本标记，必须显式报错阻断启动，禁止隐式改表或清库。

### Requirement: 双账原子协调（消灭 sync_run 补丁）
- **WHEN** `RunCoordinator` 受理新 Run，或 Run 发生任意生命周期跃迁（`queued -> running -> waiting_user / succeeded / failed / cancelled`）时
- **THEN** 在后端协调器边界同时更新热账 `runs.sqlite3` 与稳账 `zhouxu.sqlite3` 的 `conversation_runs`；任意终态时刻，`zhouxu.sqlite3.conversation_runs` 与 `runs.sqlite3.run_checkpoints` 的 Run 数量与状态必须 100% 一致。
- **WHEN** 模型处于流式输出期间生成逐字 `delta`
- **THEN** 高频写入仅落在 `runs.sqlite3`（`run_events` + `run_visible`）与内存 `EventHub`，不高频锁定写稳账 `zhouxu.sqlite3`。

### Requirement: 种子数据与初始管理员保护
- **WHEN** 系统停机做种子迁移或后台管理操作时
- **THEN** `accounts`、管理员权限、`model_providers`（加密密钥）、`model_profiles`、`user_preferences`、`user_prompt_commands`、`system_settings` 与 OpenSearch 索引完整保留；环境变量配置的初始管理员不可被停用、降级或删除（返回 HTTP 400 `bootstrap_admin_protected`）。

### Requirement: 解析缓存清理边界

- **WHEN** 定时或手动清理扫描 `materials.cache_root` 的 SHA-256 目录
- **THEN** 从 `material.json` 的 `manifest.material_id` 判断关联材料是否仍在库中，禁止以目录名直接匹配材料 ID；同内容复用缓存的 `content_fingerprint` 仍对应活跃附件时也须保留；只清理超过保护时限且明确关联已删除材料的缓存，缺失/损坏或无法识别归属的元数据保留并记录原因；原始附件目录仍按材料 ID 判断，备份不受影响。

### Requirement: 冷启动索引发布临时目录
- **WHEN** `zhouxu-init` 在只读挂载的 `/app/opensearch` 上执行法规索引发布
- **THEN** 发布脚本把 `maritime_index.py --root` 继续指向只读语料根，但 `--run-dir` 必须位于系统可写临时目录；成功后自动删除临时目录，失败时保留并输出可诊断路径，不能尝试在 `/app/opensearch/.ai-tmp` 创建目录。
