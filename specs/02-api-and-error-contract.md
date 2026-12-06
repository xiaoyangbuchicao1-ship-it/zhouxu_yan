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

### Requirement: 检索字段与案例降级合同
- **WHEN** 海事法规检索构造 OpenSearch 查询
- **THEN** 默认过滤 `kind = "article"`；返回的 `locator` 为字符串，即使索引中的 `section_path` 是数组也要规整为可读字符串。
- **WHEN** 案例索引快照校验已通过且 `CaseRetriever` 没有 embedding encoder
- **THEN** 复用已缓存的索引结构校验结果，不为每次 `search()` 重复请求 `_mapping`，并用带快照过滤的 BM25 `multi_match` 返回结果；精确 `HH\d+` 案号命中与 `case_source_id` 规则保持不变。

### Requirement: 测活与余额状态真实性
- **WHEN** 模型探针开始后供应商版本或模型 `current_revision` 已推进
- **THEN** 老版本探针结果不得写入新版本 `verification_json`，但仍记录本次测试审计结果；无模型且发现不支持时返回稳定英文下划线 `error_code`。
- **WHEN** OneAPI subscription 返回有限额度而 usage 请求失败、非 JSON 或缺少用量字段
- **THEN** 不得把用量伪造为 `0.0` 并返回完整 `status = "ok"` 余额；必须返回明确的未知/降级状态与通知，同时保留无限额度判断。

### Requirement: 管理台统计、删除与下载错误合同
- **WHEN** 管理台请求总览计数
- **THEN** `audit_events` 只统计当前时间向前 24 小时内的审计记录。
- **WHEN** 管理员删除账户
- **THEN** 账户技能记录在级联删除前统计并在响应中返回真实 `skills_deleted` 数量。
- **WHEN** 论文原文下载接口返回标准错误信封
- **THEN** 前端先读取 `error.code` / `detail` 统一翻译后再抛出 `MaritimeApiError`，不得写死与后端脱节的兜底原因。

### Requirement: 管理台会话工具与技能调用仪表
- **WHEN** 管理员请求 `GET /admin/accounts/{account_id}/conversations/{conversation_id}/tool-usage`
- **THEN** 返回该会话每个 Run 的 `{run_id, status, mode, totals:{calls, ok, partial, empty, error, avg_ms, max_ms}, tools:[{tool, source, calls, ok, partial, empty, error, avg_ms, max_ms, error_codes:{code:count}}], skills:[{skill_id, reads, activated}]}`，并附会话汇总 `totals`；工具数据取自热账 `runs.sqlite3.tool_calls`，技能读取与激活取自该 Run 检查点中的 `read_skill` 调用参数与 `active_skills`；某 Run 缺少对应记录时返回 `tools: []` / `skills: []` 并标注 `recorded: false`，不伪造 0 次调用；会话不属于该账号时返回 HTTP 404。

### Requirement: 材料上传配额的零值语义
- **WHEN** 账户材料配额 `quota_mb <= 0` 且用户上传文件
- **THEN** 总配额校验不设置上限（传递 `quota_bytes = None`），仍执行单文件硬上限与文件类型/权限校验；不得把“不限制”转换为 0 字节并返回 HTTP 413。

### Requirement: 论文信息卡筛选值合同
- **WHEN** 调用 `information_card_search`
- **THEN** Schema 描述列明 `evidence_type` 唯一有效值为 `paper_excerpt`；`topics` 为 `shipping_trade`、`ship_seafarer`、`liability_compensation`、`contract_cargo`、`jurisdiction_arbitration`、`safety_emergency`、`maritime_law_general`、`pollution_environment`，不确定时省略；零命中时依次去掉已传入的 `topics`、`evidence_type` 重查，以 `filters_relaxed` 记录实际放宽项；有命中则保留筛选。

### Requirement: 运行产物下载状态
- **WHEN** 资源所有者下载某 Run 的已生成预览产物
- **THEN** `succeeded`、`failed`、`cancelled` 状态允许下载已有且校验通过的产物；`queued`、`running`、`waiting_user` 一律拒绝下载。状态检查与文件归属检查必须同时执行。

### Requirement: 模型目录历史能力值归一
- **WHEN** 从 SQLite 当前/历史版本读取或保存模型能力字段 `capabilities.vision`
- **THEN** 历史字符串 `"true"`/`"false"` 必须归一为 `"confirmed"`/`"unsupported"` 后再进入 `ModelCapabilityFlags`；目录读取不得因单条历史脏值返回 500。

