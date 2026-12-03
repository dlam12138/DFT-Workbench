# DFT Workbench 项目开发说明书

> 2026-11-09 的历史自用范围为 VASP 6.5.0 GaAs。版本与体系的当前支持和验证范围见 [P0_STATUS](docs/P0_STATUS.md)。
> 科学证据与原始计算只读规则见 [VALIDATION](docs/VALIDATION.md) 和 [SECURITY](docs/SECURITY.md)。

> **文档版本：** 0.1.0\
> 2026-11-10 实施增量：按用户授权增加可选内置 `sumo` 绘图插件，直接生成
> 能带/DOS/PDOS/联图，不依赖 Origin；架构与原始数据只读边界不变。
> 配置和工具见 `docs/SUMO_WORKFLOW.md`；当前范围与验收唯一见 `docs/P0_STATUS.md`。
> 以下第一阶段清单保留历史设计基线，不代表当前只有两个插件。

> **文档状态：** 项目立项与架构设计稿，待审阅\
> **编写日期：** 2026-11-08\
> **项目名称：** DFT Workbench\
> **第一阶段计算引擎：** VASP\
> **目标使用者：** Codex、DSH，以及其他支持 MCP / Agent Skills 的 Agent\
> **开发原则：** 插件化、Agent 无关、本地优先、可追溯、可验证

------------------------------------------------------------------------

## 当前实施增量与历史设计的边界（2026-11-13）

当前实现/验证状态唯一见 [P0_STATUS](docs/P0_STATUS.md)，不是下文原始阶段计划的勾选状态。
已实现 Core/P0 读取导出、可选 Sumo XML 绘图、knowledge 目录/不可变修订/FTS5/原生 PDF 与离线 OCR、有限额及进程回收的 MCP。真实 GaAs/XML 与限定 DSH/Codex 调用路径已有证据；不能扩大为所有材料/版本、LLM/UI 或跨平台验收。

知识修订身份包含 document_id、原始哈希、完整 pipeline policy 和最终正文哈希；历史 manifest/text 不可改写，当前观测和当前管理属性单独存储。实时撤回守卫及版本双侧过滤见 [KNOWLEDGE](docs/KNOWLEDGE.md)。

阶段 3 增加含六张知识卡的离线 starter、显式包资源与可复现构建及源码外安装流程。方法与限制见 [DELIVERY](docs/DELIVERY.md)。

2026-11-23 作业流程增量按已登记的站点、VASP 输入和资源要求生成 Slurm 脚本。用户批准作业后，本机执行器经 SSH 提交、查询并取回结果，后续复用工作区读取及分析流程。[ADR 0013](docs/adr/0013-vasp-compute-jobs.md) · [作业配置与使用](docs/COMPUTE_JOBS.md)

2026-11-25 决定本机宿主仅支持原生 Windows。`dftw`、`python -m dft_workbench`、`Workbench`、starter 和 MCP 在读取配置、创建 home 或启动子进程前统一检查 `sys.platform == "win32"`，不支持的本机平台以稳定错误码 `PLATFORM_UNSUPPORTED` 提前退出；默认 home 为 `%APPDATA%\dft-workbench`。标准发布 wheel 通过固定 Hatchling 的构建 hook 生成当前 Windows 解释器平台标签，锁定交付为 `py3-none-win_amd64`；非 Windows 上的普通和 editable wheel 构建在开始时拒绝，editable 仍保留给 Windows 开发。Windows 客户端经 OpenSSH 使用远端 POSIX/Bash 脚本、LF、远端路径和 Slurm 站点；归档/manifest 的 POSIX 风格语法、V2 逐文件 no-replace、starter 不可覆盖提交和路径守卫不因此删除。[ADR 0014](docs/adr/0014-windows-host-only.md)

**下文第 0 节起是 2026-11-08 原始立项/架构设计基线**，保留“第一阶段”“后续”“未实现”等当时措辞供追溯，不是当前功能状态，也不授权扩大功能或分发内部培训资料。当前具体契约以 AGENTS 链接的实施文档为准；历史设计尚未实施的部分仍只是规划。

------------------------------------------------------------------------

## 0. 执行摘要

DFT Workbench
是一个面向计算材料、计算化学与催化研究的**插件化科研数据处理和分析工作台**。

它不是 DSH 专属插件，也不是 Codex 专属扩展。项目提供一套独立的 Python
Core，并通过统一的能力注册机制向外提供：

1.  **CLI**：供用户、脚本和自动化流程直接调用。
2.  **MCP Server**：供 Codex、DSH 和其他 MCP Client 调用。
3.  **Python API**：供 Jupyter Notebook、科研脚本及其他 Python
    项目复用。
4.  **Agent Skills**：为不同 Agent
    提供统一的科研方法、工作流程和工具使用指导。

项目采用功能插件化结构。第一阶段只实现 VASP
插件，但核心数据模型、插件接口和工具注册机制预留其他 DFT
软件的扩展位置。

### 核心定位

**DFT Workbench
负责计算数据的读取、检查、整理、数值处理和科研分析；Agent
负责理解用户意图、组织工作流程和解释结果；绘图软件负责最终可视化。**

DFT Workbench 不依赖 DSH、Codex 或 Origin 才能运行。

------------------------------------------------------------------------

## 1. 项目背景与边界

### 1.1 与 DSH Origin Studio 的关系

DSH Origin Studio 0.1.1 已完成基础绘图、数据导入、拟合、导出、Origin
工程保存与核验。

Origin Studio 进入维护模式：

