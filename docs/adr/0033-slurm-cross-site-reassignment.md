# ADR 0033 — Slurm 跨站改派（`dftw compute reassign`）

- **状态** Accepted
- **日期** 2026-12-25
- **关联** [Slurm 作业工作流](0013-vasp-compute-jobs.md)、[受控派生输入生成](0029-controlled-derived-input-generation.md)、[只读 MCP 任务板](0030-readonly-mcp-workflow-board.md)、[Slurm 站点运行环境适配](0031-slurm-site-runtime-adaptation.md)

## 背景

在多站点科研计算场景中，已准备或已提交的 Slurm 作业常因队列拥堵、站点维护、超时/OOM 失败或运行环境差异（例如 [ADR 0031](0031-slurm-site-runtime-adaptation.md) 记录的 `站点 A` 与 `站点 B` 间 `mpirun`/`srun`、`env_setup_script`、`stack_limit` 与 `accounting_mode` 差异，以及 [ADR 0029](0029-controlled-derived-input-generation.md) 现场核验到的两站同 `titel` 不同 `sha256` 的 PAW `POTCAR` 库）需要迁移到另一站点，或在同一站点调整资源后重试。

若由人工手工复制计划目录、拼写新命令或原地修改旧计划，会破坏 `plan_sha256` / `config_digest` / `ApprovalRecord` 不可变绑定，且易丢失原作业与新作业的谱系关系或在未核实原作业终态的情况下造成双跑。另一方面，如果向模型开放自动重提或自动 `scancel`，将扩大写权限与误杀远端作业的风险。

## 决定

在**零新增内置插件、零新增 MCP 工具、零 `tools.toml` 变更、零新增 wheel 非 `.py` 运行资源**（保持 12 个内置插件、59 个公开工具、默认 24 个、starter 3 个、37 项 wheel 运行资源）的前提下，在受信本机 `compute_admin/` 与 `dftw compute` CLI 中新增受控改派入口 `dftw compute reassign`：

### 1. 信任边界与不变量

- **受信本机 CLI 专属**：`dftw compute reassign` 绝不注册为模型可见工具。
- **绝不自动提交、绝不自动 `scancel`**：改派只生成全新的未批准计划（全新 `run_id`、`state="planned"`、`approval_required=true`），必须走既有交互式 `dftw compute approve <new_run_id>` 后方可 `submit`。
- **原作业严格不可变**：源 `plans/<source_run_id>/`、`results/<source_run_id>/` 与源 `jobs` / `approvals` 账本行保持原样，绝不覆盖或删除。
- **自由文本 `--reason` 保密隔离**：仅写入本机私有 `compute_jobs.sqlite3`（及受信 CLI 返回与 `approval_preview` stderr），**绝不写入 `plan.json`**，也**绝不投影到模型可见的 `compute_jobs.status`**。

### 2. 支持范围（schema `1.0`–`3.0` 与 `4.0`）与源计划解耦

- 仅通过 `load_plan` 读取并校验冻结的源计划字节与脚本哈希，**不依赖当前 `compute.toml` 中是否仍保留或未改动源站点**；仅对目标站点执行当前 `compute.toml` 校验、`config_digest` / `derived_config_digest` 绑定与 ADR 0031 目标运行环境脚本渲染。
- **标准计划（schema `1.0`–`3.0`）**：沿用源 `input_set_id` 或通过 `--input-set` 显式改绑到目标站点已登记输入集；允许通过 `--result-set` 与资源参数（`--nodes` / `--mpi-ranks` / `--threads-per-rank` / `--memory-mib-per-node` / `--walltime-min`）覆盖并在目标站点资源限额内重校验。拒绝传入 `--potcar-library` 或 `--check-potcar`。
- **派生输入计划（schema `4.0`，ADR 0029）**：沿用源 `derived_input.potcar_library_id` 或通过 `--potcar-library` 显式改绑到目标站点势库别名；在任何 SSH 预检或写盘前先调用 `_read_verified_derived_inputs` 重新核验归档 `input_manifest_sha256`、`INCAR`/`POSCAR`/`KPOINTS` SHA-256、链接自由与本地零 `POTCAR`。拒绝传入 `--input-set`。

### 3. 源状态 Fail-Closed 门禁与无操作阻断

从本机只读账本解析源作业状态（`jobs` 表优先；若无 `jobs` 行但存在 `approvals` 行，已消费为 `unknown`、未消费为 `approved`；均无则为 `planned`），并核对 `jobs.profile_id == source_plan.profile_id`：

| 源状态 | 默认行为 | `--allow-active-source` |
|---|---|---|
| `planned`、`approved`、`failed` | 允许改派 | 允许改派 |
| `submitting`、`submitted`、`queued`、`running`、`unknown` | **拒绝**（`ARGUMENT_INVALID`，`details.requires_flag="--allow-active-source"`） | 允许改派；记录 `allow_active_source=true` 并输出告警提示原作业未被自动取消 |
| `completed` | **拒绝**（`ARGUMENT_INVALID`） | **仍拒绝**（已完成作业不改派） |

