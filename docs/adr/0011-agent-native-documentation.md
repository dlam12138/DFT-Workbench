# ADR 0011 — Agent-Native 文档的单一入口与显式模块作用域

- 状态：Accepted（文档治理；不改变运行时、业务接口或分发白名单）
- 日期：2026-11-14
- 关联：ADR 0001/0002/0006、[DELIVERY](../DELIVERY.md)、[根 AGENTS](../../AGENTS.md)

## 背景与问题

仓库已有根 AGENTS、架构/API 专题、十份 ADR 和三份研究技能，但缺少按任务阅读的规则、统一公共 API 入口、贡献指南、模块开发测试矩阵和指令加载证据。插件小写 agent.md 被作为 runtime 资源打包，内容主要面向能力使用，不能假设每个 Agent 自动读取它。

源码交付有重要约束：`scripts/build_delivery.py` 对 `src/dft_workbench/` 内非 Python 文件只接受 13 项 runtime 资源；`pyproject.toml` 对 wheel 亦排除普通 Markdown。直接把多份 AGENTS 放入源码会使现有 sdist 快照/资源测试失败。修改构建代码放宽白名单超出本次文档建设范围。

此外，Codex/DSH/Claude/Lody 的指令发现机制不完全相同。原生路径祖先发现不会追踪普通 Markdown 链接，也不能被视为已打开所有模块和架构说明。

## 决定

1. 根 AGENTS 保持所有全局约束和任务入口，新增“受影响路径→模块指南→专题文档/测试”的强制阅读机制。README 供用户，API 供调用者，ARCHITECTURE 解释结构，CONTRIBUTING 说明开发/验证，专题文档继续保持各自职责。
2. 八个独立作用域在 `docs/agents/<scope>/AGENTS.md` 维护增量开发规则：Core、interfaces、VASP、export、Sumo、knowledge code、corpus、delivery。它们是由根指令明确赋予源码作用域的模块指南，**不是源码目录自动继承的祖先指令**。不另设机械 L3，不给普通目录逐个建规则。
3. 保留插件 `agent.md` 作为 runtime 能力说明，通过模块指南显式引用，不复制其全部内容。保留现有 ADR、历史文档和原验收身份；P0_STATUS 仍是唯一产品当前状态矩阵。
4. checkout 根增加极小 CLAUDE 导入指针，引用 AGENTS 而不复制规则；其他未验证平台提供显式启动提示。sdist 中依靠已纳入的根 AGENTS/docs，wheel 仅承担运行资源，不加入开发规则。
5. 优先复用现有 pytest/Ruff/交付审计。新增的可复用链接、工具表、版本和静态 import 核查写成 CONTRIBUTING 内的只读命令示例；本次不修改业务、测试代码、CI、安装器或打包配置。自动化覆盖和未覆盖分别记录。
6. 文档报告同时保留审计、布局理由、所有文件职责、实际检查和待确认事项。源码存在的偏差显式标注；涉及代码修复的建议另立任务，不以改文档偷偷消除约束。

## 备选方案与理由

| 方案 | 评估 |
|---|---|
| 源码内逐模块 AGENTS 并改构建资源策略 | 方便部分 Agent 的原生发现，但要求非文档修改且有白名单/资源泄漏风险；本轮不选 |
| 在 src 放 AGENTS 并接受构建失败 | 会主动破坏已有交付门槛，拒绝 |
| 全塞根 AGENTS | 科研、存储、协议细节过多，增加每任务上下文并难维护，拒绝 |
| 为各 Agent 复制规则或依赖 symlink | 规则分叉、Windows symlink 条件和宿主差异，拒绝 |
| 只有普通模块 Markdown，没有强制路径路由 | 文件存在不保证阅读，不能解决本任务核心问题，拒绝 |
| 根路由 + docs 内模块 AGENTS | 保持白名单、开发约束与可移植性，选择；代价是必须显式读取 |

## 后果、验证与后续

新会话必须主动读根矩阵相关行；仅编辑 src 文件不会让宿主原生发现 docs/agents，兼容性说明明确这一限制。全局规则不在八处重复，专业 Skill 也不承载普通项目治理。

docs 已纳入 sdist，因此能随维护源码分发；新文件不会进入 wheel runtime allowlist。root CLAUDE 作为 checkout-only 指针不放宽分发列表。内容变更仍改变 sdist 制品身份，旧构建记录不自动覆盖本次文档。

未来若单独授权修改验证/打包实现，可评估源码原生嵌套指令的精确 allowlist/排除与链接一致性检查、持久静态规则及 CI。即使采用原生布局，也保留按任务显式读取普通文档的要求。宿主与加载边界见 [兼容性](../AGENT_COMPATIBILITY.md)。