-   保留 0.1.1 功能基线。
-   不主动加入 VASP Parser、DFT 计算或催化分析能力。
-   只在发现实际 Bug、安全问题、Origin 兼容问题或明确绘图需求时修改。
-   不把 Origin 作为 DFT Workbench 的运行依赖。

两个项目通过通用数据格式协作：

``` text
VASP 原始计算结果
        |
        v
DFT Workbench
解析 / 检查 / 计算 / 整理 / 溯源
        |
        v
CSV / JSON / Parquet + Manifest
        |
        v
Origin Studio / Python / 其他绘图工具
```

### 1.2 项目目标

-   以 VASP 为第一种计算引擎，建立可靠的数据解析与分析能力。
-   将不同计算软件的解析逻辑隔离在 Engine Adapter 插件中。
-   将通用科研分析逻辑与具体计算软件解耦。
-   用统一命令注册表承载 CLI、MCP 和 Python API。
-   通过 Agent Skills 提供可复用的 DFT 科研方法与工作流程。
-   每项数据、计算结果和结论均保留来源、单位、公式、参数及警告。
-   优先支持 Windows 本地科研环境，同时保持 Linux 可移植性。

### 1.3 非目标

第一阶段不做：

-   VASP 任务提交、队列管理和 HPC 调度。
-   自动修改用户的 INCAR、POSCAR、KPOINTS、POTCAR 等原始文件。
-   自动启动 VASP 计算。
-   自动登录计算集群或保存集群凭据。
-   将 DFT Workbench 做成 DSH 专属 Cordis Plugin。
-   将 DFT Workbench 做成 Codex 专属扩展。
-   内置 LLM 或要求用户购买特定模型服务。
-   将 Origin 自动化作为 Core 的一部分。
-   第一版同时支持 VASP、Gaussian、ORCA、Quantum ESPRESSO、CP2K。
-   让模型直接执行任意 Python、Shell、LabTalk 或系统命令。

------------------------------------------------------------------------

## 2. 总体架构

### 2.1 架构原则

项目分为四个相互独立的层次：

1.  **Core
    Runtime**：插件管理、命令注册、配置、数据模型、权限、溯源和错误处理。
2.  **Functional Plugins**：VASP
    解析、科研分析、数据转换与导出等具体能力。
3.  **Agent Interfaces**：CLI、MCP、Python
    API。它们是调用入口，不是科研计算逻辑。
4.  **Research Skills**：告诉 Agent
    何时调用工具、如何组织科研流程、如何判断证据，不直接替代解析器和数值算法。

``` mermaid
flowchart TB
    subgraph Agents["Agent Clients"]
        Codex["Codex"]
        DSH["DSH"]
        Other["Other MCP / Skills Agents"]
    end

    subgraph Interfaces["统一接入层"]
        MCP["MCP Server"]
        CLI["CLI"]
        API["Python API"]
    end

    subgraph Core["DFT Workbench Core"]
        Registry["Plugin / Command Registry"]
        Schema["Schema Validation"]
        Context["Execution Context"]
        Provenance["Provenance / Validation"]
        Workspace["Workspace & Path Guard"]
    end

    subgraph Plugins["功能插件"]
        VASP["VASP Engine Plugin"]
        Analysis["Analysis Plugins"]
        Export["Data / Export Plugins"]
    end

    subgraph Skills["Research Skills"]
        General["DFT General Workflow"]
        VaspSkill["VASP Research Workflow"]
        Catalysis["Catalysis DFT Workflow"]
    end

    Codex --> MCP
    DSH --> MCP
    Other --> MCP
    Codex --> CLI
    DSH --> CLI
    Other --> API
    MCP --> Registry
    CLI --> Registry
    API --> Registry
    Registry --> Schema
    Registry --> Context
    Context --> Workspace
    Context --> VASP
    Context --> Analysis
    Context --> Export
    VASP --> Provenance
    Analysis --> Provenance
    Export --> Provenance
    Skills -. guide .-> Agents
```

### 2.2 关键决策

-   所有入口都调用同一个命令注册表，不允许 CLI、MCP、Python API
    各自实现一遍业务逻辑。
-   插件之间只通过公开命令/API 调用，不直接 import 其他插件的内部模块。
-   插件只负责自己的功能和数据，不直接修改其他插件的内部状态。
-   Core 不依赖 DSH、Codex 或 Origin 的内部 API。
-   MCP Server 首先采用本地 stdio Transport；远程 HTTP 作为后续能力。
-   第一版只加载项目内置且明确启用的插件；不开放任意目录的 Python
    动态加载。

------------------------------------------------------------------------

## 3. 插件化设计

### 3.1 插件分类

DFT Workbench 采用四类功能插件。

  插件类别             职责                             第一阶段
  -------------------- -------------------------------- --------------------
  Engine Plugin        解析特定计算软件的输入输出文件   VASP
  Analysis Plugin      执行通用科研分析与物理量计算     基础分析能力
  Data Plugin          数据清洗、转换、比较、导出       CSV / JSON
  Integration Plugin   对接外部数据源或专业工具         暂不开放第三方接入

CLI、MCP 和 Python API 属于 Core 的 Transport / Interface 层，不应与
VASP、催化分析等科研功能插件混为一谈。

Research Skills 也不是 Python 功能插件。Skills 是 Agent
的知识与流程包，实际执行仍需调用 Workbench 工具。

### 3.2 第一阶段插件清单

第一阶段只内置：

-   `vasp`：VASP Engine Plugin。
-   `data_export`：通用数据导出能力。

