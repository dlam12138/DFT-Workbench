# Sumo 绘图工作流

[← README](../README.md) · [简体中文说明](README.zh-CN.md) · [Sumo Agent 指南](SUMO_AGENT_GUIDE.md) · [公共 API](API.md) · [当前验证范围](P0_STATUS.md)

| 项 | 内容 |
|---|---|
| 固定接口 | 旧 `sumo.plot` / `sumo.validate` 与 Sumo 3.0.0 六个类型化操作 |
| 后端 | 可选外部 Sumo 环境；Workbench 运行时不自动联网安装依赖 |
| 验证边界 | 文件完整性、数值回读、视觉检查和科学适用性分别记录，见 [P0_STATUS](P0_STATUS.md) |

2026-11-13：增加完整的六个固定 Sumo 3.0.0 操作工具，详见本文“六个公开操作”。原 `sumo.plot` 五图入口继续兼容；自旋、SOC、非共线与 hybrid 输入会在保留共同结构、Hamiltonian 和能量参考检查后转到类型化接口。实现与验收状态见文末链接的 [P0_STATUS](P0_STATUS.md)。

2026-11-10：Sumo 现在作为 DFT Workbench 内置、可选的 `sumo` 插件接入。
**无需 Origin**；Origin 仅在需要可编辑 OPJU 时另行使用。

> [!NOTE]
> 本机宿主只支持原生 Windows；Sumo 是可选的本地绘图环境，运行时不会自动安装依赖。

```mermaid
flowchart LR
    workspace["Register Workspace / choose band, DOS and SCF relative paths"] --> guard["Path and size checks / read-only snapshot"]
    guard --> checks["Structure / Hamiltonian / electronic convergence / energy-reference checks"]
    checks --> legacy["sumo.plot"]
    legacy --> plotter["Sumo SBSPlotter / SDOSPlotter"]
    plotter --> legacyout["PNG / PDF / SVG + CSV + manifest + numeric readback"]
    legacyout --> review["Read warnings / inspect plots"]
    review --> validate["sumo.validate (optional)"]
    capabilities["sumo.capabilities"] --> choose["Select one fixed typed operation"]
    choose --> typed["sumo.bandplot / sumo.dosplot / sumo.phonon_bandplot / sumo.optplot / sumo.bandstats / sumo.kgen"]
    typed --> typedrun["Resolve and snapshot declared Workspace inputs / run"]
    typedrun --> typedout["Operation manifest and operation-specific artifact readback"]
    typedout --> validate
```

## 本机配置

已有 `.venv-sumo` 可复用；不修改 Origin 环境。其他机器可以在独立环境安装
`sumo==3.0.0`，或在 Workbench 环境安装 `.[sumo]`。运行时不自动联网安装依赖。

首次检查可先运行只读诊断，再用配置引导写入后端设置：

```powershell
dftw setup check --component sumo
dftw setup sumo --python-executable "E:\sumo-env\Scripts\python.exe" --output-root "E:\DFT\output" --timeout-seconds 100
```

`setup check` 使用隔离临时配置进行后端探测；`setup sumo` 是受信本机配置入口，可用 `--no-probe` 跳过探测。该流程不创建或修改研究输入。

在项目根目录运行一次（以下为操作占位路径，按本机调整；不代表新的数据验收）：

```powershell
$dftwSumoPython = Join-Path (Get-Location) '.venv-sumo/Scripts/python.exe'
$dftwOutputRoot = Join-Path (Get-Location) 'output'
.\.venv\Scripts\python.exe scripts\configure_sumo.py `
  --python-executable $dftwSumoPython `
  --workspace D:\DFT\example-workspace --workspace-id example `
  --output-root $dftwOutputRoot\sumo
