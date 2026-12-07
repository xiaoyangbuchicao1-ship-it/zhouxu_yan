# Spec 06: 模型运行物理特性、中转站实测边界与业务取舍契约

本规范补齐“业务架构规范”之外最容易被忽略的三层真相：**上游大模型本身的运行物理规律**、**第三方中转站（Relay）的真实运行特性**，以及**提前前置对齐的业务边界取舍**。凡涉及 `backend/domains/agent/`、`backend/adapters/llm/`、`backend/config/defaults.toml` 或新模型/新档位接入的改动，必须先对齐本文件，严禁把所有模型当成同质黑盒或凭印象打补丁。

## 零、业务边界前置质疑原则（项目核心经验）

- **AI 必须主动质疑不合理的“全量开放”业务边界**：模型厂商对 `max` / `xhigh` 等极限档位的定义彼此完全不同（如 Anthropic 的 `max` 是无上限思考，天然冲突其 5 分钟缓存 TTL；OpenAI 的 `xhigh/max` 会成倍放大单轮耗时与中转站断流概率），并非简单的“画质调高”。
- **先定业务取舍，再写代码**：每当新增模型家族、开放极限思考档位、拉长 Agent 轮次或新增复杂工作流前，编码助手必须先核对上游物理红线与中转站边界，**主动向开发者提出风险与业务取舍建议**（例如：哪些档位应直接收口关闭、哪些模型+档位作为商用主力黄金线），达成书面边界后再动实现；严禁盲目照单全收“全部型号 × 全部档位 × 第三方中转站”，事后再在内核里层层打补丁兜底。

---

## 一、上游模型运行物理特性（实测基线）

### 1. Anthropic Messages（`claude-*`）
- **思考与输出共享配额**：`thinking: {"type": "adaptive"}` + `output_config: {"effort": ...}` 下，思考 token 与最终正文/工具参数共享 `max_tokens`。
- **`effort="max"` 的无界思考风险**：在长篇论文或复杂工作模式下，`effort="max"` 会触发无上限深度思考，实测单轮耗时达 `450~485s` 并耗尽 `65536` 输出额触发 `stop_reason="max_tokens"` 截断。
- **5 分钟 Ephemeral Prompt Cache TTL 红线**：Anthropic 临时缓存默认 TTL 为 **300 秒（5 分钟）**。任何单轮思考/生成超过 300 秒，不仅容易撞 `max_tokens` 截断，还会导致刚建立的 90%+ 前缀缓存直接过期归零（次轮掉回 0%）。
- **显式 3 断点缓存布局 + 签名思考块绑定**：`cache_control: {"type": "ephemeral"}` 仅设于 `tools[-1]`、`system[-1]` 与最后一条稳定非思考消息块；签名 `thinking` / `redacted_thinking` 块强绑定前序精确前缀，前缀变化时仅剥离失效思考块并保留 `tool_use`；`message_delta` 合并 `usage` 时严禁用 `0` 覆盖 `message_start` 中的非零缓存计数。

### 2. OpenAI Responses（`gpt-*`）
- **原生状态与缓存键**：必须采用 `store: false`、`include: ["reasoning.encrypted_content"]`、会话级稳定 `prompt_cache_key`（长度 ≤ 64 字符）与 `reasoning: {"effort": ...}`。
- **并发与耗时特性**：支持 `parallel_tool_calls: true`；但高思考档位（`high` / `xhigh` / `max`）会显著拉长单轮响应耗时，且部分经中转转发的推理模型可能仍倾向单轮只发 1 个工具调用。系统提示词、请求参数与工具执行器三层口径必须统一，不得互相矛盾。

### 3. DeepSeek Official（`deepseek_chat_completions`）
- **自动前缀缓存**：官方直连 `/chat/completions` 自动命中前缀缓存（实测稳定 `85%~92%`），高度依赖同 Run 内 `system`、`tools` 与消息历史严格 Append-Only、逐字节不变。

---

## 二、第三方中转站（Relay）实测特性

1. **HTTP 200 SSE 流内错误与静默断流**：中转站经常先返回 `HTTP 200 text/event-stream`，随后在上游号池波动时向流内推送 `{"type":"error","error":{"type":"api_error","message":"Upstream response stream failed"}}`、`overloaded_error`、`server_is_overloaded`、`rate_limit_error`，或直接断开连接导致缺少终止事件（`missing_response_terminal_event` / `ReadTimeout` / `RemoteProtocolError`）。
2. **错误可重试边界严格二分**：
   - 上游断流、过载、限流、5xx、网络读写中断 → 统一归类为可重试 `model_unavailable`（保留脱敏上游原话，享受单轮最多 5 次退避重试）；
   - 余额/额度不足 → 归类为不可重试 `model_quota_exhausted`；
   - 参数/协议拒绝（HTTP 4xx 非 429）→ 归类为不可重试 `model_rejected`，严禁死循环重试。
3. **网关长连接与超时特性**：反向代理/中转网关对长时间无首包或单轮超长静默连接敏感。HTTP read timeout（默认 `120s`）仅衡量相邻数据块间隔；但单轮总耗时越长，遭遇中转站断流与缓存过期的概率呈非线性上升，因此**必须主动压控单轮极端耗时**，而非一味把超时越调越大。
4. **多号池路由与缓存黏性**：中转站背后可能挂载多上游渠道池；缓存命中高度依赖稳定 `prompt_cache_key`（OpenAI）、3 断点 `cache_control` 且单轮间隔 < 300s（Anthropic）以及零非预期前缀改动（三协议通用）。
5. **原生鉴权头与非标返回**：即使供应商配置为 `bearer`，走 `anthropic_messages` / `google_generative_language` 时鉴权头仍须跟随协议原生头（`x-api-key` / `x-goog-api-key`）；流式请求也可能在中转站异常时直接返回 `Content-Type: application/json`，适配器必须兼容解析并正确分类错误；OneAPI 余额/用量接口异常时严禁伪造 `0.0` 充当正常。
6. **实测事实回写原则**：模型能力与中转站支持以 `backend/config/relay_capabilities.toml`、`backend/config/relay_verification.json` 与本文件为准。任何新踩出的中转站或上游行为边界，必须先做最小真实探针验证，再回写本文件，严禁靠猜测堆补丁。