Core 提供命令注册、数据模型、路径安全、Schema 校验和溯源能力。

暂不实现 Gaussian、ORCA、QE、CP2K 插件。只预留统一 Engine Adapter 接口。

### 3.3 插件目录约定

每个插件独立目录，参考 Personal-Assistant 项目的插件组织方式：

``` text
plugins/
└── vasp/
    ├── __init__.py
    ├── plugin.py
    ├── plugin.toml
    ├── tools.toml
    ├── agent.md
    ├── parser/
    │   ├── outcar.py
    │   ├── oszicar.py
    │   ├── vasprun.py
    │   └── inputs.py
    ├── diagnostics/
    │   └── convergence.py
    ├── extractors/
    │   └── series.py
    ├── models.py
    ├── services.py
    └── tests/
```

插件应至少提供：

-   `plugin.toml`：插件身份、版本、API 版本、类型、依赖和可选依赖。
-   `plugin.py`：插件注册入口。
-   `tools.toml`：模型可调用工具声明及参数约束。
-   `agent.md`：插件职责、使用条件、边界和依赖。
-   自己的解析、服务、测试和文档。

建议的插件入口概念：

``` python
PLUGIN_API_VERSION = "1"

def register(registry, context):
    registry.command(
        "vasp.inspect_calculation",
        inspect_calculation,
    )
```

实际签名以 Phase 0 的接口定义为准。

### 3.4 插件注册和工具所有权

借鉴 Personal-Assistant 的命令总线与工具声明机制：

1.  插件由 Core Plugin Manager 按配置加载。
2.  插件通过统一 Registry 注册公开命令。
3.  Core 记录命令所属插件。
4.  插件只能在自己的 `tools.toml` 中声明自己注册的命令。
5.  未注册命令、重复命令和跨插件冒名声明均拒绝。
6.  Schema 验证由 Core 统一执行。
7.  只有启用的插件及其允许的工具才会暴露给 MCP。
8.  禁用插件后，其 CLI/MCP/Python 工具入口均不可用。

命令命名使用稳定命名空间，例如：

``` text
workspace.register
workspace.list

vasp.scan_workspace
vasp.inspect_calculation
vasp.check_convergence
vasp.extract_series
vasp.compare_calculations

dataset.validate
dataset.export
```

MCP 工具名称从命令名映射生成，例如：

``` text
vasp_scan_workspace
vasp_inspect_calculation
vasp_check_convergence
vasp_extract_series
vasp_compare_calculations
dataset_validate
dataset_export
```

工具 Schema 是唯一参数约束来源，不为 CLI、MCP 和 Python API
分别维护三套参数规则。

### 3.5 插件依赖与隔离

-   插件必须声明 `depends` 和 `optional_dependencies`。
-   Core 检查缺失依赖、版本不兼容和依赖循环。
-   插件不得直接 import 其他插件的内部模块。
-   跨插件调用走 `context.call()` 或 Core 暴露的稳定服务接口。
-   每个插件只管理自己的数据和输出命名空间。
-   禁止插件绕过 Core 直接修改其他插件的数据。
-   插件初始化失败不能静默伪装成加载成功。

第一版不为每个插件单独启动一个进程。参考 Personal-Assistant
的取舍，先使用一个轻量 Runtime
和延迟导入的可选依赖；只有性能、安全或稳定性测试证明有必要时，才引入独立
Worker。

### 3.6 外部第三方插件

第一版不开放任意本地目录动态加载。

未来可通过 Python Packaging Entry Points
或签名/摘要校验的插件包扩展，但必须先稳定：

-   Plugin API Version。
-   权限声明。
-   依赖解析。
-   插件来源与版本记录。
-   插件启停和卸载。
-   安全审计与兼容性测试。

------------------------------------------------------------------------

## 4. Agent 无关的接入方式

### 4.1 CLI

CLI 是最基础、最容易调试的入口。

建议命令：

``` powershell
dftw doctor
dftw plugins list
dftw plugins enable vasp

dftw workspace add --name catalyst-project --path "D:\DFT\project"
dftw workspace list

dftw vasp scan --workspace catalyst-project
dftw vasp inspect --workspace catalyst-project --calculation calc-001
dftw vasp convergence --workspace catalyst-project --calculation calc-001
dftw vasp extract --workspace catalyst-project --calculation calc-001 --series ionic_energy

dftw dataset validate --manifest "D:\DFT\analysis\manifest.json"
dftw dataset export --dataset calc-001 --format csv
```

CLI 命令只是公开命令注册表的适配层，不允许 CLI 另写一套分析实现。

### 4.2 MCP Server

MCP 是 Codex、DSH 和其他 Agent 共用的主要接口。

第一阶段支持：

-   MCP stdio。
-   `initialize` / `tools/list` / `tools/call`。
-   参数 Schema。
-   标准错误码。
-   有界请求和响应。
-   超时和进程退出检测。
-   工具列表只暴露已启用插件的能力。

第一版不实现远程公网 MCP Server，不提供任意 URL、Header、Cookie、Shell
或 Python 执行入口。

MCP Server 启动方式示意：

``` powershell
dftw mcp serve
```

Codex 与 DSH 分别配置同一个本地 MCP Server。具体配置文件位置由各自的
Agent Adapter 文档说明，不能把 DSH 或 Codex 的配置格式写进 Core。

### 4.3 Python API

Python API 供 Notebook、科研脚本和其他项目使用：

