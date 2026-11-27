# MCP 接入

[← README](../README.md) · [简体中文说明](README.zh-CN.md) · [CLI 参考](CLI.md) · [公共 API](API.md) · [当前验证范围](P0_STATUS.md)

## 启动与安全边界

```powershell
dftw mcp serve
```

> [!NOTE]
> MCP 服务器只通过本地 stdio 通信：stdout 专用于 MCP wire，日志写入 `DFTW_HOME/logs/workbench.jsonl`。不提供远程 HTTP、Cookie、任意 URL 或 Shell 入口。本机宿主仅支持原生 Windows；其他平台会在读取配置、创建 home 或启动 worker 前以 `PLATFORM_UNSUPPORTED` 退出。入口失败时 stdout 保持为空，即使显式传入顶层 `--json` 也只写 stderr，以免把非 JSON-RPC 文本写入 MCP wire；普通 `--json` 命令仍输出 JSON 错误。[ADR 0014](adr/0014-windows-host-only.md)

## Client 配置模板

Codex、DSH 等 MCP Client 使用同一条本地命令。具体配置文件路径由各 Agent 的适配器文档决定；不要把某个 Agent 的配置格式复制到 Core。

```json
{
  "mcpServers": {
    "dft-workbench": {
      "command": "C:\\path\\to\\venv\\Scripts\\dftw.exe",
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
| `vasp.scan_workspace` | `vasp_scan_workspace` | 默认：vasp |
| `vasp.inspect_calculation` | `vasp_inspect_calculation` | 默认：vasp |
| `vasp.check_convergence` | `vasp_check_convergence` | 默认：vasp |
| `vasp.extract_series` | `vasp_extract_series` | 默认：vasp |
| `vasp.compare_calculations` | `vasp_compare_calculations` | 默认：vasp |
| `vasp.read_electronic_context` | `vasp_read_electronic_context` | 默认：vasp |
| `vasp.read_doscar` | `vasp_read_doscar` | 默认：vasp |
| `vasp.read_eigenval` | `vasp_read_eigenval` | 默认：vasp |
| `vasp.read_procar` | `vasp_read_procar` | 默认：vasp |

### Data Export（默认启用）

| 命令 | MCP 工具名 | 默认/可选 |
|---|---|---|
| `data_export.export` | `data_export_export` | 默认：data_export |
| `data_export.export_electronic` | `data_export_export_electronic` | 默认：data_export |
| `data_export.validate` | `data_export_validate` | 默认：data_export |

### Electronic Structure（可选插件）

| 命令 | MCP 工具名 | 默认/可选 |
|---|---|---|
| `electronic_structure.dos` | `electronic_structure_dos` | 可选：electronic_structure |
| `electronic_structure.bands` | `electronic_structure_bands` | 可选：electronic_structure |
| `electronic_structure.band_gap` | `electronic_structure_band_gap` | 可选：electronic_structure |
| `electronic_structure.d_band_center` | `electronic_structure_d_band_center` | 可选：electronic_structure |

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

默认配置启用 `vasp` 和 `data_export`，并始终注册 Core，共 **14 个工具**。六个内置插件全部启用时共 **32 个工具**；starter 精确启用 `core.echo`、`knowledge.search` 和 `knowledge.read`，共 **3 个工具**。客户端可能缓存工具目录；启用或禁用插件后，应重新发现工具或建立新连接。

`knowledge` 的本地维护命令（包括 `fetch`、`rebuild`、`tombstone`、`unlock`、`verify`、`bench`、`status` 和 `sources`）不在 MCP 工具列表中。它们没有 `tools.toml` 声明；模型无法通过 MCP 触发抓取、写库或任意 URL 访问。

VASP 原生电子结构工具随 `vasp` 插件启用。可选的 `electronic_structure` 插件增加四个只读分析工具；`data_export_export_electronic` 由 `data_export` 暴露，并按需调用分析插件。分析插件未启用时，调用会返回 `PLUGIN_DEPENDENCY_MISSING`。工具参数以各自的 `tools.toml` 为准；分析页和原生 reader 页将完整响应控制在约 192 KiB，为默认 2 MiB MCP 帧中包含双 payload 留出空间。

Sumo 工具使用 `src/dft_workbench/plugins/sumo/tools.toml` 中的 Schema。先调用 `sumo_capabilities` 查看后端版本、固定 Sumo 操作的参数覆盖和输入代码范围；能力发现本身不代表某个操作已验证。`sumo_validate` 会分别验证 legacy schema `1.0` manifest 与 operation schema `2.0` manifest，不执行物理量重算。每个操作仍会校验 workspace 输入，并分别报告文件、数值、科学状态和视觉状态。已配置的 Sumo 子进程必须在 MCP 请求截止时间内完成。插件配置改变后，provider 应刷新工具目录；不会为强制刷新而终止活跃会话。

`compute_jobs` 可通过 MCP 读取站点别名和本地状态，并在输出根目录生成脚本。`compute_jobs_prepare` 可选择默认 `basic`，或额外取回 `DOSCAR` 的 `dos` 结果集。用户通过本机 `dftw compute settings` 配置站点；站点检查、用户批准和 SSH 操作使用本机 `dftw compute` 命令。若宿主授权 Agent 执行受信本机 CLI，Agent 可使用同一 `run_id` 串联准备、提交、查询和取回。[Slurm 作业工作流](COMPUTE_JOBS.md)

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

每次工具调用都在固定的独立 worker 中执行，模型不能选择脚本、解释器或代码。worker 使用该连接启动时的父进程配置、工具声明和 workspace 快照；修改磁盘配置不会扩大现有连接的权限。每个连接最多同时执行一个工具调用；长调用期间 `tools/list` 仍可响应。配置改变后应建立新连接。

`request_timeout_seconds` 范围为 1–600 秒，覆盖 worker 启动和工具执行；服务器实施硬截止时间，不依赖客户端先超时。仅进程创建与登记的短暂临界区屏蔽取消；启动等待和业务执行可取消。发送任务前会再次检查取消状态和截止时间。客户端 timeout 应大于服务器值，并为进程回收和传输留出余量。普通工具超时返回 `MCP_TIMEOUT` 后，同一连接仍可继续调用 `core_echo`。

Windows 使用父进程独占且不可继承的 Job Object（`KILL_ON_JOB_CLOSE`），先把 worker 纳入 Job 再发送任务。超时、MCP `notifications/cancelled`、stdin EOF/连接关闭和正常完成都会终止并回收 worker 及仍存活的后代；宿主强杀服务器时，Job 句柄关闭也会清理进程树。回收阶段屏蔽进一步取消，并排空、丢弃残余管道数据，避免超大 worker 输出阻塞退出。无法建立进程约束时拒绝执行，不回退到后台线程。

> [!IMPORTANT]
> 取消、终止或断连不等于副作用回滚。此前完成的文件写入可能仍然存在；调用方应先检查实际输出，不得自动重试。取消请求遵循 SDK/MCP 语义，客户端不应等待被取消请求的原始响应。生命周期故障注入只使用测试专用 fixture；生产工具目录没有 sleep 或测试执行入口。

本机服务端生命周期测试实际覆盖 Windows。本机宿主只支持 Windows Job Object；不保留 POSIX 进程组、父存活管道或 `killpg` 后备。非 Windows 入口会在启动前被拒绝，这不等于在 POSIX 主机提供替代实现。适配层只在当前安装的 MCP SDK **2.3.0** 上验证，并复用 SDK 的 stdio 和私有句柄管理接口；所需私有 API 缺失时会导入失败并拒绝启动，不会退回无限额传输。SDK 升级后必须重跑消息边界和进程生命周期测试。

## 当前验证边界（2026-11-13，Windows）

当前实现/验证矩阵和唯一维护的本轮测试/宿主统计见 [P0_STATUS](P0_STATUS.md)。本节保留阶段 2 的具体调用行为和证据边界。

完整测试覆盖有界 UTF-8 入站、未换行超限、完整出站帧、工具 busy、启动竞争，以及超时、
标准 MCP `notifications/cancelled`、EOF、服务端死亡和正常完成后的 worker/后代回收。
skip 是本机无法创建文件 symlink；8 条 warning 是既有 GaAs 静态数据的 pymatgen 离子收敛提示，
不是 MCP 失败。SDK 验证范围仍仅为 2.3.0；非 Windows 本机不是支持目标，其入口拒绝由
定向测试覆盖，不代表在 POSIX 主机实测。

DSH 使用**实际安装的 bridge 的隔离 scope**，全局 scope 中没有泄漏这些工具；没有启动模型请求、
重启 provider，也未验收完整 LLM 聊天 UI。真实索引 search/read、GaAs inspect/plot/validate、
非法路径后的继续调用，以及 1 秒服务端 `MCP_TIMEOUT` 后的继续调用均通过。
宿主取消测试实际使用 `AbortSignal`：调用被 SDK 包装为 `REQUEST_TIMEOUT` 拒绝后，同一 MCP
连接可恢复；这与服务端标准 MCP 取消协议的进程回收测试分别记录。
包装服务端自退出后，该隔离 scope 自动建立新连接，另一个 scope 的独立释放/存活也已验证。
阶段 2 的进程回收检查记录 `exit_code=0`、最终 owned 进程数为 0。

Codex 使用临时 thread 与实际 app-server 的 `mcpServer/tool/call`，没有发送 `turn/start`，
不构成模型选择、推理或聊天 UI 验收；没有复制凭证或修改全局配置。真实索引查询、GaAs 绘图验证、
非法输入恢复和服务端超时后继续调用通过。该版本 direct-call schema 没有取消方法，
**未验收 Codex direct API 取消，也未以 `turn/interrupt` 替代**。
断连后的原 thread 调用失败；新 thread 刷新成功，新 app-server 连接也能重新发现工具并查询。
不宣称 Codex 自动重连。
阶段 2 的进程回收检查记录 `exit_code=0`、最终 owned 进程数为 0。两宿主 inventory 都未暴露协商出的 MCP 协议版本。

两宿主绘图报告的 `verified=true` 表示文件验证；各自 `validation.json` 的
`numeric_readback=true`、CSV 最大回读误差为 0，`visual_reviewed=false`。
阶段 2 另有呈现检查。
直接查看 DSH PNG；Codex PNG 的 SHA256 与尺寸（5684×3107）完全一致，两者呈现检查通过。
该独立记录不修改后端报告中的标记，也不升级科学适用范围；文件/数值验证与 PNG 视觉检查分开记录。
客户端可能缓存工具列表；启用/禁用插件后需要建立新连接或刷新工具目录。
