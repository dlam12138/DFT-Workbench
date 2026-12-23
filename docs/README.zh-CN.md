<div align="center">

<h1>DFT Workbench</h1>

<p>面向计算材料科学的本地、插件化、Agent 无关科研工作台。<br>
首个计算引擎：VASP。</p>

<p>
<img alt="Platform: Windows | Linux | macOS" src="https://img.shields.io/badge/Platform-Windows%20%7C%20Linux%20%7C%20macOS-0078D4">
<img alt="Python: 3.13" src="https://img.shields.io/badge/Python-3.13-3776AB">
<img alt="VASP: 6.4.0–6.4.3 和 6.5.0" src="https://img.shields.io/badge/VASP-6.4.0%E2%80%936.4.3%20%2F%206.5.0-2E8B57">
<img alt="MCP SDK: 2.3.0" src="https://img.shields.io/badge/MCP%20SDK-2.3.0-6F42C1">
<img alt="License: MIT" src="https://img.shields.io/badge/License-MIT-blue">
</p>

<p><a href="../README.md">English</a> · <strong>简体中文</strong></p>

<p>
<a href="#features">功能与原则</a> ·
<a href="#architecture-overview">架构</a> ·
<a href="#quick-start">快速开始</a> ·
<a href="#built-in-plugins">插件与工具</a> ·
<a href="#integrated-projects">接入与参考项目</a> ·
<a href="#slurm-jobs">Slurm 作业</a> ·
<a href="#documentation">文档导航</a> ·
<a href="#validation-scope">验证范围</a>
</p>

</div>

<a id="features"></a>
## 为什么选择 DFT Workbench

工作台将科学文件访问、命令执行和证据边界明确分开：

- **源码仓库即 Agent 工作台。** 克隆仓库并用你习惯的编码 Agent 直接打开项目目录即可开展工作——确定性解析、类型化 Schema 与路径守卫固化在代码中，`AGENTS.md`、`skills/` 与本地 MCP/CLI 工具让 Agent 成为自适应科研交互层。
- **原始计算目录只读。** VASP 读取器只检查已登记的计算目录；派生文件写入受配置约束的输出根目录。
- **三种入口共用一条命令总线。** CLI、Python `Workbench` 与 MCP stdio 共用 `Runtime.call` 实现。
- **科学状态彼此区分。** `converged`、`not_converged`、`not_applicable` 和 `unknown` 不能互换。
- **缺失值保持缺失。** 不可用的数据保持 `null` 或省略，不会被转换为 0。
- **导出后执行核验。** CSV/JSON 数据带有 manifest，并进行回读验证；文件验证不等于科学有效性验证。
- **支持 Windows、Linux 与 macOS 本机宿主。** 其他不受支持操作系统会在早期以 `PLATFORM_UNSUPPORTED` 拒绝；三平台均通过本机 OpenSSH 客户端连接远端 POSIX/Bash Slurm 站点（[ADR 0026](adr/0026-cross-platform-local-host.md)；已在本地与公开 GitHub Actions CI 完成 `windows-2025`、`ubuntu-24.04` 与 `macos-15` 验证）。
- **确定性科研工序与 Policy Seam。** 受信本机 `dftw workflow` 固化 `relax_to_static`、`electronic_bundle` 与受控 `derived_inputs` 配方，配哈希链事件流与审批/审阅门禁；可选 `workflow_board` 提供脱敏只读 MCP 任务板投影。

> [!NOTE]
> 本项目以本地运行为主，且不依赖特定 Agent。MCP 使用本地 stdio，不提供远程 HTTP 服务。

### 功能概览

- **计算审计护栏**：通过显式登记的 workspace 只读检查与比较有界 VASP（及独立 QE PWSCF）记录，执行三轴收敛检查与精确版本可比性门禁（`6.4.0`–`6.4.3`、`6.5.0`）。
- **催化与 MLIP 数据治理**：通过 `vasp.read_ionic_frames` 分页读取 `OUTCAR` 离子帧，经 `data_export.export_extxyz` 执行显式清洗门禁、应力单位换算（`-0.1 / 160.2176634`）与独立语义回读；随附零原始数据的 `examples/catalysis_audit/` 压测案例。
- **确定性工作流与受控派生输入**：通过受信本机 `dftw workflow` 编排 `relax_to_static`、`electronic_bundle` 与离线 `derived_inputs` v1.0 双闸配方（`potcar_file_present=false`），可选启用只读 `workflow_board` 观察暂停门禁，并由 `dftw compute check-potcar` / `prepare-derived` 完成站端 `POTCAR` 别名装配与 schema `4.0` Slurm 批量提交。
- **分析、绘图与可引用资料库**：提供 DOS/PDOS、能带、采样路径带隙与 d 带中心分析（`electronic_structure`）、可校验 CSV/JSON 导出（`data_export`）、固定 Sumo 操作（`sumo`）以及带引用的本地资料库与可选 PDF/OCR worker（`knowledge`）。

