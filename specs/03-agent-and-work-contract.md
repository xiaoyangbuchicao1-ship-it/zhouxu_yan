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
- **THEN** 轮次上限采用 `work_max_rounds = 80`；若激活 `csl-law-paper-generator` 且尚未调用 `write`，在满足**轮次 ≥ 14（`round_index >= 14`）、或外部检索累计 ≥ 20 次、或真实模型输入上下文 ≥ 110,000 tokens（优先取模型响应 `usage.input_tokens`，无实测值时按 `used_tokens // 3` 折算，且至少已完成 4 次外部检索，避免仅读取原稿与方法卡即误触发）**任意条件时，或任意 `work` 运行进入末 `15` 轮（`round_index >= max_rounds - 15`）仍未完成 `paper_compile`，系统通过 `exhausted_tools` 关闭外部检索/分页工具（`EXTERNAL_RESEARCH_TOOLS`），保留 `read`、`write`、`edit`、`bash`、`paper_compile` 与 `read_skill` 开放并注入一次性收敛提醒，防止超预算爆仓触发压缩或卡死。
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
- **WHEN** 向模型发起一次调用，上游在 120 秒内（`model.timeout_seconds = 120`，指两次数据之间的读取间隔，不是总时长）没有返回任何数据，或返回 429 / 5xx / 网络错误 / 流内上游服务端错误（均为可重试错误）
- **THEN** 内核在当前轮内自动重试，最多 5 次（`runtime.model_retries = 5`），两次之间退避 `runtime.model_retry_backoff_seconds`（默认 2 秒）；任一次调用成功后重试计数清零，下一轮重新拥有完整的 5 次；该计数与"交付文件缺失重试"（`runtime.max_retries`）互相独立。
- **WHEN** 5 次自动重试仍失败
- **THEN** Run 进入 `failed` 并保留检查点，用户可见提示写明原因类别与已重试，如"模型服务响应超时或暂时不可用，已自动重试，当前进度已保留。请换一种模型继续尝试。"；上游明确拒绝（`model_rejected`，HTTP 4xx）不自动重试。

### Requirement C12: 论文信息卡检索的 `topics` 仅为可选收窄
- **WHEN** `information_card_search` 带 `topics` 过滤而命中 0 条
- **THEN** 工具自动去掉 `topics` 再检索一次，返回结果带 `filters_relaxed: ["topics"]` 与说明 `notice`；放宽后仍为 0 时如实返回空；带 `topics` 且有命中时行为不变。工具描述写明 `topics` 取值须来自论文卡既有标签，不确定时省略。

### Requirement C13: 论文三库前置建证与可用工具门禁
- **WHEN** `/paper` 指令或 `csl-law-paper-generator` 被激活
- **THEN** 运行指引明确要求在写作前分别调用 `information_card_search`、`dynamic_rag_search`、`search_cases`；逐一检查这三个只读工具，若当前仍在 `available_tools` 中开放且当前 Run 累计调用数为 0，交付门禁必须阻塞并要求至少补查一次；空命中/调用失败也属于真实尝试，不得要求无限重查；工具未开放、测试禁用或已进入收口阶段时不因缺少该调用阻塞；原有写入及编译成功门禁保持不变。

### Requirement C6（补充）: 进度流与快照保留细分阶段
- **WHEN** 工具发出 `{stage, label, round, detail}` 进度事件
- **THEN** NDJSON 流完整透传 `round`/`detail`，快照覆盖技能读取、材料读取/搜索、法规/案例/论文/联网检索与原文读取、文件写入/编译、执行和通用工具阶段；刷新页面不得丢失已有细分阶段及结果说明。

### Requirement C7（补充）: 交付文件只在终态出现，正文不带死链
- **WHEN** Run 仍处于 `queued` / `running` / `pausing` / `waiting_user`（即使中途已编译出 `paper.pdf` / `paper.docx`）
- **THEN** 前端不展示"交付文件"卡片；仅 `succeeded` / `paused` / `failed` 时展示，下载与预览一律走交付文件接口。

