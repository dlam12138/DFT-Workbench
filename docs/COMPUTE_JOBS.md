# 通过 SSH 运行 Slurm 上的 VASP 作业
[← README](../README.md) · [简体中文说明](README.zh-CN.md) · [CLI 参考](CLI.md) · [公共 API](API.md) · [当前验证范围](P0_STATUS.md)

| 项 | 内容 |
|---|---|
| 本机与站点 | 本机 Workbench 支持原生 Windows、Linux 与 macOS；Slurm 站点使用 POSIX/Bash，经本机 OpenSSH 连接 |
| 流程 | 配置与输入 → 只读检查 → 准备计划 → 逐作业批准 → 提交、同步、取回 → VASP 分析与数据导出 |
| 结果依据 | 作业状态、文件校验和科学收敛分别检查；作业完成不等同于科学收敛 |

本流程面向已经安装 VASP 和 Slurm 的计算服务器。用户登记服务器和资源上限，Agent 按配置生成脚本，作业获批后由本机 `dftw compute` 命令提交、查询和取回结果。[架构决定](adr/0013-vasp-compute-jobs.md)

## 流程概览

```mermaid
flowchart LR
    settings["dftw compute settings / init"] --> check["dftw compute check"]
    check --> prepare["compute_jobs.prepare"]
    prepare --> approve["dftw compute approve"]
    approve --> submit["dftw compute submit"]
    submit --> sync["dftw compute sync / watch"]
    sync --> fetch["dftw compute fetch"]
    fetch --> analysis["vasp.* & data_export.*"]
    fetch --> scan["dftw compute analyze-scan"]
```

## 1. 配置服务器与输入

> [!NOTE]
> 本机客户端支持原生 Windows、Linux 与 macOS；远端站点仍使用 POSIX/Bash 脚本，经本机 OpenSSH 连接。本机入口在读写配置前检查平台，其他不受支持操作系统以 `PLATFORM_UNSUPPORTED` 退出。[ADR 0026](adr/0026-cross-platform-local-host.md)（取代 [ADR 0014](adr/0014-windows-host-only.md)）

在本机桌面打开服务器设置。CLI 和 MCP 使用同一个 Workbench home。使用了自定义 home 时，把 `--home` 放在 `compute` 前面。

```powershell
dftw compute settings
```

1. 在「SSH 连接」填写站点别名、地址、端口和用户名，用「浏览」选择本机主机公钥文件及 SSH 身份文件。登录使用 SSH 公钥认证。
2. 在「作业与输入」填写 Slurm 分区、远端目录和 VASP 程序路径。已有准备好的输入时，可添加输入集合。「资源限额」预填 Workbench 的默认值，可以按站点额度调整。
3. 点击「保存站点」。已有站点可在上方下拉列表中选择。点击「只读预检」查看站点状态。选中某项输入集合时，结果也包含该集合的检查。站点只有一项输入集合时，预检会自动包含该集合。

图形窗口需要 Python 的 Tk 支持和桌面会话。无桌面环境时，可用 `dftw compute init` 创建模板并编辑 `[profiles.<别名>]` 和 `[profiles.<别名>.input_sets]`。两种方式都使用 Workbench home 中的 `compute.toml`。同一个 home 由 `--home`、`DFTW_HOME` 或操作系统默认目录（Windows `%APPDATA%\dft-workbench`、macOS `~/Library/Application Support/dft-workbench`、Linux `$XDG_CONFIG_HOME/dft-workbench` 或 `~/.config/dft-workbench`）选择。保存使用 `msvcrt`（Windows）或 `fcntl.flock`（POSIX）非阻塞锁并在同一锁文件上核对设置 revision；检测到外部修改时要求重新载入，不静默覆盖。用设置窗口保存时，TOML 会重新排版，手写注释会省略。

