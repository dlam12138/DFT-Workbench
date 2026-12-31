# 架构说明

[← README](../README.md) · [简体中文说明](README.zh-CN.md) · [公共 API](API.md) · [ADR 索引](adr/README.md) · [当前验证范围](P0_STATUS.md)

## 1. 目标边界

DFT Workbench 是独立的本地科研数据处理工作台，不依赖 DSH、Codex 或 Origin。
第一阶段以 VASP 为 Engine Plugin，但 Core 不为 VASP 增加特判。

> [!NOTE]
> 本机宿主支持原生 Windows、Linux 与 macOS（CPython 3.13）。三个接口、starter 和 MCP 在读取配置、创建 home 或启动 worker 之前统一检查宿主平台；其他本机操作系统以 `PLATFORM_UNSUPPORTED` 提前退出。所有受支持平台通过 OpenSSH 驱动远端 POSIX/Bash Slurm 站点，归档/manifest 也统一使用 POSIX 风格相对路径。见 [ADR 0026](adr/0026-cross-platform-local-host.md)（取代 [ADR 0014](adr/0014-windows-host-only.md)）。

```mermaid
flowchart LR
    User["Agent or local user"]

    subgraph Interfaces["Interfaces"]
        CLI["CLI (dftw)"]
        MCP["MCP stdio"]
        Worker["Bounded MCP worker"]
        Python["Python API (Workbench)"]
        MCP --> Worker
    end

    subgraph Core["Core Runtime"]
        Runtime["Runtime.call"]
        Registry["Command Registry"]
        Handler["Plugin Handler"]
        Workspace["Workspace / Path Guard"]
        Schema["Tool Schema Validation"]
        Result["Result Envelope / Error Codes"]
        Audit["Provenance / Audit"]
        Runtime --> Registry --> Handler
        Runtime --> Workspace
        Runtime --> Schema
        Runtime --> Result
        Runtime --> Audit
    end

    User --> CLI
    User --> MCP
    User --> Python
    CLI --> Runtime
    Worker --> Runtime
    Python --> Runtime
```

## 2. 模块