### Requirement C14: 插话材料校验与流式序列权威性
- **WHEN** 工作台以 `dispatch_mode = "steer"` 提交附加材料
- **THEN** 服务端在调度原 Run 前用当前账号与会话校验 `attached_material_ids`，他人材料或不存在材料一律拒绝。
- **WHEN** EventHub 写入新的 NDJSON 流事件
- **THEN** 调度器内存快照、热账 `run_checkpoints`、稳账 `conversation_runs` 的 `last_sequence` 同步不小于该事件序列；重连快照比较 `last_sequence >= lastSeenSequence` 不得因快照滞后重复发送旧事件。
- **WHEN** 模型正文包含 `sandbox:`、`file:` 协议的 Markdown 链接（路径已被脱敏，指向不存在）
- **THEN** 公开正文将其还原为纯文本（保留链接文字），不得留下可点击的死链。

### Requirement C15: EventHub 唤醒与续传不变
- **WHEN** NDJSON 流等待新事件且 `after_sequence` 已设置
- **THEN** 连接由 `EventHub` 事件唤醒，只有低频心跳触发兜底检查；新事件仍按严格递增 sequence 补发，断流重连不得丢失或重复事件。

### Requirement C16: 解析单飞与阻塞任务移出事件循环
- **WHEN** 多个请求同时解析同一份材料
- **THEN** 先查磁盘缓存，再仅对同一缓存键持有 SingleFlight 锁；不同材料可并行，且同一材料只触发一次真实解析。大文件哈希、验证码绘图和维护扫描不得阻塞 asyncio 事件循环。

### Requirement C17: 默认全局运行并发上限与满载繁忙提示
- **WHEN** 未通过 `ZHOUXU_MAX_CONCURRENT_RUNS` 或构造函数显式覆写并发数时
- **THEN** `RunScheduler` 默认将全局同时运行上限设为 `24`（`chat` 与 `work` 共享同一全局信号量）；显式传入或环境变量设为正整数时按配置生效，`0` 表示不设限。
- **WHEN** 全局并发槽位已满（`_global_semaphore.locked()` 为真），新提交的跨窗口任务需等待可用并发槽位时
- **THEN** 调度器通过 `RunCoordinator` + `EventHub` 向该任务流推送 `stage = "server_busy"`（`label = "服务器繁忙，请稍后再试"`）并同步写入快照阶段映射；工作台前端 `RunProgress` 直接渲染为「服务器繁忙，请稍后再试」，直到获得槽位后被后续执行阶段替换。

### Requirement C18: 续传清理与防复读交付门禁
- **WHEN** 通过 `continue_run` 从 `paused` 或 `failed` 恢复既有 Run
- **THEN** 清除 `payload.facts.user_answers` 中遗留的临时 `steer:*` 键（保留结构化追问或模式确认答复）；当未传入显式 `guidance` 时自动注入要求从断点推进未完成步骤并禁止复述上轮停下说明的 `continuation_guidance`；`resume_visible_output` 仅以只读防重提示写入记录，不得压入 `delivered_stages` 强行前置拼接到新回答开头。
- **WHEN** `work` 模式运行触发 `delivery_tool_gaps` 或 `missing_paper_artifacts` 门禁检查
- **THEN** 至少允许 2 次内部重纠提醒并明确禁止请求用户回复“继续”或停下二次确认，促成真实文件写入与编译交付。

