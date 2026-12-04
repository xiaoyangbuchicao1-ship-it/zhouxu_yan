# 舟序项目执行约束（最高优先级总入口）

继承上级工作区指令。任何编码助手在修改本项目前，**必须按顺序先读取以下三类文件对齐上下文**：
1. 最高工程纪律：`.agents/skills/zhouxu-sdd-tdd/SKILL.md`（强制执行 Delta SDD、无红灯不改实现、Fail-Fast 零静默吞错、架构与视觉冻结红线）
2. 现行架构契约：`specs/01-storage-and-migrations.md` 至 `specs/05-frontend-architecture.md`（全仓唯一规范真相源）
3. 历史工程教训：`docs/engineering-lessons.md`

## 核心执行与验收铁律

- **规范与黄金测试驱动（SDD + TDD）**：涉及存储、接口、智能体行为、检索或前端架构变动，先更新 `specs/*.md` 的 `WHEN/THEN` 条款，再先写失败回归测试（严禁针对单样本硬编码特判），最后写最简实现并同步删除被替代的旧代码，不留兼容胶水层。
- **架构与存储边界**：后端遵循 `main.py -> bootstrap.py -> domains/* -> core/ + adapters/ + skills/`（单文件 ≤550 行）；前端遵循 `shared -> features/* -> app` 单向依赖（TS/TSX ≤480 行、CSS ≤600 行，5 个视觉冻结动效组件严禁改动）。运行期唯一双库（`zhouxu.sqlite3` 与 `runs.sqlite3`）固定在 Docker Linux 卷 `/var/lib/zhouxu/db/`，迁移唯一入口为 `backend/core/migrations.py`，严禁新增 SQLite 或散装 `migrate_*.py` 脚本。
- **零静默吞错与真实状态**：全仓统一使用 `AppError` 显式报错，严禁无声明的 `except: pass / return None`；读取失败不得伪造默认 `0` 或空列表；未经真实连通测试的模型不得标记为已测通。
- **交付门禁（未跑通禁止宣称完成）**：修改完成后必须跑通 `python -m unittest discover -s backend/tests`、前端 `npm run lint / typecheck / test / build` 及 `python scripts/run_golden_tests.py`（涉及运行链路或界面改动须跑通 `--live http://127.0.0.1:18080` 真机浏览器与真实 DeepSeek API 端到端验收）。

## 长期工程约定

- 前端文案简短、直白、抓重点，避免重复说明、内部术语和无必要的防御性文案；验收报告用通俗中文。
- 聊天中已可用的模型同样开放工作模式，聊天/工作权限由统一执行层控制；能力验证记录保留原始事实。
- 构建与网络故障决策门：`pyproject/uv.lock/package-lock`、系统包与基础镜像未变时可复用依赖缓存层，但源码与配置必须使用当前版本；下载失败先尝试配置镜像源，仍失败则暂停交由用户选择“重试 / 更换镜像源 / 暂停”。
- 清理与备份决策门：本任务确认无用的临时容器与过程文件直接清理；SQLite、用户文件、运行历史与备份文件未经用户明确决策不得擅自删除或覆盖。