| 模块 | 职责 |
|---|---|
| `core/runtime.py` | 构建运行时，统一执行命令，生成结果信封和 doctor 信息；管理按顶层调用、Runtime、owner 隔离的临时存储生命周期 |
| `core/registry.py` | 命令注册、插件所有权、工具声明和 MCP 名称映射 |
| `core/plugin_manager.py` | 发现内置插件、校验 Manifest、依赖排序、加载/失败隔离 |
| `core/config.py` | 配置读取、校验、原子保存、路径基准 |
| `core/workspace.py` | Workspace 注册表和只读路径解析 |
| `core/process.py`、`core/_posix_guardian.py` | 跨平台进程 containment：Windows `WindowsJob`（`KILL_ON_JOB_CLOSE`）与 POSIX `PosixProcessGroup`（`start_new_session=True` + stdlib guardian 与 `killpg` 回收），由 MCP 与 MinerU adapter 共用 |
| `workspace_layout/` | `configuration.py` 管理布局和注册，`collection.py` 核对与组织归档，`paths.py` 检查路径，`publication.py` 管理 Windows 句柄 / POSIX `dir_fd` (`O_NOFOLLOW`) 引脚固定与无覆盖发布 |
| `workflows/` | 受信本机确定性科研工序（`relax_to_static`、`electronic_bundle`、`derived_inputs`）、研究任务看板（`workflow_state.json` + 哈希链 `events.jsonl` + 不可变 `recipe/`）与统一审批闸 Policy Seam（经 `Runtime.call` 调度，零插件静态依赖）。见 [ADR 0028](adr/0028-engineered-workflows-and-policy-seam.md)、[ADR 0029](adr/0029-controlled-derived-input-generation.md) 与 [ADR 0035](adr/0035-derived-inputs-catalysis-freq-and-chaining.md) |
| `setup_admin.py` | 受信本机冷启动组件诊断与 Sumo 设置引导服务 |
| `core/security.py` | 路径边界、symlink/junction、大小和输出保护 |
| `core/pagination.py` | 为限定规模的数据表生成带来源与选择身份的整行页。只深复制最终页，使调用方的嵌套字典和列表与上游缓存隔离 |
| `core/tool_schema.py` | 工具参数 Schema 校验和 JSON Schema 生成 |
| `core/models.py` | 统一数据模型、状态、来源类型、Manifest |
| `core/provenance.py` | SHA256、SourceFile、DatasetManifest 构造 |
| `interfaces/cli.py` | `dftw` 主入口与参数解析，`cli_compute.py`、`cli_knowledge.py` 与 `cli_workflow.py` 分别承载 `compute`、`knowledge` 与 `workflow` 子命令 |
| `interfaces/mcp_server.py` | 官方 MCP SDK stdio 适配层 |
| `interfaces/python_api.py` | `Workbench` Python API |
| `plugins/qe` | 独立 PWSCF 文本引擎。校验单文件，按 SCF 轮绑定电子步、力、应力及 BFGS 复算证据。见 [ADR 0022](adr/0022-qe-pwscf.md) |
| `plugins/vasp` | VASP Engine Plugin：P0 读取、收敛证据、序列、比较，有界 DOSCAR/EIGENVAL/PROCAR/电子上下文、`neb.py`（[ADR 0032](adr/0032-catalysis-ts-spin-free-energy.md) 只读 CI-NEB 路径读取），`ionic_frames.py`（[ADR 0027](adr/0027-vasp-mlip-extxyz-export.md) 增量 1 只读离子帧读取），`elements.py` 与 `electronic_xml.py` 分离元素符号表和流式 XML 解析 |
| `plugins/vasp/*_evidence.py` | 版本与参数来源、能量定义与末步对齐、收敛与交接证据各自维护 |
| `plugins/vasp/stage_handoff.py` | 通过 VASP 公共文件守卫核对松弛到静态计算的交接证据 |
| `plugins/electronic_structure` | 可选分析插件：通过 VASP 公共页计算 DOS/PDOS、bands、采样路径带边和 d-band center |
| `plugins/thermodynamics` | 校验 VASP 振动模式页，计算谐振与分子理想气体校正（含可选 Truhlar 低频熵底）。见 [ADR 0019](adr/0019-vibration-thermochemistry.md)、[0032](adr/0032-catalysis-ts-spin-free-energy.md) |
| `plugins/catalysis` | `services.py` 通过 VASP 公共命令核对表面反应配平、吸附参考、CI-NEB/唯一虚频鞍点联动及按需调用 `thermodynamics` 的反应自由能 `free_energy`，`plugin.py` 注册入口，见 [ADR 0018](adr/0018-static-chemistry.md)、[0032](adr/0032-catalysis-ts-spin-free-energy.md) |
| `plugins/structure_analysis` | `services.py` 提供距离/近邻/松弛服务，连同 `bader.py`、`trajectory.py`（含显式多段重启衔接）、`exchange.py`、`geometry.py`、`site_order.py` 与薄 `plugin.py` 组成公开结构/轨迹/Bader 分析，见 [ADR 0017](adr/0017-structure-analysis.md)、[0020](adr/0020-xdatcar.md)、[0021](adr/0021-bader-tables.md)、[0034](adr/0034-trajectory-restart-linking-and-exchange-verification.md) |
| `plugins/convergence` | 可选分析插件：`assessment.py` 执行多点收敛判定与局部五点二次拟合，`services.py` 核验比较证据并编排 `convergence.analyze`，`plugin.py` 注册命令 |
| `plugins/data_export` | `services.py` 编排，`dataset_format.py` 处理 CSV/JSON，`manifest.py` 核验已发布清单，`output_paths.py` 和 `publication.py` 管理目标与发布 |
| `plugins/sumo` | 隔离 worker 由 `operations_worker.py` 调度固定操作，`worker_*.py` 分管各类操作、输入校验、绘图与产物回读 |
| `plugins/knowledge` | 目录、不可变修订和 FTS5 检索，`benchmark.py` 编排评测，`benchmark_state.py` 固定评测输入和运行前后状态，`verification.py` 在临时副本和只读原件上核验活动代次 |
| `plugins/compute_jobs` | 可选作业插件：服务器别名、离线 Slurm 脚本和本地作业状态 |
| `plugins/workflow_board` | 默认禁用的只读任务板投影插件：在冻结工作区快照下暴露脱敏 `list`/`status` 与暂停门禁，零写权限（[ADR 0030](adr/0030-readonly-mcp-workflow-board.md)） |
| `compute_admin/` | 本机服务器配置、作业账本（含向后兼容 `reassignments` 谱系表）、跨站改派（[ADR 0033](adr/0033-slurm-cross-site-reassignment.md)）、授权核对，`slurm.py` 执行固定 Slurm over SSH 传输并由 `slurm_scripts.py` 维护远端 POSIX shell 脚本 |
| `interfaces/compute_settings.py` | 本机服务器设置窗口，复用站点配置模型及只读预检 |

