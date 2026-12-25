# 插件 API

## 1. 目录

```text
plugins/<name>/
├── __init__.py
├── plugin.py          # 必须暴露 register(registry, context)
├── plugin.toml        # 身份/版本/API/依赖/权限
├── tools.toml         # 模型可见工具的唯一参数声明
├── agent.md           # 面向 Agent 的职责和边界
├── parser/            # 可选
├── services.py        # 可选
└── tests/             # 可选
```

## 2. `plugin.toml`

```toml
schema_version = "1.0"
name = "vasp"
version = "0.1.0"
api_version = "1"
kind = "engine"          # engine | analysis | data | integration
description = "..."
entrypoint = "dft_workbench.plugins.vasp.plugin:register"
depends = []
optional_dependencies = ["pymatgen"]

[permissions]
workspace_read = true
workspace_write = false
output_write = false
network = false
```

`output_write` is a declaration only in P0; exporters still route every write through
`security.output_root` and the Core output guard.

规则：

- `name` 必须等于目录名，且匹配 `[a-z][a-z0-9_]{0,63}`。
- `api_version` 必须是 `1`，否则插件拒绝加载。
- `entrypoint` 只允许包内路径；Phase 0 不开放第三方动态加载。
- `depends` 中的插件必须同时启用并成功加载。
- `optional_dependencies` 只记录，不自动安装。

## 3. `plugin.py`

```python
def register(registry, context):
    registry.command(
        "vasp.inspect_calculation",
        inspect_calculation,
        description="Read P0 VASP files without modifying them.",
    )
```

- `registry.command()` 的 owner 由当前加载器作用域自动绑定。
- 命令必须位于插件命名空间。
- 插件间调用使用 `context.call("other.command", ...)`，不得 import 其他插件内部模块。
- 插件失败时，加载器回滚该插件注册的命令和工具。
- `context.log()` 兼容接受文本，但自由文本只会产生固定 `plugin_diagnostic_omitted` 审计事件，不记录参数或消息正文。内置加载事件使用登记事件码；插件失败审计只含稳定错误码、固定异常类别和随机 `event_id`，状态/错误详情可用该 id 关联日志。

## 4. `tools.toml`

```toml
schema_version = "1.0"

[tools."vasp.inspect_calculation"]
title = "Inspect one VASP calculation"
description = "Read OUTCAR, OSZICAR, vasprun.xml, INCAR, KPOINTS, POSCAR, and CONTCAR."
read_only = true
required = ["workspace_id"]

[tools."vasp.inspect_calculation".parameters]

[tools."vasp.inspect_calculation".parameters.workspace_id]
type = "string"
description = "Registered workspace ID."
pattern = "^[a-z0-9][a-z0-9_-]{0,63}$"
min_length = 1
max_length = 64
```

参数类型支持 `string`、`integer`、`number`、`boolean`、`array`（标量元素）。
支持 `enum`、`pattern`、`minimum/maximum`、`min_length/max_length`、
`min_items/max_items`、`nullable`、`default`。不支持任意嵌套对象。
`number` 的 `minimum/maximum` 支持有限小数，整数参数和长度、数量上下限仍要求整数。
`number` 在 Python 调用中接受精确的内建 `int` 或 `float` 类型，浮点值必须有限；
数组元素沿用其 item 类型规则。NaN 和正负无穷作为调用参数返回
`ARGUMENT_INVALID`；工具声明中的非有限 default/enum 使声明无效并返回
`TOOL_DECLARATION_INVALID`。有限性检查不改变 MCP 所公布的 JSON Schema 形状。

## 5. 启停

```powershell
dftw plugins list
dftw plugins disable vasp
dftw plugins enable vasp
```

`core.enabled_plugins` 是唯一权威启停列表；插件 section 只保存选项，不重复维护
一个 `enabled` 布尔值。禁用插件后其命令和 MCP 工具同时消失。

### 5.1 内置 `data_export`

`data_export` 依赖 `vasp`，当前提供：