``` python
from dft_workbench import Workbench

workbench = Workbench.from_config()

result = workbench.call(
    "vasp.inspect_calculation",
    workspace="catalyst-project",
    calculation="calc-001",
)
```

API 返回统一的结构化结果，不返回依赖 Agent 展示格式的自然语言段落。

### 4.4 三种入口必须共用一套实现

``` text
CLI ---------\
MCP ----------> Command Registry -> Plugin Handler -> Core Services
Python API --/
```

任何功能只能实现一次。

------------------------------------------------------------------------

## 5. 配置、Workspace 与文件权限

### 5.1 配置位置

使用独立的 DFT Workbench 用户配置目录，不读取或修改 DSH
Profile，也不依赖 Codex 配置。

建议支持：

-   Windows：`%APPDATA%\dft-workbench\config.toml`
-   Linux：`~/.config/dft-workbench/config.toml`
-   环境变量：`DFTW_HOME` 可覆盖默认目录。

### 5.2 配置示例

``` toml
[core]
enabled_plugins = ["vasp", "data_export"]
data_dir = ""

[security]
allowed_roots = ["D:/DFT"]
output_root = "D:/DFT/WorkbenchOutput"
follow_symlinks = false
max_file_size_mb = 512
max_workspace_depth = 5
max_scan_results = 500

[mcp]
transport = "stdio"
max_message_bytes = 2097152
request_timeout_seconds = 120

[plugins.vasp]
enabled = true
parser_mode = "quick"
```

具体字段以实现时的配置 Schema 为准。

### 5.3 Workspace 注册

MCP 工具不应允许 Agent 随意传入任意磁盘路径。

推荐流程：

1.  用户通过本机 CLI 显式注册工作目录。
2.  Core 为 Workspace 生成稳定 ID。
3.  MCP 工具使用 `workspace_id` 和相对路径定位数据。
4.  每次读取重新验证真实路径。
5.  输出写入配置的独立输出目录。

例如：

``` text
workspace_id: catalyst-project
root: D:\DFT\project
```

Agent 只看到已注册的 Workspace，不获得整个磁盘的访问权。

### 5.4 安全要求

-   原始 VASP 文件默认只读。
-   禁止越界路径、目录穿越、符号链接逃逸和 sibling-prefix 绕过。
-   Windows 路径比较需处理大小写、短路径/长路径和 UNC。
-   不递归扫描整个磁盘。
-   扫描深度、目录数量、单文件大小均有上限。
-   输出目录与原始计算目录分离。
-   默认禁止覆盖已有文件。
-   不执行任意 Shell、Python、LabTalk 或系统命令。
-   不把完整文件内容写入日志。
-   工具错误向 Agent 返回稳定错误码，不泄漏本机绝对路径和内部堆栈。

### 5.5 POTCAR 与隐私

-   不把 POTCAR 内容复制到导出目录或 Git。
-   只有在确有需要时提取必要元数据，例如 TITEL、ENMAX。
-   不把 POTCAR 原文放入模型上下文。
-   WAVECAR、CHGCAR 等大型文件不默认读取或复制。
-   原始计算目录不上传云端。
-   Git 默认使用 Private
    仓库；公开发布前必须检查训练资料、测试数据和用户计算文件的许可与隐私。

------------------------------------------------------------------------

## 6. 统一数据模型与溯源

### 6.1 基本数据对象

Core 定义统一模型：

-   `Workspace`
-   `Calculation`
-   `Structure`
-   `CalculationParameters`
-   `EnergyRecord`
-   `ConvergenceAssessment`
-   `DataSeries`
-   `AnalysisResult`
-   `DatasetManifest`
-   `SourceFile`

具体字段由 JSON Schema 和 Python 类型模型共同约束。

### 6.2 数据状态

所有工具结果必须区分：

-   `ok`：完整成功。
-   `partial`：部分数据成功，存在警告或缺失项。
-   `unknown`：证据不足，不能判断。
-   `invalid`：输入文件或数据结构不满足要求。
-   `error`：执行失败。

不能把缺失值转换成 0，也不能把解析失败转换成空结果。

### 6.3 数值来源类型

每个结果字段标明：

-   `read`：从文件直接读取。
-   `computed`：使用明确公式计算。
-   `interpreted`：基于证据作出的科学解释。

不能把模型推断标记为文件直接读取的结果。

### 6.4 单位规范

第一阶段统一使用：

  物理量   标准单位
  -------- -----------------------------
  能量     eV
  长度     Å
  力       eV/Å
  应力     kBar 或明确转换后的 GPa
  磁矩     μB
  角度     degree
  DOS      states/eV，并说明归一化口径

原始单位和转换后的单位都应记录。禁止在没有转换记录的情况下混合不同单位。

### 6.5 Manifest

每次数据导出生成 `manifest.json`，至少包含：

-   Schema 版本。
-   Workbench 版本。
-   插件名称和版本。
-   Parser 名称和版本。
-   源文件相对路径、大小、SHA256。
-   解析时间。
-   解析模式和参数。
-   数据集类型。
-   列名称、单位和物理意义。
-   原始值/派生值标记。
-   公式和假设。
-   警告、缺失字段和错误。
-   输出文件路径与 SHA256。

示意：

``` json
{
  "schema_version": "1.0",
  "workbench_version": "0.1.0",
  "plugin": {
    "name": "vasp",
    "version": "0.1.0"
  },
  "parser": {
    "name": "pymatgen",
    "version": "verified-at-runtime"
  },
  "dataset": {
    "kind": "ionic_energy_series",
    "status": "ok",
    "columns": [
      {
        "name": "ionic_step",
        "unit": "1",
        "source_type": "read"
      },
      {
        "name": "free_energy_F",
        "unit": "eV",
        "source_type": "read"
      }
    ]
  },
  "source_files": [],
  "warnings": []
}
```