目录前缀为 `src/dft_workbench/`。`__main__.py`/pyproject 的 console entry 指向 CLI；包顶层导出 Workbench。`starter.py` 是受信本地初始化流程，不是插件/模型工具。`knowledge/` 是人工资料输入，`skills/` 是研究方法，`scripts/` 是开发/交付/显式本地维护；这些层不参与插件动态发现。

三分区 workspace 和 setup 管理调用属于受信本机 CLI，不注册为 Runtime/MCP 模型工具。工作区布局服务将用户 inbox 放在 `security.output_root` 之外，并将派生 runs 与 deliverables 放在输出根下；结果收集通过 no-replace 发布及 manifest 记录衔接只读科学数据。`setup check` 对空 home 不写配置，并以本地离线检查诊断可选组件。

`compute_admin/scan.py` 负责已发布 Slurm 作业的本地核验与分析接入。CLI 使用 `WorkspaceRegistry` 的只读快照给本次 Runtime 提供临时工作区，通过现有 `convergence.analyze` 执行科学分析。[作业规范](adr/0013-vasp-compute-jobs.md)

## 3. 启动与插件生命周期

1. 检查本机宿主属于受支持平台（`win32`、`linux`、`darwin`）；失败时不读取配置、不创建 home、不启动子进程。
2. 读取 `DFTW_HOME` 或 OS 默认 home（Windows `%APPDATA%\dft-workbench`、macOS `~/Library/Application Support/dft-workbench`、Linux `$XDG_CONFIG_HOME/dft-workbench` 或 `~/.config/dft-workbench`），校验 `config.toml`。
3. 创建 `Runtime`，注册 Core 命令和 Core 工具声明。
4. `PluginManager.discover()` 只扫描包内 `plugins/`，不扫描用户任意目录。
5. 按 `core.enabled_plugins` 和 `depends` 拓扑顺序加载。
6. 插件 `register(registry, context)` 只能注册自身命名空间命令。
7. 读取插件 `tools.toml`，验证命令属于该插件且没有 MCP 名称冲突。
8. 任一插件失败：移除该插件已注册的命令，记录 `failed` 状态，不伪装成功。
9. 三个入口通过 `Runtime` 读取当前已加载工具列表。

## 4. 结果与错误

通过 `Runtime.call` 的命令返回 `ResultEnvelope`。插件 handler 可以返回普通数据，Core 包装为 `ok`；
需要 `partial`/`unknown` 时返回 `ResultEnvelope` 或由服务层构造。

错误不会跨接口泄漏内部堆栈。审计使用固定事件/阶段和运行时注册命令、插件、状态、耗时、稳定错误码、服务生成的 `event_id` 与固定异常类别；未知 command 记作 `unregistered`，`PluginContext.log()` 自由文本记作 `plugin_diagnostic_omitted`。失败信封的 `details.event_id` 与日志关联。异常文本和 traceback 不落盘，日志写入失败不会改变业务结果或回退到 stdout/stderr。插件初始化失败保留 `PLUGIN_INIT_FAILED`，并在失败后回滚该插件命令与工具。历史实现偏差及旧日志边界见 [SECURITY 第 11 节](SECURITY.md)。