### Requirement C19: Claude 工具调用超长截断恢复、上游断流归类与边界续轮衔接
- **WHEN** `anthropic_messages` 协议流式输出 `tool_use` 参数 JSON 时因 `stop_reason == "max_tokens"` 截断
- **THEN** 适配器在 `content_block_stop` 不提前抛出 `model_invalid_response`，而是待 `message_delta` 确认 `max_tokens` 后作为 `length` 截断交由内核触发分章续写提醒（`write(..., append=true)`），避免盲目原样重试浪费额度。
- **WHEN** 任意 `main` 轮次因 `finish_reason == "length"` 触发内核截断恢复（`length_recoveries < 2`）
- **THEN** 下一恢复轮次通过粘性递增降档字段 `ReasoningInput.thinking_override`（经 `step_down_thinking_mode` 按 `max/xhigh/high -> medium -> low` 逐步降档并持续保持至本次 Run 结束，不再回跳重思考）保持完整 `tools` 与 `work` 模式 `output_reserved` 上限，Anthropic Messages 维持 `thinking={"type":"adaptive"}` 不破坏前缀缓存，同时按当前 `thinking_override` 解析单轮调用超时。
- **WHEN** `anthropic_messages` 或 `openai_responses` 协议在 HTTP 200 SSE 流或响应体中收到 `error` / `response.failed` 事件（如中转站上游断流 `{"type":"api_error","message":"Upstream response stream failed"}`、`overloaded_error`、`server_error` 或 `rate_limit_error`）
- **THEN** 适配器保留脱敏后的原始错误载荷写入日志与事件诊断，将上游服务端断流/过载/限流错误归类为可重试的 `model_unavailable`（余额/配额不足归类为 `model_quota_exhausted`），且即便此前已流式输出前置文本也抛出可重试 `PortError` 交由内核自动重试，不得误归类为不可重试错误或 0 次重试直接失败。
- **WHEN** Run 因 `round_limit`、`timeout`、`deliverable_missing`、`model_invalid_response`、`model_unavailable` 或 `model_output_incomplete` 停止且无可见正文输出
- **THEN** `recovery_for_state` 提供清晰非故障感文案（`round_limit` 为“已达到单轮步数上限，为节省额度已自动停下；当前内容与工作区文件已保留。点击“继续”即可继续完成。”），且 `WorkspaceService.context_records` 将已完成步骤线索摘要带入下一轮历史，确保新一轮“继续”对话不重复空转。

### Requirement C20: 前缀缓存稳定布局与技能读取参数容错
- **WHEN** 智能体在同一 Run 内推进多轮工具调用（未触发压缩裁剪前）
- **THEN** 每轮动态变化的 `task-state`、`context-inventory` 与 `active-skill-state` 均置于消息序列末尾，严禁插入历史对话与既有 `tool_call`/`tool_result` 之前，确保上游 Prompt Cache 前缀逐字节稳定。
- **WHEN** 模型调用 `read_skill` 时传入带 `v` 前缀（如 `"v1"`）、整数主版本（如 `4` 对应 `"4.0"`）或多余引号（如 `'"4.0"'`）的版本号，或空串 / `"SKILL.md"` 作为 `resource`
- **THEN** `SkillReadTool` 归一化后正常读取对应内置技能正文，不误报 `invalid_arguments` 造成多轮纠偏空转；聊天模式下 `request_work_mode` 工具描述明确说明只读检索类 Skill 已直接开放、无需申请升级工作模式，防止普通法条问答误触发“等待你的补充”；在 `work` 模式下当已激活技能（如 `csl-law-paper-generator`）通过 `supersedes` 覆盖某只读研究技能时，直接返回轻量 `superseded` 回执而非再次把整份旧技能正文塞入上下文。