- `data_export.export`：把 `ionic_energy` / `scf_energy` / `force_summary` 导出为 CSV 或 JSON。
- `data_export.export_electronic`：把 `dos` / `pdos` / `bands` / `d_band_center_summary` 导出为 CSV 或 JSON。它按需调用 `electronic_structure`，不是该插件的硬依赖；插件关闭时在 staging 前报 `PLUGIN_DEPENDENCY_MISSING`。
- `data_export.export_table` 按[选择表](API.md#科学数据表导出)调用 `vasp`、`structure_analysis` 或 `qe` 的公共页。
  只在选中对应表时需要这些可选提供方。固定列和严格 V2 `table` 证据沿用下述电子导出的行数和大小限制。
  [独立校验](DATA_SCHEMA.md#科学数据表)无需启用对应分析或 QE 插件。
- `data_export.validate`：重新校验 manifest 与输出文件的 size/SHA256。

导出只写 `security.output_root`，保持现有数据文件名和 JSON 数据 schema `1.0`，并在成功前回读数据逐值核对。新 manifest 使用严格 schema `2.0`；V1 旧 manifest 可验证并标记 `legacy_untracked`。新发布先独占 staging、再以同卷 hard-link no-replace 发布数据，最后发布 manifest 作为 commit 点。该两文件序列不是原子事务；失败时最终文件不自动删除，验证/恢复边界见 [DATA_SCHEMA](DATA_SCHEMA.md) 与 [SECURITY](SECURITY.md)。

电子导出使用四种严格固定列和强类型 `analysis` 元数据；每个数据集最多 50,000 行、数据文件最多 16 MiB、manifest 最多 192 KiB，均进一步受 `security.max_file_size_bytes` 限制。独立 validate 会核对行覆盖、组/段映射、参考能量关系和有效 d-band center 的 M₁/M₀，不重新读取原始 VASP 计算。

### 5.2 内置 `electronic_structure`

这是可选 analysis 插件，硬依赖仅为 `vasp`。它提供只读 `dos`、`bands`、`band_gap`、`d_band_center`，只通过 `PluginContext.call("vasp.…")` 消费 VASP 的有界公共页和上下文；不 import VASP 私有模块，也不读写文件或访问网络。它不要求 `data_export` 启用。选择器、参考态、line-mode、占据判据和积分定义见 [ADR 0015](adr/0015-electronic-structure-phase3.md) 与 [API](API.md)。

### 5.3 内置 `convergence`

`convergence.analyze` 是依赖 `vasp` 的可选只读分析工具。它通过 `PluginContext.call` 取得一次公开比较的采样、收敛和来源证据，再计算每原子能量及采样范围内的阈值判定。入口与结果见 [API](API.md#跨目录收敛分析) 和 [DATA_SCHEMA](DATA_SCHEMA.md#54-跨目录收敛分析)。

### 5.4 内置 `structure_analysis`

可选只读分析插件。`bader_sites` 将 `vasp.read_bader` 和结构页配对，核对[位点积分](DATA_SCHEMA.md#bader-积分)。
通过 `vasp.read_xdatcar` 获取[轨迹块](DATA_SCHEMA.md#轨迹检查)，按帧统计位移和间距。
使用 `vasp.read_structure` 时按来源身份和连续位点页检查晶格、元素和
选择性动力学标记，计算周期距离、截断配位及松弛位移。可选的同元素几何配对只作顺序复核。
结构读取依赖 pymatgen。见
[几何定义](DATA_SCHEMA.md#结构几何与松弛)。

### 5.5 内置 `catalysis`

可选只读插件，硬依赖为 `vasp`。通过 `PluginContext.call` 取得 `vasp.audit_static_terms`（含 opt-in `catalysis-static-pbe-v2`）、
`vasp.read_structure`、`vasp.read_vibrations` 与 `vasp.read_neb`，核对反应配平、CI-NEB 路径与唯一虚频鞍点联动；
`catalysis.free_energy` 对非 `"none"` 项按需调用 `thermodynamics.harmonic` 或 `thermodynamics.ideal_gas`（不增加硬依赖）。
无配置写入和工作区写入权限。
[静态能量与催化分析](API.md#静态能量与催化分析)

### 5.6 内置 `thermodynamics`

可选只读插件只依赖 `vasp`。通过 `PluginContext.call` 取得连续的 `vasp.read_vibrations` 页，
核对质量来源、类型计数及总质量，保留显式默认质量假设，
检查索引、质量与投影证据。可选 `low_frequency_cutoff_cm_inverse` 仅对正实频振动熵施加 Truhlar 熵底；
不接受手工频率或任意源文件名，不放行零频或虚频。
[振动与热力学](API.md#振动与热力学)

### 5.7 内置 `qe`

可选只读 engine，无插件或第三方依赖。单独启用时只有 Core 与三个 [PWSCF 工具](API.md#quantum-espresso)。
`reader.py` 负责受控文件与哈希，`records.py` 负责数值、力和应力，
`cycles.py` 绑定电子步，`pwscf.py` 管理运行证据，`optimization.py` 检查优化终态。
无 VASP 回退、跨引擎能量比较、网络访问或执行权限。使用边界见
[能力说明](../src/dft_workbench/plugins/qe/agent.md) 和 [ADR 0022](adr/0022-qe-pwscf.md)。

### 5.8 内置 `workflow_board`

默认禁用的可选只读 integration 插件，无插件或第三方依赖。仅暴露 `workflow_board.list` 与 `workflow_board.status` 两个 `read_only=true` 模型工具，投影 `runs/<task>/` 的脱敏任务板状态、`pause_reasons`、摘要哈希及可选经哈希链校验的事件尾部。强制核验当前会话冻结 `WorkspaceRegistry` 快照，绝不暴露人工理由/备注或本机绝对路径，也不提供任何写操作或审批跃迁。见[能力说明](../src/dft_workbench/plugins/workflow_board/agent.md) 与 [ADR 0030](adr/0030-readonly-mcp-workflow-board.md)。

## 6. `agent.md`

小写 `agent.md` 是显式打包的插件能力/使用说明；加载插件不代表 Coding Agent 自动读了它。开发任务由[根 AGENTS](../AGENTS.md) 的路径表显式要求读取 `docs/agents/` 模块指南，再由指南引用本文件及 agent.md。不要直接向源码插件目录新增开发 Markdown：当前资源白名单会拒绝它，见 [ADR 0011](adr/0011-agent-native-documentation.md)。

内置可选 `sumo` 独立于 `vasp` 内部模块，通过固定 Worker 使用本机配置的 Sumo Python
环境。兼容入口为 `sumo.plot` / `sumo.validate`；六个固定上游操作为
`sumo.bandplot`、`sumo.dosplot`、`sumo.phonon_bandplot`、`sumo.optplot`、
`sumo.bandstats` 和 `sumo.kgen`，能力发现为 `sumo.capabilities`。模型只见
`tools.toml` 中的类型化有界参数。服务逐文件解析 workspace 输入、验证 companion、
制作新隔离快照，并写 manifest；不接受任意代码/CLI、路径或 kwargs。Sumo 不需要
Origin，也不会自动安装 optional dependencies。上游参数覆盖、输入组合和当前证据见
[Sumo 工作流](SUMO_WORKFLOW.md) 与 [P0_STATUS](P0_STATUS.md)。

内置可选 `knowledge` 提供 `knowledge.search` / `knowledge.read` 两个只读模型工具，
以及只在本机 CLI/Python 中注册的维护命令（`fetch`、`rebuild`、`tombstone`、`verify`、
`bench`、`status`、`sources`）。来源、术语表、入门卡和补充资料在仓库 `knowledge/`。
原始快照、规范化文本与 SQLite 在 `security.output_root/knowledge`。维护命令只读取目录中
已登记的 URL/本地路径，模型工具不接受 URL、SQL、shell、代码或任意绝对路径。
`knowledge.verify` 在隔离副本核对活动数据库，逐修订核验快照、正文与全部片段。只读模型权限保持不变。
starter init 只启用 knowledge，最小 MCP 工具为 core.echo、knowledge.search/read；不等于生产四插件配置。显式资源和交付边界见 [DELIVERY](DELIVERY.md)。
文本 PDF 优先原生抽取，缺失页可选离线 OCR（固定 worker + 本地模型清单）；OCR 段落带
提取方式与置信度，并在检索结果中显式警告公式/下标可能误读。
存储、版本与失败语义见 [ADR 0009](adr/0009-knowledge-corpus.md)、
[知识库使用说明](KNOWLEDGE.md) 和 [OCR 后端](../knowledge/OCR_BACKEND.md)。

内置可选 `compute_jobs` 提供 `profiles`、`prepare` 和 `status`。模型通过配置别名选择站点和已备输入，按固定资源字段生成本地 Slurm 脚本。结果集合 `basic` 含 7 个文件（schema 1.0），`dos` 增加 DOSCAR（schema 2.0），`band` 增加 EIGENVAL 与 PROCAR（schema 3.0）；新增文件沿用每文件 512 MiB 限制及站点总量上限。受信本机执行器使用独立配置和账本，处理用户批准的 SSH 和 Slurm 操作。[Slurm 作业工作流](COMPUTE_JOBS.md)

VASP 另外公开四个只读原生电子结构命令：`read_electronic_context`、`read_doscar`、`read_eigenval` 和 `read_procar`。它们使用 VASP owner 的固定文件 allowlist、逐文件 Workspace 守卫、有界流式解析和完整行分页。该层只返回原始数值、执行上下文及来源身份；PR 2 的 `electronic_structure` 分析和电子导出位于独立插件，通过公共 `PluginContext.call` 消费这些页，见 [ADR 0015](adr/0015-electronic-structure-phase3.md)。

`vasp.check_stage_handoff` 检查受限阶段交接：固定 basename allowlist 仅含 CONTCAR、POSCAR、INCAR、KPOINTS、OUTCAR、OSZICAR 和 vasprun.xml，并沿用 workspace 单文件大小守卫。它不读取 POTCAR、WAVECAR、CHG 或 CHGCAR；字节完全相同也只证明文件字节相同，不证明结构几何等价。结果分列报告结构交接、源收敛证据、参数检查、冲突和差异。

`vasp.read_electronic_context` 的 `site_magnetization` 视图将 OUTCAR 最新迭代的完整 x/y/z 自旋磁矩表转换为有界位点页，页内保留来源身份与 spinor 基底。字段与错误见 [DATA_SCHEMA](DATA_SCHEMA.md#51-原生电子结构读取结果phase-3-pr-1)。

同一命令的 `spinor_projections` 从 `vasprun.xml` 逐页读取标准非共线 `LORBIT=11` 轨道投影，并附上 XML 报告的 `SAXIS`。[受支持布局](adr/0015-electronic-structure-phase3.md#spinor-轨道投影)

VASP 的 `vasp.scan_workspace` 默认只查元数据。显式[归档指纹](adr/0024-archive-fingerprints.md)在插件内完成，复用工作区守卫，不建立永久索引，不能用作能量比较依据。

VASP owner 的公开工具为 `vasp.plugin_info`、`vasp.scan_workspace`、`vasp.inspect_calculation`、`vasp.check_convergence`、`vasp.extract_series`、`vasp.compare_calculations`、`vasp.audit_static_terms`、`vasp.read_neb`、`vasp.read_vibrations`、`vasp.check_stage_handoff`、`vasp.read_structure`、`vasp.read_xdatcar`、`vasp.read_ionic_frames`、`vasp.read_bader`、`vasp.read_electronic_context`、`vasp.read_doscar`、`vasp.read_eigenval` 和 `vasp.read_procar`。每项输入仍由唯一 `tools.toml` schema 声明；本机 workspace 管理命令不在此模型工具列表中。

每个插件必须说明：

- 职责和当前实现边界；
- 不能做什么；
- 依赖和可选依赖；
- 失败时应如何向用户报告；
- 不得伪造的能力。

## 7. 新增插件检查清单

- [ ] 目录名/Manifest 名/命令前缀一致。
- [ ] `api_version = "1"`。
- [ ] 没有重复命令或跨插件工具声明。
- [ ] 所有文件访问通过 Workspace/PATH guard。
- [ ] `tools.toml` 参数有界、有描述。
- [ ] 不读取或输出 POTCAR 正文。
- [ ] 有成功、缺失、非法参数和路径越界测试。

当前能力/验证范围统一见 [P0_STATUS](P0_STATUS.md)，不从 optional_dependencies 声明推断外部环境已安装。
