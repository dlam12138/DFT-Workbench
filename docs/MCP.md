# MCP 接入

[← README](../README.md) · [简体中文说明](README.zh-CN.md) · [CLI 参考](CLI.md) · [公共 API](API.md) · [当前验证范围](P0_STATUS.md)

## 启动与安全边界

```powershell
dftw mcp serve
```

> [!NOTE]
> MCP 服务器只通过本地 stdio 通信：stdout 专用于 MCP wire，日志写入 `DFTW_HOME/logs/workbench.jsonl`。不提供远程 HTTP、Cookie、任意 URL 或 Shell 入口。本机宿主支持 Windows、Linux 与 macOS（CPython 3.13）；其他操作系统会在读取配置、创建 home 或启动 worker 前以 `PLATFORM_UNSUPPORTED` 退出。入口失败时 stdout 保持为空，即使显式传入顶层 `--json` 也只写 stderr，以免把非 JSON-RPC 文本写入 MCP wire；普通 `--json` 命令仍输出 JSON 错误。[ADR 0026](adr/0026-cross-platform-local-host.md)（取代 [ADR 0014](adr/0014-windows-host-only.md)）

## 合成硅算例的交付验证

在已有项目 `mcp` 依赖的 Python 3.13 环境中，从仓库根目录运行。此例只启动本机 stdio 进程。

```powershell
$mcpWork = Join-Path (Get-Location) ("output/si-mcp-" + [guid]::NewGuid().ToString("N"))
.\.venv\Scripts\python.exe .\examples\si650\run.py --workdir $mcpWork --with-mcp --json
```

