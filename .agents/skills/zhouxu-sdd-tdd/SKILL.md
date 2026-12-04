---
name: zhouxu-sdd-tdd
description: 舟序（Zhouxu）存量重塑与迭代的最高优先级工程纪律：强制规范驱动（SDD）、黄金测试驱动（TDD）、Fail-Fast 零静默吞错，以及架构防腐门禁。
---

# 舟序工程纪律（SDD + 黄金测试 TDD + Fail-Fast）

本仓库所有重构与功能迭代必须严格遵守以下四条铁律，违背即视为未完成。

## 1. 规范先于代码（Delta SDD）

- 任何涉及存储、接口、智能体行为、检索或前端架构的改动，**必须先更新 `specs/` 下对应规范文件**，再动业务代码。
- 规范采用精确可测的 `WHEN ... THEN ...` 场景条款；禁止写模糊的愿望清单。
- 代码合入后，同步删掉已被替代的旧代码、旧兼容层、空壳目录与过期文档，绝不留缝合怪。

## 2. 黄金测试先行与完成前实证（TDD + Verification）

- 仓库唯一核心验收基准集中于根目录 `tests/golden/`（共 5 组用户旅程与架构纯洁度测试）。
- **无红灯不改实现**：修 Bug 或重写核心合同时，先在真实边界写失败断言并运行确认 RED，再写最简干净代码使其 GREEN，最后清理重构。
- **拒绝凑数测试 & 物理隔离**：后端契约测试统一放入 `backend/tests/`，禁止往 `backend/domains/`、`backend/core/`、`backend/adapters/` 业务目录混放 `test_*.py`。
- **实证铁律**：未在当轮重新跑通 `scripts/run_golden_tests.py` 与前端 `npm run lint && npm run typecheck && npm run build`，禁止宣称已完成或已修复。

## 3. Fail-Fast 与禁止静默吞错

- 后端全仓使用统一 `AppError(code, message, status_code, recoverable)`，严禁再发明领域私有异常类。
- **严禁**无脑使用 `except Exception: pass` / `return None` / `return []` 掩盖真实故障。仅在 `close()` 清理等极少数资源释放点允许显式记录后安全回收；所有业务逻辑与 I/O 边界必须快速、响亮地抛出带明确错误码的异常。
- 前端仅在 `src/shared/api/client.ts` 与 `error-messages.ts` 集中处理 HTTP 错误与 401 登录过期跳转，禁止组件各自解析错误或吞掉异常返回空列表充数。

## 4. 架构防腐与视觉冻结红线

- **模块化单向边界**：
  - 后端：`main.py -> bootstrap.py -> domains/* -> core/ + adapters/ + skills/`；`domains/*` 之间禁止环形依赖；业务模块单文件尽量不超过 450 行。
  - 前端：`shared -> features/* -> app`；ESLint 强制禁止跨 `features/*` 互相引用、禁止 `shared/*` 反向引用业务域。
- **数据双账铁律**：稳账（`zhouxu.sqlite3`）与热流账（`runs.sqlite3`）同置于纯 Linux Docker 命名卷 `/var/lib/zhouxu/db/`；严禁在 Windows 宿主机直接打开运行中的 WAL 库；严禁散落 `sync_run()` 补丁或新增第三套 SQLite。
- **视觉冻结保护区**：`LoadingScreen.tsx`、`Hero.tsx`（仅主按钮目标路径可调整）、`Explorations.tsx`、`AuthVaultBackground.tsx`、`hexagonal-vault.tsx` 的动效逻辑与着色器参数禁止修改，改动前后必须截图核验。