该结构是设计示意，最终以正式 Schema 为准。

------------------------------------------------------------------------

## 7. 第一阶段 VASP 插件功能范围

### 7.1 P0：基础文件读取

  文件            第一阶段能力
  --------------- ------------------------------------
  `OUTCAR`        能量、力、应力、磁矩、计算结束证据
  `OSZICAR`       SCF 与离子步能量序列
  `vasprun.xml`   结构化结果、参数、结构及离子步信息
  `INCAR`         计算参数读取
  `KPOINTS`       k 点设置读取
  `POSCAR`        初始结构读取
  `CONTCAR`       最终结构读取

优先使用 pymatgen 的成熟解析器，不从头重写所有文件格式解析。

ASE 可作为后续结构和轨迹处理的可选依赖；py4vasp 只在确认用户有
`vaspout.h5` 且 VASP 环境满足要求后再评估。

### 7.2 P1：后续电子结构

-   `DOSCAR`：总态密度。
-   `PROCAR`：投影能带。
-   `EIGENVAL`：本征值。
-   DOS / PDOS 提取。
-   自旋分辨数据。
-   能带数据。
-   d-band center。

注意：PROCAR 的投影能带数据不能简单等同于 DOSCAR 的 PDOS。

### 7.3 P2：高级数据

-   `CHGCAR`：电荷密度网格。
-   `LOCPOT`：局域静电势。
-   `XDATCAR`：分子动力学轨迹。
-   `vaspout.h5`：HDF5 输出。
-   Bader 电荷。
-   RDF、MSD 等轨迹统计。

### 7.4 第一版五个核心工具

#### `vasp.scan_workspace`

扫描已注册 Workspace
中的计算目录，识别文件、目录结构、文件大小和完整性线索。

#### `vasp.inspect_calculation`

提取计算版本、元素组成、原子数、结构、参数、能量、力、应力和磁矩。

#### `vasp.check_convergence`

分别判断：

-   电子收敛。
-   离子收敛。
-   计算是否正常完成。

状态使用
`converged`、`not_converged`、`not_applicable`、`unknown`，并返回证据文件和判断依据。

#### `vasp.extract_series`

第一阶段支持：

-   离子步能量序列。
-   SCF 能量序列。
-   力汇总序列。

最大力定义：

\[ F\_{`\max`{=tex}}=`\max`{=tex}\_i\|`\mathbf{F}`{=tex}\_i\| \]

原子力向量 RMS 定义：

\[ F\_{`\mathrm{RMS}`{=tex}}=
`\sqrt{\frac{1}{N}\sum_{i=1}^{N}\|\mathbf{F}_i\|^2}`{=tex} \]

必须明确这不是逐分量 RMS。

#### `vasp.compare_calculations`

比较多个计算目录的元素组成、原子数、参数、能量、收敛状态和计算条件。

比较结论使用：

-   `comparable`
-   `partially_comparable`
-   `not_comparable`
-   `unknown`

不得直接按不同原子数、不同组成或不同参考态的总能量排序。

### 7.5 能量定义

至少区分：

-   `free_energy_TOTEN_eV`
-   `energy_without_entropy_eV`
-   `energy_sigma_to_zero_eV`

具体字段必须与实际 VASP 输出和 Parser API
对应。不能把不同能量定义统一命名为含糊的 `total_energy`。

------------------------------------------------------------------------

## 8. 科研分析插件规划

VASP Parser 只负责读取和规范化数据。公式计算和科学解释属于 Analysis
Plugin。

### 8.1 未来插件

  插件                     功能
  ------------------------ --------------------------------
  `convergence`            数值收敛和计算质量诊断
  `electronic_structure`   DOS、PDOS、能带、磁矩、d-band
  `catalysis`              吸附能、反应能、能垒
  `thermodynamics`         ZPE、熵、Gibbs 自由能
  `structure_analysis`     配位环境、键长、结构比较
  `charge_analysis`        电荷差分、Bader 结果整理
  `ml_catalysis`           催化数据集整理、特征和模型评估

第一阶段只实现基础收敛检查和数据提取，不提前宣传上述后续能力。

### 8.2 物理量计算要求

每项公式必须有：

-   公式。
-   输入物理量。
-   单位。
-   参考态。
-   计量系数。
-   符号约定。
-   必需修正项。
-   缺失数据处理。
-   测试用参考结果。

例如吸附能：

\[ E\_{`\mathrm{ads}`{=tex}}= E\_{`\mathrm{slab+adsorbate}`{=tex}}
-E\_{`\mathrm{slab}`{=tex}} -E\_{`\mathrm{adsorbate}`{=tex}} \]

必须记录三个能量各自的计算来源和参考态，不能只让 Agent
自由拼接目录名称后计算。

Gibbs
自由能计算必须明确温度、ZPE、熵、溶剂及其他修正项是否存在。缺失时不得给出伪精确结果。

------------------------------------------------------------------------

## 9. Research Skills 体系

### 9.1 与功能插件分离

Skills 负责：

-   任务分类。
-   科研流程指导。
-   参数与证据检查。
-   工具选择。
-   结果解释规范。
-   报告组织。

Python 插件负责：

-   文件解析。
-   数值计算。
-   数据转换。
-   验证和导出。

Skill 不能假装具有尚未实现的 Parser 能力。

