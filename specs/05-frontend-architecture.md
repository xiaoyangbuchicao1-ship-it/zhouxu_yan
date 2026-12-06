# Spec 05: 前端单向分域架构、视觉冻结与状态合同

## 1. 目录与单向依赖铁律

- 依赖流向严格单向：`src/shared -> src/features/{landing,auth,workspace,maritime,admin} -> src/app`。
- ESLint 禁止 `features/*` 之间交叉导入，禁止 `shared/*` 反向导入 `features/*` 或 `app/*`。
- 移除无人引用的冗余源码（`RunTimeline.tsx`、`workbench-types.ts`、`NavLink.tsx`、`use-mobile.tsx` 等）及冗余依赖（`next-themes`）。

## 2. 视觉冻结保护区（动效零改动）

以下 5 个模块的视觉动效、着色器、GSAP/Framer-Motion 序列与视差逻辑必须保持不变，重构前后截图比对验收：
- `features/landing/LoadingScreen.tsx`
- `features/landing/Hero.tsx`（仅主行动按钮直达 `/workspace` 入口优化）
- `features/landing/Explorations.tsx`
- `features/auth/AuthVaultBackground.tsx`
- `features/auth/hexagonal-vault.tsx`

## 3. 行为与界面规范（WHEN / THEN）

### Requirement: 唯一错误处理与登录过期守卫
- **WHEN** 全站任意接口返回错误码或 HTTP 401 `authentication_required`
- **THEN** 统一通过 `shared/api/client.ts` 与 `error-messages.ts` 翻译为直白中文，401 自动清除本地会话并跳转登录页，消灭 5 套分散错误处理。

### Requirement: 工作台三层正交状态（消除轮询冲卡）
- **WHEN** 侧栏对话列表定时刷新或用户切换会话时
- **THEN** 服务端会话列表缓存（`useWorkspaceCatalog`）、单一运行流状态机（`useActiveRunStream`）与输入草稿（`useComposerState`）互不覆盖；`paused`、`waiting_user`、`failed` 与刚完成的回答卡片绝不被侧栏轮询抹除；`pausing` 期间禁止叠加新输入。

### Requirement: 细节体验闭环（已对齐待办）
- **WHEN** 个人偏好接口加载失败时，禁用保存按钮并提示错误，严禁用空默认值覆盖用户已有长期记忆。
- **WHEN** 展示键盘快捷键时，按当前系统仅显示单套键帽（`Ctrl`+`K` 或 `⌘`+`K`），输入框底部仅保留 `/` 与搜索提示。
- **WHEN** 打开管理台模型页时，采用顶部供应商标签 + 紧凑单行模型表 + 右侧连接设置抽屉，未测试模型如实显示“未测试”，测试失败显示失败阶段与上游原话；总览页聚焦待处理异常。
- **WHEN** 管理员在模型页点击单个"测试"或当前供应商的"全部测试"
- **THEN** 前端等待上限不低于 120 秒；"全部测试"逐个串行测试该供应商下全部模型并显示进度与通过/失败汇总；无论成功或失败都重新拉取模型目录，表格状态与服务端记录一致，不残留"未测试"。
- **WHEN** 回答卡片处于进行中
- **THEN** 头部耗时以服务端快照 `active_elapsed_ms` 为基准、按本地时钟每 100ms 递增，不依赖各阶段耗时是否齐全；结束后显示服务端结算的总时长。
- **WHEN** 追问卡片只有一个问题且问题原文与卡片标题相同
- **THEN** 只显示一次该句，不重复渲染。