## 5. 数据流

```mermaid
flowchart TB
    Workspace["Register Workspace"]
    Scan["vasp.scan_workspace - names, sizes and optional P0 byte comparison"]
    Inspect["vasp.inspect_calculation - structure / settings / energy / forces / stress / moments / completion"]
    Convergence["vasp.check_convergence - electronic / ionic / completion states"]
    Series["vasp.extract_series - ionic energy / SCF / force summary"]
    Compare["vasp.compare_calculations - comparability gates"]
    Handoff["vasp.check_stage_handoff - bounded stage evidence"]
    ScanAssessment["convergence.analyze - sampled energy trends"]
    Export["data_export.export - CSV / JSON / manifest / read-back"]
    Readers["vasp.read_doscar / read_eigenval / read_procar / read_electronic_context"]
    Analysis["electronic_structure.dos / bands / band_gap / d_band_center"]
    ElectronicExport["data_export.export_electronic - strict V2 analysis manifest / independent read-back"]
    Tables["data_export.export_table · fixed scalar columns / V2 table evidence"]
    Extxyz["data_export.export_extxyz · gated OUTCAR frames / eV/A^3 stress / V2 extxyz read-back"]
    Validate["data_export.validate - re-hash manifest and output files"]
    Consumers["Origin / Python / other tools"]

    Workspace --> PW["qe.inspect_calculation · PWSCF text"]
    PW --> History["qe.read_scf · cycles / iterations"]
    PW --> ForcePage["qe.read_forces · selected cycle"]
    Workspace --> Scan --> Inspect --> Convergence --> Series --> Compare --> Export
    Frequencies["vasp.read_vibrations"] --> Thermal["thermodynamics.harmonic / ideal_gas"]
    StaticTerms["vasp.audit_static_terms"] --> Catalysis["catalysis.adsorption_energy / reaction_energy / barrier"]
    ACF["vasp.read_bader"] --> Basins["structure_analysis.bader_sites"]
    Structure --> Basins
    Frames["vasp.read_xdatcar"] --> Motion["structure_analysis.trajectory"]
    Structure["vasp.read_structure"] --> Geometry["structure_analysis.distance / neighbors / relaxation"]
    History --> Tables
    ForcePage --> Tables
    Structure --> Tables
    Geometry -->|relaxation| Tables
    ACF --> Tables
    Basins --> Tables
    Frames --> Tables
    Motion --> Tables
    Frequencies --> Tables
    Tables --> Validate
    Inspect --> Handoff
    Compare --> ScanAssessment
    Export --> Readers --> Analysis --> ElectronicExport --> Validate --> Consumers
```

松弛端点分析可在同一批已验证的结构页上按元素求最小代价指派，复用最终晶格和周期镜像预算。
候选配对只作附加核查，约束、轨迹和表格仍使用原始位点编号。见 [ADR 0025](adr/0025-relaxation-site-order.md)。

目录扫描由 VASP 服务限制深度和结果数量。只有显式请求时，`scan_fingerprints.py` 才通过工作区守卫读取
允许的 P0 文件并在调用内比较，结果不写入知识索引或计算目录。见 [ADR 0024](adr/0024-archive-fingerprints.md)。

## 6. 当前阶段

