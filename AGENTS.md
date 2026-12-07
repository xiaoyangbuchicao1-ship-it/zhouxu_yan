# 舟序项目执行约束（最高优先级总入口）

继承上级工作区指令。任何编码助手在修改本项目前，**必须按顺序先读取以下三类文件对齐上下文**：
1. 最高工程纪律：`.agents/skills/zhouxu-sdd-tdd/SKILL.md`（强制执行 Delta SDD、无红灯不改实现、Fail-Fast 零静默吞错、架构与视觉冻结红线）
2. 现行架构契约：`specs/01-storage-and-migrations.md` 至 `specs/06-model-physics-and-relay-contract.md`（全仓唯一规范真相源；其中 `specs/06` 为模型物理特性与中转站实测边界硬约束）
3. 历史工程教训：`docs/engineering-lessons.md`

## 核心执行与验收铁律

- **规范与黄金测试驱动（SDD + TDD）**：涉及存储、接口、智能体行为、模型协议、中转站容错、检索或前端架构变动，先更新 `specs/*.md` 的 `WHEN/THEN` 条款，再先写失败回归测试（严禁针对单样本硬编码特判），最后写最简实现并同步删除被替代的旧代码，不留兼容胶水层。
- **模型物理特性、业务边界质疑与防打补丁铁律**：严禁把所有模型或中转站当同质黑盒；涉及新模型接入、极限思考档位（`max`/`xhigh`）、长程工作流或大改动前，必须先核对 `specs/06-model-physics-and-relay-contract.md` 的物理红线并**主动质疑业务边界、提出务实取舍**，严禁盲目全量开放后再靠热补丁兜底。排查故障须先看热账微观遥测（`model_calls` / `tool_calls`），协议请求参数、系统提示词与执行器行为三层口径必须一致；内核 `backend/domains/agent/` 严禁写死模型名、`skill_id`、领域文件名或 `if protocol == ...` 分支；新发现的模型或中转站实测边界须先经最小探针证实并回写 `specs/06`。
- **架构与存储边界**：后端遵循 `main.py -> bootstrap.py -> domains/* -> core/ + adapters/ + skills/`（业务文件 ≤550 行，`kernel.py` 目标 ≤450 行）；前端遵循 `shared -> features/* -> app` 单向依赖（TS/TSX ≤480 行、CSS ≤600 行，5 个视觉冻结动效组件严禁改动）。运行期唯一双库（`zhouxu.sqlite3` 与 `runs.sqlite3`）固定在 Docker Linux 卷 `/var/lib/zhouxu/db/`，迁移唯一入口为 `backend/core/migrations.py`，严禁新增 SQLite 或散装 `migrate_*.py` 脚本。
- **零静默吞错与真实状态**：全仓统一使用 `AppError` 显式报错，严禁无声明的 `except: pass / return None`；读取失败不得伪造默认 `0` 或空列表；未经真实连通测试的模型不得标记为已测通；压缩与重试等内部模型调用必须有超时保护并完整写入 `model_calls`，不留遥测盲区。
- **交付门禁（未跑通禁止宣称完成）**：修改完成后必须跑通 `python -m unittest discover -s backend/tests`、前端 `npm run lint / typecheck / test / build` 及 `python scripts/run_golden_tests.py`（涉及运行链路、协议适配、上下文治理或界面改动须跑通 `--live http://127.0.0.1:18080` 真机浏览器与 **DeepSeek / GPT (OpenAI Responses) / Claude (Anthropic Messages)** 三协议真实论文端到端验收，并附微观 Trace 核验结果）。

## 长期工程约定

- 前端文案简短、直白、抓重点，避免重复说明、内部术语和无必要的防御性文案；验收报告用通俗中文。
- 聊天中已可用的模型同样开放工作模式，聊天/工作权限由统一执行层控制；能力验证记录保留原始事实。
- 构建与网络故障决策门：`pyproject/uv.lock/package-lock`、系统包与基础镜像未变时可复用依赖缓存层，但源码与配置必须使用当前版本；下载失败先尝试配置镜像源，仍失败则暂停交由用户选择“重试 / 更换镜像源 / 暂停”。
- 清理与备份决策门：本任务确认无用的临时容器与过程文件直接清理；SQLite、用户文件、运行历史与备份文件未经用户明确决策不得擅自删除或覆盖。