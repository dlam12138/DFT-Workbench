# ADR 0031 — Slurm 站点运行环境适配（mpirun、环境脚本、栈限制与 scontrol/marker 终态查询）

- **状态** Accepted
- **日期** 2026-12-23
- **关联** [Slurm 作业工作流](0013-vasp-compute-jobs.md)、[跨平台本机宿主](0026-cross-platform-local-host.md)、[受控派生输入生成](0029-controlled-derived-input-generation.md)

## 背景

2026-12-23 对两台真实科研 Slurm 工作站（`站点 A`：Slurm `22.05.5`、`站点 B`：Slurm `24.11.6`）执行只读 SSH 排查后确认，两台站点均满足以下实际部署特征，导致既有固定 `srun --exact` + `sacct` 模板无法直接执行或完成终态核验：

1. **依赖 Intel oneAPI 环境初始化与 `mpirun`**：两站 `vasp_std` 均动态链接 Intel MKL / compiler 运行库，未加载 `setvars.sh` 时 `ldd` 报告 6 项共享库 `not found`；且 `setvars.sh` 在 `set -euo pipefail` 下直接 `source` 返回退出码 `1`，须在 `set +u` 与 `unset SETVARS_COMPLETED` 下加载后恢复 `set -u`。此外 `站点 A` 的 `srun --mpi=list` 无 `pmix` 插件且无 `libpmi2.so`，须以 `mpirun -np <N>` 启动 Intel MPI；两站参考提交脚本亦均显式提高进程栈软限制（`ulimit -S -s`）。
2. **关闭 `slurmdbd` 记账**：两站 `AccountingStorageType=(null)`、`JobCompType=(null)`、`MinJobAge=300 sec`，`sacct` 直接退出 `1`（`Slurm accounting storage is disabled`），仅提供 `squeue` 与 `scontrol`（支持 `--local`、`-M`/`--cluster`、`-o`/`--oneliner`）。
3. **内存请求参数兼容**：两站分区均采用 `select/cons_tres` + `CR_CORE_MEMORY` 且 `DefMemPerNode=UNLIMITED`、`MaxMemPerNode=UNLIMITED`，`#SBATCH --mem=<M>M` 可继续保留，无需改动模型可见 `tools.toml` Schema。

仅靠远端 wrapper 无法解决 `站点 A` 缺少 `srun` PMI/PMIx 支持，也无法绕过两站禁用 `sacct` 的问题。因此需要扩展受信本机 `compute.toml` 与固定远端脚本契约，同时不破坏任何现有默认站点的脚本字节、配置摘要或模型安全边界。

## 决定

在受信本机 `compute.toml` 的 `ComputeProfile` 上新增 4 个可选字段（零新增插件、零 `tools.toml` 变更），默认行为保持与既有实现逐字节一致：

1. **`mpi_launcher: Literal["srun", "mpirun"] = "srun"`**
   - `srun`（默认）：继续生成 `srun --ntasks=... --cpus-per-task=... --exact "<vasp_executable>"`。
   - `mpirun`：生成 `mpirun -np <mpi_ranks> "<vasp_executable>"`；预检项由 `srun` 切换为 `mpirun`（若配置了 `env_setup_script`，则在隔离 `/bin/bash -c` 中 `set +u; unset SETVARS_COMPLETED; . "$1" >/dev/null 2>&1` 后检查 `command -v mpirun`，且先验证脚本不是符号链接）。
2. **`env_setup_script: str | None = None`**
   - 须通过严格远端规范绝对 POSIX 路径校验（无空格、元字符、`..`）。
   - `render_script` 在 `set -euo pipefail` 和 `export OMP_NUM_THREADS=...` 后插入 `dftw_run_dir=$PWD`、`set +u`、`unset SETVARS_COMPLETED`、`source "<env_setup_script>"`、`set -u`、`cd "$dftw_run_dir"`。
   - 预检新增 `env_setup_script` 可读普通非符号链接文件检查。
   - 属于私密站点路径，`public_profile` 绝不投影给模型，`slurm_preview` 清单亦禁止记录 `env_setup_script`。
3. **`stack_limit: Literal["unlimited"] | int | None = None`**
   - `mode="before"` 严格校验仅接受 `None`、`"unlimited"` 或严格 `int`（拒绝 `bool`、数字字符串及浮点数），范围限定为 `8192..67108864` KiB。
   - 非 `None` 时在启动 VASP 前输出 `ulimit -S -s <value>`。
