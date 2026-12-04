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