```

此命令保留已有插件与配置，新增 `sumo`，注册只读工作区。`--home` 可选择隔离配置。
仅本机配置允许指定 Python 可执行文件；模型工具没有此参数。主运行时与绘图依赖隔离。
插件超时默认 100 秒，必须小于 MCP 请求超时；已启动的 MCP 服务需重启后加载新插件。
配置完成本身不构成宿主验收；已有的限定 Codex/DSH 调用路径证据与限制见 [P0_STATUS](P0_STATUS.md)。

## 一次生成五类图

CLI、Python API、MCP 使用相同参数。独立图默认横版，联图的 DOS 面板与能带共享纵向能量轴。

```powershell
$plotParams = '{"workspace_id":"gaas","band_path":"7-band","dos_path":"6-dos","scf_path":"5-scf","plot_types":["band","dos","element_pdos","orbital_pdos","band_dos"]}'
.\.venv\Scripts\dftw.exe --json call sumo.plot --params $plotParams
```

```python
from dft_workbench import Workbench
w = Workbench.from_config()
result = w.call(
    "sumo.plot", workspace_id="gaas", band_path="7-band", dos_path="6-dos",
    scf_path="5-scf",
    plot_types=["band", "dos", "element_pdos", "orbital_pdos", "band_dos"],
)
print(result.to_jsonable())
```

MCP 工具名：`sumo_plot`、`sumo_validate`。其他可选参数：

| 参数 | 默认 / 用途 |
|---|---|
| `energy_reference` | `scf_fermi`，要求 `scf_path` |
| `energy_zero_ev` | 仅 `energy_reference=explicit` 时提供，不能同时提供 `scf_path` |
| `energy_min_ev`, `energy_max_ev` | −4、4，单位 eV |
| `style` | `color` 或 `monochrome` |
| `formats` | `png`、`pdf`、`svg`，可选子集 |
| `run_id` | 自动生成；指定时也不得复用已有目录 |

只画 DOS 不需要 `band_path`；只画能带不需要 `dos_path`。图类型或格式不允许重复。
不接受绝对输入路径、可执行代码、自定义脚本或任意样式文件。

## 产物与核验

```text
security.output_root/plots/<run_id>/
  figures/          PNG 600 dpi、矢量 PDF/SVG
  data/             bands.csv 和/或 dos.csv
  plot.json         实际参数
  manifest.json     源/输出哈希、版本、单位、能量参考、警告
  validation.json   CSV 回读、图中曲线与数据逐值核对记录
```

`bands.csv` 按 Sumo 实际绘图分支保存端点；分支编号避免跨不连续路径连线，
不强行压缩为旧表的 96 行。`dos.csv` 保存原始 XML 网格及元素/轨道列，
能量按同一参考平移；不使用 Sumo CLI 的 `.dat`，避免其零点与自定义图零点不一致。

```powershell
.\.venv\Scripts\dftw.exe --json call sumo.validate `
  --params '{"manifest_path":"plots/<返回的run_id>/manifest.json"}'
```

- `verified=true` 表示文件哈希与记录的数值回读通过；不是科学结论或视觉验收。
- `visual_reviewed=false` 留给 Agent/人工查看 PNG/PDF 后另行记录。
- `partial` 可以带有完整且校验通过的文件，应阅读警告，不要把它解释为绘图失败。

## 科学定义和当前边界

Phase 3 的无图分析与表格导出由可选 `electronic_structure` / `data_export.export_electronic` 提供，直接消费受限 VASP 原生页，定义见 [ADR 0015](adr/0015-electronic-structure-phase3.md)。Sumo 工作流仍负责其既有 XML 输入、绘图、声子/光学操作和 bandstats；两条路径的输入参考与验收证据分别记录，不互作隐式回退。

- 默认零点取规则 SCF XML 的高精度 `efermi`，与 OUTCAR 最后一个 `E-fermi` 核对（允许打印精度差）；本批 GaAs 为 **2.3218867307 eV**。图和 CSV 同时减去该值。
- 不二次平移已处理的 VASPKIT DOS；本插件直接解析 XML 的绝对能量。
- legacy `sumo.plot` 比较晶格、原子顺序/位置和 ENCUT、泛函、U、电子数等参数；这不是完整参考态审查。不要求 band/DOS/SCF 使用同样的 k 网格或 ICHARG。类型化多记录电子操作逐对检查已知结构、spin 和 Hamiltonian 值；缺失值保持 unknown，不能遮挡后续冲突或非传递容差链。门禁不证明潜势执行身份或能量排名。
- 路径标签来自实际 KPOINTS。GaAs 的 8 原子常规胞相对原胞体积比为 4，属于折叠能带；Γ 与输入 X 的低能带相同不能据此认定数据复制。
- DOS 单位为 states/eV/模拟胞，ISPIN=1 自旋求和。PDOS 投影不要求加起来等于 TDOS。
- 原始 `sumo.plot` 的真实图验收覆盖非自旋极化 VASP **6.5.0 GaAs**。该事实不限制新增固定操作的输入材料或通道；它们的接口接入和 fixture 运行状态另列，不等于自旋、SOC、hybrid、声子或投影的科学验收。
- K 点/ENCUT 收敛和晶格扫描沿用既有分析/辅助绘图，不冒充 Sumo 原生功能。

