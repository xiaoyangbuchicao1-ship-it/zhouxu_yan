# Spec 03: 智能体瘦内核与工作模式（Work Mode）7 项执行合同

## 行为规范（WHEN / THEN）

### Requirement C1: 工作模式动态输出 Token 预算
- **WHEN** 运行处于 `work` 模式（无论思考档位为 `none` 或其它档位、无论使用 `deepseek_chat_completions`、`openai_chat_completions`、`openai_responses`、`anthropic_messages` 还是 `google_generative_language` 协议）
- **THEN** `budget` 与 `BudgetTransport` 统一按 `min(capability.max_generation_tokens, 32768)`（高思考档取更大约定值）放开输出上限，不再被 `modes.none = 8192` 锁死导致长篇论文截断缩水；`ModelRegistry` 即使接入 SQLite 目录仍需加载 `relay_capabilities.toml` 事实表；`chat` 模式继续保持轻量默认预算。

### Requirement C2: 绑定材料只读入沙箱 `/workspace/inputs/`
- **WHEN** `work` Run 启动准备阶段且存在绑定材料
- **THEN** `MaterialStager` 自动将绑定原件及完整解析后的全文 Markdown 只读写入 `<run_workspace>/inputs/`；`write`/`edit` 禁止覆写 `inputs/`；产物扫描器忽略 `inputs/`；首轮感知向模型注入 `inputs/` 文件清单与路径，模型可直接读取全文或用脚本处理原稿。

### Requirement C3: 单卡批量追问（ClarificationBatch）与防过度追问
- **WHEN** 执行缺失关键信息必须向用户追问时
- **THEN** `request_user_input` 将 `1~3` 个问题打包进**同一个** `InputRequest.questions` 列表，前端单卡一次展示全部问题表单；用户提交一次即可唤醒原 Run；`waiting_user` 期间严禁提前完成或触发 `observe()`。
- **WHEN** `inputs/` 中已存在用户上传初稿
- **THEN** 模型必须先读取原稿提取标题、作者、单位、基金与既有结构，原稿已有信息或可用常规学术占位表达的内容严禁追问用户。

### Requirement C4: 技能互斥（Supersedes）
- **WHEN** 在 `work` 模式激活写入/编译类技能（如 `csl-law-paper-generator`）
- **THEN** 按技能声明的 `supersedes` 自动抑制冲突的纯只读研究技能（如 `maritime-paper-research`），避免两套引注或交付规范互相打架。

### Requirement C5: 初稿修订引注保护 + 工作模式联网配额提升
- **WHEN** 运行处于 `work` 模式
- **THEN** `web_search` 与 `web_read` 各自配额由 `4` 次提升至 `16` 次；`web_read` 遇二进制 PDF 或站点拦截时返回结构化原因码（如 `unsupported_pdf_url` / `upstream_blocked`），绝不静默伪造空白结果。
- **WHEN** 任务属于“基于用户上传初稿的修订/扩写”
- **THEN** **新增引注**必须经工具核验原文才准写入；**用户原稿既有的引注**若因外网限制暂未抓到外文判决/国际组织决议全文，必须完整保留原稿引注与论证，并在交付说明末尾列出“待人工复核原文清单”，严禁擅自删光原稿段落。

### Requirement C6: 结构化轮次进度与防死循环熔断
- **WHEN** 工具或综合轮次推进时
- **THEN** 进度事件输出结构化 `{stage, label, round, detail}`，前端同阶段自动折叠显示当前轮次与总耗时；`LoopGuard` 剔除 `duration_ms` 等易变字段后识别连续重复动作（含 `bash`/`write`/`paper_compile`），触发梯级提醒与强制收敛。

### Requirement C7: 真实编译交付门禁与路径脱敏
- **WHEN** 声明交付论文撰写任务（使用 `csl-law-paper-generator`）完成 `succeeded`
- **THEN** 工作区必须存在本次运行实际编译生成且非空的 `.pdf` 与 `.docx` 交付文件；`paused` 或 `failed` 时保留并暴露已生成的中间产物供下载；公开正文自动剥离 `work/...`、`papers/...`、`inputs/...` 等内部路径。