### Requirement: 工作台与管理台登录态外壳几何与自动化验收
- **WHEN** 打开工作台 `/workspace*` 或管理台 `/admin/*` 桌面端页面
- **THEN** `/workspace` 根容器使用 `.workspace`（挂载 `--ws-*` 变量与水平分栏）、无障碍跳转链接 `.ws-skip-link` 默认移出视口上方（`top: -70px`，`:focus` 时可见）、桌面侧栏 `<motion.aside className="ws-sidebar">` 与主舞台 `.ws-main-shell` 左右并排、桌面端隐藏 `.ws-mobile-menu`、资料面板滚动容器使用 `.ws-panel-scroll`；管理台账户与模型页使用横向 `.admin-toolbar`（`.admin-search` 与 `.admin-toolbar-filters .admin-filter-trigger` 同行紧凑排布，宽度 `< 260px`）、`.admin-view-tabs` 胶囊标签、圆角单行 `.admin-success`（不支持在线余额查询等中性通知使用 `.is-info` 与 `Info` 图标）及 `.admin-cell-primary`；静态门禁禁止 `admin/**/*.tsx` 与 `workspace/**/*.tsx` 使用未在 CSS 中定义的 `admin-*` / `ws-*` 类名，`scripts/verify_live_ui.mjs` 必须覆盖未登录视觉冻结区与登录态 `/workspace*` + `/admin/*` 几何布局与零报错断言。

### Requirement: 回答卡片与资料面板的克制文案
- **WHEN** 任务未结束（含等待你确认）
- **THEN** 不显示"交付文件"卡片，任务结束（成功、暂停、失败）后才显示。
- **WHEN** Markdown 链接没有有效的 `http(s)` / 站内 href
- **THEN** 渲染为纯文本，不渲染可点击的空链接（避免新标签页打开当前页而回到登录页）。
- **WHEN** 输入框有已关联资料
- **THEN** 不在输入框底部显示"N 份已选资料"；资料面板"附件与资料库"不显示"仅属于这段对话…""供整段对话持续依据…"这类说明句。
- **WHEN** 管理员打开某账号的会话详情
- **THEN** 每个 Run 下方有"工具与技能调用"仪表：总调用数、成功/部分/空/失败、平均与最长耗时、按工具的调用表（含失败原因码）、技能读取与激活列表；无记录时如实显示"未记录"。

### Requirement: 管理台模型表单与统一错误
- **WHEN** 管理台接口返回标准错误信封或 HTTP 401
- **THEN** 管理台优先读取 `error.code` 进行中文翻译，401 清除会话并跳转登录；供应商新建由后端生成去重 ID，空 API Key 表示“不修改”，空备注表示清空备注，模型协议选项包含 `deepseek_chat_completions`。
- **WHEN** 新建模型或修改当前默认模型的上游 ID/协议
- **THEN** 新建模型默认 `enabled = false`；当前默认模型的关键路由字段改变时先安全退回非默认、未启用态，再执行重新校验，不能把目录锁死在失效默认模型上。

### Requirement: 偏好异步回填与长连接重试
- **WHEN** 打开 `?settings=1` 后偏好请求异步返回且用户尚未编辑对应字段
- **THEN** 服务端值可以安全回填；用户已编辑的字段保持原值。偏好开关保存失败时恢复到保存前的值并显示错误。
- **WHEN** 工作台 `follow()` 收到不可恢复的 4xx 或连续重试达到上限
- **THEN** 立即停止循环并显示错误，不得无限重试；可恢复网络/5xx 仍按有限次数退避重试。

### Requirement: 安全链接与资源清理
- **WHEN** 管理台渲染来源或运行记录中的外链
- **THEN** 所有外链先经过 `isNavigableHref`，仅允许安全 `http(s)` 或站内路径；危险协议不得生成可点击链接。
- **WHEN** 着陆页跑马灯或工作台新对话 Hook 卸载/切换
- **THEN** 定时器、GSAP 动画与对应 AbortController 均被精确清理，不误杀其他会话流，也不留下无限动画。

### Requirement: 前端残留依赖收口
- **WHEN** 构建前端
- **THEN** 零引用 UI 壳与未使用依赖被移除，示例部署端口与卷名说明与当前 `18080`/`zhouxu-db` 契约一致。