### Requirement: 上传压缩成员真实解压上限
- **WHEN** 技能包、DOCX 或 XLSX 读取 ZIP 成员
- **THEN** 必须通过 `ZipFile.open()` 分块累计真实解压字节数；DOCX/XLSX 使用独立的 `max_uncompressed_bytes`（默认 `128 MiB`）熔断，不拿 `30 MiB` 上传压缩上限误杀合法大表格；压缩头部伪造的小 `file_size` 仍不得绕过熔断，50 MB 以内合规技能包仍可完整读取。

### Requirement: 代理来源与内联附件边界
- **WHEN** 请求从非 Cloudflare 受信链路到达，或携带外部伪造的 `CF-Connecting-IP`
- **THEN** 限流只使用真实连接对端或由受信代理剥离后注入的地址；外部请求头不得改变客户端 IP。
- **WHEN** 用户请求材料 `download?inline=1`
- **THEN** 仅 PNG/JPEG/WEBP/GIF 与 PDF 可内联；SVG/HTML 等主动内容强制附件下载，并返回 `X-Content-Type-Options: nosniff` 与 `Content-Security-Policy: sandbox`。

### Requirement: 外连端点 SSRF 与重定向防线
- **WHEN** 模型发现探针、视觉辅助、`WebParser` 或 MinerU 远程接口向外连端点发请求
- **THEN** 端点先经统一 `endpoint_policy` 校验并使用固定解析传输；关闭自动重定向（仅允许逐跳校验安全目标），默认禁止私网、环回、元数据和 Unix socket，`allow_local` 显式开启时仍允许配置的本地模型地址。

### Requirement: 并发偏好初始化幂等
- **WHEN** 同一账户并发首次读取或更新个人偏好
- **THEN** 初始化必须是原子幂等操作，不得因 Check-Then-Insert 触发主键冲突 500，且首次命令播种仍只执行一次。

### Requirement: 执行沙箱与恢复日志边界
- **WHEN** 论文编译工具执行
- **THEN** 使用配置选择的执行沙箱工厂；恢复写日志前拒绝符号链接，所有写入仍限制在当前工作区。

### Requirement: 语料路径与历史附件降级
- **WHEN** 显式配置 `information_cards_dir` 或从任意工作目录启动
- **THEN** 显式目录优先，所有相对路径均锚定项目根；历史 Run 引用已删除附件时返回可继续的明确降级提示，不伪造材料内容。

### Requirement: 管理台宏微观全链路可观测接口（`GET /admin/observability/*`）
- **WHEN** 管理员请求 `GET /admin/observability/macro`（支持 `range`、`model_profile_id`、`protocol`、`account_id`、`mode` 筛选）
- **THEN** 聚合热账 `model_calls`、`tool_calls`、`run_telemetry_summary` 与稳账元信息，返回：Run 数量与终态/边界停因分布、真实加权平均缓存命中率（`sum(cached_tokens) / sum(input_tokens)`）与 Token 趋势、端到端与单轮 P50/P95 耗时、TTFT P50/P95、模型/协议横向对比、工具调用排行（次数/成功率/平均与 P95 耗时/错误码）以及最近异常与低缓存 Run 列表；无数据时 `recorded = false` 且缺失指标为 `null`，严禁伪造 `0`；非管理员访问返回 HTTP 403/401。
- **WHEN** 管理员请求 `GET /admin/observability/runs/{run_id}/trace`
- **THEN** 返回该 Run 的健康摘要（平均缓存率、工具成功率、重试/压缩/前缀失效计数、论文 PDF/Word 与三库建证核验状态）及按 `round_index` 排序的逐轮模型调用卡片与工具调用卡片；历史无遥测记录的老 Run 返回 `recorded = false`；全部响应严禁包含 API 密钥、请求鉴权头、原始 System Prompt 或宿主机绝对路径。

### Requirement: 精简运行控制端点（v2 终态机）
- **WHEN** 客户端提交或控制运行任务
- **THEN** 公开工作台接口收敛为提交（`POST /workspace/conversations/{id}/runs`）、结构化追问恢复（`POST /workspace/runs/{id}/resume`）与取消（`POST /workspace/runs/{id}/cancel`）；废弃的 `/pause`、`/continue`、`/steer` 与 `dispatch_mode in {"queue","steer"}` 一律彻底移除，不再保留兼容分支。