2026-11-10 起，可选内置 `sumo` Integration Plugin 通过同一命令总线暴露
`sumo.plot` / `sumo.validate`。2026-11-13 增加 `sumo.capabilities` 与固定的
`sumo.bandplot`、`sumo.dosplot`、`sumo.phonon_bandplot`、`sumo.optplot`、
`sumo.bandstats`、`sumo.kgen` 操作。所有调用先经过 `tools.toml` Schema 和
WorkspaceRegistry 文件守卫，再由隔离的可选 Python 环境执行固定 Worker；没有任意
脚本、CLI 或动态插件入口。旧 schema 1.0 manifest 与新 schema 2.0 operation manifest
由 `sumo.validate` 分流校验。文件完整性、数值回读、科学状态和视觉审核各自独立。
具体输入矩阵、限制和证据见 [Sumo 工作流](SUMO_WORKFLOW.md)、
[ADR 0008](adr/0008-sumo-plotting-adapter.md)、[ADR 0010](adr/0010-sumo-public-operations.md)
和 [P0_STATUS](P0_STATUS.md)。Phase 3 PR 1 提供原始 DOSCAR/PROCAR/EIGENVAL 读取；PR 2 增加独立的电子结构分析插件和电子导出。分层、接口与验证边界见 [ADR 0015](adr/0015-electronic-structure-phase3.md)，当前接受范围见 P0_STATUS。

同一日期的知识库增量：可选内置 `knowledge` 插件把“来源目录 → 抓取/导入 → 不可变修订 →
规范化 `document.txt`/`chunks.jsonl` → SQLite/FTS5 → 新 generation → 原子切换
`active.json`”串成一条本地维护链，只通过 `Runtime` 暴露 `knowledge.search` /
`knowledge.read`。快照、提取文本、数据库与报告全部在 `security.output_root/knowledge`，
不进 Git；历史 chunk_id 在更新后仍可读取且不漂移。文本 PDF 先读原生层；无文本页可交给
可选的离线 OCR worker（固定脚本 + 本地模型，无网络），逐页记录提取方式与置信度。
本机也可选固定版本的 MinerU 处理 PDF。维护命令将源 PDF 的校验副本交给独立受控 Worker（Windows 使用 `WindowsJob`，POSIX 使用 `PosixProcessGroup`）。Worker 先提取原生文字，再对符合条件的页运行本地 CPU OCR。返回的段落按物理页分块，再进入同一不可变修订和索引构建流程。模型工具沿用现有检索和引用入口。
参见 [知识库说明](KNOWLEDGE.md)、[OCR 后端](../knowledge/OCR_BACKEND.md) 和
[ADR 0009](adr/0009-knowledge-corpus.md)。

Phase 0 运行时、P0 基础读取和 P0 CSV/JSON 导出路径均已实现。Phase 3 PR 1 增加 VASP 原生 DOSCAR、PROCAR、EIGENVAL 读取和电子上下文；PR 2 增加独立的 DOS/PDOS、bands、band-gap、d-band-center 分析插件及严格电子数据导出。当前实现与验证范围唯一见 [P0_STATUS](P0_STATUS.md)。轨迹和 Parquet 尚未实现，
不能从 `vasp.plugin_info` 的能力列表推断它们已存在。详见 `docs/P0_STATUS.md`。

## 7. 当前观测、历史引用与交付资源

knowledge 发布修订的身份包含原始内容、完整策略和最终正文；manifest/text/chunks 不可覆盖。
`state/current.json` 记录最近成功观测，首次 fetched_at 留在不可变 manifest；A→B→A 重新观测选择 A，失败产生的 orphan 不提升。
legacy rebuild 保留旧选择；首次 ingest 先从已发布活动索引建立基线，不能扫描未提交规范化目录来选当前修订。
查询同时检查当前 catalog 和持久 tombstone；撤回/恢复的失败关闭顺序、历史 manifest 与 catalog_metadata 的分离见 [KNOWLEDGE](KNOWLEDGE.md)。

`starter init` 是受信本地管理流程，在新空 home 中导出包内允许的自有六卡/词表并注册本地 workspace；不注册模型维护工具。
wheel/sdist 的资源与源码外安装边界见 [DELIVERY](DELIVERY.md)。当前实现/验证状态唯一在 [P0_STATUS](P0_STATUS.md)。

## 8. 实际依赖和隔离流程