### 9.2 研究流程的来源

适配后的研究流程及其分发边界见 [ADR 0006](docs/adr/0006-skill-adaptation.md)。
现有绘图流程见 [Skills](skills/README.md)。

### 9.3 建议的 Skill 清单

``` text
skills/
├── dft-general-workflow/
├── dft-vasp-research-workflow/
├── vasp-data-analysis/
├── vasp-convergence-diagnostics/
├── electronic-structure-analysis/
├── catalysis-dft-analysis/
├── hydroformylation-dft-workflow/
└── single-atom-catalysis/
```

第一阶段只整理并适配前四项中的通用 DFT、VASP 工作流、VASP
数据分析和收敛诊断。

### 9.4 多 Agent 安装

各宿主的加载路径按其配置选择。安装前核对版本、目标目录与同名冲突。
可显式读取 [Skills](skills/README.md) 中的源指引。

------------------------------------------------------------------------

## 10. 技术选型

  层次          建议                           说明
  ------------- ------------------------------ --------------------------
  语言          Python                         科学计算生态成熟
  包管理        `pyproject.toml`               可选依赖和可复现安装
  VASP 解析     pymatgen                       第一解析引擎
  结构辅助      ASE                            后续按需加入
  HDF5 后处理   py4vasp                        后续可选
  MCP           官方 MCP Python SDK            独立 MCP Server
  CLI           Typer 或 argparse              先评估依赖，避免重复框架
  数据模型      Pydantic v2 或等价强类型模型   统一输入输出验证
  表格数据      pandas / NumPy                 解析和数值处理
  导出          CSV / JSON，Parquet 后续       通用数据交换
  测试          pytest                         单元、集成、参考数据
  CI            GitHub Actions                 Windows + Linux

### 10.1 依赖原则

-   pymatgen 放在 VASP 插件的可选依赖组中。
-   MCP SDK 放在 MCP 接口的可选依赖组中。
-   不要求只使用某一个 Agent。
-   不将 DFT 依赖安装到 Origin Studio 的 Python 环境。
-   不使用无版本约束的生产依赖。
-   先验证 Python 3.13.3 与 Windows x64，再声明兼容范围。
-   ASE、py4vasp、phonopy、sumo 等不在第一阶段全部安装。

### 10.2 初步安装形态

建议支持：

``` powershell
py -3.13 -m venv .venv
.\.venv\Scripts\Activate.ps1

python -m pip install -e ".[vasp,mcp]"
dftw doctor
dftw plugins list
dftw mcp serve
```

正式依赖版本必须经安装、CI 和真实数据测试后固定。

------------------------------------------------------------------------

## 11. 建议仓库目录

``` text
dft-workbench/
├── AGENTS.md
├── README.md
├── CHANGELOG.md
├── pyproject.toml
├── LICENSE
├── .gitignore
│
├── src/
│   └── dft_workbench/
│       ├── __init__.py
│       ├── core/
│       │   ├── runtime.py
│       │   ├── registry.py
│       │   ├── plugin_manager.py
│       │   ├── context.py
│       │   ├── config.py
│       │   ├── schemas.py
│       │   ├── errors.py
│       │   ├── workspace.py
│       │   ├── security.py
│       │   └── provenance.py
│       │
│       ├── interfaces/
│       │   ├── cli/
│       │   ├── mcp/
│       │   └── python_api.py
│       │
│       └── plugins/
│           ├── vasp/
│           │   ├── __init__.py
│           │   ├── plugin.py
│           │   ├── plugin.toml
│           │   ├── tools.toml
│           │   ├── agent.md
│           │   ├── parser/
│           │   ├── diagnostics/
│           │   ├── extractors/
│           │   └── models.py
│           │
│           └── data_export/
│               ├── plugin.py
│               ├── plugin.toml
│               ├── tools.toml
│               └── exporters/
│
├── skills/
│   ├── dft-general-workflow/
│   ├── dft-vasp-research-workflow/
│   ├── vasp-data-analysis/
│   └── vasp-convergence-diagnostics/
│
├── scripts/
│   └── dev.ps1
│
├── tests/
│   ├── core/
│   ├── plugins/
│   │   └── vasp/
│   ├── interfaces/
│   │   ├── cli/
│   │   └── mcp/
│   ├── fixtures/
│   └── integration/
│
├── docs/
│   ├── ARCHITECTURE.md
│   ├── PLUGINS.md
│   ├── MCP.md
│   ├── CLI.md
│   ├── DATA_SCHEMA.md
│   ├── SECURITY.md
│   ├── VALIDATION.md
│   ├── ROADMAP.md
│   └── adr/
│
└── examples/
    ├── vasp/
    └── datasets/
```

目录可以根据 Phase 0 实际实现调整，但必须保持 Core、插件、接口和 Skills
的边界。

------------------------------------------------------------------------

## 12. 第一阶段 MVP 的验收标准

第一阶段的目标不是功能数量，而是完整闭环。

### 12.1 环境与插件

-   [ ] Windows 11 x64 可安装。
-   [ ] Python 3.13.3 安装和导入验证通过。
-   [ ] `dftw doctor` 能检查环境。
-   [ ] 插件可启用、禁用和列出。
-   [ ] 插件依赖缺失时明确失败。
-   [ ] 未启用插件的工具不出现在 MCP 工具列表。
-   [ ] 重复命令、跨插件工具冒名声明被拒绝。

### 12.2 VASP 数据

