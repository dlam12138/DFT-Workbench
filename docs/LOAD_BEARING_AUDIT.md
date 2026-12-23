# Governance Load-Bearing Audit

本文定义 DFT Workbench 面向模型能力演进的**三层治理分类与定期承重审查规范**（见 [ADR 0028](adr/0028-engineered-workflows-and-policy-seam.md)）。核心原则是：**执行路径硬闸永不随模型变强而撤除；纯散文流程规则随模型能力提升定期复审与收束**。

## 1. 三层分类

| 层级 | 性质 | 退场策略 | 本项目关键落地与核验锚点 |
|---|---|---|---|
| **Tier 1：执行路径硬闸（Execution-Path Gates）** | 站在副作用与数据访问的真实执行路径上，模型即使“选择不遵守”也无法绕过 | **永久保留（生产保证）** | - 扁平强类型 Schema：`core/tool_schema.py` + 各 `tools.toml`（`test_tool_schema.py`）<br>- 逐文件只读守卫与链接拒绝：`core/workspace.py`、`core/security.py`、`workspace_layout/paths.py`（`test_security_workspace.py`）<br>- 固定 MCP Worker 与进程树 containment：`core/process.py`、`_posix_guardian.py`、`interfaces/mcp_process.py`（`test_mcp_limits.py`）<br>- `manifest-last-no-replace-v1` 发布：`plugins/data_export/publication.py`、`workspace_layout/publication.py`（`test_data_export_publication.py`、`test_workspace_layout.py`）<br>- Slurm 审批绑定与离线核验：`compute_admin/`（`test_compute_jobs.py`）<br>- 确定性科研工序审批闸与哈希链：`workflows/policy.py`、`workflows/board.py`（`test_workflows.py`）<br>- 脱敏固定字段审计日志：`core/audit.py`（`test_interfaces.py`） |
| **Tier 2：自动化静态与回归护栏（Automated Checks & Tests）** | 由 CPU 确定性执行的静态约束、打包审计、文档/API 对齐与回归测试 | **持续维护与扩充** | - 静态依赖隔离（`core/`、`interfaces/`、`workflows/` 禁静态依赖 `plugins.*`，禁跨插件静态 import）：`tests/test_governance_audit.py`、[CONTRIBUTING §3](CONTRIBUTING.md#3-可复用的只读文档架构检查)<br>- 版本与 `docs/API.md` 必填参数对齐：`tests/test_governance_audit.py`<br>- 散文字节预算与模块指南双向一致性：`tests/test_governance_audit.py`<br>- 分发白名单与隐私扫描：`tests/test_delivery.py`、`scripts/build_delivery.py`<br>- 公开 Skill manifest 双哈希与外部 URL 冻结：`tests/test_skill_package.py` |
| **Tier 3：散文指南（Prose Guides）** | 位于模型**决策路径**上的说明文档（`AGENTS.md`、`docs/agents/*/AGENTS.md`、`skills/*/SKILL.md`） | **每次前沿模型换代后复审收束** | - 根路由与全局红线：[AGENTS.md](../AGENTS.md)<br>- 9 份模块指南：`docs/agents/*/AGENTS.md`（见根表）<br>- 公开研究方法 Skill：`skills/vasp-research-workflow/`、`skills/vasp-sumo-plots/` |

## 2. 散文字节预算

为防止提示词/规则膨胀导致模型遵循度下降，[test_governance_audit.py](../tests/test_governance_audit.py) 自动强制以下 UTF-8 字节上限：

- 仓库根 `AGENTS.md`：`<= 24,576` bytes（24 KiB）
- 每份 `docs/agents/*/AGENTS.md`：`<= 8,192` bytes（8 KiB）

超预算时优先判断相关条款是否可以下沉为 Tier 1 代码约束或 Tier 2 pytest/AST 检查，而不是盲目放宽阈值。

## 3. 模型换代承重审查清单

每次主力模型或宿主大版本升级后，逐项复核 Tier 3 散文规则：

1. **能否下沉为 Tier 1？** 涉及安全、写入边界、审批顺序或数值缺失语义的要求，若仅靠文字叮嘱，应补齐代码守卫或 Policy Seam 状态机检查。
2. **能否下沉为 Tier 2？** 涉及命名、Schema 同步、链接有效性、模块边界或清单字段的规则，优先写入 pytest 或 AST 检查，删除重复文字。
3. **是否已重复或过时？** 核查 `SKILL.md` / `workflows/*.md` 是否仍把已固化为 `dftw workflow run`、`dftw compute analyze-scan` 的确定性链路写成冗长手动步骤；若已固化，保留触发条件、方法论边界和判断工位说明即可。
4. **是否误删生产保证？** 任何精简不得弱化 [AGENTS.md](../AGENTS.md) 中的 Engineering rules 1–12 或 [SECURITY.md](SECURITY.md) 的执行路径边界。

## 4. 明确不自动固化的边界

科研探索中的异常处理与物理判断（如特殊自旋态、栈上限/HPC 环境诊断、非标准目录证据冲突）不从对话轨迹自动编译为生产脚本。新工序只有经领域核查、ADR 评审和真实算例/回归验证后，才沉淀到 `src/dft_workbench/workflows/`。