```mermaid
flowchart LR
    CLI["CLI scientific call"] --> Runtime["Runtime.call"]
    Python["Workbench.call"] --> Runtime
    MCP["MCP bounded stdio"] --> Executor["WorkerExecutor"]
    Executor --> Worker["MCP fixed worker with startup snapshot"]
    Worker --> Runtime
    Runtime --> Registry["Owner registry and tools.toml validation"]
    Registry --> VASP["VaspService and parsers"]
    Registry --> Electronic["ElectronicStructureService"]
    Registry --> Export["DataExportService"]
    Export -->|PluginContext.call| VASP
    Electronic -->|PluginContext.call| VASP
    Export -->|on-demand PluginContext.call| Electronic
    Export -->|on-demand PluginContext.call| EngineQE["qe"]
    Export -->|on-demand PluginContext.call| StructureAnalysis["structure_analysis"]
    StructureAnalysis -->|PluginContext.call| VASP
    EngineQE --> Guard
    Registry --> Sumo["Sumo services"]
    Sumo --> SumoWorker["Fixed optional Sumo worker"]
    Registry --> Knowledge["KnowledgeService"]
    Knowledge --> Store["Files and generations / SQLite FTS5"]
    Knowledge --> PDF["Fixed optional PDF / OCR workers"]
    VASP --> Guard["WorkspaceRegistry / path guards"]
    Sumo --> Guard
    Knowledge --> Guard
```

图中的 Runtime 节点表示共享实现，不表示 MCP 与 CLI 在同一进程；MCP 每个调用在固定 worker 中依据连接启动快照执行。路径守卫由实际读取服务逐文件调用，不能只依赖 Runtime 自动替插件保护 I/O。Manifest 权限是声明；受限入口和固定 worker 不构成对任意恶意 Python 插件的通用安全沙箱。

`data_export`、`electronic_structure`、`convergence`、`structure_analysis`、`thermodynamics` 和 `catalysis` 各自只硬依赖 `vasp`。电子导出只在调用时增加 `data_export -> electronic_structure` 公共命令边，不把分析插件设为 data_export 硬依赖；缺失时在 staging 前失败。VASP 的电子 reader 仍在 VASP owner 内，analysis 插件只通过 `PluginContext.call` 消费其有界页。Sumo 通过自身固定可选环境调用上游 API，不 import VASP 插件内部；knowledge 不依赖科学解析插件。Core 和 interfaces 不静态依赖科学插件；Core 临时存储只提供调用期、按 owner 隔离的生命周期，不存科学业务。内置发现由 PluginManager 的受限动态导入实现。修改上游序列/模型/守卫时要复核下游导出、接口、绘图和检索消费者。

[科学数据表](adr/0023-scientific-table-export.md)按选择连接三个提供方，使用同一个发布器。
分页期间分别由 VASP、结构分析、QE 的 owner 持有结构、轨迹计算和 PWSCF 解析结果。
读取页只暴露独立副本。文件身份、选择和页头逐页校验，调用结束后释放。独立回读从同一份有界字节核对摘要及数值。

> [!IMPORTANT]
> 三条不同的数据流不得混写。以下条目分别说明数据导出、Sumo worker 与 knowledge generation 的边界。

1. VASP 或 PWSCF 原始文件 → 守卫 → parser/service → 科学状态/来源 → export rows → 独占 staging 与数值回读 → 同卷 no-replace 数据发布 → manifest-last commit → 最终 pair 验证。`data_export.validate` 分流 legacy V1 与严格 V2 manifest，重核磁盘数据关系，不重算科学结果。
2. Sumo 的已登记源/companions → 大小/身份/hash 检查 → 新 run 快照 → 固定上游 API → 图/科学坐标/统计或 k 点 → operation-specific 回读 → manifest。源目录不作 worker cwd。
3. knowledge 的受信 catalog → fetch/本地读取 → 不可变修订 → 规范化正文/chunks → staging DB/验证 → 发布 generation/active 指针；模型查询读取活动索引并同时施加当前 catalog/tombstone 守卫。PDF/OCR 只在维护提取路径运行。

starter 则在新空 home 导出允许的自有六卡/词表，注册 workspace、只启用 knowledge，再由本地 fetch 建索引；它不交付完整私有语料或科学后端。

