# 通过 SSH 运行 Slurm 上的 VASP 作业
[← README](../README.md) · [简体中文说明](README.zh-CN.md) · [CLI 参考](CLI.md) · [公共 API](API.md) · [当前验证范围](P0_STATUS.md)

| 项 | 内容 |
|---|---|
| 本机与站点 | 本机 Workbench 使用原生 Windows；Slurm 站点使用 POSIX/Bash，经 Windows OpenSSH 连接 |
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
    submit --> sync["dftw compute sync"]
    sync --> fetch["dftw compute fetch"]
    fetch --> analysis["vasp.* & data_export.*"]
```

## 1. 配置服务器与输入

> [!NOTE]
> 本机客户端只支持原生 Windows；远端站点仍使用 POSIX/Bash 脚本，经 Windows OpenSSH 连接。本机入口在读写配置前检查平台，其他平台以 `PLATFORM_UNSUPPORTED` 退出。[ADR 0014](adr/0014-windows-host-only.md)

在本机桌面打开服务器设置。CLI 和 MCP 使用同一个 Workbench home。使用了自定义 home 时，把 `--home` 放在 `compute` 前面。

```powershell
dftw compute settings
```

1. 在「SSH 连接」填写站点别名、地址、端口和用户名，用「浏览」选择本机主机公钥文件及 SSH 身份文件。登录使用 SSH 公钥认证。
2. 在「作业与输入」填写 Slurm 分区、远端目录和 VASP 程序路径，添加已准备的输入集合。「资源限额」预填 Workbench 的默认值，可以按站点额度调整。
3. 点击「保存站点」。已有站点可在上方下拉列表中选择。选择输入集合后，点「只读预检」查看该站点的检查结果。

图形窗口需要 Python 的 Tk 支持和桌面会话。无桌面环境时，可用 `dftw compute init` 创建模板并编辑 `[profiles.<别名>]` 和 `[profiles.<别名>.input_sets]`。两种方式都使用 Workbench home 中的 `compute.toml`。同一个 home 由 `--home`、`DFTW_HOME` 或 Windows 默认目录（`%APPDATA%\dft-workbench`）选择。保存使用 `msvcrt` 字节锁并在同一锁文件上核对设置 revision；检测到外部修改时要求重新载入，不静默覆盖。用设置窗口保存时，TOML 会重新排版，手写注释会省略。

| 配置 | 填写内容 |
|---|---|
| `host`, `port`, `user` | 登录节点的 IP 或域名、SSH 端口和用户名 |
| `known_hosts`, `identity_file` | 包含已核验主机公钥的本机 `known_hosts` 文件绝对路径，以及可选的本机身份文件绝对路径。使用本机 SSH agent 时，`identity_file` 可指向与已加载密钥匹配的公钥文件 |
| `remote_run_root` | 用户可写的现有服务器目录，用于独占创建每个作业的工作目录 |
| `partition`, `account`, `vasp_executable` | Slurm 分区、站点要求的计费账户，以及能在站点通过 `srun` 执行的 VASP 程序绝对路径 |
| `max_nodes`, `max_mpi_ranks`, `max_threads_per_rank`, `max_memory_mib_per_node`, `max_walltime_min` | 按站点额度设置每个作业可请求的资源上限 |
| `timeout_seconds`, `max_result_mib` | 每次 SSH 操作的超时和单个作业的取回总量上限。每个文件最多 512 MiB |
| `input_sets` | 给已准备的输入目录起别名。该目录位于服务器，提供 `INCAR`、`POSCAR`、`KPOINTS` 和有权使用的 `POTCAR` |

使用站点提供的主机公钥核对 known_hosts，非默认端口对应条目使用 `[host]:port`。本机使用 OpenSSH 公钥认证，登录节点和计算节点应能访问配置中的作业根与输入。站点提供兼容的 `sbatch`、`squeue`、`sacct`、`srun`、Bash 和 `sha256sum`。作业结束需要可查询的 Slurm 记账记录。VASP 所需的 MPI、模块和动态库由站点的启动环境提供。[OpenSSH 配置手册](https://man.openbsd.org/ssh_config.5) · [Slurm MPI 指南](https://slurm.schedmd.com/mpi_guide.html)

将配置和身份文件放在受信的本机目录。为作业根与已备输入指定彼此分离的真实目录，服务器上用 `pwd -P` 查看绝对路径。配置只引用认证文件及站点输入位置。计划绑定输入目录的配置值，批准后应保持该目录的输入以及站端势文件版本稳定，直至作业完成。

## 2. 检查站点并请 Agent 准备作业

填写配置后，可从本机终端检查指定站点和输入集合。将 `example` 和 `static` 替换为 `compute.toml` 中的别名。

若只需检查本机配置和 SSH 预检条件，可运行 `dftw setup check --component compute --profile example`。它使用本地 `ssh-keygen -F` 查找已登记的 known_hosts 项，不连接计算站点；完整站点状态仍由下方 `dftw compute check` 经 SSH 查询。

```powershell
dftw --json compute check example static
```

检查使用已配置的 SSH 主机密钥与非交互认证。一次连接返回登录节点的观察结果。可在准备计划和启用插件前运行，无需作业号。

| 检查项 | `ok` 的含义 |
|---|---|
| `run_root` | 作业根是真实目录，登录账户可以进入且具有写权限 |
| `input_dir`、`INCAR`、`POSCAR`、`KPOINTS`、`POTCAR` | 输入目录可进入且为真实路径，四个文件均为可读普通文件。只检查文件类型和权限，输入目录检查失败时文件项为 `skipped` |
| `vasp_executable`、`bash` | 配置的 VASP 程序和 `/bin/bash` 在登录节点均可执行 |
| `sha256sum`、`sbatch`、`srun` | 登录环境可找到这些命令 |
| `partition_up` | `sinfo` 报告配置的分区处于 `up` |
| `queue_query`、`accounting_query` | `squeue` 和 `sacct` 对当前登录用户的本集群查询成功返回，作业列表可以为空 |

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

## 3. 批准、提交并跟踪

在本机交互终端审阅计划并键入完整作业号来批准。把命令中的 `RUN_ID` 替换为准备步骤返回的 `run_id`。

```powershell
dftw compute approve RUN_ID
dftw --json compute submit RUN_ID
dftw --json compute sync RUN_ID
dftw --json call compute_jobs.status --params '{"run_id":"RUN_ID"}'
```

Agent 在宿主允许执行受信本机命令时，可用相同的 `submit` 和 `sync` 入口跟踪已批准的作业。批准绑定当前计划、脚本与站点配置。`status` 读取最近保存的本地观测。`sync` 按提交回执中的集群查询，回执省略集群时查询登录节点所在集群。回执丢失或提交进程中断时先运行 `sync` 对账，结果仍待核实时可用本地作业号对应的 `dftw-<run_id>` 作业名在集群侧核对。[Slurm 队列查询](https://slurm.schedmd.com/squeue.html) · [Slurm 记账查询](https://slurm.schedmd.com/sacct.html)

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

结果需要归档到用户工作区时，`workspace collect --run-id` 会先对本地已发布的作业结果做只读核验，再复制计划、脚本、结果 manifest 与通过校验的结果文件到 `runs/<task>/<run_id>/`。归档不连接 SSH；manifest/文件用 no-replace 方式发布。

```powershell
dftw workspace init --id catalyst --name "Catalyst project" --inbox-root "D:\DFT\inbox"
dftw workspace collect catalyst --task band-review --run-id RUN_ID
```

有关结果集合 schema 和清单字段，见 [DATA_SCHEMA](DATA_SCHEMA.md)；三分区目录边界见 [ADR 0016](adr/0016-user-workspace.md)。

Slurm 的完成和退出码是作业执行记录。电子、离子及正常结束的科学证据来自现有 VASP 检查。源码与现场验证范围见 [P0_STATUS](P0_STATUS.md)。