### Requirement: 管理台模型启用与账户权限清晰反馈
- **WHEN** 管理员查看「模型」列表页，且某已测通模型处于停用状态
- **THEN** 表格行直接提供「启用 / 停用」操作按钮（未测通模型禁止启用并提示原因），顶部操作栏在存在已测通但未启用模型时提供「启用已测通」一键顺序启用，不再要求逐个打开编辑抽屉。
- **WHEN** 管理员查看「账户列表」「权限分组」卡片或某账户详情抽屉
- **THEN** 若账户 `model_policy == "disabled"`，列表行必须显式展示「模型已禁用」（`.admin-group-badge.is-off`），不再仅展示分组或默认开放标签；组内或管理员作用域下包含未在「模型」页启用的模型时，分组卡片与详情抽屉必须显式标记“未启用”并提示前往模型页开启；将账户切换为「禁用全部模型」时须经确认弹窗防止误操作，选项文案使用直白的「按角色与分组」「仅限指定模型」「禁用全部模型」。
- **WHEN** 工作台 `GET /workspace/models` 已加载完成但当前账号可用模型数量为 `0`
- **THEN** 输入栏模型选择器不得静默隐藏为纯空白，必须渲染 `.ws-model-empty` 状态提示（「暂无可用模型」及悬浮原因说明）。

### Requirement: 简化续轮与去干扰交互
- **WHEN** 历史任务处于 `paused` 或 `failed` 终态，用户在输入框发送新消息（如直接输入“继续”）
- **THEN** 一律作为独立的新一轮对话提交（`api.submit`），不再劫持为旧 Run 的 `continueRun` 或切换输入提示为“补充继续要求”；回答操作区移除旧版断点「继续处理」按钮。
- **WHEN** 当前会话正在处理回答（`ws.busy`）或用户主动停止生成（`cancelled`）
- **THEN** 输入框右下角仅保留单个按钮：空闲时为发送（`↑`），生成中原地切换为停止（`■`，点击直接取消），不再并排显示停止与发送两个按钮；处理中禁止在当前会话继续排队发送消息，彻底移除「排队中」卡片与会话内排队调度 UI；手动取消后的回答卡片只保留顶部一行状态与步骤条，不重复渲染横线「已取消」框和「重新做」按钮。
- **WHEN** 会话中**最新一条**回答因触及步数/耗时边界停下，或因上游模型返回不完整/不可用停下（非 `cancelled`）
- **THEN** 在该最新回答下方展示非红色、克制青灰玻璃态的提示条（`.ws-continue-banner`），回答区不再提供「重新做」按钮；属于步数/耗时边界时右侧提供「继续」按钮（点击即代用户发送全新回合消息 `继续`），属于上游模型故障时提示「请换一种模型继续尝试」且不展示「继续」/「重新做」；一旦用户点击「继续」或自行发送任意下一条消息，上一条回答上的该提示条立即自动消失。
- **WHEN** 用户在输入框切换不同模型
- **THEN** 前端自动将思考档位重置为目标模型自身的 `default_thinking_mode`，不将上一个模型选过的 `max` 等重思考档位偷偷带入新模型。

### Requirement: 管理台宏观大盘与微观 Trace 体检页面
- **WHEN** 管理员访问 `/admin/observability` 或在账号会话详情中点击某条 Run 的「全链路微观 Trace」
- **THEN** 宏观页面提供按时间窗、模型、协议、账号、模式筛选的 Run 统计、加权平均缓存命中率与 Token 趋势、P50/P95 延迟与 TTFT、模型/协议对照、工具排行与异常列表；微观抽屉提供整条链路健康摘要（平均缓存率、工具成功率、重试/压缩/前缀失效次数、论文交付校验）与逐轮时间线（模型卡片 + 工具卡片）；无遥测数据时明确展示「未记录」而不伪造 `0`；前端工作台彻底清理 `continueRun` / `pause` / `steer` 死代码，仅保留发送/停止单按钮、`waiting_user` 结构化答复与新回合续接。

### Requirement: 单活跃会话事件流连接池保护
- **WHEN** 用户同时在多个会话中运行任务并切换当前查看的会话
- **THEN** 前端仅对当前激活会话保持 `/events` NDJSON 长连接，离开旧会话时主动中止旧会话的前端事件流监听（不影响服务端后台任务运行），后台任务状态由既有 3 秒列表轮询同步，切回时按最新 `last_sequence` 自动续接，避免多并发任务耗尽浏览器 HTTP/1.1 同源 6 连接池导致详情接口超时。