VASP 计算作业由 `compute_jobs.prepare` 在派生输出根生成脚本和计划。受信本机 `dftw compute` 按本地作业号核对批准并调用 SSH 适配器，使用站端专用运行目录及 Slurm 回执管理作业。确认终态后按批准计划取回固定文件集合：`basic` 为 7 个文件，`dos` 增加 DOSCAR，`band` 增加 EIGENVAL 和 PROCAR（schema 3.0）。文件校验后接入现有 Workspace 读取和分析链。[ADR 0013](adr/0013-vasp-compute-jobs.md)

`compute watch` 在本机前台依序为显式指定的一个或多个 `run_id` 调用 `sync`，在共享的单调时钟窗口内按轮刷新。用户指定 `--fetch` 并取得账本终态时，各作业沿用 `fetch` 的批准、回执和发布流程。[作业跟踪](COMPUTE_JOBS.md#长时间排队)

`compute analyze-scan --watch` 先校验扫描请求，再复用相同的批量跟踪和取回流程。整组作业以成功终态结束后，通过本地归档验证和调用期工作区执行分析。[按作业号分析](COMPUTE_JOBS.md#按作业号分析收敛扫描)

`compute analyze-scan --report` 在同一本机流程中用分析信封和暂存输入身份生成报告。报告先写入调用期暂存目录并回读，再以同卷无覆盖重命名发布。[扫描报告](COMPUTE_JOBS.md#保存扫描报告)

`compute verify-scan-report` 由 `compute_admin/scan_report.py` 从输出根回读已发布的报告文件。显式加 `--verify-inputs` 时，先校验报告，再复用本机归档服务核对报告记录的作业和文件身份。[校验扫描报告](COMPUTE_JOBS.md#校验扫描报告)

确定性科研工序与研究任务看板位于 `src/dft_workbench/workflows/`，所有科学步骤经 `Runtime.call` 执行，状态跃迁与审批/审阅工位由 `policy.py` 集中拦截，任务产物按 `no-replace` 写入 ADR 0016 的 `runs/<task>/` 并与 `logs/workbench.jsonl` 脱敏审计日志分离。如需在 MCP 会话中只读观察任务板状态与暂停门禁，可显式启用默认禁用的 `workflow_board` 插件（仅 `list`/`status`，强制冻结工作区快照并过滤备注与绝对路径）。[确定性工序](WORKFLOWS.md) · [ADR 0028](adr/0028-engineered-workflows-and-policy-seam.md) · [ADR 0030](adr/0030-readonly-mcp-workflow-board.md)

## 9. 选型、扩展与开发知识入口

Python 复用科学生态；Pydantic 提供版本化严格模型，TOML 显式声明身份和工具参数；本地文件保留引用正文，SQLite/FTS5 提供可重建双语检索；可选固定 worker 隔离重型依赖/生命周期。这些选择的背景、备选与代价见 [ADR 索引](adr/README.md)，不是当前平台外推的证明。

扩展内置插件时维护 register/Manifest/tools.toml/agent.md、owner/依赖、服务和成功/非法/越界测试；跨插件只调公共命令，不能给 CLI/MCP 另写实现。新增科学后端/格式先明确可用输入、物理量、单位/参考、资源上限、来源/产物与独立验证，再判断是否需要新 ADR。远程服务、动态第三方加载、HPC 和原始输入写入仍受根范围约束。

[根 AGENTS](../AGENTS.md) 按任务和源码路径显式路由到模块开发指南；[API](API.md) 是调用契约入口；[CONTRIBUTING](CONTRIBUTING.md) 维护测试选择/只读静态检查；[兼容性说明](AGENT_COMPATIBILITY.md) 区分原生发现和手工读取。源码内不新增 Markdown 的原因见 [ADR 0011](adr/0011-agent-native-documentation.md)。现有静态检查不证明任意动态 import/I/O 安全；日志异常路径和输出并发边界见 SECURITY 的已知偏差。
