# ADR 0028 — 确定性科研工序、研究任务看板、治理承重审查与统一审批闸

- **状态**：Accepted（2026-12-22 实施）
- **日期**：2026-12-22
- **关联**：[命令总线](0001-plugin-runtime-and-command-bus.md)、[工具 Schema](0002-plugin-manifest-and-tool-schema.md)、[路径安全](0003-workspace-and-path-security.md)、[结果信封](0004-result-envelope-and-error-codes.md)、[接口同路](0005-interface-parity-and-mcp-transport.md)、[文档治理](0011-agent-native-documentation.md)、[无覆盖发布](0012-data-export-publication.md)、[Slurm 作业](0013-vasp-compute-jobs.md)、[电子结构](0015-electronic-structure-phase3.md)、[三分区工作区](0016-user-workspace.md)、[跨平台宿主](0026-cross-platform-local-host.md)、[MLIP 离子帧](0027-vasp-mlip-extxyz-export.md)

## 背景

对照工程智能体（Engineered Agent）演进视角，DFT Workbench 在**原子工序与执行路径硬闸**上已经具备闭合约束（扁平 `tools.toml` Schema、逐文件 `WorkspaceRegistry` 守卫、MCP 进程 containment、`manifest-last-no-replace-v1` 发布与 Slurm 事前审批绑定）。但在跨工具编排、任务级追踪、散文规则维护与长周期状态机四个层面仍存在结构性张力：

1. 高频多步科研链路（如松弛到静态核对、电子结构后处理与出图）主要写在 `skills/` 散文里，依赖宿主模型自觉读取并按序调用，缺少版本化、断点可续、每步哈希串联的确定性复合工序。
2. `logs/workbench.jsonl` 按安全规范只记固定脱敏字段，缺少面向科研复现与跨会话续接的任务级状态看板及可回放事件流。
3. 散文规范文档（`AGENTS.md`、`docs/agents/`、`skills/`）随项目演进持续增长，缺乏明确的“执行路径硬闸 vs 自动化护栏 vs 可退场散文”分层与自动审计。
4. 模型侧 MCP 与本机受信 CLI 的长周期作业/审阅操作之间缺乏统一的状态机与审批闸（Policy Seam）模型。

同时，[开发路线图](../DEVELOPMENT_TASKS.md) 阶段 D 明确要求收敛战线、控制插件与公开工具数量膨胀。

## 决定

### 1. 确定性版本化科研工序（不新增 MCP 插件或模型写工具）

在受信本机层新增纯 Python 包 `src/dft_workbench/workflows/` 与 CLI 子命令组 `src/dft_workbench/interfaces/cli_workflow.py`（`dftw workflow ...`），与 `workspace_layout/`、`compute_admin/` 并列：

- 保持内置插件数为 **11**、公开 MCP 工具数为 **54**（默认 **22**、仅 `vasp` **18**、starter **3**）、wheel 运行时资源白名单为 **34**（`src/dft_workbench/` 下不新增 `.toml`/`.md`）。
- 严格通过 `Runtime.call(...)` 调度所有科学命令；静态依赖隔离禁止 `workflows/`、`core/`、`interfaces/` 静态 import `dft_workbench.plugins.*`。
- 首批固化两套经真实需求沉淀的 `v1.0` 工序配方（Recipe）：
  - `relax_to_static`：串联松弛收敛检查、`vasp.check_stage_handoff`、静态收敛检查及可选 `structure_analysis.relaxation`。
  - `electronic_bundle`：串联 `vasp.read_electronic_context`、可选 `electronic_structure.band_gap` / `d_band_center`、`data_export.export_electronic`（发布至 `deliverables/<task>/`）及可选固定 Sumo 操作（`dosplot` / `bandplot`）。
- 支持冻结规范摘要（`recipe/spec.json`）、逐步不可变产物发布（`recipe/steps/<idx>-<step_id>.json`）、汇总与清单（`recipe/summary.json`、`recipe/manifest.json`）、失败后显式 `--resume` 断点复用已完成且哈希匹配的产物，以及独立 `dftw workflow verify [--verify-exports]` 回读校验。

### 2. 三分区工作区下的研究任务看板与哈希链事件流

在 [ADR 0016](0016-user-workspace.md) 的 `runs/<task>/` 下引入任务级看板，与 `logs/workbench.jsonl` 脱敏安全审计日志严格分离：