4. **`accounting_mode: Literal["sacct", "scontrol_marker"] = "sacct"`**
   - `sacct`（默认）：完全保留既有 `sacct` 预检项、状态查询与 `source=accounting` 严格契约；在 `sacct` 模式下拒绝 `source=scontrol` 或 `source=marker`。
   - `scontrol_marker`：预检由 `accounting_query` 切换为 `scontrol`（检查 `command -v scontrol`）；生成的作业脚本在执行 VASP 后捕获退出码并原子写入 `dftw.exit`（`.dftw.exit.tmp` → `mv`）：
     ```text
     DFTW-SLURM-EXIT-1
     run_id=<32hex>
     job_id=<SLURM_JOB_ID>
     exit_code=<rc>:0
     ```
     远端 `_STATUS_REMOTE` 沿用既有 `squeue` 活跃检查；当队列无活跃记录或已终态时：
     1. 调用 `scontrol --local`（或绑定集群的 `--cluster=<cluster>`，注意单数形式）`show job -o <job_id>`，以 POSIX `awk` 严格提取单行且无 `|` 的 `JobId`/`UserId`/`JobName`/`JobState`/`ExitCode`，匹配 `me` 与 `dftw-<run_id>`；若非终态返回 `source=queue`；若为终态，在存在 `dftw.exit` 时先严格校验该标记（拒绝符号链接、超长、缺行、篡改或身份不匹配），且若 `scontrol` 报 `COMPLETED 0:0` 而 `dftw.exit` 报非 `0:0` 则判 `source=ambiguous`（fail-closed）；否则返回 `source=scontrol`。
     2. 若 `scontrol` 已过 `MinJobAge` 清除记录，则读取并严格校验 `dftw.exit`：`0:0` 映射 `COMPLETED`，非 `0:0` 映射 `FAILED`，返回 `source=marker`。
     3. 若 `scontrol` 无记录且无 `dftw.exit`（例如作业被 OOM/TIMEOUT/CANCELLED 终止且超过 `MinJobAge` 未写出标记），返回 `source=none`（保持 `unknown` 待人工核实，不臆测完成或失败）。

### 向后兼容与摘要绑定

- `profile_snapshot()` 与 `derived_profile_snapshot()` 仅在 4 项运行环境字段**偏离默认值**时才写入快照字典；因此既有默认站点的 `config_digest`、`derived_config_digest` 及 `render_script` 字节保持 100% 不变。
- 任一非默认字段均纳入 `config_digest` / `derived_config_digest` 与审批绑定。
- 桌面设置窗口 `dftw compute settings` 新增「运行环境」标签页以表单管理上述 4 项字段；`mpi_launcher="srun"` 与 `accounting_mode="sacct"` 在未偏离默认值时不写入 `compute.toml`。

## 备选方案与取舍

- **拒绝任意自由 shell 片段（`pre_run_script` / `launch_command`）**：任意模板文本会削弱固定脚本可审阅性与批准绑定安全性；改为 4 个强类型、有界枚举/路径/整数字段。
- **拒绝放宽默认 `sacct` 模式**：启用了 `slurmdbd` 的站点仍以权威 `sacct` 主作业记录为准，绝不自动回退到用户可写的 `dftw.exit` 标记。
- **拒绝从 VASP `OUTCAR` 推断作业调度终态**：作业调度完成与科学收敛严格分离，未取得 `scontrol` 或合法 `dftw.exit` 时宁可保留 `unknown`。
- **拒绝取消 `#SBATCH --mem`**：实测两台目标站点均支持 `--mem=<M>M`，无需改动 `tools.toml` 公共参数契约。

## 验证与后续范围

- 本 ADR 对应实现须通过：配置/摘要兼容性与 `render_script` 单测、`SlurmSSH` 协议与默认模式拒收测试、本地 POSIX shell 对 `_CHECK_REMOTE`/`_STATUS_REMOTE`/`render_script` 端到端模拟（含 `set +u`、符号链接拒收、`scontrol` 与 `dftw.exit` 冲突、`MinJobAge` 清除及缺标记保持 `unknown`）、Tk 设置窗口与 `derived_inputs` 预览脱敏测试。
- 真实 `站点 A` 与 `站点 B` 的 `compute.toml` 改写及现场作业提交/同步/取回验收须经用户确认后单独执行，结果按实回填 [P0_STATUS](../P0_STATUS.md)。

关联文档：[作业配置与使用](../COMPUTE_JOBS.md) · [数据契约](../DATA_SCHEMA.md) · [安全模型](../SECURITY.md) · [当前状态](../P0_STATUS.md)
