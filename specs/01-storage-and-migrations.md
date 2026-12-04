# Spec 01: 数据治理、双账收口与唯一版本化迁移

## 1. 存储物理分层（冷热彻底分家）

- **活数据库卷（纯 Linux Docker 命名卷 `zhouxu-db`，挂载 `/var/lib/zhouxu/db`）**：
  - `zhouxu.sqlite3`（稳账）：账户、会话令牌哈希、项目、对话、绑定材料元数据、Run 权威生命周期摘要与产物清单、模型供应商与目录、技能包元数据、业务审计、`schema_migrations`。
  - `runs.sqlite3`（热流与统计账）：`run_checkpoints`（执行断点检查点与控制指令）、`run_events`（递增 `sequence` 公开事件流）、`run_visible`（流式最新可见快照）、`tool_calls`（工具调用指标）。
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
- **WHEN** `zhouxu-init` 或应用数据库初始化启动时
- **THEN** 由 `backend/core/migrations.py` 检查 `schema_migrations` 表，按版本号顺序执行尚未应用的迁移脚本（基线为 `0001_clean_baseline`）；若遇到非空旧库且无合法版本标记，必须显式报错阻断启动，禁止隐式改表或清库。

### Requirement: 双账原子协调（消灭 sync_run 补丁）
- **WHEN** `RunCoordinator` 受理新 Run，或 Run 发生任意生命周期跃迁（`queued -> running -> waiting_user / paused / succeeded / failed / cancelled`）时
- **THEN** 在后端协调器边界同时更新热账 `runs.sqlite3` 与稳账 `zhouxu.sqlite3` 的 `conversation_runs`；任意终态时刻，`zhouxu.sqlite3.conversation_runs` 与 `runs.sqlite3.run_checkpoints` 的 Run 数量与状态必须 100% 一致。
- **WHEN** 模型处于流式输出期间生成逐字 `delta`
- **THEN** 高频写入仅落在 `runs.sqlite3`（`run_events` + `run_visible`）与内存 `EventHub`，不高频锁定写稳账 `zhouxu.sqlite3`。

### Requirement: 种子数据与初始管理员保护
- **WHEN** 系统停机做种子迁移或后台管理操作时
- **THEN** `accounts`、管理员权限、`model_providers`（加密密钥）、`model_profiles`、`user_preferences`、`user_prompt_commands`、`system_settings` 与 OpenSearch 索引完整保留；环境变量配置的初始管理员不可被停用、降级或删除（返回 HTTP 400 `bootstrap_admin_protected`）。