---

## 三、强制工程契约（WHEN / THEN）

### Requirement M1: 三层并发口径统一（协议参数 = 提示词 = 执行器）
- **WHEN** 模型单轮返回多个 `action_requests`（涵盖 `deepseek_chat_completions`、`openai_responses`、`anthropic_messages`）
- **THEN** `tool_runner` 将连续的**可并行只读工具**（`spec.read_only == True` 且不涉及工作区写副作用、未触发阻塞）以受控并发（`asyncio.gather` + 并发上限）执行，非只读工具（`write`、`edit`、`bash`、`paper_compile` 等）保持严格顺序执行；全部 `tool` 结果与遥测回执仍严格按原始 `action_requests` 顺序追加到 `MessageLedger` 与 `retained_results`，确保跨轮前缀 100% 确定；`defaults.toml` 的 `[protocol_policies.*]` 提示词与适配器 `parallel_tool_calls` 参数完全一致，删除“本协议单轮仅执行 1 次工具调用”这类自相矛盾的提示词。

### Requirement M2: Anthropic 思考档位业务收口（上限 `high`）与思考状态断点持久化
- **WHEN** `anthropic_messages` 协议模型在工作模式（或用户端配置）被调用，或在运行中发生粘性思考降档（`thinking_override`）
- **THEN**
  1. 按已确认的业务边界取舍，通过 `defaults.toml` 的 `[protocol_policies.anthropic_messages]` 与能力/运行策略将 `anthropic_messages` 工作模式有效思考上限**明确收口封顶在 `high`**（拒绝或主动映射 `xhigh` / `max` 至 `high`，不向长程工作流放开无界 `max` 思考；检索收口进入长文写稿阶段时按策略切至 `medium`），彻底杜绝单轮思考超 300s 击穿 5 分钟缓存 TTL 并烧光 65536 输出的物理死循环；
  2. `thinking_override` 必须持久化至 `ExecutionState` 检查点，等待用户或续跑恢复后保持当前思考档位不丢失、不回弹。

### Requirement M3: `ContextCompactor` 回合边界安全切分、超时受控与遥测全覆盖
- **WHEN** `ContextCompactor.compact()` 触发深度压缩（165K 软顶或超 warning 压透至 ~45K）
- **THEN**
  1. 保留尾部 `tail` 的任何裁剪都必须落在**完整回合边界**（优先按最后完整 `assistant` + 其全部配对 `tool` 消息块整体保留或整体移入摘要），严禁 `tail[-2:]` 裸切产生孤立 `tool` / `tool_result` 消息导致上游协议报 400 错误；
  2. 压缩模型调用必须包在 `asyncio.wait_for(..., timeout=min(compaction_seconds, remaining))` 内，超时或上游故障时记录诊断并安全回退确定性交接摘要；
  3. 压缩模型调用无论成功、超时还是失败，都必须以 `purpose="compaction"` 写入热账 `model_calls`（含耗时、4 项 Token、HTTP 状态与脱敏错误摘要），消除遥测盲区。

### Requirement M4: 内核瘦身与零打地鼠补丁纪律
- **WHEN** 维护或重构智能体内核（`backend/domains/agent/kernel.py` 及同域策略模块）
- **THEN** `kernel.py` 行数重构压降至 **≤ 450 行**（留足架构安全余量，远离 550 行红线），将单轮模型调用/重试循环与检查点/终态封装拆至独立内聚 helper；`backend/domains/agent/` 严禁出现硬编码模型名、`skill_id`、领域文件名或 `if protocol == "..."` 补丁分支；所有协议物理特性配置集中声明于 `backend/config/defaults.toml` 的 `[protocol_policies.*]` 与对应协议适配器。

### Requirement M5: 三协议 `high` 档论文真机端到端验收门禁（Paper E2E + Micro-Trace Gate）
- **WHEN** 完成涉及智能体内核、协议适配器、中转站容错、上下文压缩或可观测链路的迭代
- **THEN** 除离线单测（`backend/tests`）、前端四检（`lint / typecheck / test / build`）与离线黄金测试外，必须以真实论文任务《俄乌冲突对全球航运贸易的冲击与对策启示（修改稿）.docx》在 **商用主力黄金档位（`high` 档）** 完成 **DeepSeek（`deepseek_chat_completions`）、GPT（`openai_responses`）、Claude（`anthropic_messages`）** 三协议真机端到端验收，并结合管理台微观 Trace（`model_calls` / `tool_calls` / `run_telemetry_summary`）逐项达标：
  1. 三条链路均 `status == "succeeded"`，产出真实可读且 > 5 KB、魔数合法的 `.pdf` 与 `.docx`，且 `three_corpus_checked == true`；
  2. 常规未压缩轮次 `prefix_invalidated == 0`，多轮综合 Prompt Cache 命中率 ≥ 70%；
  3. Claude 链路单轮耗时健康，无超 300s 击穿 5 分钟缓存 TTL 归零或反复 `finish_reason == "length"` 截断死循环；
  4. 中转站瞬断（如出现）均触发自动重试并完整留痕于 `model_calls`，压缩调用（如触发）完整入库且零孤立 `tool_result` 报错；
  5. 工具调用明细完整可追溯，无自相矛盾的提示词或虚假成功状态。