<a id="architecture-overview"></a>
## 架构概览

```mermaid
flowchart LR
    subgraph Interfaces["用户接口"]
        CLI["CLI：dftw"]
        Python["Python API：Workbench"]
        MCP["MCP stdio"]
        Worker["受限 MCP worker"]
        MCP --> Worker
    end

    subgraph Core["Core Runtime 与守卫"]
        Runtime["Runtime.call"]
        Registry["命令注册表"]
        Schema["tools.toml Schema"]
        Workspace["WorkspaceRegistry"]
        Output["输出与溯源"]
        Runtime --> Registry
        Runtime --> Schema
        Runtime --> Workspace
        Runtime --> Output
    end

    CLI --> Runtime
    Python --> Runtime
    Worker --> Runtime

    subgraph Plugins["内置插件"]
        VASP["vasp"]
        Analysis["electronic_structure"]
        Export["data_export"]
        Sumo["sumo"]
        Knowledge["knowledge"]
        Jobs["compute_jobs"]
    end

    Registry --> VASP
    Registry --> Analysis
    Registry --> Export
    Registry --> Sumo
    Registry --> Knowledge
    Registry --> Jobs
```

Core 校验已声明的工具输入并分发调用。科学或领域逻辑由插件负责；跨插件调用走公开 Runtime 命令。

<a id="built-in-plugins"></a>
## 内置插件与工具