- `workflow_state.json`：记录配方版本、`spec_sha256`、生命周期状态、执行状态、`visual_reviewed`、待清除判断工位（`pending_gates`）、步骤摘要、导出/Sumo manifest 摘要、已关联的 Slurm `run_id`、审批与审阅记录及事件链尾指针。
- `events.jsonl`：仅追加（append-only）、带连续 `seq`、`prev_event_sha256` 与 `event_sha256` 的单行 JSONL 事件流，支持事后完整性验证。
- `recipe/`：通过 `workspace_layout.publication._publish_bytes_no_replace` 无覆盖发布冻结规范、步骤信封、汇总与清单。
- 所有写盘受 `workspace_registry_lock`、`output_root` 边界、链接拒绝与跨平台目录锚定（Windows 句柄 / POSIX `dir_fd`）保护。

### 3. Skills 职责收束与三层治理承重审查

- `skills/vasp-research-workflow/` 与 `skills/vasp-sumo-plots/` 聚焦于**发现路由、VASP 物理方法论边界（动态指向 `docs/P0_STATUS.md`）、以及判断工位升级条件**，将成熟确定性多步链路路由到 `dftw workflow run/verify`。
- 新增 [治理承重审查规范](../LOAD_BEARING_AUDIT.md) 与自动化 `tests/test_governance_audit.py`，将控制分为 Tier 1（永久执行路径硬闸）、Tier 2（自动化静态/回归护栏）、Tier 3（随模型换代复审收束的散文指南），并强制 `AGENTS.md <= 24 KiB`、模块指南 `<= 8 KiB`、模块表双向一致及 `workflows/` 静态导入隔离。

### 4. 统一审批闸（Policy Seam）与 Durable Pause 状态机

在 `workflows/policy.py` 集中强制状态跃迁与调用者身份（`engine` / `trusted_local_cli` / `trusted_local_human`）：

- 状态集合：`draft`、`pending_approval`、`approved`、`running`、`fetched`、`pending_review`、`archived`、`failed`、`rejected`（其中 `archived`、`rejected` 为终态只读）。
- 事前审批：`require_approval=true` 时任务停在 `pending_approval`；仅受信本机 `dftw workflow approve`（校验冻结 `recipe/spec.json` SHA-256；非 TTY 必须显式提供 `--spec-sha256`，TTY 须输入精确任务名）可将状态推进为 `approved`，执行启动时一次性消费审批。
- 显式判断工位（`pending_review`）：
  - 包含 Sumo 绘图时**必须**挂起 `visual_review` 工位，`visual_reviewed` 保持 `false` 直至受信人工审阅绑定当前 `manifest_sha256` 批准。
  - 执行非 `ok`、存在警告、松弛/静态收敛非理想或 `stage_handoff` 结论非 `match` 时挂起 `diagnosis` 工位。
- 未来只读 MCP 观察面预留契约：若后续需要让模型观察任务板，须另立窄提案，仅允许暴露**只读投影**（状态、阶段、摘要哈希、待办工位），绝不开放 `approve`、`reject`、`run`、`review` 或任何副作用跃迁给模型工具。

新增四个稳定错误码：`WORKFLOW_NOT_FOUND`、`WORKFLOW_STATE_INVALID`、`WORKFLOW_APPROVAL_REQUIRED`（均归入 `INVALID_ERROR_CODES`）以及 `WORKFLOW_VERIFICATION_FAILED`（`status=error`）。

## 备选与理由

- **新建 MCP `workflows` 插件并向模型暴露执行/审批工具**：被否决。既增加插件与工具数量，也违反“副作用与审批闸只属于受信本机入口”的信任边界。
- **从 Agent 对话轨迹全自动编译生产工序**：被否决。科研场景最大的风险是“无报错但物理前提错误”，轨迹自动固化容易把临时权宜之计变成默认规范；仍坚持人工/领域评审 + ADR + 回归验证后再固化。
- **开放自由沙盒 Code Mode 编排工具**：被否决。会削弱固定白名单、强类型 Schema 与可回读审计的既有安全不变量。

## 后果与边界

- **收益**：高频多步流程具备版本化、哈希串联、断点续跑与独立校验能力；安全审计日志（`logs/workbench.jsonl`）与科研任务看板（`runs/<task>/`）各司其职；散文预算与静态隔离成为自动回归约束。
- **边界**：当前仅实现受信本机 CLI 与 Python 包入口，未新增 MCP 只读观察工具；未覆盖 Linux/macOS 实机复测或真实 Sumo 后端联跑 `electronic_bundle`；不自动修改 VASP 原始输入，也不替代 `dftw compute` 的 SSH 提交审批流（通过 `link-run` 离线关联已校验归档）。