| 配置 | 填写内容 |
|---|---|
| `host`, `port`, `user` | 登录节点的 IP 或域名、SSH 端口和用户名 |
| `known_hosts`, `identity_file` | 包含已核验主机公钥的本机 `known_hosts` 文件绝对路径，以及可选的本机身份文件绝对路径。使用本机 SSH agent 时，`identity_file` 可指向与已加载密钥匹配的公钥文件 |
| `remote_run_root` | 用户可写的现有服务器目录，用于独占创建每个作业的工作目录 |
| `partition`, `account`, `vasp_executable` | Slurm 分区、站点要求的计费账户，以及能在站点通过 `srun` 执行的 VASP 程序绝对路径 |
| `max_nodes`, `max_mpi_ranks`, `max_threads_per_rank`, `max_memory_mib_per_node`, `max_walltime_min` | 按站点额度设置每个作业可请求的资源上限 |
| `timeout_seconds`, `max_result_mib` | 每次 SSH 操作的超时和单个作业的取回总量上限。每个文件最多 512 MiB |
| `input_sets` | 给已准备的输入目录起别名。该目录位于服务器，提供 `INCAR`、`POSCAR`、`KPOINTS` 和有权使用的 `POTCAR` |
| `potcar_libraries` | 可选（[ADR 0029](adr/0029-controlled-derived-input-generation.md)）：给站端 PAW 势库根目录起别名（最多 32 个），目录内按 `<alias>/POTCAR` 存放，须与 `remote_run_root` 物理分离 |
| `mpi_launcher` | 可选（[ADR 0031](adr/0031-slurm-site-runtime-adaptation.md)）：`srun`（默认）或 `mpirun`。Intel MPI 等无法走 `srun` PMI/PMIx 的站点设为 `mpirun` |
| `env_setup_script` | 可选（[ADR 0031](adr/0031-slurm-site-runtime-adaptation.md)）：服务器上的环境初始化脚本绝对 POSIX 路径（如 `/opt/intel/oneapi/setvars.sh`，无空格），脚本将在 `set +u` 且 `unset SETVARS_COMPLETED` 下加载后恢复 `set -u` |
| `stack_limit` | 可选（[ADR 0031](adr/0031-slurm-site-runtime-adaptation.md)）：进程栈软限制，留空沿用站点默认，可填 `"unlimited"` 或 `8192`–`67108864` 的整数 KiB（例如 `102400`） |
| `accounting_mode` | 可选（[ADR 0031](adr/0031-slurm-site-runtime-adaptation.md)）：`sacct`（默认）或 `scontrol_marker`。关闭 `slurmdbd` 记账的站点设为 `scontrol_marker` |