-   [ ] 扫描已注册 Workspace。
-   [ ] 识别 P0 文件。
-   [ ] 提取计算参数、结构和能量。
-   [ ] 分开判断电子收敛、离子收敛和计算完整性。
-   [ ] 提取离子步能量、SCF 序列和力汇总。
-   [ ] 比较多组计算并检查可比性。
-   [ ] 输出 CSV、JSON 和 Manifest。
-   [ ] 导出后重新读取，数值和单位一致。
-   [ ] 原始计算文件没有修改。

### 12.3 Agent 接入

-   [ ] CLI 能调用 VASP 插件。
-   [ ] Python API 能调用相同的命令。
-   [ ] MCP `tools/list` 与插件启用配置一致。
-   [ ] MCP `tools/call` 能执行真实 VASP 数据读取。
-   [ ] Codex 能连接本地 MCP Server。
-   [ ] DSH 能连接同一 MCP Server。
-   [ ] 两个 Agent 不需要各自安装或实现 VASP Parser。
-   [ ] Agent Skills 可分别安装到 Codex 和 DSH。
-   [ ] 安装 Skills 不修改 Agent 的其他 Profile 和配置。

### 12.4 质量与隐私

-   [ ] Windows 单元测试通过。
-   [ ] Linux 单元测试通过。
-   [ ] Python Parser 有参考数据测试。
-   [ ] MCP 协议、超时、退出和异常均有测试。
-   [ ] 路径越界、符号链接逃逸和覆盖保护有测试。
-   [ ] 日志不包含原始计算文件正文。
-   [ ] POTCAR 内容不被复制或提交。
-   [ ] 不存在未经许可的用户计算数据。
-   [ ] 真实 VASP 测试和合成测试分开报告。
-   [ ] 未完成的测试不能写成通过。

### 12.5 Origin 数据交接

-   [ ] CSV 能被 Origin Studio 0.1.1 导入。
-   [ ] 列名、单位和物理意义完整。
-   [ ] Manifest 能追溯原始计算文件。
-   [ ] Origin 绘图不改变原始数据。
-   [ ] 输出 OPJU 和图片能独立重开/核验。

------------------------------------------------------------------------

## 13. 开发路线

### Phase 0：项目骨架与架构验证

-   建立仓库和 Python 包。
-   实现 Core Runtime、Plugin Registry、Plugin Manager。
-   定义插件 API 和工具 Schema。
-   实现 Workspace 与路径安全。
-   实现 CLI、MCP stdio 和 Python API 的最小可运行版本。
-   建立 Windows CI。
-   适配用户上传的 DFT/VASP Skill。

验收：空插件可以注册、启停；CLI、MCP、Python API 调用同一个测试命令。

### Phase 1：VASP 基础解析

-   OUTCAR、OSZICAR。
-   vasprun.xml。
-   INCAR、KPOINTS、POSCAR、CONTCAR。
-   工作目录扫描。
-   计算信息提取。
-   收敛诊断。
-   离子步/SCF/力序列。
-   多计算比较。
-   CSV/JSON/Manifest。

验收：真实 VASP 数据可以通过 CLI、MCP 和 Python API 读取与导出。

### Phase 2：Agent 工作流

-   完善 MCP Schema 和错误语义。
-   Codex 接入验收。
-   DSH 接入验收。
-   Skill 安装器。
-   VASP 数据分析 Skill。
-   收敛诊断 Skill。
-   Agent 与工具的端到端测试。

验收：Codex 和 DSH 使用同一个本地 Workbench，无需重复安装解析能力。

### Phase 3：电子结构分析

-   DOS / PDOS。
-   能带。
-   自旋分辨数据。
-   磁矩。
-   d-band center。
-   电子结构数据导出。

验收：有已知参考数据、数值对照和 Origin 绘图闭环。

### Phase 4：催化分析

-   吸附能。
-   反应能。
-   活化能。
-   ZPE 与热力学校正。
-   Gibbs 自由能。
-   反应路径比较。
-   单原子催化相关分析。

验收：每个物理量有明确参考态、单位、公式、适用条件和测试结果。

### Phase 5：其他计算引擎

按实际需求逐个增加：

-   Quantum ESPRESSO。
-   Gaussian。
-   ORCA。
-   CP2K。

新增计算软件时只增加对应 Engine Plugin，并转换为统一数据模型，不改动
Core 和 Agent 接口。

------------------------------------------------------------------------

## 14. 测试与工程治理

### 14.1 测试层次

1.  Core 单元测试：注册、插件所有权、Schema、配置和路径。
2.  Parser 单元测试：各 VASP 文件的字段提取。
3.  科学数值测试：公式、单位、边界条件和参考结果。
4.  MCP 协议测试：握手、工具目录、调用、错误、超时和退出。
5.  CLI/Python API 测试：同一输入得到一致结果。
6.  集成测试：真实 VASP 数据。
7.  Agent 测试：Codex 与 DSH 分别连接同一 MCP Server。
8.  Origin 联调：导出数据进入 Origin Studio。

### 14.2 测试数据管理

-   优先使用明确来源和许可的公开测试数据。
-   合成数据只能验证格式和边界，不能代替真实计算验证。
-   用户真实计算数据未经允许不得进入 Git。
-   POTCAR、WAVECAR、CHGCAR 等不进入测试仓库。
-   对真实数据测试记录 VASP 版本、文件来源和脱敏情况。
-   科学结果必须有参考值或独立计算交叉验证。

### 14.3 工程治理