1. SDK 客户端在第一个服务中列出工具，核对两个阶段的 [P0 指纹](DATA_SCHEMA.md#归档指纹)，
   计算松弛后两个位点的最短周期距离并导出坐标。
2. 第一个服务关闭后，第二个服务使用独立的 `home/mcp-reader`，只共用输出根。
   它先确认 `vasp_scan_workspace` 对未登记的 `si650` 返回 `WORKSPACE_NOT_FOUND`，
   再用 `data_export_validate` 验证 `demo/si-relax/structure.csv.manifest.json` 和数据文件。
3. 查看 `mcp` 中的 `distance_A`、`disk_row_count`、`reader_source_denied`、`verified` 与 `scientific_status`。
   成功时距离约为 2.351259 Å，CSV 有两条记录。输入哈希见 `input_integrity`。

缺少 SDK 时，移除 `--with-mcp` 可运行[基础示例](../examples/si650/README.md)。也可以同时使用 `--with-sumo`。
中断后先检查产物，再用新目录重试。合成示例只验证工具和本地进程之间的数据流，不能代替实际宿主和材料验收。

## Client 配置模板

Codex、DSH 等 MCP Client 使用同一条本地命令。具体配置文件路径由各 Agent 的适配器文档决定；不要把某个 Agent 的配置格式复制到 Core。

```json
{
  "mcpServers": {
    "dft-workbench": {
      "command": "$dftwInstallRoot\\Scripts\\dftw.exe",
      "args": ["mcp", "serve"],
      "env": {
        "DFTW_HOME": "C:\\Users\\<you>\\AppData\\Roaming\\dft-workbench"
      }
    }
  }
}
```

若 `dftw` 已加入 PATH，`command` 可写为 `dftw`。

## 工具目录与命名

MCP 工具名由命令名中的点替换为下划线。以下目录按插件命名空间分组；默认启用状态对应标准配置，客户端应通过 `tools/list` 获取当前实际目录。

### Core（默认加载）

| 命令 | MCP 工具名 | 默认/可选 |
|---|---|---|
| `core.echo` | `core_echo` | 默认：Core |

### VASP（默认启用）

| 命令 | MCP 工具名 | 默认/可选 |
|---|---|---|
| `vasp.plugin_info` | `vasp_plugin_info` | 默认：vasp |
| `vasp.scan_workspace` | `vasp_scan_workspace` | vasp 默认启用。`fingerprint` 默认 `none`，`p0_sha256` 读取并比较[实际 P0 文件](DATA_SCHEMA.md#归档指纹)。结果过大时用 `relative_path` 或 `max_depth` 缩小范围 |
| `vasp.inspect_calculation` | `vasp_inspect_calculation` | 默认：vasp |
| `vasp.check_convergence` | `vasp_check_convergence` | 默认：vasp |
| `vasp.extract_series` | `vasp_extract_series` | 默认：vasp |
| `vasp.compare_calculations` | `vasp_compare_calculations` | 默认：vasp |
| `vasp.check_stage_handoff` | `vasp_check_stage_handoff` | 默认：vasp |
| `vasp.read_bader` | `vasp_read_bader` | 默认 vasp |
| `vasp.read_xdatcar` | `vasp_read_xdatcar` | 默认 vasp |
| `vasp.read_structure` | `vasp_read_structure` | 默认：vasp |
| `vasp.read_electronic_context` | `vasp_read_electronic_context` | 默认：vasp |
| `vasp.read_doscar` | `vasp_read_doscar` | 默认：vasp |
| `vasp.read_eigenval` | `vasp_read_eigenval` | 默认：vasp |
| `vasp.read_procar` | `vasp_read_procar` | 默认：vasp |

### Data Export（默认启用）

| 命令 | MCP 工具名 | 默认/可选 |
|---|---|---|
| `data_export.export` | `data_export_export` | 默认：data_export |
| `data_export.export_table` | `data_export_export_table` | 默认随 data_export 提供，分析与 PWSCF 表按需启用提供方 |
| `data_export.export_electronic` | `data_export_export_electronic` | 默认：data_export |
| `data_export.export_extxyz` | `data_export_export_extxyz` | 默认：data_export（经 `vasp.read_ionic_frames` 读取并清洗导出） |
| `data_export.validate` | `data_export_validate` | 默认：data_export |

### Electronic Structure（可选插件）

| 命令 | MCP 工具名 | 默认/可选 |
|---|---|---|
| `electronic_structure.dos` | `electronic_structure_dos` | 可选：electronic_structure |
| `electronic_structure.bands` | `electronic_structure_bands` | 可选：electronic_structure |
| `electronic_structure.band_gap` | `electronic_structure_band_gap` | 可选：electronic_structure |
| `electronic_structure.d_band_center` | `electronic_structure_d_band_center` | 可选：electronic_structure |
| `convergence.analyze` | `convergence_analyze` | 可选 convergence，已有静态计算的扫描汇总 |

### 振动与热力学

| 业务命令 | MCP 名称 | 可见条件 |
|---|---|---|
| `vasp.read_vibrations` | `vasp_read_vibrations` | 默认 vasp |
| `thermodynamics.harmonic` | `thermodynamics_harmonic` | 可选 thermodynamics |
| `thermodynamics.ideal_gas` | `thermodynamics_ideal_gas` | 可选 thermodynamics |

显示所用温压、质量来源、保留模式数和排除理由。缺少质量证据时请勿自动开启 `assume_default_masses`。`unknown` 时请检查 `blocking_reasons`，不要自动忽略虚频。
[命令和结果](API.md#振动与热力学)

### 静态能量与催化分析

| 命令 | MCP 工具名 | 默认/可选 |
|---|---|---|
| `vasp.audit_static_terms` | `vasp_audit_static_terms` | 默认 vasp |
| `catalysis.adsorption_energy` | `catalysis_adsorption_energy` | 可选 catalysis |
| `catalysis.reaction_energy` | `catalysis_reaction_energy` | 可选 catalysis |
| `catalysis.barrier` | `catalysis_barrier` | 可选 catalysis |

按输入顺序传递路径、角色和系数数组。unknown 仍是业务响应，不能以 isError=false 推断能量可用。
[命令和结果](API.md#静态能量与催化分析)

### Quantum ESPRESSO

| 命令 | MCP 工具名 | 默认/可选 |
|---|---|---|
| `qe.inspect_calculation` | `qe_inspect_calculation` | 可选 qe |
| `qe.read_scf` | `qe_read_scf` | 可选 qe |
| `qe.read_forces` | `qe_read_forces` | 可选 qe |

三条命令可独立启用。先查 `diagnostics`。变胞目标压力须来自已知输入。
后续页保留文件名、目标压力、轮次与视图等选择条件，按 `dataset_id` 续读。
[参数](API.md#quantum-espresso) · [示例](CLI.md#quantum-espresso)

### 结构分析（可选插件）

| 命令 | MCP 工具名 | 默认/可选 |
|---|---|---|
| `structure_analysis.bader_sites` | `structure_analysis_bader_sites` | 可选 structure_analysis |
| `structure_analysis.trajectory` | `structure_analysis_trajectory` | 可选 structure_analysis |
| `structure_analysis.distance` | `structure_analysis_distance` | 可选 structure_analysis |
| `structure_analysis.neighbors` | `structure_analysis_neighbors` | 可选 structure_analysis |
| `structure_analysis.relaxation` | `structure_analysis_relaxation` | 可选 structure_analysis |

可在 `structure_analysis_relaxation` 中指定 `check_site_order=true`，续页沿用此值。
检查 `site_order_check.outcome`，不要用几何候选位点替换原始约束编号。

五条命令均依赖 VASP。[Bader 积分](API.md#bader-积分)、[轨迹块](API.md#轨迹检查)与几何分析各自分页。分页续读时沿用原始选择参数并传入 `offset` 与 `expected_id`。[参数](API.md#结构分析)

### Sumo（可选插件）

| 命令 | MCP 工具名 | 默认/可选 |
|---|---|---|
| `sumo.capabilities` | `sumo_capabilities` | 可选：sumo |
| `sumo.plot` | `sumo_plot` | 可选：sumo |
| `sumo.validate` | `sumo_validate` | 可选：sumo |
| `sumo.bandplot` | `sumo_bandplot` | 可选：sumo |
| `sumo.dosplot` | `sumo_dosplot` | 可选：sumo |
| `sumo.phonon_bandplot` | `sumo_phonon_bandplot` | 可选：sumo |
| `sumo.optplot` | `sumo_optplot` | 可选：sumo |
| `sumo.bandstats` | `sumo_bandstats` | 可选：sumo |
| `sumo.kgen` | `sumo_kgen` | 可选：sumo |

### Knowledge（可选插件）

| 命令 | MCP 工具名 | 默认/可选 |
|---|---|---|
| `knowledge.search` | `knowledge_search` | 可选：knowledge |
| `knowledge.read` | `knowledge_read` | 可选：knowledge |

### Compute Jobs（可选插件）

| 命令 | MCP 工具名 | 默认/可选 |
|---|---|---|
| `compute_jobs.profiles` | `compute_jobs_profiles` | 可选：compute_jobs |
| `compute_jobs.prepare` | `compute_jobs_prepare` | 可选：compute_jobs |
| `compute_jobs.status` | `compute_jobs_status` | 可选：compute_jobs |

### Workflow Board（可选插件）

| 命令 | MCP 工具名 | 默认/可选 |
|---|---|---|
| `workflow_board.list` | `workflow_board_list` | 可选：workflow_board（默认禁用，`read_only=true`） |
| `workflow_board.status` | `workflow_board_status` | 可选：workflow_board（默认禁用，`read_only=true`） |

默认配置启用 `vasp` 和 `data_export`，并始终注册 Core，共 **23 个工具**。十二个内置插件全部启用时共 **57 个工具**。starter 启用 `core.echo`、`knowledge.search` 和 `knowledge.read`，共 **3 个工具**。启停插件后可重新发现工具或建立新连接，以取得最新工具目录。

`workflow_board` 仅暴露 `runs/<task>/` 的只读脱敏投影（不含审批理由、审阅备注、事件备注或本机绝对路径），并强制核验当前 MCP 会话启动时的冻结工作区快照；所有准备、审批、执行、审阅、拒绝与作业关联仍仅限受信本机 `dftw workflow` CLI。[ADR 0030](adr/0030-readonly-mcp-workflow-board.md)

`dftw workspace init/paths/collect` 和 `dftw setup check/sumo` 是受信本机 CLI 管理入口，不是 MCP 工具；MCP 不提供工作区分区创建、归档收集或冷启动诊断。

`knowledge_search` 的 `term_coverage` 结果可能漏掉英文问句中的条件。核对警告并调用 `knowledge_read` 复查。游标版本为 4，旧版需要从第一页查询。详见[知识库检索规则](KNOWLEDGE.md#7-中文与解析策略)。

`knowledge` 的本地维护命令（包括 `fetch`、`rebuild`、`tombstone`、`unlock`、`verify`、`bench`、`status` 和 `sources`）不在 MCP 工具列表中。它们没有 `tools.toml` 声明；模型无法通过 MCP 触发抓取、写库或任意 URL 访问。

`data_export_export_table` 接收 [API 列表](API.md#科学数据表导出)中的单个表名和相关选择。
固定 worker 负责有界翻页与发布，返回摘要和相对路径。用 `data_export_validate` 回读相邻清单。
进程被取消或超时时先检查两个目标文件。清单提交和调用结果到达客户端是两个不同事件。

VASP 原生电子结构工具随 `vasp` 插件启用。可选的 `electronic_structure` 插件增加四个只读分析工具；`data_export_export_electronic` 由 `data_export` 暴露，并按需调用分析插件。分析插件未启用时，调用会返回 `PLUGIN_DEPENDENCY_MISSING`。工具参数以各自的 `tools.toml` 为准；分析页和原生 reader 页将完整响应控制在约 192 KiB，为默认 2 MiB MCP 帧中包含双 payload 留出空间。

`vasp_read_electronic_context` 的 `summary` 与 `site_magnetization` 分别返回胞磁矩和位点三分量页。MCP、CLI 和 Python 共用 OUTCAR 读取及 VASP spinor 基底定义。位点续页传入同一数据集的 `expected_id`。[结果字段](DATA_SCHEMA.md#51-原生电子结构读取结果phase-3-pr-1)

同一 MCP 工具的 `view="spinor_projections"` 返回 XML 原始轨道权重和带符号的三轴投影。续页使用返回的 `next_offset` 和 `dataset_id`，后者填入 `expected_id`。[基底和单位](DATA_SCHEMA.md#51-原生电子结构读取结果phase-3-pr-1)

如果 POSCAR 没有可靠元素名，`vasp_read_electronic_context` 的 `summary` 返回 `partial` 和 `formula=null`，`isError=false`。此时 `view="sites"` 返回 `isError=true` 和 `CALCULATION_INVALID/unsupported_layout`。请独立核对元素与位点顺序。

Sumo 工具使用 `src/dft_workbench/plugins/sumo/tools.toml` 中的 Schema。先调用 `sumo_capabilities` 查看后端版本、固定 Sumo 操作的参数覆盖和输入代码范围；能力发现本身不代表某个操作已验证。`sumo_validate` 会分别验证 legacy schema `1.0` manifest 与 operation schema `2.0` manifest，不执行物理量重算。每个操作仍会校验 workspace 输入，并分别报告文件、数值、科学状态和视觉状态。已配置的 Sumo 子进程必须在 MCP 请求截止时间内完成。插件配置改变后，provider 应刷新工具目录；不会为强制刷新而终止活跃会话。

`compute_jobs` 可通过 MCP 读取站点别名和本地状态，并在输出根目录生成脚本。`compute_jobs_prepare` 支持 `basic`（7 个文件，schema 1.0）、`dos`（增加 `DOSCAR`，schema 2.0）和 `band`（增加 `EIGENVAL`、`PROCAR`，schema 3.0）结果集。用户通过本机 `dftw compute settings` 配置站点；站点检查、用户批准和 SSH 操作使用本机 `dftw compute` 命令。若宿主授权 Agent 执行受信本机 CLI，Agent 可使用同一 `run_id` 串联准备、提交、查询和取回。[Slurm 作业工作流](COMPUTE_JOBS.md)

排队原因和估时通过本机 `dftw compute sync` 获取，持续跟踪一批指定作业使用本机 `dftw compute watch`。`compute_jobs_status` 回读最近保存的作业状态。[队列和跟踪字段](DATA_SCHEMA.md#vasp-作业与-slurm-观测)

按作业号核验并分析归档使用本机 `dftw compute analyze-scan`。在同一本机入口加 `--watch` 可跟踪和取回，加 `--report NAME` 可保存扫描报告。MCP 的 `convergence_analyze` 使用当前连接快照中的工作区。[本机归档分析](COMPUTE_JOBS.md#按作业号分析收敛扫描)

在受信本机 CLI 中，用 `dftw compute list-scan-reports` 查找已保存的报告名，再用 `dftw compute verify-scan-report NAME` 核验。校验入口支持 `--verify-inputs`，同时核对报告与本机作业归档。[查找报告](COMPUTE_JOBS.md#查找扫描报告) · [校验报告](COMPUTE_JOBS.md#校验扫描报告)

## 协议与结果

Phase 0 使用官方 MCP Python SDK。当前适配器按 MCP SDK **2.3.0** 验证，不声明兼容所有 2.x 版本。已覆盖的协议流程包括：

- `initialize`（协议版本 `2025-06-18`）
- `notifications/initialized`
- `tools/list`
- `tools/call`

业务结果同时放在 text JSON 和 `structuredContent` 中：

```json
{
  "schema_version": "1.0",
  "command": "vasp.inspect_calculation",
  "status": "ok",
  "data": {},
  "warnings": [],
  "errors": []
}
```

`isError` 仅用于 `invalid`/`error`；`partial`/`unknown` 是可用结果，但调用方仍须阅读 warnings。

## 消息限额与工具生命周期

默认配置：

```toml
[mcp]
transport = "stdio"
max_message_bytes = 2097152
request_timeout_seconds = 120
```

`max_message_bytes` 范围是 4096–16777216，按完整 UTF-8 JSON 帧的字节数计算，**包含末尾换行**，不是字符数。入站数据在 UTF-8 解码和 JSON 解析之前逐行有界读取；没有换行的超大输入同样会触发上限。

以下入站内容会在解析边界有界拒绝并关闭当前连接，不回显请求正文：超限帧、非法 UTF-8、语法无效 JSON、嵌套过深的 JSON，以及超过解释器整数解析位数上限的长整数字面量。预期拒绝不会输出 SDK 原始异常组或 traceback；stdout 仍只承载协议消息，服务端会回收该连接拥有的 worker 进程树。整数解析位数限制保持 Python 默认值，不会为此放大帧上限或改变 Python 数值调用契约。

出站限制在 SDK 完成整个响应序列化后检查。text JSON、`structuredContent`、转义和协议元数据全部计入同一上限；不把两个 payload 分别计算，也不截断内容。完整响应超限时，服务器返回短 JSON-RPC 错误 `code=-32001`、`message="MCP_MESSAGE_TOO_LARGE"`。若请求 ID 本身使短错误仍然超限，则关闭连接而不发送超限帧。若 worker 的单份结果已经超限，则返回对应的错误信封。

| 稳定错误码 | 含义 |
|---|---|
| `MCP_BUSY` | 当前连接已有工具调用在执行或回收；本次调用未排队，也未执行。 |
| `MCP_TIMEOUT` | 服务端执行截止时间已到；worker 及其后代已被终止并回收。 |
| `MCP_MESSAGE_TOO_LARGE` | worker 结果或完整出站帧超过配置的字节上限。 |
| `MCP_WORKER_FAILED` | 固定 worker 无法安全启动、未通过准入或返回不可用结果；不会暴露 stderr、参数或 traceback。 |

上述工具执行失败使用 `ResultEnvelope.status="error"` 和 `CallToolResult.isError=true`；完整出站帧超限使用前述 JSON-RPC 错误。业务调用仍通过统一路径 `Runtime.call_mcp_tool` → `Runtime.call` 执行，既有 `partial`/`unknown` 语义不变。

每次工具调用都在固定的独立 worker 中执行，模型不能选择脚本、解释器或代码。在一次调用正常完成后，服务端可在连接空闲期间按同一冻结快照和独立进程 containment（Windows 为 `WindowsJob`，POSIX 为 `PosixProcessGroup`）预启动至多 1 个待命 worker 并在其内按目标工具所属插件及其已启用依赖按需加载（首次调用、异常恢复与启动故障测试路径保持冷启动）；但无论是否命中待命进程，每次工具调用仍严格独占一进程并在完成后立即终止回收，连接关闭或服务端退出时同步清理待命进程。worker 使用该连接启动时的父进程配置、工具声明和 workspace 快照；修改磁盘配置不会扩大现有连接的权限。每个连接最多同时执行一个工具调用；长调用期间 `tools/list` 仍可响应。配置改变后应建立新连接。

`request_timeout_seconds` 范围为 1–600 秒，覆盖 worker 启动和工具执行；服务器实施硬截止时间，不依赖客户端先超时。仅进程创建与登记的短暂临界区屏蔽取消；启动等待和业务执行可取消。发送任务前会再次检查取消状态和截止时间。客户端 timeout 应大于服务器值，并为进程回收和传输留出余量。普通工具超时返回 `MCP_TIMEOUT` 后，同一连接仍可继续调用 `core_echo`。

Windows 使用父进程独占且不可继承的 Job Object（`KILL_ON_JOB_CLOSE`），POSIX（Linux / macOS）使用 `start_new_session=True` 独立进程组配合无外部依赖的 `_posix_guardian.py` 父存活守护进程（干净关闭以 `b"D"` 解除武装，父进程异常退出时执行 `os.killpg(..., SIGKILL)`）；两者都在发送任务前建立 containment。超时、MCP `notifications/cancelled`、stdin EOF/连接关闭和正常完成都会终止并回收 worker 及仍存活的后代；宿主强杀服务器时，Job 句柄或 guardian 管道关闭也会清理进程树。回收阶段屏蔽进一步取消，并排空、丢弃残余管道数据，避免超大 worker 输出阻塞退出。入站 `BoundedInput` 在完整行限制外统一检查 JSON 嵌套深度上限（`MAX_JSON_DEPTH = 128`），保证深嵌套帧在 Linux/macOS 大栈环境与 Windows 一致被拒绝。无法建立进程约束时拒绝执行，不回退到后台线程。

> [!IMPORTANT]
> 取消、终止或断连不等于副作用回滚。此前完成的文件写入可能仍然存在；调用方应先检查实际输出，不得自动重试。取消请求遵循 SDK/MCP 语义，客户端不应等待被取消请求的原始响应。生命周期故障注入只使用测试专用 fixture；生产工具目录没有 sleep 或测试执行入口。

跨平台进程生命周期自 `v0.5.0`（[ADR 0026](adr/0026-cross-platform-local-host.md)）起已在原生 Windows x64、WSL2 Ubuntu-24.04 Linux x86_64 与 macOS arm64 完成本地实测，并已在公开 GitHub Actions CI（`ubuntu-24.04`、`macos-15` 与 `windows-2025`）验证通过。适配层仍在固定 MCP SDK **2.3.0** 上运行，并复用 SDK 的 stdio 和私有句柄管理接口；所需私有 API 缺失时会导入失败并拒绝启动，不会退回无限额传输。SDK 升级后必须重跑消息边界和进程生命周期测试。

## 当前验证边界

当前实现和已接受范围以 [P0_STATUS](P0_STATUS.md) 为准。MCP worker、帧限额、取消和进程回收的工程边界由本页描述；对应测试通过不证明所有桌面宿主、模型回合或科学后端均已验收。版本和适用环境随当前状态矩阵维护。