### Requirement C8: 上下文压缩视图一致性与工作模式收敛预算
- **WHEN** `ContextRecovery` 在轮内提交摘要或 `reference_only` 回退后
- **THEN** `compacted_record_ids` 必须立即过滤当轮重算前的 `memory.records`、`memory.items` 与 `memory.required_item_ids`（同时保留 `task_state`），防止同轮重试再次对已覆盖记录重复压缩；`ContextRecovery` 组包必须排除 `context-inventory` 与 `source="harness"` 的合成上下文项，且 `select_context` 保持 `measure([item]).tokens <= budget.target` 的单条工具结果内联阈值。
- **WHEN** 运行处于 `work` 模式
- **THEN** 轮次上限采用 `work_max_rounds = 80`；若激活 `csl-law-paper-generator` 且已执行 `>= 22` 轮仍未调用 `write`，或任意 `work` 运行进入末 `15` 轮（`round_index >= max_rounds - 15`）仍未完成 `paper_compile`，系统关闭外部检索/分页工具（`EXTERNAL_RESEARCH_TOOLS`），保留 `read`、`write`、`edit`、`bash`、`paper_compile` 与 `read_skill` 开放并注入一次性收敛提醒，防止超预算卡死。
- **WHEN** 多个不同厂商/协议（如官方 `deepseek_chat_completions` 与中转 `openai_responses`）的 `work` 会话携绑定 `.docx` 材料并发执行并调用 `paper_compile`
- **THEN** 模型路由上下文（`ContextVar` + `run_id`）、沙箱工作区、编译器瞬态沙箱与双账 SQLite 状态彼此隔离，互不串扰，每条并发任务均能独立产出可读且通过校验的 `.pdf` 与 `.docx` 交付文件。

### Requirement C9: 用户已答复后不再重复追问
- **WHEN** 本 Run 的 `facts.user_answers` 已存在用户答复，而模型再次提出 `needs_input`
- **THEN** 内核不立即进入 `waiting_user`，而是注入一次性提醒（基于已有答复检索候选或带假设作答）并继续执行；同一次执行中模型第二次坚持追问时才进入 `waiting_user`。
- **WHEN** 用户指代模糊但可通过检索工具找到候选（如"第一份案例"）
- **THEN** 提示词要求先检索并给出候选或按最可能对象作答，不转成追问。

### Requirement C10: Claude 签名思考块与前缀绑定
- **WHEN** `anthropic_messages` 协议回放上一轮带签名的 `thinking` / `redacted_thinking` 块，而本轮该助手消息之前的前缀（system、tools、此前全部 messages）与产生它时的请求前缀不一致
- **THEN** 适配器仅移除该消息中的思考块、保留 `tool_use` 与正文后发送，避免上游以 "thinking block is bound to a different conversation" 拒绝；前缀一致时原样保留签名思考块。前缀指纹随续接状态持久化，不进入公开正文。

### Requirement C11: 模型调用超时与逐轮自动重试
- **WHEN** 向模型发起一次调用，上游在 120 秒内（`model.timeout_seconds = 120`，指两次数据之间的读取间隔，不是总时长）没有返回任何数据，或返回 429 / 5xx / 网络错误（均为可重试错误）
- **THEN** 内核在当前轮内自动重试，最多 2 次（`runtime.model_retries = 2`），两次之间退避 `runtime.model_retry_backoff_seconds`（默认 2 秒）；任一次调用成功后重试计数清零，下一轮重新拥有完整的 2 次；该计数与"交付文件缺失重试"（`runtime.max_retries`）互相独立。
- **WHEN** 2 次自动重试仍失败
- **THEN** Run 进入 `failed` 并保留检查点，用户可见提示写明原因类别与已重试，如"模型服务响应超时或暂时不可用，已自动重试，进度已保留，可以继续处理。"；上游明确拒绝（`model_rejected`，HTTP 4xx）不自动重试。

### Requirement C12: 论文信息卡检索的 `topics` 仅为可选收窄
- **WHEN** `information_card_search` 带 `topics` 过滤而命中 0 条
- **THEN** 工具自动去掉 `topics` 再检索一次，返回结果带 `filters_relaxed: ["topics"]` 与说明 `notice`；放宽后仍为 0 时如实返回空；带 `topics` 且有命中时行为不变。工具描述写明 `topics` 取值须来自论文卡既有标签，不确定时省略。

### Requirement C7（补充）: 交付文件只在终态出现，正文不带死链
- **WHEN** Run 仍处于 `queued` / `running` / `pausing` / `waiting_user`（即使中途已编译出 `paper.pdf` / `paper.docx`）
- **THEN** 前端不展示"交付文件"卡片；仅 `succeeded` / `paused` / `failed` 时展示，下载与预览一律走交付文件接口。
- **WHEN** 模型正文包含 `sandbox:`、`file:` 协议的 Markdown 链接（路径已被脱敏，指向不存在）
- **THEN** 公开正文将其还原为纯文本（保留链接文字），不得留下可点击的死链。