### Requirement C22: v2 极简内核——Append-Only 单一消息流、原生协议与两道上下文防线
- **WHEN** `Harness` 在 v2 架构下执行任意对话或工作模式 Run
- **THEN** 智能体内核直接基于严格 Append-Only 的 `MessageLedger`（`system` + 锁定 `tools` + 历史 + 当轮尾追加消息）运行，彻底移除 `InMemoryMemory`、`TextPerception`、`ContextItem`、`context-inventory`、`active-skill-state` 每轮重写机制，以及 `deliver_response` 人工控制工具与 `DeliveryText` 状态机，全面回归 DeepSeek / OpenAI Responses / Anthropic Messages 原生文本流与原生工具调用；统一由 `prompt_policy` 单一真相源基于 `mode` + `tools` + `SkillRegistry` 生成一致系统提示词，确保 `chat` 模式不误弹“升级工作模式”。
- **WHEN** 上下文持续增长
- **THEN** 除第一道 `work` 论文收口防线（C8：`round_index >= 14` / 外部检索 `>= 20` / 实测 `input_tokens >= 110,000` 且外部检索 `>= 4`）外，配置第二道兜底压缩防线：无论模型标称窗口大小（含 1M 上下文），一旦上游实测 `input_tokens >= 165,000`（无实测值时按 `// 3` 折算）或触发预算硬限，立即执行 `ContextCompactor` 将旧历史**一次压透至 ~45,000 tokens**（传入真实 `workspace_files` 与已收口工具清单 `exhausted_tools`，强制写入 `[交接锚点]`，连同已激活 Skill ID、任务目标与最近 2 轮完整工具往返一并保留），并把压缩前/后 Token 与触发事件持久化到 `model_calls`；若模型在研究收口后仍尝试调用 `exhausted_tools` 内的外部检索工具，执行器返回专属 `research_converged` 提示而非误导性的 `tool_repeated`。
- **WHEN** 启用 `csl-law-paper-generator` 的 `work` 模式运行在 `round_index < 14` 且 `context_tokens < 155,000` 时触及 `110,000` token 收口阈值，或具配置化上限/收敛降档策略的协议（如 `[protocol_policies.anthropic_messages]`）运行长程工作流
- **THEN** `should_converge_to_writing` 不得提前封锁尚未调用过的三库核心检索工具（`information_card_search`、`dynamic_rag_search`、`search_cases`），收口时亦将未调用过的三库工具保留在可执行范围以确保 `three_corpus_checked` 完整通过；按 `[protocol_policies.*].max_work_thinking_mode`（`anthropic_messages` 封顶 `"high"`，收到 `xhigh`/`max` 主动映射至 `"high"`）与 `converged_max_thinking_mode`（进入写稿阶段切至 `"medium"`）主动降档思考深度，`thinking_override` 必须写入 `ExecutionState` 检查点并在恢复后延续，同时禁止内部思考预演全文，消除超 300s 击穿 5 分钟缓存 TTL 与 65536 `length` 截断黑洞。
- **WHEN** 每一轮向模型发起调用或执行工具调用
- **THEN** 内核计算当轮稳定前缀哈希 `prefix_hash` 并比对同 Run 上一轮检测是否发生非预期前缀失效（`prefix_invalidated`），并将每次模型尝试（含 `purpose="main"|"compaction"`、TTFT、4 项 Token、命中率、前缀失效、压缩标记、脱敏上游错误）写入热账 `model_calls`、工具明细（含 `round_index`、脱敏入参/回执摘要与 `hit_count`）写入 `tool_calls`，Run 终态（`succeeded / failed / cancelled`）结算写入 `run_telemetry_summary`；彻底移除 `pause / pausing / steer / continue_run / queue` 残留调度状态机。

### Requirement C21: 三协议统一严格 Append-Only 缓存前缀、锁定工具表与缓存遥测
- **WHEN** `Harness` 执行多轮 Run（涵盖 `deepseek_chat_completions`、`openai_responses`、`anthropic_messages`）
- **THEN** `available_tools` 在第 1 轮调用模型前即一次性锁定（存在 `material_catalog` 时首轮即声明 `read_material`/`search_material`），运行中途严禁通过追加材料工具或剔除收敛/重复工具修改发送给模型的 `tools` 列表；工具收敛与限流由执行层 `exhausted_tools` 拦截，交付门禁按 `available_tools - exhausted_tools` 判定，确保跨轮 `tools` 序列逐字节不变；未发生压缩或阻塞的常规轮次严格保持 **Append-Only 前缀单调性**（上一轮完整消息序列必须为下一轮的逐字节严格前缀，不再每轮删除并重写易变的 `task-state`、`context-inventory` 或 `active-skill-state` 尾部块）；`work` 模式已挂载至 `inputs/*.md` 的绑定材料不再引导重复调用 `read_material` 全文重读。
- **WHEN** `OpenAIResponsesModel` 组装请求或处理流式错误
- **THEN** 请求必带绑定会话或运行 ID 的稳定 `prompt_cache_key`（长度 ≤ 64 字符，同会话/运行跨轮保持不变）；错误码包含 `overload`（如 `server_is_overloaded`）时归类为可重试的 `model_unavailable`。
- **WHEN** `AnthropicMessagesModel` 组装请求或解析 SSE `message_delta`
- **THEN** 在 `tools` 末项、`system` 末块以及尾部动态状态（若存在）之前的最后一条稳定非思考消息块上设置显式 `cache_control: {"type": "ephemeral"}` 断点，严禁把断点打在易变尾部块上；`_prefix_fingerprint` 计算忽略 `cache_control` 元数据以保持签名思考块校验准确；`message_delta` 合并 `usage` 时不得用 `0` 覆盖 `message_start` 中已返回的非零 `cache_read_input_tokens` / `cache_creation_input_tokens` / `input_tokens`。
- **WHEN** 任一模型适配器收到上游 `usage` 字段
- **THEN** 归一化提取 `input_tokens`、`cached_tokens`、`cache_creation_tokens`、`uncached_input_tokens`、`output_tokens`、`total_tokens` 与 `cache_hit_ratio`，写入 `RunEvent.diagnostics["usage"]` 并记录结构化 `model_usage` 日志。