| 组件 | 默认状态 | 能力 |
|---|---|---|
| Core | 始终加载 | Runtime、配置、workspace 注册表、统一结果信封、路径守卫、溯源，以及 CLI/Python/MCP 接口和 `core.echo`。 |
| `vasp` | 默认启用 | 有界 P0 读取、workspace 扫描、计算检查、收敛证据、序列提取、计算比较、阶段交接检查、`read_ionic_frames`（`OUTCAR` 逐帧审计），以及原生 DOSCAR/EIGENVAL/PROCAR/电子上下文读取。 |
| `data_export` | 默认启用 | VASP 序列、电子分析、十种科学表及受门禁 MLIP `extxyz` 的导出、清单和独立回读。 |
| `electronic_structure` | 可选 | 经 VASP 公共命令派生 DOS/PDOS、能带、采样路径带隙和 d 带中心。 |
| `thermodynamics` | 可选 | [检查振动模式，计算指定温度的零点能、熵和分子理想气体 Gibbs 校正](CLI.md#振动与热力学)。 |
| `catalysis` | 可选 | [审查中性 PBE 单点，整理吸附能、表面反应能和候选能垒](CLI.md#静态能量与催化分析)。 |
| `qe` | 可选 | [检查 Quantum ESPRESSO PWSCF 输出](CLI.md#quantum-espresso)，按轮读取自洽历史、原子力和应力，按已知目标压力核对变胞复算。可独立启用。 |
| `structure_analysis` | 可选 | [量取位点距离、统计配位、检查松弛约束与同元素位点顺序](CLI.md#结构分析)，[跟踪 XDATCAR 位移和位点距离](CLI.md#轨迹检查)，[按位点核对 Bader 积分](CLI.md#bader-积分)。 |
| `convergence` | 可选 | 汇总 ENCUT、规则 Γ 网格和均匀晶格扫描。按用户给定的单原子能量阈值判定采样结果，见 [使用说明](CLI.md#跨目录收敛分析)。 |
| `sumo` | 可选 | Sumo 3.0.0 能力发现、六个类型化操作，以及兼容的 `sumo.plot` / `sumo.validate` 工具。 |
| `knowledge` | 可选 | 通过 `knowledge.search` 和 `knowledge.read` 进行带引用的本地检索；维护命令仍是受信本地操作。 |
| `compute_jobs` | 可选 | 通过模型工具接口离线准备 Slurm 作业计划与脚本，支持 basic、DOS 和 band 结果集（及受信本机 `dftw compute prepare-derived` 的 schema `4.0` 批量装配提交）；SSH 检查及作业生命周期操作由本机 `dftw compute` 接口执行。 |
| `workflow_board` | 可选 | 默认禁用的脱敏只读任务板投影插件（`workflow_board.list`、`workflow_board.status`），在冻结 MCP 工作区快照下返回暂停门禁、摘要哈希与可选哈希校验事件尾部（[ADR 0030](adr/0030-readonly-mcp-workflow-board.md)）。 |

默认启用 `vasp` 和 `data_export` 时，模型工具目录含 **23 个工具**。启用全部十二个内置插件时共 **57 个工具**。独立 starter 提供 **3 个工具**，即 `core.echo`、`knowledge.search` 和 `knowledge.read`。

> [!IMPORTANT]
> 作业结束不代表科学收敛。文件完整性、解析状态、科学适用性和图像审核属于不同证据。

## 效果展示

![Agent 检查合成 Si 的收敛状态](assets/demo/agent-convergence.png)
*合成 Si（VASP 6.5.0 格式）演示；不是真实计算，也不构成科学验收。*

![合成 Si 的能带与 DOS 图](assets/demo/band-dos.png)
*合成 Si（VASP 6.5.0 格式）演示；不是真实计算，也不构成科学验收。*

![Workbench 计算设置窗口](assets/demo/compute-settings.png)
*隔离临时设置窗口中的 example-cluster 占位值；不是实际站点配置或验收，路径仅作演示。*

## 核心工作流亮点

### 五分钟公开演示（`examples/si650`）

从仓库根目录运行合成 Si 工作流，查看收敛、电子结构分析、数据导出和回读核验。演示使用运行时生成的 fixture，不是 VASP 实算，也不代表硅材料的科学验收。

```powershell
# Windows PowerShell
$work = Join-Path $env:TEMP ("dftw-si650-" + [guid]::NewGuid().ToString("N"))
.\.venv\Scripts\python.exe .\examples\si650\run.py --workdir $work --json
```

```bash
# Linux / macOS
work=$(mktemp -d "${TMPDIR:-/tmp}/dftw-si650-XXXXXX")
.venv/bin/python examples/si650/run.py --workdir "$work" --json
```

如果当前 Python 环境已有 MCP 依赖，在上面的命令中加 `--with-mcp`，即可由一个本机服务导出硅原子坐标，
再通过没有登记源工作区的第二个服务[验证交付文件](MCP.md#合成硅算例的交付验证)。每次使用新的工作目录。

参见[演示说明](../examples/si650/README.md)和[预期结果](../examples/si650/expected.json)。

### 零原始数据催化压测案例（`examples/catalysis_audit`）

支持离线合成（`--mode synthetic`）或联网只读回放公开 CC-BY-4.0 NOMAD 催化归档（`--mode nomad`），验证脏 `OUTCAR` 拒收、XML 回退与跨版本拒绝，仓库内不保存任何第三方原始 VASP 文件：

```bash
work=$(mktemp -d "${TMPDIR:-/tmp}/dftw-cat-XXXXXX")
.venv/bin/python examples/catalysis_audit/run.py --mode synthetic --workdir "$work" --json
```

参见[催化压测案例说明](../examples/catalysis_audit/README.md)。

### 受门禁 MLIP `extxyz` 清洗导出

通过 `vasp.read_ionic_frames` 读取 `OUTCAR` 离子步，再由 `data_export.export_extxyz` 施加显式清洗门禁、执行 VASP `in kB` → `eV/Å³` 应力换算并经 `data_export.validate` 独立语义回读：

```bash
dftw --json call vasp.read_ionic_frames --params '{"workspace_id":"project","calculation_path":"md-run","limit":16}'
dftw --json call data_export.export_extxyz --params '{"workspace_id":"project","calculation_path":"md-run","max_force_ev_per_a":1.0}'
dftw --json call data_export.validate --params '{"manifest_path":"exports/project/md-run/ionic_frames.extxyz.manifest.json"}'
```

### 确定性工序、受控派生输入与只读观察

受信本机 `dftw workflow` 提供 `relax_to_static`、`electronic_bundle` 与强制双闸的离线 `derived_inputs` 配方（`potcar_file_present=false`），并通过 `dftw compute check-potcar` / `prepare-derived` 衔接站端 `POTCAR` 别名装配与 schema `4.0` 批量提交：

```bash
dftw --json workflow prepare project --task gaas-encut --recipe derived_inputs --source-path gaas --calc-type static --scan-mode encut --encut-values 400,500,600 --kmesh 4x4x4 --potcar-alias Ga=Ga_d --potcar-alias As=As
dftw --json workflow approve project --task gaas-encut --spec-sha256 <SPEC_SHA256> --reason "Reviewed scan settings"
dftw --json workflow run project --task gaas-encut
dftw --json workflow verify project --task gaas-encut
dftw --json compute check-potcar SITE_ID LIB_ID --alias Ga_d --alias As
```

可选启用 `workflow_board`（`dftw plugins enable workflow_board`）在 MCP 中只读查询 `workflow_board.list` / `workflow_board.status`。详见 [WORKFLOWS](WORKFLOWS.md) 与 [ADR 0030](adr/0030-readonly-mcp-workflow-board.md)。

### 隔离的三分区用户工作区

`inbox` 必须位于 `security.output_root` 之外；`runs` 和 `deliverables` 位于输出根目录内。

```powershell
dftw workspace init --id catalyst --name "Catalyst project" --inbox-root "D:\DFT\inbox"
dftw workspace paths catalyst
dftw workspace collect catalyst --task review --run-id RUN_ID
```

### 一条命令检查与配置

```powershell
dftw setup check
dftw setup check --component compute --profile SITE_ID
dftw setup check --component sumo
dftw setup sumo --python-executable "D:\sumo-env\Scripts\python.exe" --output-root "D:\DFT\output"
```

`setup check` 在不存在或空 home 上零写入，可先于 `starter init` 运行。Sumo 检查使用隔离临时配置。

### 阶段交接检查

比较松弛阶段 `CONTCAR` 与后续静态计算的 `POSCAR`，并检查源收敛证据和参数差异：

```powershell
dftw --json call vasp.check_stage_handoff --params '{"source_workspace_id":"project","source_calculation_path":"relax","target_workspace_id":"project","target_calculation_path":"static"}'
```

字节一致不证明几何等价。

### Slurm `band` 结果取回

`compute_jobs.prepare` 可指定 `result_set="band"`，在七个基础文件外增加 `EIGENVAL` 和 `PROCAR`，结果清单 schema 为 3.0。取回仍受单文件和站点总量限制。

```powershell
dftw --json call compute_jobs.prepare --params '{"profile_id":"SITE_ID","input_set_id":"INPUT_SET","memory_mib_per_node":8192,"walltime_min":30,"result_set":"band"}'
```

### 公开研究 Skill

[VASP 研究工作流 Skill](../skills/vasp-research-workflow/README.md)（`0.3.0`，含阴性反例解读指南、BibTeX 引用与许可边界）是基于公开 VASP Wiki 独立撰写的跨 Agent 方法指南。清单驱动安装器支持 Windows `scripts/install-skills.ps1`（`-List`/`-Check`/`-TargetDir`）与 Linux/macOS `scripts/install-skills.sh`（`--list`/`--check`/`--target-dir`）；安装后请显式要求 Agent 加载，不会自动更新活跃会话。

<a id="quick-start"></a>
## 快速开始

### 用 Agent 打开项目目录直接开始（Repo-as-Workbench）

使用 DFT Workbench 无需死记每一条命令行参数。直接克隆源码，并用你常用的编码 Agent（如 OpenAI Codex、Claude Code、DSH、Cursor 等）打开项目文件夹即可开始：

```powershell
git clone https://github.com/dlam12138/DFT-Workbench.git
cd DFT-Workbench
```

在项目目录中，三层结构会直接协同配合 Agent 工作：

1. **规则与真实边界**：[AGENTS.md](../AGENTS.md)（及 `CLAUDE.md`）负责把 Agent 路由到对应模块约束、接口契约与 [P0_STATUS.md](P0_STATUS.md) 中的真实已验证范围。
2. **类型化受限工具面**：`dftw mcp serve`、`dftw --json call` 与 Python `Workbench` 共用同一命令总线，让 Agent 只读检查输入、产出经 manifest 回读核验的结果。
3. **可复用科研方法**：[skills/](../skills/README.md) 与本地 `knowledge` 资料库沉淀了绘图工作流和可引用知识卡。

打开目录后，可以直接发给 Agent 这样一段开场提示词：

```text
请先阅读 AGENTS.md 和 docs/P0_STATUS.md。帮我配置好本机 Python 3.13 开发环境
（.[vasp,mcp,dev]），给出我本机登记 VASP 目录为只读 workspace 的命令；登记完成后，
检查 calc-001 的电子与离子收敛状态，并将 ionic_energy 序列导出为带 manifest 校验的 CSV。
```

> [!TIP]
> 并非所有 Agent 宿主都会自动加载仓库指令文件，首轮显式让 Agent 先读 `AGENTS.md` 在任意客户端都可靠生效（详见 [Agent 兼容性](AGENT_COMPATIBILITY.md)）。登记工作区（`dftw workspace add`）与批准 Slurm 作业（`dftw compute approve`）仍由本机用户亲自确认执行。

### 独立 Wheel 与本地 Starter

请按[交付指南](DELIVERY.md)构建并安装 wheel。starter 只能初始化到全新、空的 home，或尚不存在的 home。不要先对该 home 运行 `doctor` 等会创建文件的命令。如果当前 PowerShell 会话设置了 `DFTW_CONFIG`，请先移除该环境变量。

```powershell
# 使用干净 wheel 安装环境中的 dftw
dftw --home E:\dftw-starter-new starter init
dftw --home E:\dftw-starter-new knowledge fetch
dftw --home E:\dftw-starter-new knowledge search "ENCUT" --limit 3
```

starter 导出六张自有知识卡和本地 catalog 资源，注册 `starter` workspace，并且只启用 `knowledge`。fetch 只读取这些本地卡片，不访问网络。适用性保持 unknown；不包含私有 GaAs 数据、第三方快照、OCR 资源或 Sumo 环境。

### 开发者快速开始（Python 3.13：Windows / Linux / macOS）

```powershell
# Windows PowerShell
py -3.13 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[vasp,mcp,dev]"

dftw doctor
dftw plugins list
dftw workspace add --name project --path "E:\path\to\vasp-project"
dftw --json call vasp.scan_workspace --params '{"workspace_id":"project"}'
dftw --json call vasp.inspect_calculation --params '{"workspace_id":"project","calculation_path":"calc-001"}'
dftw --json call data_export.export --params '{"workspace_id":"project","calculation_path":"calc-001","series_name":"ionic_energy","format":"csv"}'
```

```bash
# Linux / macOS
python3.13 -m venv .venv
source .venv/bin/activate
python -m pip install -e ".[vasp,mcp,dev]"
```

查找重复归档时，在扫描参数中增加 `"fingerprint":"p0_sha256"`。请选择已停止写入的目录，
并检查跳过项、缺件和截断情况。见[归档指纹](DATA_SCHEMA.md#归档指纹)。

本机运行要求 CPython 3.13（Windows、Linux 或 macOS）。首次检查若不想使用已有配置，请为诊断单独指定一个 home。

### 可选后端与安装位置说明

**无需**将可选后端或模型手动下载到项目源码目录中。DFT Workbench 运行时不会自动联网装包或下载模型；三类可选后端各自独立存放，并通过本机用户配置（Windows 默认 `%APPDATA%\dft-workbench\config.toml`，macOS 默认 `~/Library/Application Support/dft-workbench/config.toml`，Linux 默认 `~/.config/dft-workbench/config.toml` 或 `$XDG_CONFIG_HOME`，或由 `--home` / `DFTW_HOME` 指定）绑定路径：

| 类别 | 对应后端 | 安装与绑定方式 | 存放位置 |
|---|---|---|---|
| **Python 可选依赖** | `pymatgen`（`[vasp]`）、`mcp`（`[mcp]`）、`dev` | 执行 `pip install "dft-workbench[vasp,mcp]"` 或 `pip install -e ".[vasp,mcp,dev]"` | 当前使用的 Python 3.13 虚拟环境 |
| **独立本地后端** | `Sumo 3.0.0`、`RapidOCR` + ONNX 模型、`MinerU` | 安装在任意独立本地目录或虚拟环境（OCR 亦可用 `knowledge/scripts/install_ocr_site.py`），再通过 `dftw setup sumo --python-executable ...` 或 `config.toml` 的 `[plugins.knowledge]` 绑定路径 | 磁盘任意非 Git 跟踪目录（`.venv-sumo` / `.ocr-site` 仅是受 `.gitignore` 忽略的开发惯例） |
| **外部 / 机群软件** | `VASP`、`Slurm`、`Origin`（可选 OPJU） | 由用户或机群独立安装与授权；Slurm 站点使用 `dftw compute settings` 或 `dftw compute init` 配置 | 远端计算集群或本机独立授权软件 |

随时可运行零写入的 `dftw setup check` 查看哪些组件已就绪或待配置。如果使用编码 Agent 打开本仓库，Agent 会按 [AGENTS.md](../AGENTS.md) 先运行只读诊断、引导将后端安装在仓库跟踪目录之外，并在装包或改写持久配置前征求你的确认。各后端详细配置见 [SUMO_WORKFLOW](SUMO_WORKFLOW.md)、[OCR_BACKEND](../knowledge/OCR_BACKEND.md)、[KNOWLEDGE](KNOWLEDGE.md) 与 [COMPUTE_JOBS](COMPUTE_JOBS.md)。

### 电子结构分析

启用可选分析插件后，通过共享命令总线调用。`data_export.export_electronic` 由 `data_export` 暴露，并在调用时按需使用分析插件。

```powershell
dftw plugins enable electronic_structure
dftw --json call electronic_structure.dos --params '{"workspace_id":"project","calculation_path":"calc-001","energy_reference":"calculation_fermi","limit":64}'
dftw --json call electronic_structure.band_gap --params '{"workspace_id":"project","calculation_path":"calc-001"}'
dftw --json call data_export.export_electronic --params '{"workspace_id":"project","calculation_path":"calc-001","dataset":"pdos","elements":["Ga"],"orbitals":["d"],"format":"csv"}'
```

VASP 原生读取器提供有界 DOSCAR、EIGENVAL、PROCAR 和电子上下文记录。独立分析插件据此计算 DOS/PDOS、能带、采样路径带边和 d 带中心。数据布局和科学验证范围以 [P0_STATUS](P0_STATUS.md) 为准。

<a id="slurm-jobs"></a>
### 导出科学数据表

已登记工作区且有可读的 CONTCAR 时，默认插件可以导出末态位点坐标。
使用新的输出名，保留数据文件和相邻清单。

```powershell
dftw --json call data_export.export_table --params '{"workspace_id":"project","calculation_path":"relax","dataset":"structure","source":"CONTCAR","format":"csv","output_path":"tables/final.csv"}'
dftw --json call data_export.validate --params '{"manifest_path":"tables/final.csv.manifest.json"}'
```

同时看 `data.verified` 和 `data.status`。文件通过核验时，原始科学证据仍可能只有 partial。
其他表的命令和选项见[使用示例](CLI.md#导出科学数据表)与[选择表](API.md#科学数据表导出)。

### VASP 作业提交到 Slurm

桌面环境可用 `dftw compute settings` 打开站点设置表单。无桌面的环境可用 `dftw compute init` 创建配置模板。登记输入集合前，可用 `dftw compute check PROFILE` 预检已保存的站点。输入就绪后，启用可选的 `compute_jobs` 插件并将 `PROFILE`、`INPUT_SET` 替换为已配置的站点和输入集别名，然后依次检查站点、准备计划、审阅并批准具体作业，再用本机 CLI 管理作业：

```powershell
dftw plugins enable compute_jobs
dftw compute check PROFILE INPUT_SET
dftw --json call compute_jobs.prepare --params '{"profile_id":"PROFILE","input_set_id":"INPUT_SET","memory_mib_per_node":2048,"walltime_min":30}'
dftw compute approve RUN_ID
dftw compute submit RUN_ID
dftw compute watch RUN_ID --fetch
```

`compute_jobs.prepare` 会在派生输出根目录生成可审阅的计划和脚本。本机 `watch --fetch` 跟踪已批准的作业，确认终态后取回并核验文件。也可分别用 `sync` 查询和 `fetch` 取回。[Slurm 作业指南](COMPUTE_JOBS.md)

将扫描的 Workbench 作业号传给 `compute analyze-scan`，即可核验归档并执行收敛分析。加 `--watch` 可在同一命令中跟踪已提交作业并取回结果。[按作业号分析](COMPUTE_JOBS.md#按作业号分析收敛扫描)

分析时可用 `--report NAME` 保存报告。用 `dftw compute list-scan-reports` 查找报告名，再用 `dftw compute verify-scan-report NAME` 离线校验。加 `--verify-inputs` 可同时核对本机作业归档。[查找报告](COMPUTE_JOBS.md#查找扫描报告) · [校验报告](COMPUTE_JOBS.md#校验扫描报告)

### Sumo 绘图与操作

安装并配置可选 Sumo 后端，先调用 `sumo.capabilities` 查看已安装 API 的覆盖范围和支持的输入，再选择固定的类型化操作：`sumo.bandplot`、`sumo.dosplot`、`sumo.phonon_bandplot`、`sumo.optplot`、`sumo.bandstats` 或 `sumo.kgen`。兼容的 `sumo.plot` 和 `sumo.validate` 仍可使用。六种操作只接受声明过的类型化参数，不开放任意 CLI flags 或 `kwargs`。

### 科研资料库、PDF、OCR 与 MinerU

使用 `knowledge.search` 和 `knowledge.read` 进行有界、带引用的检索。受信本地维护命令负责 catalog fetch、本地文件入库、索引重建、撤回、校验和评测。没有独立的 `knowledge.import` 命令。

在仓库根目录运行 `python -B knowledge/workflow_cards/evaluate.py`，可离线试用 [12 张工作流卡和 66 道中英文题](../knowledge/workflow_cards/README.md)。每次运行单独建库、逐段回读引用并报告漏检和误报。示例与已安装的 starter 相互独立。

默认 PDF 流程及可选离线 RapidOCR 后端仍可使用。MinerU 4.2.3 是可选的本地 PDF worker，可提取原生文本并对扫描页执行 OCR。OCR 引用保留页码位置，但需要回查源 PDF；OCR 文本不能作为参数值的依据。详见[知识库指南](KNOWLEDGE.md)和[OCR 后端指南](../knowledge/OCR_BACKEND.md)。

### 三种接口保持一致

三种入口调用同一套命令实现：

```powershell
dftw --json call core.echo --params '{"message":"parity"}'
```

```python
from dft_workbench import Workbench

with Workbench.from_config() as workbench:
    print(workbench.call("core.echo", message="parity").to_jsonable())
```

```text
dftw mcp serve
# MCP 客户端通过 tools/list 发现 core_echo，再用 tools/call 调用。
```

MCP 工具名将命令中的点替换为下划线，例如 `core.echo` 对应 `core_echo`。MCP 调用在受限 worker 中执行，并使用连接建立时的配置快照。

## Workspace 与安全模型

注册源目录是由受信本机用户执行的操作：

```powershell
dftw workspace add --name catalyst-project --path "D:\DFT\project"
dftw workspace list
```

工具接收 `workspace_id` 和相对路径，不接受模型任意提供的绝对路径。每次读取时都会重新校验解析后的路径及单个文件；遍历路径、绝对路径、链接、超大文件以及越出注册根目录的路径都会被拒绝。原始 VASP 计算目录保持只读。

模型可见结果不会暴露 POTCAR 正文或原始 traceback。结果仅包含有界、已声明的记录；现有 knowledge search/read 契约允许返回有界的规范化引用段落，且段落正文不会进入日志。

<a id="integrated-projects"></a>
## 接入与参考项目

### 已接入的核心依赖、可选后端与协议

| 项目 | 接入方式与用途 | 随包/环境边界 |
|---|---|---|
| [pymatgen](https://github.com/materialsproject/pymatgen) | 版本范围 `>=2026.1,<2027`；VASP XML、结构和输入解析的可选 `vasp` extra，使用 `Vasprun`、`Poscar`、`Incar` 和 `Kpoints`。 | 可选 Python 依赖；不属于 core 安装。 |
| [Sumo](https://github.com/SMTG-Bham/sumo) | 可选隔离插件使用 `sumo==3.0.0`，提供电子/声子能带、DOS/PDOS、光学响应、能带统计和 k 点路径生成。Sumo 上游 API 还处理其支持的 [Phonopy](https://github.com/phonopy/phonopy) 声子输入和 [SeeK-path](https://github.com/materialscloud-org/seekpath) 高对称 k 路径。 | 通过固定 worker 环境使用可选后端；可用 API 由 `sumo.capabilities` 探测。 |
| [Model Context Protocol Python SDK](https://github.com/modelcontextprotocol/python-sdk) | 固定为 `mcp==2.3.0`，用于本地 stdio 工具服务器和受限 worker 生命周期。 | 可选 `mcp` extra；已验证的 SDK 版本仅此固定版本。 |
| [Pydantic](https://github.com/pydantic/pydantic) | Pydantic v2 严格模型用于校验版本化、强类型数据契约；声明范围为 `>=2.10,<3`。 | Core 依赖。 |
| [tomli-w](https://github.com/hukkin/tomli-w) | 写入 TOML 配置；声明范围为 `>=1.0,<2`。 | Core 依赖。 |
| [Hatchling](https://github.com/pypa/hatch) | `hatchling==1.27.0` 是固定构建工具链的一部分，用于跨平台可复现打包（`py3-none-any`）。 | 构建依赖，不是运行时依赖。 |
| [SQLite FTS5](https://www.sqlite.org/fts5.html) | 为 `knowledge` 插件提供本地全文索引和双语检索。 | 通过 Python 使用本地 SQLite；无需远端检索服务。 |
| [PyMuPDF](https://github.com/pymupdf/PyMuPDF) / [pypdf](https://github.com/py-pdf/pypdf) | `knowledge` 插件可选的原生 PDF 文本提取后端。 | 单独配置的本地 worker 依赖；基础包不会安装。 |
| [RapidOCR](https://github.com/RapidAI/RapidOCR) + [ONNX Runtime](https://github.com/microsoft/onnxruntime) | 可选离线 CPU OCR 后端；文档所述本地环境固定 `rapidocr-onnxruntime==1.3.25` 和 `onnxruntime==1.31.1`。 | 使用独立本地环境和模型资源；不包含在项目 wheel 中。 |
| [MinerU](https://github.com/opendatalab/MinerU) | 可选 PDF 专用 worker，固定为 `4.2.3`，用于原生文本提取和扫描页本地 OCR。 | 需要独立本地环境和已核验的模型文件；不随包分发。 |
| [Slurm](https://slurm.schedmd.com/) + [OpenSSH](https://www.openssh.com/) | 可选 `compute_jobs` 插件准备计划；受信本机命令通过密钥 SSH 执行远端 Slurm 检查和获批作业，涉及 `sbatch`、`squeue`、`sacct`、`srun` 和 `sinfo`。 | Slurm 与远端 VASP 由站点提供；本机宿主需提供可用的 OpenSSH 客户端（`ssh` / `ssh-keygen`）。 |

### 外部协同软件与 Agent 宿主

这些软件和宿主均需由用户或计算站点单独安装，不随 DFT Workbench wheel 分发。

| 软件或宿主 | 与 DFT Workbench 的关系 | 分发与验证边界 |
|---|---|---|
| [VASP](https://www.vasp.at/) | 只读解析、电子结构分析和 Slurm 脚本生成所面向的主要 DFT 引擎。 | 运行 VASP 需要独立的许可证和可执行程序。 |
| [Origin / OriginPro](https://www.originlab.com/) | 可选外部桌面软件，通过 `vasp-origin-tutorial-plots` skill 支持可编辑 `.opju` 工作流。 | 不是运行时依赖，也不包含在 wheel 中。 |
| [OpenAI Codex](https://openai.com/codex/)、[DSH](https://www.npmjs.com/package/%40deepseek-ai/dsh)（`@deepseek-ai/dsh`）和 [Claude Code](https://code.claude.com/docs/en/memory) | 外部 Agent 宿主；项目按 Agent 无关原则设计，并记录 MCP 与指令文件兼容方式。 | 各宿主的指令发现和验收范围不同。详见 [Agent 兼容性](AGENT_COMPATIBILITY.md) 和 [P0 状态](P0_STATUS.md)。 |

### 设计参考与科研生态项目

以下公开项目是科研或架构参考，不是 DFT Workbench 的运行时依赖：

| 项目 | 参考主题 |
|---|---|
| [VASP Wiki](https://www.vasp.at/wiki/) | VASP 输入、标签、收敛和工作流的主要科研资料来源。 |
| [ASE](https://gitlab.com/ase/ase) | 原子结构和计算材料工作流。 |
| [custodian](https://github.com/materialsproject/custodian) | 计算工作流中的错误处理和作业管理边界。 |
| [AiiDA](https://github.com/aiidateam/aiida-core) 与 [aiida-vasp](https://github.com/aiida-vasp/aiida-vasp) | 保留溯源信息的工作流与 VASP 集成设计。 |
| [atomate2](https://github.com/materialsproject/atomate2) | 类型化工作流数据和计算材料工作流。 |
| [pyiron](https://github.com/pyiron/pyiron_base) | 工作流组织和计算材料项目结构。 |

<a id="documentation"></a>
## 文档导航

### 入门

| 文档 | 说明 |
|---|---|
| [项目指令](../AGENTS.md) | 任务路由、工程边界与必读资料 |
| [English README](../README.md) | 英文项目介绍与快速导航 |
| [贡献与验证](CONTRIBUTING.md) | 开发流程和只读文档检查 |
| [CLI 参考](CLI.md) | 本地命令、选项和退出码 |
| [公共 API](API.md) | CLI、Python、MCP、工具 Schema 和调用契约 |
| [MCP 接入](MCP.md) | stdio 配置、工具目录、限额和生命周期 |
| [交付与本地 Starter](DELIVERY.md) | 可复现构建、源码外独立安装与离线 starter |

### 工作流

| 文档 | 说明 |
|---|---|
| [Slurm 作业](COMPUTE_JOBS.md) | 桌面配置、无桌面设置、作业审阅、提交和取回 |
| [确定性科研工序](WORKFLOWS.md) | 版本化配方、任务看板、Policy Seam、`derived_inputs` 与只读 `workflow_board` |
| [催化压测案例](../examples/catalysis_audit/README.md) | 零原始数据离线合成与 NOMAD CC-BY-4.0 回放 |
| [Sumo 工作流](SUMO_WORKFLOW.md) | 后端设置及固定绘图/分析操作 |
| [Sumo Agent 指南](SUMO_AGENT_GUIDE.md) | 操作选择和结果解读 |
| [科研资料库](KNOWLEDGE.md) | 来源、修订、引用、检索和维护 |
| [PDF 与 OCR 后端](../knowledge/OCR_BACKEND.md) | 可选本地 PDF 提取和 OCR 设置 |
| [研究 Skills](../skills/README.md) | 仓库 Skills 和安装边界 |

### 契约与验证

| 文档 | 说明 |
|---|---|
| [架构](ARCHITECTURE.md) | Runtime 分层、依赖和数据流 |
| [插件](PLUGINS.md) | 内置插件契约和扩展边界 |
| [数据 Schema](DATA_SCHEMA.md) | 共用模型、字段和科学状态 |
| [安全模型](SECURITY.md) | workspace、输出、进程和日志边界 |
| [验证计划](VALIDATION.md) | 证据类型和验证方法 |
| [当前状态](P0_STATUS.md) | 唯一权威的实现与验证矩阵 |
| [Agent 兼容性](AGENT_COMPATIBILITY.md) | 指令发现机制及宿主限制 |
| [ADR 索引](adr/README.md) | 架构决策及其状态 |
| [治理承重审查](LOAD_BEARING_AUDIT.md) | 三层治理门禁、散文字节预算与模型换代审查清单 |

### 历史与规划

| 文档 | 说明 |
|---|---|
| [开发任务](DEVELOPMENT_TASKS.md) | 按日期记录的实现任务 |
| [项目规范](../PROJECT_SPEC.md) | 产品设计历史和原始范围 |
| [变更日志](../CHANGELOG.md) | 未发布及已发布变更 |

<a id="validation-scope"></a>
## 验证范围与许可证

Workbench 识别 **VASP 6.4.0–6.4.3 和 6.5.0** 的精确版本证据。跨目录比较能量须使用相同版本。各版本、体系和设置的实测范围见验证矩阵。[P0_STATUS](P0_STATUS.md)

Parquet 导出、原始 CHGCAR 读取器以及多段重启分子动力学分析（物理时间、扩散系数与 RDF）**尚未实现**。原生读取器不会读取 POTCAR 正文、WAVECAR、CHG 或 CHGCAR。适配器 fixture 或代码已实现本身，不能单独作为科学接受证据。

README 和 docs 是源码分发包（sdist）的构建输入；它们不属于运行时 wheel 文档。因此修改文档会改变 sdist 输入，但不代表已构建或验收新的发布包。

> [!TIP]
> 查询后端、宿主、数据集或 VASP 参数是否受支持时，请以 `docs/P0_STATUS.md` 中有日期的证据和边界为准。

### 许可证

Copyright © 2026 `dlam12138`.

DFT Workbench 采用 [MIT License](../LICENSE) 开源许可。

外部软件与可选后端（如 VASP、Origin、Sumo、MinerU 及 OCR 模型）均不随包分发，仍各自遵守其原有许可证。