- 阻断无意义同站重复创建：当目标站点与源站点相同、源状态为 `planned`/`approved` 且输入别名、资源、`result_set` 与 `config_digest` 均未变化时，拒绝改派（`ARGUMENT_INVALID`）。

### 4. 可选只读远端预检（默认完全离线）

复用既有 `ComputeService.check` 与 `ComputeService.check_potcar`（**零新增 SSH 远端脚本**），默认不发起任何网络连接：

- **`--check-site`**：调用 `check(target_profile_id, None if is_derived else target_input_id)`；任一检查项不为 `ok` 则以 `COMPUTE_RESULT_INVALID`（`details.failed_checks`）中止，不写盘、不写账本。
- **`--check-potcar`（仅 schema `4.0`）**：对 `ordered_potcar_sequence` 保序去重后调用 `check_potcar(target_profile_id, resolved_potcar_lib, unique_aliases)`；库或任一别名校验失败则以 `COMPUTE_RESULT_INVALID`（`details.failed_aliases`）中止，不写盘、不写账本。若源提交回执记录了 `potcar_metadata.segments`，自动比对每个别名的 `titel` 与 `sha256`，存在差异时附加非阻断提示告警（提醒用户确认跨站赝势库一致性）。

### 5. 向后兼容的数据契约与模型只读谱系

- **`ComputePlan.reassigned_from: ReassignmentLineage | None = None`**：仅在改派计划中序列化（非改派计划通过 `_serialize_plan` 省略该键，确保既有 schema `1.0`–`4.0` 计划字节与 `plan_sha256` 100% 不变）；改派计划强制 `source_run_id != run_id`，并将 `reassigned_from` 纳入新 `plan_sha256` 与 `ApprovalRecord`。
- **本地 SQLite `reassignments` 表**：在可写 `ComputeLedger` 初始化时建表 `reassignments` 与索引 `idx_reassignments_source`，记录 `new_run_id`、`source_run_id`、`source_profile_id`、`target_profile_id`、`source_state`、`allow_active_source`、可选受限 `reason`（≤ 200 字符、拒绝控制字符）与 `created_at`。若记录账本失败，仅在字节完全匹配时回滚新建计划目录与文件。所有 `read_only=True` 查询先探测 `sqlite_master`，对不含该表的旧版账本直接返回 `None`/`[]` 且零写入、零迁移。
- **`compute_jobs.status` 只读谱系投影**：新增 `reassigned_from`（来自 `plan.reassigned_from`）与 `reassigned_to`（来自只读 `reassignments` 列表，每项仅含 `run_id`、`profile_id`、`source_state`、`allow_active_source`、`reassigned_at`），严禁投影 `reason` 或主机/路径信息，并核对账本 `reassignments` 与 `plan.reassigned_from` 一致性（不一致返回 `COMPUTE_PLAN_CHANGED`）。
- **`approval_preview` 审阅提示**：交互批准改派作业时在 stderr 展示来源作业、`source_state`、可选本地 `reassignment_reason` 以及 `allow_active_source=true` 时的未自动取消告警。

## 备选方案与取舍

- **无人值守自动重提与自动 `scancel`**：被否决。自动重提易在记账短暂不可用或跨站势库不一致时制造静默双跑；自动 `scancel` 扩大了破坏远端作业的风险。
- **原地修改源 `plan.json`**：被否决。破坏不可变批准与历史审计哈希链。
- **新增 `compute_jobs.reassign` MCP 工具**：被否决。改派涉及目标站点绑定、资源覆盖与可选 SSH 预检，属于受信本机编排动作。
- **新增远端 `scancel` SSH 脚本**：被否决。本决策聚焦安全改派与谱系绑定，如确需远程取消应另立 ADR 单独审定。

## 验证与后果

- **收益**：在零新增插件、工具和 SSH 脚本下打通跨站（含不同 ADR 0031 运行环境及不同 PAW 势库）与同站调参重试的受控改派闭环，保持不可变审计链与 100% 向后兼容。
- **边界**：当前以 macOS arm64 离线模拟、CLI 子进程与本地 POSIX shell（零真实网络）完成验证；尚未在两台真实远程 Slurm 集群之间执行实机跨站改派联调，也未在 Windows/Linux 复跑。验证结果统一维护于 [P0_STATUS](../P0_STATUS.md)。

关联文档：[作业工作流](../COMPUTE_JOBS.md) · [CLI 参考](../CLI.md) · [数据契约](../DATA_SCHEMA.md) · [当前状态](../P0_STATUS.md)