### Requirement C23: OpenAI Responses 协议收敛、统一并发与模式升级遥测同步
- **WHEN** 运行使用 `openai_responses` 协议且处于 `work` 模式并激活声明前置检索的写作技能
- **THEN** 鉴于部分中转/推理模型在单轮可能仅发出 1 次函数调用，`should_converge_to_writing` 按 `defaults.toml` 的 `[protocol_policies.openai_responses]` 配置（`converge_round = 24`、`converge_ext_calls = 14`，兼容 `ext_calls >= 20` 或 `context_tokens >= 110,000` 且 `ext_calls >= 4`）触发写稿收口（其余协议按各自策略执行）；请求载荷带工具时显式声明 `parallel_tool_calls: true`，系统提示词与执行层严格遵循 `specs/06-model-physics-and-relay-contract.md` 的 M1 三层并发口径统一要求（鼓励批量并行只读检索、批量脚本修订优先于逐句多轮 `edit`，严禁再宣称“本协议单轮仅执行 1 次工具调用”）。
- **WHEN** 同一 Run 从 `chat` 触发 `waiting_user` 后以 `work` 模式恢复执行
- **THEN** 内核初始化遥测追踪时立即调用 `mark_run_running` 将 `run_telemetry_summary` 中的 `mode` 同步为最新模式并把 `status` 重置为 `running`（清空 `stop_reason` / `error_code` / `completed_at`），终态写入时同样覆盖 `mode` / `model_profile_id` / `protocol` / `thinking_mode`。

### Requirement C24: 内核去硬编码与元数据/配置驱动纯洁度
- **WHEN** `Harness`、`helpers`、`prompt_policy`、`compactor`、`loop_guard` 或 `delivery_gate` 执行收敛、预检工具保护、工作模式提示、截断恢复提示、工作区重复计数失效或交付产物门禁判定
- **THEN** `backend/domains/agent/` 核心域严禁出现具体 `skill_id`（如 `csl-law-paper-generator`）、领域文件名（`paper.typ` / `ledger.md`）、具体编译工具名（`paper_compile`）或 `if protocol == "..."` 协议硬分支；全部领域规则统一从已激活 `SkillDescriptor.metadata`（`preflight_tools`、`required_tools`、`required_artifacts`、`convergence_hint`）读取，全部协议差异统一由 `defaults.toml` 的 `[protocol_policies.<protocol>]` 配置表（`Settings.protocol_policies`）声明驱动，长耗时工具超时由 `Settings.runtime.tool_timeouts` 映射。
- **WHEN** 非只读工作区变更工具执行成功，或 `length` 截断触发粘性降档恢复
- **THEN** `LoopGuard.invalidate_workspace_tools(tool_names)` 仅对调用方动态传入的检视与关联构建工具失效，不再写死 `"paper_compile"`；截断恢复提示依据当前是否开放写文件工具选择通用分段写入提示或简洁分点作答提示。
- **补充引用**：三大模型运行物理特性、第三方中转站实测边界、只读工具受控并发、Anthropic 5 分钟缓存 TTL 主动防护、压缩边界安全切分与三协议论文真机门禁，统一以 `specs/06-model-physics-and-relay-contract.md`（Requirement M1~M5）为准。
