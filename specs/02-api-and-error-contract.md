# Spec 02: HTTP API 域边界、统一错误信封与流式续传合同

## 1. 六大业务路由域

1. `auth`：`/auth/*`、`/account/*`
2. `workspace`：`/workspace/conversations*`、`/workspace/projects*`、`/workspace/materials*`、`/workspace/runs*`
3. `maritime`：`/maritime/search`、`/maritime/skills*`、`/workspace/sources*`（统一检索与技能资源）
4. `models`：`/workspace/models`、`/admin/model-providers*`、`/admin/models*`、`/admin/model-directory`
5. `admin`：`/admin/overview`、`/admin/accounts*`、`/admin/tasks*`、`/admin/skills*`、`/admin/tools*`、`/admin/data*`、`/admin/audit*`、`/admin/ops*`、`/admin/capabilities*`、`/admin/model-groups*`、`/admin/resources/health`、`/admin/runtime/health`、`/admin/system/metrics`
6. `health`：`/healthz`（必须实测读取稳账与热账数据库，任一不可读返回 HTTP 503）

## 2. 行为规范（WHEN / THEN）

### Requirement: 唯一错误响应信封与 Fail-Fast
- **WHEN** 任何领域服务抛出业务或边界错误
- **THEN** 统一抛出 `AppError(code, message, status_code, recoverable)`，由全局异常处理器输出标准 JSON：`{"detail": "<用户可读中文>", "error": {"code": "<稳定错误码>", "message": "<用户可读中文>", "recoverable": true|false}}`；禁止吞错返回假空数据或把栈追踪暴露给公网。

### Requirement: 鉴权与资源隔离
- **WHEN** 未携带有效 Bearer Token 或账号已被停用，访问任意受保护接口或已打开的 SSE/NDJSON 事件流
- **THEN** 立即返回 HTTP 401 `authentication_required` 或断开流；普通用户访问他人会话/材料/运行产物一律返回 HTTP 403/404。

### Requirement: NDJSON 流式续接与状态权威性
- **WHEN** 客户端携带 `after_sequence` 订阅 `/workspace/conversations/{id}/events`
- **THEN** 服务端仅输出该会话名下归属合法且 `sequence > after_sequence` 的事件；`done` 仅表示当前文本段闭合，Run 终态以生命周期快照与 `run_completed` / `run_status` 为准。

### Requirement: 资料库计数与分页精确性
- **WHEN** 请求 `GET /workspace/materials` 或 `GET /workspace/materials/{id}/passages`
- **THEN** 返回准确整型 `conversation_count`（不再出现 `undefined`），并在预览段落超出单页限制时返回 `has_more` 与 `next_offset` 支持连续加载。

### Requirement: 管理台数据库视图目录合同（`GET /admin/data`）
- **WHEN** 管理员请求 `GET /admin/data`
- **THEN** 返回完整一致的数据目录响应：`recording`（`bool`）、`corpus`（`laws`/`cases`/`papers` 状态与近 24 小时 `SQLiteRunStore.source_summary(hours=24)` 统计）、`stores`（`file`、`label`、`purpose`、合并 `-wal` 体积的 `size_bytes`、`wal_bytes`、`modified_at`、`tables`）、`disk`（5 个标准数据目录 `{label, size_bytes, files}` 的非阻塞后台缓存列表，字段名固定为 `disk`）、`backups`、`host_storage`、`elastic_storage`、`cleanup_preview`。

### Requirement: 运行中实时耗时
- **WHEN** 请求 `GET /workspace/runs/{id}` 或会话快照，且 Run 处于 `running` / `pausing`
- **THEN** `active_elapsed_ms` 返回"此前已累计执行时长 + (服务端当前时间 − 本段开始执行时间 `segment_started_at`)"，而不是只在本段结束后才写入；每次调度进入 `running` 都刷新 `segment_started_at`，本段结束时清空。

### Requirement: 模型测通即真实对话路径
- **WHEN** 管理员调用 `POST /admin/models/{id}/test`
- **THEN** 服务端复用运行期同一套适配器、鉴权头与思考参数，以流式请求完成"首轮返回工具调用 → 回填工具结果 → 次轮被上游接受并给出合法决策"两轮往返；任一步失败记为 `failed`，并在 `verification.connectivity` 中保存失败阶段 `stage`（`stream` / `tool_call` / `tool_result`）、`http_status` 与截断后的上游原话 `upstream_message`；只发"你好"不调用工具的轻量请求不得记为 `verified`。单次测通总时长上限 90 秒，超时记为 `failed`、`error_code = probe_timeout`；网络层失败在 `upstream_message` 中保留异常类型（如 `ReadTimeout`）。服务商测试与模型发现的鉴权头同样遵循下条"鉴权头跟随协议"。

### Requirement: 鉴权头跟随协议
- **WHEN** 供应商鉴权方式为 `bearer`，而模型协议为 `anthropic_messages` 或 `google_generative_language`
- **THEN** 运行期、测通与视觉辅助统一使用该协议原生鉴权头（分别为 `x-api-key` / `x-goog-api-key`）；`none` 保持不带鉴权头；OpenAI 兼容协议继续使用供应商配置的方式。

### Requirement: 上游拒绝保留原话
- **WHEN** 模型上游返回非 2xx
- **THEN** 适配器在 `PortError.detail` 中携带 `http_status` 与截断（≤300 字）的上游错误原话，并写入服务端日志与模型调用事件诊断；面向用户的文案仍为统一中文提示，不暴露密钥与堆栈。

### Requirement: 模型核验日期可为空
- **WHEN** 模型档案或其版本的 `checked_on` 为空（从未核验，或管理端编辑生成的新版本沿用了空值）
- **THEN** `ModelProfile`、`ModelRunSnapshot`、`ModelCapabilities` 均接受空值，`GET /workspace/models` 与管理端目录正常返回，不得因单个模型字段为空使整张模型列表返回 500。

### Requirement: 管理台会话工具与技能调用仪表
- **WHEN** 管理员请求 `GET /admin/accounts/{account_id}/conversations/{conversation_id}/tool-usage`
- **THEN** 返回该会话每个 Run 的 `{run_id, status, mode, totals:{calls, ok, partial, empty, error, avg_ms, max_ms}, tools:[{tool, source, calls, ok, partial, empty, error, avg_ms, max_ms, error_codes:{code:count}}], skills:[{skill_id, reads, activated}]}`，并附会话汇总 `totals`；工具数据取自热账 `runs.sqlite3.tool_calls`，技能读取与激活取自该 Run 检查点中的 `read_skill` 调用参数与 `active_skills`；某 Run 缺少对应记录时返回 `tools: []` / `skills: []` 并标注 `recorded: false`，不伪造 0 次调用；会话不属于该账号时返回 HTTP 404。