使用站点提供的主机公钥核对 known_hosts，非默认端口对应条目使用 `[host]:port`。本机使用 OpenSSH 公钥认证，登录节点和计算节点应能访问配置中的作业根与输入。站点提供兼容的 `sbatch`、`squeue`、`sacct`、`srun`、Bash 和 `sha256sum`。作业结束需要可查询的 Slurm 记账记录。VASP 所需的 MPI、模块和动态库由站点的启动环境提供。[OpenSSH 配置手册](https://man.openbsd.org/ssh_config.5) · [Slurm MPI 指南](https://slurm.schedmd.com/mpi_guide.html)

将配置和身份文件放在受信的本机目录。为作业根与已备输入指定彼此分离的真实目录，服务器上用 `pwd -P` 查看绝对路径。配置只引用认证文件及站点输入位置。计划绑定输入目录的配置值，批准后应保持该目录的输入以及站端势文件版本稳定，直至作业完成。

## 2. 检查站点并请 Agent 准备作业

填写配置后，可从本机终端经 SSH 检查指定站点。第一个命令可在登记输入集合前运行，返回九项站点检查。第二个命令额外检查指定输入集合。将 `example` 和 `static` 替换为 `compute.toml` 中的别名。

```powershell
dftw --json compute check example
dftw --json compute check example static
```

检查使用已配置的 SSH 主机密钥与非交互认证。一次连接返回登录节点的观察结果。可在准备计划和启用插件前运行，无需作业号。

本机离线诊断使用 `dftw setup check --component compute --profile example`。它通过本地 `ssh-keygen -F` 查找已登记的 known_hosts 项。站点没有已登记输入时，离线诊断返回 `no_input_sets_configured` 警告。

| 检查项 | `ok` 的含义 |
|---|---|
| `run_root` | 作业根是真实目录，登录账户可以进入且具有写权限 |
| `input_dir`、`INCAR`、`POSCAR`、`KPOINTS`、`POTCAR` | 输入目录可进入且为真实路径，四个文件均为可读普通文件。只检查文件类型和权限，输入目录检查失败时文件项为 `skipped` |
| `vasp_executable`、`bash` | 配置的 VASP 程序和 `/bin/bash` 在登录节点均可执行 |
| `env_setup_script` | 仅在配置了 `env_setup_script` 时出现；脚本为可读的普通非符号链接文件 |
| `sha256sum`、`sbatch`、`srun` / `mpirun` | 登录环境可找到这些命令；`mpi_launcher="mpirun"` 时检查 `mpirun`（有 `env_setup_script` 时在加载该脚本后探测） |
| `partition_up` | `sinfo` 报告配置的分区处于 `up` |
| `queue_query`、`accounting_query` / `scontrol` | `squeue` 对当前登录用户的本集群查询成功返回；默认 `accounting_mode="sacct"` 检查 `sacct`，`accounting_mode="scontrol_marker"` 检查 `scontrol` 可用 |

> [!NOTE]
> `accounting_mode="scontrol_marker"` 适用于关闭 `slurmdbd` 记账的站点：生成的作业脚本在执行 VASP 后原子写入 `dftw.exit` 退出标记；`sync` 先查 `squeue`，再查 `scontrol show job -o`（记录仍在 `MinJobAge` 内时核对身份与终态，若与 `dftw.exit` 矛盾则判 `ambiguous`），记录被清除后仅采信通过严格格式和身份校验的 `dftw.exit`。若作业被 `OOM`/`TIMEOUT`/`CANCELLED` 强杀且超过 `MinJobAge` 后无标记，状态保持 `unknown` 待人工核实。[ADR 0031](adr/0031-slurm-site-runtime-adaptation.md)

检查过程只查询路径、权限和 Slurm。作业批准和提交仍按第 3 节执行。账户与分区的提交权限、实际资源额度、写盘、计算节点的挂载及 VASP/MPI 环境需要用获批的现场作业验证。[Slurm 分区](https://slurm.schedmd.com/sinfo.html) · [队列](https://slurm.schedmd.com/squeue.html) · [记账](https://slurm.schedmd.com/sacct.html)

用 `dftw plugins enable compute_jobs` 启用作业准备功能。在 Agent 的 MCP 会话中使用 `compute_jobs_profiles`、`compute_jobs_prepare` 和 `compute_jobs_status`。工具列表在插件配置更新后由宿主重新加载。CLI 使用同一套准备工具。调用示例中的别名和资源按实际配置填写。

```powershell
dftw --json call compute_jobs.profiles
dftw --json call compute_jobs.prepare --params '{"profile_id":"example","input_set_id":"static","nodes":1,"mpi_ranks":8,"threads_per_rank":1,"memory_mib_per_node":8192,"walltime_min":30}'
```

`prepare` 离线生成本地作业号，并返回 `script_path`、`plan_path`、`result_set` 和 `result_files`。两个文件位于 `security.output_root/compute_jobs/plans/<run_id>/`。MPI 进程数是作业总数，内存按每节点 MiB 配置，运行时限用分钟。查看脚本及计划中的资源、输入和站点配置绑定后再批准。

准备 DOS 作业时，在相同的 `prepare` JSON 参数中加入 `"result_set":"dos"`。默认值 `basic` 取回七个基础文件，`dos` 在其后增加 `DOSCAR`。请使用会生成可分析 DOSCAR 的站端输入集合。该选项只选择取回文件，运行脚本与 VASP 输入保持原样。批准预览列出文件，计划哈希绑定这份文件清单。

需要能带文件时，使用 `result_set="band"`。该集合采用 schema `3.0`，在七个基础文件后追加 `EIGENVAL` 和 `PROCAR`，共九个固定文件。两个新增文件各自沿用 512 MiB 单文件上限，并受站点取回总量上限约束；该选项只控制允许取回的结果，不改写 VASP 输入或脚本。

```powershell
dftw --json call compute_jobs.prepare --params '{"profile_id":"example","input_set_id":"static","nodes":1,"mpi_ranks":8,"threads_per_rank":1,"memory_mib_per_node":8192,"walltime_min":30,"result_set":"band"}'
```

### 从已归档 `derived_inputs` 工序批量准备（schema 4.0）

当已通过 `dftw workflow review --gate input_review` 归档 [ADR 0029](adr/0029-controlled-derived-input-generation.md) 的 `derived_inputs` 任务后，可先做只读站端势库核验，再批量生成 schema `4.0` 计划（逐作业仍须 `dftw compute approve` 后提交，提交时在站端按 `ordered_potcar_sequence` 装配 `POTCAR` 并仅回传元数据与哈希）：

```powershell
dftw --json compute check-potcar example paw_pbe --alias Ga_d --alias As
dftw --json compute prepare-derived research --task gaas-encut --profile example --potcar-library paw_pbe `
  --nodes 1 --mpi-ranks 8 --threads-per-rank 1 --memory-mib-per-node 8192 --walltime-min 30 --result-set basic
```

## 3. 批准、提交并跟踪

在本机交互终端审阅计划并键入完整作业号来批准。把命令中的 `RUN_ID` 替换为准备步骤返回的 `run_id`。

```powershell
dftw compute approve RUN_ID
dftw --json compute submit RUN_ID
dftw --json compute sync RUN_ID
dftw --json call compute_jobs.status --params '{"run_id":"RUN_ID"}'
```

Agent 在宿主允许执行受信本机命令时，可用相同的 `submit`、`sync` 和 `watch` 入口管理已批准的作业。批准绑定当前计划、脚本与站点配置。`status` 读取最近保存的本地观测。`sync` 按提交回执中的集群查询，回执省略集群时查询登录节点所在集群。回执丢失或提交进程中断时先运行 `sync` 对账。正式回执缺失时可从完整的临时回执恢复，查询过程保持只读，提交次数仍为一次。结果待核实时可用本地作业号对应的 `dftw-<run_id>` 作业名在集群侧核对。[Slurm 队列查询](https://slurm.schedmd.com/squeue.html) · [Slurm 记账查询](https://slurm.schedmd.com/sacct.html)

### 长时间排队

`sync` 匹配到唯一一条 `PENDING` 队列记录时，会显示排队原因、从提交和进入可调度状态算起的等待时间，以及 Slurm 当时的预计开跑时间。JSON 的 `queue` 对象还列出提交、可调度及预计开跑的 UTC 时间。估时会随队列和回填调度变化，缺失时显示为不可用。可保存当次 JSON，供后续查询对照。[队列字段](DATA_SCHEMA.md#vasp-作业与-slurm-观测) · [Slurm 回填调度](https://slurm.schedmd.com/sched_config.html)

用 `watch` 在本机前台跟踪当前 home 中的 1–20 个已提交作业。传入同一批收敛扫描的多个 Workbench 作业号，可以让每个计算点在确认终态后分别取回。带 `--fetch` 时按原计划取回成功结果或失败诊断。

```powershell
dftw compute watch RUN_ID --fetch
dftw compute watch RUN_ID_A RUN_ID_B --fetch
```

默认立即开始第一轮，此后每轮结束等候 300 秒，跟踪窗口为 24 小时。用 `--interval-seconds` 调整间隔（至少 60 秒），用 `--timeout-minutes` 调整跟踪窗口（1–10080 分钟）。各作业共享跟踪窗口，在每轮内按参数顺序处理。查询遇到 `COMPUTE_SSH_FAILED` 或 `COMPUTE_STATUS_UNAVAILABLE` 时按剩余时间最多重试两次，其余作业可在当前轮继续。

确认某个作业的终态后，`--fetch` 随即为该作业取回。取回遇到 `COMPUTE_SSH_FAILED` 时，可在剩余窗口内独立重试两次。每次重试复核账本终态和批准，校验并复用已发布结果，或在新的暂存目录重新下载。遇到 `COMPUTE_RESULT_INVALID` 等校验错误时记录该作业的失败并继续跟踪其余作业。跟踪窗口限制新查询和重试的发起时间，进行中的 SSH 查询和结果传输沿用各自的站点超时。尚未轮到查询的作业在窗口结束时返回 `timeout`，其 `observation` 为 `null`。

在一次跟踪中，每个作业可调度等待满 2 小时和 24 小时各触发一次提醒。该作业首次查询已达 24 小时时直接报告 24 小时提醒。窗口到期或按 Ctrl+C 后，可用原作业号继续。跨站改派需要先核实原作业终态，再走新作业的批准流程。[CLI 参数](CLI.md#slurm-计算作业) · [JSON 字段](DATA_SCHEMA.md#vasp-作业与-slurm-观测)

1. **提交前核对站点和资源。** 按计算需要选择时限和资源。在支持的站点，可通过 `sbatch --test-only` 校验脚本并获取当时估时。该选项只做预检。[Slurm 提交手册](https://slurm.schedmd.com/sbatch.html#OPT_test-only)
2. **排队时按原因复查。** 遵循站点的查询频率要求。短测试可以在可调度满 2 小时后查看原因，满 24 小时后复核是否继续等候。`Priority` 可核对当前分区和优先级，站点支持时可用 `sprio --jobs=JOB_ID` 查看优先级构成。`Resources` 或配额原因可复核资源请求和站点额度。依赖、预留或暂停原因应先核对对应条件。[排队原因](https://slurm.schedmd.com/job_reason_codes.html) · [优先级查询](https://slurm.schedmd.com/sprio.html) · [查询频率](https://slurm.schedmd.com/squeue.html#SECTION_PERFORMANCE)
3. **换站前确认原作业已终止。** 先用原回执核对终态，遇到记录缺失或站点记账不可用时保留待核实状态。确认后核对新站输入、程序版本和资源，再使用 `dftw compute reassign` 为新作业准备计划并重新批准。Workbench 取回仍以匹配的 Slurm 记账终态为准。[批准与取回契约](adr/0013-vasp-compute-jobs.md)

### 跨站改派与本地谱系（ADR 0033）

需要把未提交、已失败（例如 `TIMEOUT`/`NODE_FAIL`）或经人工确认需迁移的作业改派到另一站点（或同站调整资源重试）时，使用受信本机 CLI `dftw compute reassign`。命令只生成全新 `run_id` 的**未批准**计划并写入本地 `reassignments` 谱系，**绝不自动提交、绝不自动 `scancel`，也不修改或删除原计划与账本行**：

```bash
# 标准计划（schema 1.0–3.0）：默认离线重绑定到目标站点，可覆盖资源与 result_set，可选 --check-site
dftw compute reassign SOURCE_RUN_ID --to-profile site_b --input-set static_b \
  --walltime-min 120 --result-set dos --reason "queue timeout on site_a" --check-site

# 派生输入计划（schema 4.0）：重新核验归档 INCAR/POSCAR/KPOINTS 与零本地 POTCAR，可选 --check-potcar
dftw compute reassign SOURCE_RUN_ID --to-profile site_b --potcar-library paw_pbe_b \
  --check-potcar --reason "migrate to site_b"

# 接着按正常流程人工审阅并批准新作业
dftw compute approve NEW_RUN_ID
```

- **源状态门禁**：`planned`、`approved`、`failed` 默认允许；`submitting`、`submitted`、`queued`、`running`、`unknown` 默认拒绝，仅在显式加 `--allow-active-source` 时放行并输出告警（原作业不会被自动取消，须自行核实或取消以免双跑）；`completed` 始终拒绝。同站未提交且参数、`config_digest` 均未变化的无操作重复改派会被拒绝。
- **可选远端预检**：默认完全离线；传入 `--check-site` 或 `--check-potcar`（仅 schema `4.0`）时复用既有只读预检，任一项失败则中止且不创建新计划或账本行。源回执含 `potcar_metadata` 时，跨站 `titel` 或 `sha256` 差异会给出非阻断提示告警。
- **隐私与谱系**：`--reason`（≤ 200 个可打印字符）仅保存在本机私有 `compute_jobs.sqlite3`、受信 CLI 返回及 `approve` 预览 stderr，绝不写入 `plan.json` 或模型可见的 `compute_jobs.status`。源计划与当前 `compute.toml` 解耦，即使原站点已移除或修改仍可改派到有效目标站点。[ADR 0033](adr/0033-slurm-cross-site-reassignment.md)

## 4. 取回结果并检查收敛

在 `sync` 确认作业终态后用 `fetch` 取回文件。

> [!IMPORTANT]
> 原始 VASP 计算目录保持只读。`fetch` 不覆盖或删除已存在的目标目录：先按作业身份、计划、配置和清单验证；验证失败返回 `COMPUTE_RESULT_INVALID`，需人工核对后再处理。

```powershell
dftw --json compute fetch RUN_ID
```

文件传输中断后可用原作业号重试 `fetch`。下载内容先写入独占 staging，校验通过后用同卷 `os.rename` 一次性发布目录。若目标目录已存在，`fetch` 全程不覆盖、不删除：先按作业身份、计划、配置和清单重新校验已有目录，校验通过则复用该目录并返回摘要、同步本地结果状态；缺少可验证清单、身份不匹配或文件校验失败时返回 `COMPUTE_RESULT_INVALID`，链接路径按路径守卫拒绝。无效目录需先人工核对并移存，再用同一作业号取回。

取回目录为 `security.output_root/compute_jobs/results/<run_id>/`。默认取回 `INCAR`、`POSCAR`、`KPOINTS`、`CONTCAR`、`OUTCAR`、`OSZICAR`、`vasprun.xml`。批准的 DOS 计划还会在这七个文件之后尝试取回 `DOSCAR`，并采用同样的单文件和总量限制。清单记录作业身份、文件大小及 SHA-256。`missing_files` 记录服务器上缺失的文件，`unfetched_files` 记录取回额度耗尽后尚未检查的文件。将 `compute_jobs/results` 作为本地只读结果来源登记为一个 Workspace。分析命令用 `run_id` 指定计算子目录。

```powershell
dftw workspace add --name slurm-results --id slurm-results --path 'E:\your-output\compute_jobs\results'
dftw --json call vasp.inspect_calculation --params '{"workspace_id":"slurm-results","calculation_path":"RUN_ID"}'
dftw --json call vasp.check_convergence --params '{"workspace_id":"slurm-results","calculation_path":"RUN_ID"}'
```

若 DOS 计划取回了 `DOSCAR`，并包含解析所需的执行参数证据，可在上述工作区导出总 DOS。启用 `electronic_structure` 和 `data_export`，将 `RUN_ID` 替换为 Workbench 的本地作业号，将校验命令中的文件名替换为导出结果返回的 manifest 路径。

```powershell
dftw --json call data_export.export_electronic --params '{"workspace_id":"slurm-results","calculation_path":"RUN_ID","dataset":"dos","format":"csv","energy_reference":"file","output_path":"slurm-export/dos.csv"}'
dftw --json call data_export.validate --params '{"manifest_path":"slurm-export/dos.csv.manifest.json"}'
```

结果需要归档到用户工作区时，`workspace collect --run-id` 会先对本地已发布的作业结果做只读核验，再复制计划、脚本、结果 manifest 与通过校验的结果文件到 `runs/<task>/<run_id>/`。归档核对冻结计划、已消费批准、终态账本及结果清单。更新当前站点的 SSH 超时等设置后仍可离线核验历史归档。文件与清单采用无覆盖发布。

```powershell
dftw workspace init --id catalyst --name "Catalyst project" --inbox-root "D:\DFT\inbox"
dftw workspace collect catalyst --task band-review --run-id RUN_ID
```

有关结果集合 schema 和清单字段，见 [DATA_SCHEMA](DATA_SCHEMA.md)；三分区目录边界见 [ADR 0016](adr/0016-user-workspace.md)。

Slurm 的完成和退出码是作业执行记录。电子、离子及正常结束的科学证据来自现有 VASP 检查。源码与现场验证范围见 [P0_STATUS](P0_STATUS.md)。

### 按作业号分析收敛扫描

启用 `convergence` 和它依赖的 `vasp`。批量取回完成后，将同一组已发布归档的 2–20 个 Workbench `run_id` 交给分析。替换下例的占位作业号，按扫描目标选择能量定义和阈值。

```powershell
dftw --json compute analyze-scan RUN_ID_A RUN_ID_B RUN_ID_C --scan-type encut --energy-quantity energy_sigma_to_zero_eV --energy-tolerance-mev-per-atom 1
```

命令在本地核对批准、计划、终态账本、结果清单和文件哈希，要求每个作业的调度终态为 `COMPLETED / 0:0`。归档不可用时返回失败作业的 `run_id`，供重新核对和取回。清单中已确认缺失或未取回的文件作为缺失证据交给分析。结果只读取已验证的基础 VASP 文件。命令本身无需 SSH 或预先登记结果目录。

可用 `--scan-type kmesh` 或 `--scan-type lattice` 分析其他两种扫描。晶格可加 `--fit-lattice` 请求五点拟合。采样阈值和拟合仍由 [收敛分析](API.md#跨目录收敛分析) 判定。

处理已经提交、仍在排队或运行的扫描时，加 `--watch` 将跟踪、取回和分析合在一条命令里。

```powershell
dftw --json compute analyze-scan RUN_ID_A RUN_ID_B RUN_ID_C --watch --scan-type encut --energy-quantity energy_sigma_to_zero_eV --energy-tolerance-mev-per-atom 1
```

命令先核对作业号、分析参数和允许目录，再开始[批量跟踪](#长时间排队)。各作业分别提醒、重试并在终态后取回。只有每个作业均以 `COMPLETED / 0:0` 结束，且所有归档均通过校验时，才分析这组数据。窗口到期可以用原作业号续跑，已验证的归档可复用。`--interval-seconds` 和 `--timeout-minutes` 在此入口需与 `--watch` 同用。[JSON 结果和退出码](DATA_SCHEMA.md#vasp-作业与-slurm-观测)

### 保存扫描报告

在离线分析或 `--watch` 命令中加入 `--report NAME`，将本次分析保存在 `security.output_root/compute_jobs/scan_reports/NAME/`。

```powershell
dftw compute analyze-scan RUN_ID_A RUN_ID_B RUN_ID_C --scan-type encut --energy-quantity energy_sigma_to_zero_eV --energy-tolerance-mev-per-atom 1 --report gaas-encut
```

| 文件 | 内容 |
|---|---|
| `points.csv` | 按传入作业号顺序保存扫描设置、能量、每原子能量差和收敛三轴，缺值留空 |
| `analysis.json` | 完整科学分析信封，包含判定、证据等级、警告和可选拟合 |
| `manifest.json` | 查询参数、各作业的回执与计划身份、暂存输入及两份报告数据的大小和 SHA-256 |

报告名由最多 64 个小写英文字母、数字、下划线或连字符组成，首字符须为字母或数字。请选择尚未使用且避开 Windows 设备名的名称。分析为 `ok`、`partial` 或 `unknown` 时均可保存。若发布失败，可以用原作业号及新的报告名重试，已取回的归档可复用。[文件格式与错误](DATA_SCHEMA.md#扫描报告schema-10)

### 查找扫描报告

用 `list-scan-reports` 查看当前输出根下保存的报告名、创建时间、扫描类型、原分析状态和作业数。

```powershell
dftw compute list-scan-reports
dftw --json compute list-scan-reports
```

结果按报告名排序。若有下一页，将返回的 `next_after` 值传给 `--after NAME`。JSON 的 `issues` 提供无法列出的报告名和错误码。列表只核对固定文件节点和清单结构。拿到报告名后，用 `verify-scan-report NAME` 核验完整报告。[分页与返回字段](DATA_SCHEMA.md#扫描报告schema-10)

### 校验扫描报告

传入保存时使用的报告名，检查当前输出根下的报告。仅凭报告目录即可离线执行。

```powershell
dftw compute verify-scan-report gaas-encut
dftw --json compute verify-scan-report gaas-encut
dftw --json compute verify-scan-report gaas-encut --verify-inputs
```

命令核对报告文件的大小、SHA-256 及 CSV、分析 JSON 和清单之间的对应关系。校验通过时退出 0，并显示保存时的原分析状态。

加 `--verify-inputs` 后，报告通过校验才开始读取本机作业归档。此模式使用当前 home 的账本以及输出根下的冻结计划和已发布结果，即使 `compute.toml` 已更改或移除也可校验。命令核对已消费批准、成功终态、报告记录的作业与计划身份，以及基础文件的大小和摘要。全部通过后 JSON 返回 `input_archives="verified"`。作业归档不可用或与报告不符时，命令退出 2 并显示失败的作业号。需要重新执行科学分析时，可用原作业号运行 `compute analyze-scan`。[校验字段与错误](DATA_SCHEMA.md#扫描报告schema-10)