> [!IMPORTANT]
> 原始目录不写入；仅快照所需 XML、KPOINTS、SCF OUTCAR，完成/失败后删除快照。不读取 POTCAR 文件正文、WAVECAR、CHG、CHGCAR，不运行数据目录脚本。指定的 `run_id` 不得复用已有目录。

后端接口依据 [Sumo bandplot](https://smtg-bham.github.io/sumo/sumo-bandplot.html)
和 [Sumo dosplot](https://smtg-bham.github.io/sumo/sumo-dosplot.html)；当前固定验证版本 3.0.0。

## 六个公开操作

Agent 的操作选择与参数语义详见 [SUMO_AGENT_GUIDE](SUMO_AGENT_GUIDE.md)。先调用 `sumo.capabilities` 查看已配置后端、六个上游函数的 Python 签名、逐参数映射、输入 calculator 和证据边界。此发现只说明 adapter/backend 是否可用，不检查当前数据，也不代表科学或视觉验收。每个工具的唯一参数声明在 `src/dft_workbench/plugins/sumo/tools.toml`。工具调用只接受 schema 中固定参数，不能传任意 CLI 字符串、模块、Python、路径或 kwargs。

| 需求 | 固定工具 | 支持的上游输入 | 参数示例 |
|---|---|---|---|
| 能带、投影能带、能带 + DOS | `sumo.bandplot` | VASP XML、CASTEP `.bands`、Questaal `bnds.ext`；VASP 分段 XML 各配对应 KPOINTS | `projection_selection`, `mode=rgb/stacked`, `normalise`, `spin`, `dos_file`, selector 和图形参数 |
| 总 DOS、PDOS | `sumo.dosplot` | VASP XML、CASTEP `.bands`、Questaal `dos.ext`，按 code 收集 `.cell`、`.pdos_bin`、`site.ext`、`tdos.ext` | `elements`, `lm_orbitals`, `atoms`, `spin`, `subplot`, broadening 和零点 |
| 声子色散、可选 DOS / overlay | `sumo.phonon_bandplot` | Phonopy `FORCE_SETS`、`FORCE_CONSTANTS`、受限 HDF5、safe `band.yaml`；CASTEP `.phonon` | `dim`, `born`, `qmesh`, primitive axis, custom path, units, safe JSON overlay |
| 光学响应 | `sumo.optplot` | VASP dielectric XML 或 Questaal `opt.ext` / `eps_bse.out` | 六种 modes、平均/trace、eV/nm、每个输入的 label/band gap 与边界 |
| 带边、有效质量 | `sumo.bandstats` | VASP XML 与对应 KPOINTS，独立路径另配 `KPOINTS_OPT` | 抛物/非抛物拟合、邻近 k 点数、简并容差 |
| 生成 band/phonon 路径 | `sumo.kgen` | VASP structure、CASTEP `.cell`、Questaal site/init structure | 路径算法、density、对称性、split、cartesian 或自定义分支；VASP 可附 IBZKPT |

### 能力与输入组合

- 能力由请求和真实文件决定，不按材料名称拒绝。
- VASP XML 有独立 `KPOINTS_OPT` 本征值时，保留同目录的带标签倒空间 line-mode `KPOINTS_OPT` 和配套 KPOINTS。`bandplot` 与 `bandstats` 核对该路径并读取独立本征值。用计算自身的主网格费米能或所需能量参考绘图。
- 在独立路径上画轨道投影时，使用 VASP 6.5.0 或更新版本写出的带逐位点、逐轨道数据的 XML。该图使用同一 XML 中的 `projected_kpoints_opt`。单份 XML 的 `bandstats` 可在主网格参考穿带时核对占据并采用独立路径参考，详细条件和诊断见 [Sumo Agent 指南](SUMO_AGENT_GUIDE.md)。
- VASP 杂化能带位于主 XML 数据时，使用正权重网格及其后的零权重路径，配套显式倒空间 KPOINTS。分段时每段都要满足此条件。详细错误与配套文件规则见 [代理指南](SUMO_AGENT_GUIDE.md#参考能量和组合)。
- Questaal band + DOS 在 Sumo 3.0.0 中没有实现；请求返回稳定错误。
- CASTEP 投影需要匹配 `.pdos_bin`，Questaal 需要 code-specific 辅件；缺失项会在输入完整性信息中列出或在必需时拒绝。
- Questaal DOS 不自动做 VASP 风格 Fermi shift。
- 声子 DOS 计算需要 force data、POSCAR 和有界 qmesh；safe YAML/overlay 能绘图但不能代替科学核验。
- 上游 `bandstats.temperature` 未实现，工具中不暴露。
- `kgen.make_folders` 固定为 false，避免复制 calculation 文件。
- `kgen.phonon=true` 只对上游支持的 CASTEP 路径开放。

### 选择器、输入快照与输出

- 选择器使用有限字符串数组，例如 `elements=["Sn:s,p", "I:p"]`、`atoms=["Sn:0,1"]`、`projection_selection=["Sn.s", "I.p"]`。
- SOC 或非共线 VASP 的单通道投影能带绘制 spinor 的总轨道权重。省略 `spin` 即可保留该通道。回读中的 `up` 为后端通道标签，磁化三分量属于独立的投影量。
- 自定义 k 路径用受限字符串描述坐标分支；矩阵使用有界扁平数字数组。
- 样式和字体只接受 allowlist，图尺寸/DPI和数据量有服务端上限。
- 每个输入和精确 companion 都通过 WorkspaceRegistry 单独解析、哈希并快照；上游只在新 run 内执行。
- 快照不包括 POTCAR、WAVECAR、CHG/CHGCAR 或 LOCPOT。
- 输出路径、prefix 与绘图对象由服务端管理。

例子：

```json
{"workspace_id":"project","filenames":["calc/bands/vasprun.xml.gz"],"code":"vasp","projection_selection":["Ga.s,p","As.p"],"mode":"rgb","spin":"up","zero_energy":2.1}
{"workspace_id":"project","filename":"calc/dos/vasprun.xml.gz","elements":["Ga:s,p","As:p"],"spin":"down","gaussian":0.05}
{"workspace_id":"project","filename":"phonon/FORCE_SETS","poscar":"phonon/POSCAR","dim":[2,2,2],"dos_mode":"compute","qmesh":[20,20,20]}
{"workspace_id":"project","filenames":["opt/vasprun.xml.gz"],"modes":["absorption","eps_real","loss"],"average":false,"units":"eV"}
{"workspace_id":"project","filenames":["bands/vasprun.xml.gz"],"num_sample_points":5,"parabolic":false}
{"workspace_id":"project","filename":"structure/POSCAR","code":"vasp","mode":"seekpath","density":60}
```

### Manifest、回读与证据边界

- `sumo.validate` 同时识别旧 schema 1.0 `sumo.plot` manifest 和新 schema 2.0 `sumo.operation` manifest。
- 新 operation run 输出源和产物 SHA256、输入完整性、后端/adapter版本、映射参数、数值回读、`scientific_status=not_assessed` 与图形 `visual_reviewed=false`。
- `verified` 表示输出文件完整；`numeric_readback` 表示文件和必要数值结构通过回读；两者都不表示科学正确。
- `bandstats`/`kgen` 没有图，视觉状态为 null。
- 旧 `sumo.plot` 遇到 spin/SOC/noncollinear/hybrid 时会路由到 typed API，保留显式公共能量零点并继续返回旧入口 manifest；路由输出警告呈现/PDOS 语义可能与旧 renderer 不同，科学状态仍未评估。
- VASP 电子组合核对各 XML 的版本，已知异版拒绝。单点重复分支的坐标核验和版本告警见 [SUMO_AGENT_GUIDE](SUMO_AGENT_GUIDE.md)。

当前接受范围及工程/科学验证边界以 [P0_STATUS](P0_STATUS.md) 为准。

任何图在未直接查看前都不能标记视觉验收通过。

## 将 Sumo 成品收集到用户工作区

`workspace collect --sumo-manifest` 会校验输出根目录内的 Sumo manifest 和成品，再把文件收集到三分区用户工作区的 `deliverables/<task>/`。`inbox` 必须位于 `security.output_root` 之外；`runs` 和 `deliverables` 位于输出根目录内。收集采用 no-replace 发布，manifest 与文件已有且哈希相同才会复用。

```powershell
dftw workspace init --id catalyst --name "Catalyst project" --inbox-root "D:\DFT\inbox"
dftw workspace collect catalyst --task band-dos --sumo-manifest "sumo/RUN_ID/manifest.json"
```

归档清单结构及来源哈希见 [DATA_SCHEMA](DATA_SCHEMA.md) 和 [SECURITY](SECURITY.md)。

## 2026-11-13 接手修复后的契约

### 能量参考与组合门禁

- 电子组合在受保护快照上核对结构、Hamiltonian、自旋、电子收敛和参考能量；已知不兼容拒绝，未知项显式告警。
- 新操作的实际参考模式、数值 eV 和是否平移都写入 `resolved_parameters.energy_zero`。
- DOS `shift=false` 保持绝对能量；显式零点覆盖默认 shift。
- 多材料光学和声子 overlay 不套用电子同体系门禁。

### 绘图数据与回读

- operation 图的 `plot_data.json` 使用 `dftw.sumo.plot-data/2`，只保留科学数据 artist，含单位、通道、RGBA、线型、散点大小；参考线和图例代理不计数。
- `bandplot` 联图左边是能带，右边是 DOS，宽度比为 3∶1，纵轴为共同参考下的能量。横轴单位随面板记录，分别为 `1/angstrom` 与 `states/eV/cell`。
- 电子图另有 `source_data.json` 保存上游解析后的源坐标序列及实际零点。
- `sumo.validate` 重新解析并比较坐标，拒绝非有限科学点，不信任已有布尔结果。
- 投影 render attributes 回读和 orbital-weight 科学验收分开；后者仍未评估。
- 有效质量和 kgen 分别需要带边/拟合样本和可重新解析的生成坐标。
- 图片容器也必须存在并通过基础结构检查，视觉判断保持单独记录。

### 光学参数与本机证据

- 光学 marker 支持数字/null/auto/另一个登记 XML 来源，逐 mode 轴限及多格式导出有安全的扁平数组映射；完整例子和限制见 Agent 指南及唯一 `tools.toml`。
- `local_evidence` 对当前请求标为 unvalidated，外部 developer/tester 报告按操作、版本和组合记录证据，不把 fixture 结果附会给任意用户数据。

### 输入上限与冻结边界

- 输入上限为 32 个文件、单文件 100 MiB、gzip 单项展开 200 MiB、压缩和展开后的总量分别不超过 500 MiB；实际复制/展开再次计数。
- Questaal init 不运行外部 rdfile。
- 没有安装依赖、修改环境或重建旧交付包。
- 当前实现的工程与科学接受范围以 [P0_STATUS](P0_STATUS.md) 为准；测试报告和图像审阅必须绑定实际输入与版本。

### v2 单位与覆盖约定

- 2026-11-13 v2：规范曲线采用双向覆盖，phonon 也必须有独立源序列；仅有参考线不再通过。
- YAML/旧无标记 JSON 的 THz 约定、新 JSON 单位标记和跨单位导入/导出详见 Agent 指南。
- `yscale` 只影响上游 DOS 轴限；Questaal density 保持 native 数值、归一化未确认。
- v1、v2、v3 的独立结果与限制见 P0_STATUS，并分别绑定各自 freeze 与报告。