-   使用 `AGENTS.md` 统一 Codex/Agent 开发约束。
-   每个插件有自己的 `agent.md`。
-   重要架构变更使用 ADR 记录。
-   版本使用 SemVer。
-   CI 至少覆盖 Windows 和 Linux。
-   不允许 CI 失败时绕过质量门发布。
-   不把模拟 Agent 测试写成真实 Codex/DSH 验收。
-   不把文档完成写成代码功能完成。

------------------------------------------------------------------------

## 15. 项目安全原则

1.  默认本地运行，原始 VASP 文件不上传云端。
2.  只访问用户显式注册的 Workspace。
3.  原始计算目录只读。
4.  输出目录独立且默认不覆盖。
5.  不允许任意 Shell/Python 执行。
6.  MCP 工具只暴露固定、经过 Schema 校验的能力。
7.  插件必须显式启用。
8.  第三方插件默认不自动加载。
9.  日志只记录必要元数据和错误码，不记录文件正文。
10. 解析失败、字段缺失和科学不确定性必须明确报告。
11. 模型输出和原始文件证据严格区分。
12. 不将内部实验室资料、培训材料和用户计算数据擅自公开。

------------------------------------------------------------------------

## 16. 与 Personal-Assistant 项目的借鉴关系

本项目借鉴其架构原则，而不是复制其运行时。

### 16.1 直接借鉴

-   一个功能一个插件目录。
-   `plugin.py` 负责注册能力。
-   `agent.md` 说明插件职责、边界和依赖。
-   `tools.toml` 声明模型可用工具及参数约束。
-   Core 命令总线统一 CLI 和工具入口。
-   插件之间通过 `ctx.call()` 或公开 API 通信。
-   插件只管理自己的数据。
-   插件启停通过配置控制。
-   MCP 外部适配采用固定版本、目录核验、权限过滤和错误收敛。

### 16.2 不复制的部分

-   DSH headless 模型运行时。
-   DSH 原生工具 guard。
-   个人助手的邮件、记忆、手机通道和任务调度。
-   个人助手的 SQLite 业务表。
-   DSH 专属 Cordis Plugin。
-   个人助手对 QQ/钉钉的通道适配。

DFT Workbench 自己提供 Core Runtime 和 MCP Server，任何 Agent 都只是
Client。

------------------------------------------------------------------------

## 17. 当前已知风险与待验证项

  --------------------------------------------------------------------------
  项目                       当前状态                处理方式
  -------------------------- ----------------------- -----------------------
  Python 3.13 + pymatgen     待验证                  Phase 0 安装测试
  Windows 兼容性                                     

  MCP Python SDK 与          待验证                  分别做真实连接测试
  Codex/DSH 客户端兼容性                             

  VASP 不同版本输出差异      未完成                  建立 Parser
                                                     Compatibility Matrix

  大型 vasprun.xml 内存占用  未实测                  使用真实文件基准测试

  第三方插件安全加载         暂不开放                等插件 API 稳定后再设计

  Skill 两端安装路径         需适配                  分别实现并测试安装器

  实验室培训资料再分发权限   待确认                  未确认前不公开提交

  远程 MCP 服务              不在第一阶段            先本地 stdio
  --------------------------------------------------------------------------

------------------------------------------------------------------------

## 18. 第一轮开发的明确任务

收到本说明书后，Agent 不应直接开始大规模编码。

第一轮应只完成 Phase 0 的技术审查和设计产物：

1.  审查本说明书与 Personal-Assistant 插件架构的映射。
2.  审查研究流程的适配和使用权限。
3.  验证 Python 3.13.3、pymatgen、MCP SDK 的 Windows 安装可行性。
4.  确定插件 Manifest、注册接口和工具 Schema。
5.  确定统一数据模型和错误码。
6.  确定 Workspace 与路径安全策略。
7.  确定 Codex 和 DSH 的 MCP 接入方案。
8.  产出 ADR、目录树、开发任务拆分和验收测试计划。

**Phase 0 审查完成并经用户确认后，再开始 Phase 1 VASP Parser 实现。**

------------------------------------------------------------------------

## 19. 项目立项结论

DFT Workbench 应当是一个独立、插件化、Agent 无关的科研数据工作台。

其长期价值不是让某一个 Agent 学会读 VASP
文件，而是将科研计算数据解析、数值处理、科学分析和数据溯源沉淀为可复用的软件能力。

最终形态：

``` text
                 DFT Workbench
                        |
        +---------------+---------------+
        |               |               |
      Codex            DSH          Other Agents
        |               |               |
        +---------------+---------------+
                        |
                  Shared MCP
                        |
                 Core Runtime
                        |
              Plugin / Command Bus
                        |
          +-------------+-------------+
          |             |             |
         VASP        Analysis       Export
          |             |             |
          +-------------+-------------+
                        |
              Structured Datasets
                        |
            Origin / Python / Others
```

**短期目标：** 先把 VASP 的读取、检查、提取和导出做可靠。

**中期目标：** 增加电子结构和催化分析插件。

**长期目标：** 让不同
Agent、不同计算引擎和不同科研软件共享同一套数据处理与分析能力。

------------------------------------------------------------------------

## 附录 A：项目参考资料

### 技术参考

-   [pymatgen](https://pymatgen.org/)
-   [ASE](https://ase-lib.org/)
-   [VASP Wiki](https://vasp.at/wiki/)
-   [py4vasp](https://vasp.at/py4vasp/latest/)
-   [Model Context Protocol](https://modelcontextprotocol.io/)
-   [Agent Skills](https://agentskills.io/)

------------------------------------------------------------------------

**文档结束**
