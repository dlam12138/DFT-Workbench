# 公共 API 与调用契约

本文描述当前源码接口，不代替 [P0_STATUS](P0_STATUS.md) 的验证矩阵。参数类型、枚举、默认值、长度及数量上限以各 `tools.toml` 为唯一机器声明；这里提供稳定入口、命令索引、关键含义与失败约定。所有示例从仓库根运行，业务数据示例须替换成已登记的真实 workspace/相对路径。

## 1. 三个入口

| 入口 | 公开用法 | 实现来源 |
|---|---|---|
| CLI | `dftw [--home HOME] [--config FILE] [--json] call COMMAND --params JSON` | [cli.py](../src/dft_workbench/interfaces/cli.py)，更多管理选项见 [CLI](CLI.md) |
| Python | `from dft_workbench import Workbench` | [python_api.py](../src/dft_workbench/interfaces/python_api.py) |
| MCP | `dftw [--home HOME] [--config FILE] mcp serve`，`tools/list` / `tools/call` | [MCP](MCP.md)，本地 stdio；工具名将命令的 `.` 换成 `_` |

科学调用的公共执行路径是 `Runtime.call`。Python/CLI 可以访问已注册的本地管理命令；MCP 只能调用当前工具声明中的命令，不开放通用 `call` 工具。插件间 `PluginContext.call(name, **params)` 经 `Runtime.call_native` 共用 registry/参数规范化，返回 handler 原值，不保证一定是 ResultEnvelope。插件作者另读 [PLUGINS](PLUGINS.md)。

三个入口的本机宿主支持 Windows、Linux 与 macOS（CPython 3.13）。`Config.load` 在读取配置文件前、
`Runtime.__init__` 在创建 home 前、CLI/MCP 在分派前统一检查平台；其他操作系统返回稳定错误码
`PLATFORM_UNSUPPORTED`，不读取或写入配置、不创建 home、不启动子进程。MCP stdio 入口失败时
stdout 为空（含显式顶层 `--json`），普通 `--json` 调用仍得到 JSON 错误对象。远端 Slurm 继续
通过本机 OpenSSH 使用 POSIX/Bash 脚本。[ADR 0026](adr/0026-cross-platform-local-host.md)（取代 [ADR 0014](adr/0014-windows-host-only.md)）

### Python 门面

以下是实际签名的类型摘要；`Config`、`Runtime` 属于高级构造入口，不表示全部内部方法都是稳定公共 API。

```python
Workbench(config: Config | None = None, *, runtime: Runtime | None = None)
Workbench.from_config(config_path: str | Path | None = None, *, home: str | Path | None = None) -> Workbench
w.call(command: str, **params) -> ResultEnvelope
w.call_dict(command: str, **params) -> dict
w.list_tools() -> list[dict]
w.plugins() -> list[dict]
w.doctor() -> dict
w.config -> Config                     # property
w.close() -> None
```

支持 `with Workbench.from_config(...) as w`；close 是当前无后台进程的门面占位，不负责关闭外部 MCP 客户端。`call` 捕获预期业务错误并返回信封；配置加载、运行时构造等调用前错误仍可能抛出 WorkbenchError。`doctor/plugins/list_tools` 不是命令信封，分别返回诊断字典/状态列表/工具列表。

安全的隔离 echo 示例（只创建本地派生 home）：

```python
from pathlib import Path
from uuid import uuid4
from dft_workbench import Workbench

check_home = Path("output") / ("api-example-" + uuid4().hex)
with Workbench.from_config(check_home / "config.toml", home=check_home) as w:
    result = w.call("core.echo", message="hello")
    payload = result.to_jsonable()
    assert payload["status"] == "ok"
    assert payload["data"]["message"] == "hello"
```

### 配置和路径

`--config` / Python config_path 优先于 `DFTW_CONFIG`；home 显式参数优先于默认 home 选择。显式 config 与 home 可以同时指定：前者决定读取文件，后者决定运行数据基准。省略 home 时先看 `DFTW_HOME`，否则按操作系统选用 Windows `%APPDATA%\dft-workbench`（或 `Path.home()/AppData/Roaming/dft-workbench`）、macOS `~/Library/Application Support/dft-workbench` 或 Linux 绝对路径 `$XDG_CONFIG_HOME/dft-workbench`（回退 `~/.config/dft-workbench`）。不要在一次性验证中无意复用生产 home。

模型源文件参数使用 `workspace_id` 加相对路径；允许根目录的字段用 `.`，文件字段需具体文件。所有返回的 output/manifest 路径相对 `security.output_root`，不是 cwd。工作区注册/插件启停是受信本地管理流程，不能从模型工具扩权。各路径守卫和限额见 [SECURITY](SECURITY.md)。

## 2. 当前模型工具索引

十二个内置插件全部启用时，此表对应 59 个工具。默认配置启用 vasp/data_export，共 24 个工具并包含原生结构、离子帧、轨迹、Bader 表、振动、NEB 路径、电子结构读取、阶段交接检查、电子与科学表导出及受门禁 `extxyz` 导出入口。分析插件与只读 `workflow_board` 投影由本机配置启用。starter 提供 knowledge 的两个模型工具和 `core.echo`，共 3 个。客户端通过 `tools/list` 获取当前启用的工具。

| 命令 | Schema 必填参数 | 返回与重要约定 |
|---|---|---|
| `core.echo` | 无 | data 含 message/runtime；message 默认 pong，1–500 字符 |
| `vasp.plugin_info` | 无 | 插件版本、当前 `capabilities` 和 `files`，`phase` 仅作历史兼容 |
| `vasp.scan_workspace` | workspace_id | 默认只列名称、大小和缺失情况。`relative_path` 默认 `.`，`max_depth` 0–32 受本地上限约束。`fingerprint` 默认 `none`，可选 `p0_sha256` 生成[归档指纹](DATA_SCHEMA.md#归档指纹) |
| `vasp.inspect_calculation` | workspace_id | 参数、结构、能量、力/应力、三轴收敛和 source_files；calculation_path 默认 `.` |
| `vasp.check_convergence` | workspace_id | electronic/ionic/completed 各自状态、证据与警告 |
| `vasp.extract_series` | workspace_id, series_name | ionic_energy/scf_energy/force_summary；缺失或不可信 series 可为 null |
| `vasp.compare_calculations` | workspace_id, calculation_paths | 2–20 个目录；可选 purpose/energy_quantity/scan_protocol；报告可比性与证据限制，不执行或输出能量排序 |
| `vasp.read_vibrations` | workspace_id | 分页读取 OUTCAR 振动频率、实虚标志与刚性运动投影 |
| `thermodynamics.harmonic` | workspace_id, temperature_k | 计算指定温度下振动的零点能、内能、熵、定容热容和 Helmholtz 校正 |
| `thermodynamics.ideal_gas` | workspace_id, temperature_k, pressure_pa, geometry, symmetry_number, electronic_degeneracy, rigid_modes | 单个孤立分子的刚性转子谐振子理想气体 Gibbs 校正 |
| `vasp.audit_static_terms` | workspace_id, calculation_paths, roles | 审计中性静态计算项的来源、收敛、共有势信息与周期晶胞；支持 opt-in `catalysis-static-pbe-v2` |
| `vasp.read_neb` | workspace_id | 只读解析 VASP 或 VTST CI-NEB `00`..`N+1` 路径图像、受力与磁矩突变 |
| `catalysis.adsorption_energy` | workspace_id, adsorbed_path, clean_path, reference_path, reference_kind | 计算每个吸附物相对指定参考的静态能量差 |
| `catalysis.reaction_energy` | workspace_id, calculation_paths, roles, coefficients | 按有符号系数核对配平并计算整式表面反应能 |
| `catalysis.barrier` | workspace_id, initial_path, transition_path, final_path | 整理候选过渡几何相对两端的能量差，并支持可选 `neb_path`/`vibration_path` 鞍点联动 |
| `catalysis.free_energy` | workspace_id, calculation_paths, roles, coefficients, temperature_k, thermal_models, vibration_paths | 按需调用 `thermodynamics` 将静态电子反应能与逐项谐振/理想气体热修正合成为反应自由能 ΔG |
| `qe.inspect_calculation` | workspace_id | 检查指定 PWSCF 文本、运行结束、电子及 BFGS 证据 |
| `qe.read_scf` | workspace_id | 按自洽轮或电子迭代读取能量、力与应力证据 |
| `qe.read_forces` | workspace_id | 读取特定电子收敛轮的逐原子笛卡尔力 |
| `vasp.read_bader` | workspace_id | 读取 ACF.dat 原子积分并检查打印总量与真空项 |
| `structure_analysis.bader_sites` | workspace_id, source, length_unit, density_kind | 按给定结构顺序核对位置、体积及分区积分 |
| `vasp.read_xdatcar` | workspace_id | 分页读取 XDATCAR 中指定帧和位点的分数坐标及逐帧晶格 |
| `vasp.read_ionic_frames` | workspace_id | 分页读取 OUTCAR 逐离子步能量、原始 kbar 应力、晶胞、电子收敛、磁矩、脏帧标记及可选 128 位点坐标/受力块 |
| `structure_analysis.trajectory` | workspace_id | 按保存帧计算内部位移、累计路程和可选位点对距离 |
| `vasp.read_structure` | workspace_id | 分页读取指定 POSCAR 或 CONTCAR 位点、晶格与选择性动力学标志 |
| `structure_analysis.distance` | workspace_id, site_a, site_b | 最短周期距离，或指定第二个位点的整数平移 image |
| `structure_analysis.neighbors` | workspace_id, site_index, cutoff_a | 按给定半径（Å）统计完整近邻壳并分页返回各镜像 |
| `structure_analysis.relaxation` | workspace_id | 核对同目录 POSCAR、CONTCAR 的位移及固定分量 |
| `convergence.analyze` | workspace_id, calculation_paths, scan_type, energy_tolerance_mev_per_atom | 可选 convergence，按指定能量定义整理 2–20 个静态计算的扫描点，并评估采样范围内的能量阈值 |
| `vasp.check_stage_handoff` | source_workspace_id, source_calculation_path, target_workspace_id, target_calculation_path | 检查松弛 CONTCAR 到静态 POSCAR 的字节交接、源收敛证据及参数差异；`handoff_type` 默认 `relax_to_static`，几何等价保持未验证 |
| `vasp.read_electronic_context` | workspace_id | `summary` 上下文、`sites` 结构、`kpath` 端点、`site_magnetization` 位点自旋磁矩、`spinor_projections` 三轴轨道投影。行视图包含分页与来源身份 |
| `vasp.read_doscar` | workspace_id | summary/total/site；site 视图还要求 site_index；分别返回 states/eV 的总 DOS 或位点 PDOS |
| `vasp.read_eigenval` | workspace_id | summary/states；保留原始占据值和 k/band/spin 顺序 |
| `vasp.read_procar` | workspace_id | summary/weights；无量纲位点权重，明确区分 ion 与 block_total 行 |
| `electronic_structure.dos` | workspace_id | `kind=dos/pdos`；DOSCAR 总 DOS 或选择聚合位点谱，支持零点、能窗、自旋、组别及通用分页 |
| `electronic_structure.bands` | workspace_id | 完整验证 line-mode 路径后按 k/band 范围分页；仅显式请求投影时读取 PROCAR |
| `electronic_structure.band_gap` | workspace_id | 所有采样带/自旋上的 `majority_v1` 带边，报告 `scope=sampled_path`；占据数逐 k 汇总为有界摘要，完整响应 ≤192 KiB |
| `electronic_structure.d_band_center` | workspace_id, e_min, e_max | 受限 d 谱分组与 piecewise-linear M₀/M₁/中心；缺定义时保持 null/reason |
| `data_export.export` | workspace_id, series_name, format | 三类序列，csv/json；output_path 可选；返回 manifest、行数与回读结果 |
| `data_export.export_table` | workspace_id, dataset, format | 导出十种固定的[科学数据表](#科学数据表导出)，附来源、单位和独立校验清单 |
| `data_export.export_electronic` | workspace_id, dataset, format | 导出 dos/pdos/bands/d_band_center_summary；类型化分析参数按 dataset 选择，csv/json + 严格 V2 manifest |
| `data_export.export_extxyz` | workspace_id | 经 `vasp.read_ionic_frames` 读取 OUTCAR 离子帧，施加显式 MLIP 门禁并将 kbar 应力换算为 `eV/A^3`，发布 `extxyz` + 严格 V2 清单与独立回读 |
| `data_export.validate` | manifest_path | manifest 结构及输出文件 size/SHA256，verified 与科学 status 分开 |
| `sumo.capabilities` | 无 | 安装后端、固定 API 签名/参数 disposition、code/input 范围与限制 |
| `sumo.plot` | workspace_id, plot_types | 旧五图；band_path/dos_path/scf_path 按请求组合要求；原公共 SCF/显式参考契约 |
| `sumo.validate` | manifest_path | 分流验证 legacy schema 1.0 和 operation schema 2.0，无物理重算 |
| `sumo.bandplot` | workspace_id, filenames | 能带、VASP 投影、支持的 band+DOS。VASP 杂化主路径核对零权重后缀，独立 `KPOINTS_OPT` 路径核对坐标并使用独立本征值及可用的独立轨道权重。SOC 单通道图说明总轨道权重的含义 |
| `sumo.dosplot` | workspace_id, filename | 总/元素/轨道/原子/spin DOS；默认参考按实际 reader 语义 |
| `sumo.phonon_bandplot` | workspace_id | filename/force-data/overlay 等按操作组合约束；不能只因 Schema 必填少就省略实际数据 |
| `sumo.optplot` | workspace_id, filenames | 六种光学 modes、codes、gap markers 与有界逐 mode 轴限 |
| `sumo.bandstats` | workspace_id, filenames | 带边和有效质量拟合。单文件独立路径有充分占据证据时可采用路径 XML 费米值。采样路径仍有能带穿越所用费米能时返回 `bandstats_metallic_path`。[参考规则](SUMO_AGENT_GUIDE.md#参考能量和组合) |
| `sumo.kgen` | workspace_id, filename | 新 run 中生成 k 点文件；make_folders 固定 false，不改源 KPOINTS |
| `knowledge.search` | query | query 1–512 字符、最多 64 词项；limit 默认 5，范围 1–20；返回 hits/cursor/引用线索 |
| `knowledge.read` | collection_id, chunk_id | ck_ + 24 hex；offset 默认 0、max_chars 默认 6000，范围 100–16000；正文/历史 citation/适用性/catalog_metadata |
| `compute_jobs.profiles` | 无 | 已配置站点与输入集合的别名，及作业资源上限 |
| `compute_jobs.prepare` | profile_id, input_set_id, memory_mib_per_node, walltime_min | 离线生成 Slurm 脚本、计划和本地作业号。`result_set=basic` 为 7 个基础文件（schema 1.0）；`dos` 在基础集合上增加 `DOSCAR`（schema 2.0）；`band` 增加 `EIGENVAL`、`PROCAR`（schema 3.0） |
| `compute_jobs.status` | run_id | 本地已保存的作业状态与调度观测 |
| `workflow_board.list` | workspace_id | 可选 `workflow_board`；只读枚举 `runs/` 下研究任务板摘要，支持 `state`/`recipe_name` 过滤与分页，不含备注与本机绝对路径 |
| `workflow_board.status` | workspace_id, task_name | 可选 `workflow_board`；只读投影单任务状态、`pause_reasons`、摘要哈希及可选经哈希链校验的事件尾部 |

`vasp.extract_series` 的 `scf_energy` 和 `ionic_energy` 在 OSZICAR 存在但因权限拒绝无法读取时返回
`FILE_UNREADABLE`，失败信封含 Runtime 生成的 `errors[].details.event_id`。缺失文件或读取阶段确认文件已消失，
以及可读但没有相应记录，仍按无记录处理：SCF 保持 `unknown`/null；`ionic_energy` 继续回退到 OUTCAR、再到 `vasprun.xml`。
`data_export.export` 传播该读取错误，且不会发布数据文件或 manifest。`vasp.inspect_calculation` 保留逐来源读取状态，
仍可返回 OUTCAR 等独立来源的数据。

`vasp.read_electronic_context(view="site_magnetization")` 读取 OUTCAR 最新运行和末次迭代的完整 x/y/z 位点磁矩表，按离子编号分页。每页有 VASP spinor 基底、原文报告的 Euler 角（如有）和 OUTCAR 来源身份。错误与字段见 [DATA_SCHEMA](DATA_SCHEMA.md#51-原生电子结构读取结果phase-3-pr-1)。

`vasp.read_electronic_context(view="spinor_projections")` 读取同一份 `vasprun.xml` 的总轨道权重与三轴带符号投影，每页附执行 `SAXIS` 和 XML 身份。输入需使用标准非共线 `LORBIT=11` 四组投影布局。按 `next_offset` 续页，并用 `expected_id` 核对同一数据集。[布局与字段](DATA_SCHEMA.md#51-原生电子结构读取结果phase-3-pr-1)

四个原生 reader 仅支持 ADR 0015 列出的布局与边界；共用 `view`、`offset`、`limit`、`expected_id` 参数定义以 VASP `tools.toml` 为准。数值行视图 DOSCAR `total/site`、EIGENVAL `states` 与 PROCAR `weights` 必须有 OUTCAR 或 vasprun.xml 实际报告 ISPIN=1/2；INCAR 中的 ISPIN 只作为请求值，不能授权读取。缺执行 ISPIN 时数值视图返回 `CALCULATION_INVALID/unsupported_layout`，summary 仍可用，并在 `spin_evidence` 中报告请求值、执行值及来源、文件头/布局观察；EIGENVAL 首行第 4 字段必须与执行 ISPIN 和行列布局一致。所有实际读取的证据文件计入 `source_files` 和 `dataset_id`；不支持模式或证据冲突也返回该稳定错误。DOSCAR 和 `electronic_structure.dos` 可请求每页最多 1,024 行，默认 64 行。分页按包含全部元数据的完整 UTF-8 响应 192 KiB 预算缩页；kpath 每页都含坐标制与每段点数。续页必须带上一页返回的 `dataset_id` 作为 `expected_id`。这些命令提供原始数据和上下文，不做高层分析；分析结果由独立 `electronic_structure` 插件经 `PluginContext.call` 读取，且不接触文件系统。`vasp.check_convergence` 与电子上下文使用 OUTCAR 最新运行和末步的 EDIFF/NELM、离子精度和计时证据。更新的运行或步骤尚未完成时，旧伴随文件不能建立收敛。OUTCAR 与 XML 的电子或离子证据相反时，对应轴为 `unknown`，并列入 `convergence.evidence_conflicts`。

`electronic_structure.dos` 的 `kind=pdos` 是对 DOSCAR 位点谱的选择/求和，不保证投影总和等于 TDOS。三个能量参考固定为 `file`、`calculation_fermi`、`scf_fermi`；SCF 零点要求执行来源报告 ICHARG 0/1/2，单有 INCAR 请求不足以证明实际执行方式。所有 ICHARG≥10、INCAR/执行证据冲突均拒绝，缺少执行证据保持 unknown。`bands` 只接受与 EIGENVAL 顺序可核验的 reciprocal line-mode KPOINTS；带隙只描述采样路径，不推断全布里渊区极值。带隙输出占据分类/热尾计数及 ISMEAR/SIGMA 证据，并要求每自旋占据带数、带序和本次费米分割一致；缺失/不一致时不返回可信带边或带隙。电子收敛为 `not_converged/unknown` 或 MD 预测本征值时，带隙与 d 带中心为 unknown；原始只读页仍可读取。d-band center 采用 `piecewise_linear_moments_v1`，缺谱/零权重/负谱不伪造中心。分析和导出的详细字段、容差及状态见 [DATA_SCHEMA](DATA_SCHEMA.md) 与 [ADR 0015](adr/0015-electronic-structure-phase3.md)。

`vasp.check_convergence` 和电子上下文以最新 OUTCAR 的带注释执行报告和可用 XML 执行参数判断离子任务。没有这两项执行证据时参考 INCAR 请求。任一无冲突的 `NSW=0` 或 `IBRION=-1` 将离子轴标为 `not_applicable`。执行设置冲突且无法确定为静态时，离子轴为 `unknown`，`convergence.evidence_conflicts` 包含 `ionic`。

`vasp.inspect_calculation` 和 `vasp.check_convergence` 将 OUTCAR 中完整的 `EATOM` 动能修正行识别为正常计算输出。[数据模型](DATA_SCHEMA.md)

电子上下文和三个原生数值读取器完整扫描已读取的 `vasprun.xml`。已知电子数组行单独计数，读取器继续处理文件末尾的执行证据和语法检查。任一 XML 记录预算耗尽时返回 `CALCULATION_INVALID/record_limit`。[XML 数组限额](adr/0015-electronic-structure-phase3.md#电子数组限额)

`vasp.inspect_calculation` 和电子上下文从最新 OUTCAR 运行的末次迭代读取总自旋磁矩。单值沿用原标量字段，完整三分量按 VASP spinor 基底单独返回。返回字段与缺失值规则见[数据模型](DATA_SCHEMA.md#51-原生电子结构读取结果phase-3-pr-1)。

共线双自旋 PROCAR 可在两个完整序列之间重复相同维度头。线路径 KPOINTS 接受点数行的注释，端点标签可以紧跟坐标，或使用 `!`、`#` 分隔。

`data_export.export_electronic` 在 data_export 已启用时可发现；它按需调用 `electronic_structure`，因此不把该插件设为 data_export 的硬依赖。禁用或未能加载分析插件时，导出在 staging 前返回 `PLUGIN_DEPENDENCY_MISSING`。四类电子 kind 的列、预算、V2 `analysis` 元数据和独立校验语义见 [DATA_SCHEMA](DATA_SCHEMA.md)。

当电子结构分析使用另一计算的 `scf_fermi`，两目录需要同一已观测的支持版本。已知版本不同会返回 `CALCULATION_INVALID/vasp_version_mismatch`。版本缺失、冲突或超出支持范围时，版本兼容性保持 `unknown`，零点保持 null。

### 科学数据表导出

`data_export.export_table(workspace_id, dataset, format, ...)` 每次导出一张表。
`format` 为 `csv` 或 `json`。`calculation_path` 默认为工作区根 `.`。
省略 `output_path` 时写到 `exports/<工作区短名>/<计算目录短名>/<dataset>.<format>`。短名保留 ASCII 字母、数字、点、下划线与连字符，其他连续字符替换为一个连字符，再去掉首尾的 `-._`，空短名用 `root`。不同原路径可能得到同一短名。
自定路径相对 `security.output_root`，不自动改后缀。相邻清单名为数据文件名加 `.manifest.json`。

| dataset | 公共数据源 | 允许的附加选项 |
|---|---|---|
| `structure` | `vasp.read_structure` | `source` 默认 POSCAR，也可选 CONTCAR |
| `relaxation` | `structure_analysis.relaxation` | `periodic_axes`、`constraint_tolerance`，直接坐标容差默认 1e-6，范围 0–0.1 |
| `xdatcar` | `vasp.read_xdatcar` | 帧和位点选择，另可选 `stride`，默认 1 |
| `trajectory` | `structure_analysis.trajectory` | 连续帧和位点选择、`periodic_axes`、两个不同且已选位点组成的 `pair` |
| `bader` | `vasp.read_bader` | 无，保持来源单位及未归属积分 |
| `bader_sites` | `structure_analysis.bader_sites` | 必填 `source`（POSCAR/CONTCAR）、`length_unit`（angstrom/bohr）、`density_kind`（electron_density/spin_density），另可选 `periodic_axes` |
| `vibrations` | `vasp.read_vibrations` | `assume_default_masses` 默认 false，参见[质量证据](#振动与热力学) |
| `qe_cycles` | `qe.read_scf` 的 cycles | PWSCF 选项 |
| `qe_iterations` | `qe.read_scf` 的 iterations | PWSCF 选项 |
| `qe_forces` | `qe.read_forces` | PWSCF 选项，另可选 `cycle_index`（1–8192），默认最后观测轮 |

- 需要启用 `vasp` 与 `data_export`。分析表和 PWSCF 表各自按需启用对应插件。缺少提供方会在暂存前返回 `PLUGIN_DEPENDENCY_MISSING`。
- `periodic_axes` 默认 `abc`，可选 `ab/ac/bc/a/b/c/none`。帧序号 1 起算，`start_frame` 默认 1，
  `end_frame` 默认末帧且包含该帧上界，步长从起点计算。帧参数取 1–16384。
  `site_indices` 默认为全部，显式可给 1–128 个不重复的 1–4096 位点，保留传入顺序。
- PWSCF 的 `source` 默认 `pw.out`，文件名和 `target_pressure_kbar` 要求见 [Quantum ESPRESSO](#quantum-espresso)。
  目标压力取 −1,000,000 至 1,000,000 kbar，只能在已知输入和变胞判据下提供。不会用前轮的力替补缺失的末轮。
- 仅接受所选表的参数，错误或漏填为 `ARGUMENT_INVALID`。无可用记录为 `CALCULATION_INVALID/missing_source`。
  无效页、变化的页、超行数及跨列矛盾分别可见 `table_page_invalid`、`dataset_changed`、`record_limit` 和
  `table_semantics_invalid`。上游固定错误仍可返回。超字节预算为 `FILE_TOO_LARGE`。
- 成功结果给出 `row_count`、`columns`、两条相对路径及 SHA-256、`manifest`、`verification` 和 `publication`。
  [字段及独立核对](DATA_SCHEMA.md#科学数据表)与[示例](CLI.md#导出科学数据表)给出读取办法。

### 受门禁 `extxyz` 导出

`data_export.export_extxyz(workspace_id, ...)` 仅通过 `PluginContext.call` 消费 `vasp.read_ionic_frames`（只读 `OUTCAR`），施加显式清洗门禁（`require_electronic_converged`、`require_valid_forces`、`require_valid_stress`、`exclude_truncated_final_step`、`max_force_ev_per_a`、`min_energy_ev`/`max_energy_ev`、`min_magnetization_mub`/`max_magnetization_mub`），并将 VASP `in kB` 应力显式转换为 ASE/MACE 惯例的 `eV/Å³`（系数 `-0.1 / 160.2176634`）。

- 必填 `workspace_id`；`calculation_path` 默认 `.`，`output_path` 默认 `exports/<workspace>/<calculation>/ionic_frames.extxyz`。
- 能量定义由 `energy_quantity` 显式指定（默认 `energy_sigma_to_zero_eV`），缺失时拒收而不隐式回退。支持 `energy_key`/`forces_key`/`stress_key`（默认或 `REF_*`）与 `pbc`。
- 全部选定帧未通过门禁时返回 `CALCULATION_INVALID`（`reason="no_passing_frames"`）且不创建输出目录或暂存文件；任意帧被过滤、上游存在警告、非 `observed_supported` 版本或应力覆盖不一致时返回 `status="partial"`。
- 发布沿用 [ADR 0012](adr/0012-data-export-publication.md) 的 `manifest-last-no-replace-v1` 协议；`data_export.validate` 独立解析 `extxyz` 并校验帧数、元素序列、能量、最大受力、对称应力与门禁约束。字段定义见 [DATA_SCHEMA](DATA_SCHEMA.md#受门禁-extxyz-导出)。

### Dataset export publication

`data_export.export` keeps its existing arguments, the three VASP series, CSV/JSON data
formats, final filenames, and JSON data body schema `1.0`. New manifests use the strict
manifest schema `2.0`; a missing manifest version or exact `1.0` is read as legacy V1 and
reported as `legacy_untracked`. Unknown versions are rejected. V1 validation applies the configured file limit to each output before reading it. All three export routes guard registered raw calculation directories under the output root. Export validates rows
and source metadata before staging, reads staged numeric values back, then publishes the data
file and finally the manifest using same-volume hard links with no replacement. Publishing
the manifest commits the operation. An interruption between the two publications can leave
only the data file. The recovery record can lag the file state on disk. `validate` rechecks
the committed V2 manifest/data relationship and numeric rows without rerunning a calculation.
Preflight may create `security.output_root` and needed output parent directories, but does not
create either final file until publication begins.
The `format` recorded in a V2 manifest controls data read-back; an explicitly supplied
`output_path` retains its caller-selected filename.
The `manifest_path` argument accepts either slash style as a guarded relative path.
V2 checks the stored adjacent data path against the resolved manifest location.
Older validators that require the V1 schema reject V2 manifests.

Failure details use a service-generated `operation_id`, fixed `phase` and
`publication_state`, relative residual paths, observed size/hash, and a cleanup outcome.
Final files are never automatically removed after a publication failure; inspect or validate
the named residual before retrying. Same-volume and supported hard-link behavior are required.
This contract does not claim power-loss durability, universal network-filesystem behavior, or
complete protection from hostile concurrent filesystem changes.

完整参数与默认值直接查 [core Schema](../src/dft_workbench/core/tools.toml)、[VASP Schema](../src/dft_workbench/plugins/vasp/tools.toml)、[export Schema](../src/dft_workbench/plugins/data_export/tools.toml)、[Sumo Schema](../src/dft_workbench/plugins/sumo/tools.toml)、[knowledge Schema](../src/dft_workbench/plugins/knowledge/tools.toml)、[compute jobs Schema](../src/dft_workbench/plugins/compute_jobs/tools.toml)。不能把此表的“Schema 必填”当作全部科学/组合前置条件。

对声明为 `number` 的参数，Python API 接受精确的内建 `int` 或 `float`；浮点值必须有限。
布尔值、数字字符串、`Decimal` 和仅实现 `__float__` 的对象不会被强制转换。数组中的
`number` item 使用相同规则。NaN/±Inf 参数以 `ARGUMENT_INVALID` 拒绝，错误消息不回显
提交值；声明中的非有限 default/enum 则以 `TOOL_DECLARATION_INVALID` 拒绝。运行时有限性
约束不改变现有工具名称、参数签名或 MCP JSON Schema。

类型化 `sumo.bandplot` 联图的能带在左、DOS 在右，共享纵向能量轴。各面板单位在 `plot_data.json` 的 `axes[].units` 中。结构化选择器、spin、能量参考、上游排除项和产物读回见 [SUMO_AGENT_GUIDE](SUMO_AGENT_GUIDE.md)。capabilities 只是发现；legacy 五图与六操作的实际科学接受范围分开。`knowledge.search` 按当前目录分类筛选。若 `match_mode=term_coverage`，须核对英文问句中未命中的限定条件。分页使用 v4 游标。指定版本时，`effective_version_status` 记录目录和引用修订共同支持的级别。知识库的分页、实时访问拒绝、不可变历史与双侧版本过滤见 [KNOWLEDGE](KNOWLEDGE.md)。

### VASP 结构的元素来源

`vasp.inspect_calculation` 遇到缺少可靠元素名的 POSCAR 或 CONTCAR 时返回 `partial`，并标明受影响的文件。检查结构的 `source_file` 可区分原结构文件和可用的 XML 结构。没有结构证据时相应结构为 `null`。

`vasp.read_electronic_context` 的 `summary` 可保留无标签 POSCAR 的晶格和原子数，返回 `partial`、警告和 `formula=null`。`sites` 只依据 POSCAR 中的元素信息，缺少可靠标签时返回 `CALCULATION_INVALID`，原因为 `unsupported_layout`。仅从 XML 读取的 `spinor_projections` 仍按位点编号提供数据。

### VASP purpose-aware comparison

`vasp.compare_calculations` defaults to `purpose="settings_audit"`,
`energy_quantity="free_energy_TOTEN_eV"`, and
`scan_protocol="uniform_fixed_fractional"`. Supported purposes are `settings_audit`,
`encut_convergence`, `kmesh_convergence`, `lattice_scan`, and `energy_ranking`. The energy quantity must
be exactly `free_energy_TOTEN_eV`, `energy_without_entropy_eV`, or
`energy_sigma_to_zero_eV`; a missing selected value stays unknown and never falls
back to another energy definition. The only R1 scan protocol is
`uniform_fixed_fractional`.

The result retains all requested calculation rows, read failures, coverage,
checks, unknowns, conflicts, differences, and scan points where applicable.
`parameter_evidence` preserves INCAR requests and XML-reported values separately.
XML is preferred for the comparison projection when present, but precedence does
not imply agreement: source conflicts remain explicit. Supported scans can at most
be `partially_comparable` / `CONDITIONALLY_USABLE` when their required evidence is
complete and only weak potential metadata remains. Public R1 `energy_ranking`
remains `unknown` / `NOT_YET_TRUSTED` without execution-bound potential identity;
a known blocker takes precedence and yields `not_comparable`; when independent unknown evidence also exists, the envelope remains `partial`. Geometry differences
alone are allowed for ranking, and the tool never returns a ranked list.

When POTCAR is absent, the comparison can use complete OUTCAR potential headers
whose element order matches the structure. The result records the OUTCAR path
and hash and uses the headers as weak metadata for conditional comparisons.

Applicability is assessed per calculation. The reviewed exact versions are `6.4.0`,
`6.4.1`, `6.4.2`, `6.4.3` and `6.5.0`. Conditional `LHFCALC` and `LDAU` branches
require the corresponding false switch and a hashed OUTCAR that reports a reviewed
version. Missing, conflicting, unbound or unsupported version evidence keeps the
branch unknown. The parser reads the complete bounded token immediately after a
line-start OUTCAR run-header `vasp.` with optional ASCII space or tab. It accepts
dotted numeric tokens and the legacy `5.4.4.18Apr17` release token with an
optional `-<count>-g<hex>` build suffix. It records these legacy tokens and
`6.5.0.1` in full as unsupported. Body references are ignored. Malformed or
overlong tokens and other suffixes count as unrecognized markers. A valid header and an
unrecognized header in the same OUTCAR keep the version unresolved. The parser
records the parsed XML version with its source identity when available. Conflicting
versions in one calculation yield `version.source_conflict` and `not_comparable`.
Different verified versions across calculations yield `version.mismatch` and `not_comparable`.
`convergence.analyze` retains the individual measurements and withholds cross-point
deltas, thresholds and fits. Version support and real-data coverage are recorded
in [P0_STATUS](P0_STATUS.md).

The comparison preserves each source's reported value for `PREC` and treats
`Accurate` and `Accura` as equivalent spellings. For a reviewed version,
the tool can mark a parameter inactive when the bound settings establish its
inactive value. Omitted `METAGGA` requires a parsed INCAR explicitly selecting
PBE with no requested `METAGGA`, `XC`, `XC_C`, or XC scaling coefficients.
When XML reports `XC_C` or any coefficient, the default branch requires `6.4.3`
or `6.5.0`, a bound parsed `INCAR` with `LHFCALC = .FALSE.` or omitted `LHFCALC`
paired with bound XML `LHFCALC = false`, and bound scalar 1 observations for each
reported coefficient. A reported `XC_C` must be scalar 1 and requires all six
coefficients (`ALDAX`, `ALDAC`, `AGGAX`, `AGGAC`, `AMGGAX`, `AMGGAC`).
The comparison preserves unsupported scaling and source disagreements even
when XML omits `XC_C`.
[VASP XC](https://vasp.at/wiki/XC) · [VASP XC_C](https://vasp.at/wiki/XC_C) · [VASP METAGGA](https://vasp.at/wiki/METAGGA)

For active LDAU, only methods 1, 2 and 4 have reviewed ordered `LDAUL`/`LDAUU`/
`LDAUJ` comparisons. A mapping is known only when contiguous ordered structure
species groups match the element in each fully parsed TITEL metadata line in the
same order. Missing, reversed, ambiguous, repeated same-element or unparseable
titles keep the mapping unknown; TITEL remains weak metadata, not execution
identity. Each child array is validated independently, so one unknown array does
not hide a known conflict in another. Method 3 (linear response) and other or
invalid methods remain `policy_not_evaluated`; arrays are retained as reported and
no U-J reduction is performed. `SIGMA` is omitted only for observed `ISMEAR=-4/-5` under the same
version branch; `-2`, `-3`, `-14`, `-15` and unrecognized modes remain unknown.
Only exact integer `ICHARG` 0/1/2 is treated as supported self-consistent initial
charge; 10/11/12 is a fixed-charge blocker for scientific energy purposes (and descriptive in `settings_audit`), while all other modes remain unknown.
`ISPIN` is compared only for pairs proven collinear; proven noncollinear pairs mark
it not relevant while preserving the reported values and source disagreements.
VASP 6.5.0 aborts on `ISPIN=2` + `MAGMOM` + `LNONCOLLINEAR=true`, so the comparison
flags a blocker when those settings are known. In VASP 6.4.0 through 6.4.3, ISPIN
is ignored in that branch. Incomplete version evidence leaves legality unknown.
[VASP ISPIN](https://vasp.at/wiki/ISPIN) · [VASP known issue 26](https://vasp.at/wiki/Known_issues#I26)

`energy_evidence` retains the legacy selected value/source plus every finite
observation for each of the three energy definitions from OUTCAR, OSZICAR and
vasprun.xml, with guarded source identity and record/step alignment. The existing
source priority remains OUTCAR, then OSZICAR, then vasprun.xml for the same energy
definition. Only aligned final records of the same definition are compared; a difference
beyond the 1e-5 eV text-source consistency tolerance adds an unknown limitation
(pairs involving an 8-significant-digit scientific `OSZICAR` `E16.8` token apply
`effective_tolerance_eV = max(1e-5, 0.5 * printed_resolution_eV + 1e-8)`, while
`OUTCAR` vs `vasprun.xml` stays strictly 1e-5 eV and coarser tokens never widen
tolerance). Differing steps or unproven alignment are not called physical
conflicts. `vasprun_final_energy_eV` is a separate definition. ENCUT scan points
use the same XML-first `comparison_value` as policy and retain source agreement.
For `LREAL`, `INCAR` requests `Auto`/`A`/`On`/`O` agree directionally with
`vasprun.xml` `<parameters>` boolean `true`, while `comparison_value` selects
`INCAR` so `Auto`, `On`, and `.TRUE.` remain distinct across calculations.
For each energy definition, `alignment.selected_record_matches_final` reports
whether the selected value is backed by the final record of its source. OUTCAR
recognizes iteration and energy-summary headers as well as later groups where
the energy-label sequence starts over. If sections can be identified, final-record
evidence requires an observation in the last section. Source agreement is reported separately.
Explicit OUTCAR ionic energy summaries supply a separate physical step count.
Alignment with OSZICAR and XML uses complete matching step sequences when this
information is available. Earlier electronic iterations retain their original
observation ordinals.
When a blocker coexists with independent unknown evidence, `comparability` remains
`not_comparable` and the envelope is `partial`.

For `kmesh_convergence`, the reviewed input format is an unshifted regular Γ
mesh from `KPOINTS`. Mesh subdivisions may vary across fixed structures, while
the ENCUT and other comparison fields use the same gates as the other scan
purposes. The mesh is a declaration from the archived input. Fixed Γ and
Monkhorst-Pack comparisons use the declared shift. Unverifiable shifts are
reported as unknown. [VASP KPOINTS](https://vasp.at/wiki/KPOINTS#Regular_k-point_mesh)

### 振动与热力学

三条命令使用已注册的 `workspace_id` 和相对目录 `calculation_path`（默认 `.`）。先调用
`vasp.read_vibrations`。页参数 `limit` 为 1–256，默认 64。续页传 `offset=next_offset` 及
`expected_id=dataset_id`。模式序号从 1 起。需核对质量、模式范围、虚频和收敛证据。

三条命令都接受可选布尔值 `assume_default_masses`，默认为 false。仅在缺少运行质量汇总时，
显式传 true 才会尝试按各势头的默认质量计算投影。仅用于已核对无质量改写的算例。
查看 `mass_evidence.source` 并在续页和下游校正中沿用同一选择。缺少可用质量时无法排除刚性模式。

启用 `thermodynamics` 后可选两种模型。

- `thermodynamics.harmonic` 要求 `temperature_k` 在 0–10000 K。默认全部保留。
  可明确传三个平移模式 `translation_modes` 和一个非零虚频 `reaction_coordinate`。
  可选可空 `low_frequency_cutoff_cm_inverse`（1–500 cm⁻¹）仅对正实频振动熵施加 Truhlar 低频熵底，不影响 ZPE、内能与热容，亦不放行零频/虚频。
- `thermodynamics.ideal_gas` 要求 1–10000 K、`pressure_pa` 在 10⁻³⁰–10¹² Pa，以及
  1–10000 的整数 `symmetry_number` 和 `electronic_degeneracy`。线性分子用 `geometry=linear`
  并指定五个 `rigid_modes`，非线性分子用 `nonlinear` 和六个序号。只适用于坐标完整且未跨边界拆开的孤立分子。
  同样接受可选可空 `low_frequency_cutoff_cm_inverse`（1–500 cm⁻¹）。

重复、越界或数量不对的排除序号返回 `ARGUMENT_INVALID`。源表损坏、页不一致返回
`CALCULATION_INVALID`。条件不足时 `unknown` 给出 `blocking_reasons`，校正为空。
可计算时为 `partial`，需要独立判断收敛及模型适用性。
[单位和公式](DATA_SCHEMA.md#振动与热力学) · [示例](CLI.md#振动与热力学)

### 静态能量与催化分析

`vasp.audit_static_terms` 审计同一工作区内 2–8 个不同目录。`calculation_paths` 与 `roles`
一一对应。`periodic` 用于同一周期晶胞，`isolated` 用于独立 Γ 点参考。调用者先根据物理体系选择角色。
`energy_quantity` 默认 `energy_sigma_to_zero_eV`，也可统一选择 `energy_without_entropy_eV`
或 `free_energy_TOTEN_eV`。缺少所选量时不换定义。该命令不会判定反应是否守恒。
`protocol` 默认 `neutral-static-pbe-v1`（严格非自旋、无色散、无偶极）；显式传 `catalysis-static-pbe-v2`
可按 [ADR 0032](adr/0032-catalysis-ts-spin-free-energy.md) 放行共线 `ISPIN=2`、`IVDW` ∈ `{0,10,11,12}`、
`LDIPOL`/`IDIPOL`/`DIPOL`、`ISMEAR` ∈ `{0,1,2}`（孤立项限 `0`）、`ALGO`/`IALGO` 匹配，并附带可调
`magnetization_jump_threshold_mub`（默认 `0.5`）的 `spin_audit` 磁矩/自旋翻转检查。

`vasp.read_neb`（默认加载）只读检查 `00`..`{N+1:02d}` 目录下的 VASP 或 VTST CI-NEB 计算
（根 `INCAR` 必需 `IMAGES` 1–32、可选根 `KPOINTS`，各子目录白名单限 `POSCAR`/`CONTCAR`/`OUTCAR`/`OSZICAR`；
严禁接触 `POTCAR`/`WAVECAR`/`CHG`/`CHGCAR`/`LOCPOT`）。接受 `workspace_id`、`calculation_path`（默认 `.`）、
`energy_quantity` 与 `magnetization_jump_threshold_mub`。支持 VTST 4.2 `FORCES: max atom, RMS` 投影力行（版本尾标点自动清理）及 `OSZICAR` `E16.8` 打印分辨率交叉核对。自身 `transition_state_verified` 恒为 `false`。

启用 `catalysis` 后，四个命令复用静态审计并支持 `protocol` 与 `magnetization_jump_threshold_mub`。

- `adsorption_energy` 依次接收 `adsorbed_path`、`clean_path`、`reference_path`。前两项是周期表面，
  第三项是单个孤立参考。`reference_kind` 明确选 `atom`、`molecule` 或 `half_diatomic`。
  `adsorbate_count` 单位是每个吸附后晶胞增加的吸附物个数，默认 1，最大 256。
- `reaction_energy` 接受相同的路径与角色数组，加等长 `coefficients`。负值消耗反应物，正值生成产物。
  每个系数为绝对值 1–256 的整数，至少一个周期反应物和一个周期产物。有分数时先放大整条方程。
- `barrier` 的 `initial_path`、`transition_path`、`final_path` 是三份单独的周期静态计算。
  可选联动 `vibration_path`（含 `reaction_coordinate`、`assume_default_masses`、`min_imaginary_wavenumber_cm_inverse`）
  与 `neb_path`（含 `neb_climbing_image`）执行几何绑定、收敛性及唯一显著虚频核查，输出 `saddle_verification_level`、
  `spin_state_consistent` 和 `transition_state_verified`。
- `free_energy` 使用等长扁平平行数组（`calculation_paths`、`roles`、`coefficients`、`thermal_models`、
  `vibration_paths`，可选 `excluded_modes_specs`、`reaction_coordinates`、`pressures_pa`、`geometries`、
  `symmetry_numbers`、`electronic_degeneracies`）及 `temperature_k`、可选 `low_frequency_cutoff_cm_inverse`
  与 `assume_default_masses`。非 `"none"` 项按需调用 `thermodynamics` 插件（未启用则返回 `PLUGIN_DEPENDENCY_MISSING`）。
  `solvation_correction_eV` 恒为 `null`。

参数矛盾、个数不符、重复目录用 `ARGUMENT_INVALID`。路径和读源错误按原有错误码拒绝整组。
来源变化或上游审计不一致用 `CALCULATION_INVALID`，输入组或响应超限用 `FILE_TOO_LARGE`。
缺证据或有冲突时返回 `unknown`，派生能量为 null。单纯重排同种原子或平移整个晶胞
会触发 `geometry.repeated_state`。重复检查超出共享搜索预算时见 `geometry.match_limit`。
有多个硬链接的文件和指向其他文件的别名不适用于此审计，返回 `CALCULATION_INVALID`。
[政策、字段和单位](DATA_SCHEMA.md#静态能量与催化分析) · [使用示例](CLI.md#静态能量与催化分析)

### Quantum ESPRESSO

本机启用可选 `qe` 后，三个工具在已登记的 `workspace_id` 下使用相对目录 `calculation_path`
（默认 `.`）和单个 `source`。可选 `pw.out`（默认）、`pwscf.out`、`qe.out`、`aiida.out`、
`scf.out`、`relax.out` 或 `vc-relax.out`。只有文本含 BFGS 晶胞判据时才可指定
`target_pressure_kbar`（−1000000 到 1000000，取实际输入值）。没有隐含目标压力。

- `qe.inspect_calculation` 返回 `last_cycle`、`optimization`、`convergence`、`diagnostics`
  及有条件的 `final_scf_energy_Ry`、`final_scf_energy_eV`。先核实运行和几何证据。
- `qe.read_scf` 默认 `view="cycles"`，每行含该轮打印的设置、电子证据、能量、力摘要与应力。
  `view="iterations"` 按文件顺序返回 `cycle_index`、轮内 `iteration_index`、估计或标记能量、
  精度关系符、磁矩和本征值告警次数。序号均从 1 开始。
- `qe.read_forces` 可传 `cycle_index`（1–8192）。省略时使用最后观察到的轮。
  没有完整力表或该轮电子总能不可确认时返回 `unknown` 和空页，绝不退回上一轮。
  显式选择早期轮时，`cycle_electronic` 只描述该轮，顶层 `convergence` 仍描述整个运行和末轮。

两张表支持 `limit`（默认 64，1–256）、`offset`（默认 0）和 `expected_id`。
从 `next_offset` 续读要传上次的 `dataset_id`，其余选项保持不变。
选择或文件变化返回 `CALCULATION_INVALID`（`dataset_changed`），无效选择和越界为 `ARGUMENT_INVALID`。
没有支持的 SCF 轮返回 `unknown`，有轮次但证据不完整或冲突返回 `partial`。
缺文件为 `FILE_UNREADABLE`，超出文件大小为 `FILE_TOO_LARGE`。多次运行、标记错序、坏数据块、
超限和读时变化分别可见 `CALCULATION_INVALID` 的 `pw_multiple_runs`、`pw_scf_sequence`、
`pw_number` 等 `pw_*`、`truncated_block`、`binary_output`、`record_limit` 或 `source_changed` 原因。
[证据和单位](DATA_SCHEMA.md#quantum-espresso) · [调用示例](CLI.md#quantum-espresso)

### Bader 积分

两条命令都接受 `workspace_id`、`calculation_path`（默认 `.`）和[结构分页参数](#结构分析)。

- `vasp.read_bader` 固定读取既有 ACF.dat，无需配套结构。成功为 `partial`，保留无归属积分。
- `structure_analysis.bader_sites` 必须传 `source`（`POSCAR` 或 `CONTCAR`）、
  `length_unit`（`angstrom` 或 `bohr`）、`density_kind`（`electron_density` 或 `spin_density`）。
  可传 `periodic_axes`，默认 `abc`。核对通过为 `partial`。不能可靠归属时为 `unknown`，
  `rows` 为空，保留 `blocking_reasons`、来源和诊断。

缺少必填项或未知枚举为 `ARGUMENT_INVALID`。缺文件、列格式错误、数值超限、跨页或来源不一致
返回 `CALCULATION_INVALID`。检查 `details.reason` 中的 `source_missing`、`bader_header`、
`bader_precision` 或 `bader_page_invalid` 等原因。文件过大为 `FILE_TOO_LARGE`。
[核对规则](DATA_SCHEMA.md#bader-积分) · [命令示例](CLI.md#bader-积分)

### 轨迹检查

两条命令均接受 `workspace_id`、`calculation_path`（默认 `.`）、`start_frame`（默认 1）、
`end_frame`（默认最后一帧）、`site_indices` 和 [结构分析](#结构分析) 的三个分页参数。
帧按保存顺序从 1 编号，包含两端。可选 1–128 个不同的位点号，省略表示全部。

- `vasp.read_xdatcar` 另接受 `stride`，默认 1，可选 1–16384。每行属于一帧，最多包含
  128 个位点。大体系需按 `frame_index`、`site_offset` 重组，页末可能只含一帧的一部分。
- `structure_analysis.trajectory` 逐帧分析选区，不接受跨帧抽样。可传 `periodic_axes`
  及 `pair`，后者是两个不同且均在选区内的位点号。单段模式每行对应完整一帧（`trajectory-1`）。
  可选传入 2–16 个互异相对目录 `segment_paths`（与非 `.` `calculation_path` 互斥）以显式衔接多段重启
  `XDATCAR`（`trajectory-2`，核对全原子物种顺序与共享预算）；多段模式支持 `seam_overlap_tolerance_a`
  （0–1 Å，默认 `0.0001` Å）与 `deduplicate_overlap`（默认 `false`，仅剔除已验证 `overlap_duplicate` 边界帧）。
  单段与多段均支持 `check_site_exchange=true`（默认 `false`），按相邻保存帧与起止端点执行同元素最小平方位移指派以核验原子交换。
  结果为 `partial`，不推断物理时间、扩散系数或收敛。详见 [ADR 0034](adr/0034-trajectory-restart-linking-and-exchange-verification.md)。

越界、重选或无效区间为 `ARGUMENT_INVALID`，缺 pymatgen 为 `PLUGIN_DEPENDENCY_MISSING`。
源格式、续页或搜索范围不符时返回 `CALCULATION_INVALID`，详见
[数据及限制](DATA_SCHEMA.md#轨迹检查) · [命令示例](CLI.md#轨迹检查)。

### 离子帧读取

`vasp.read_ionic_frames` 只读取指定计算目录的单个 `OUTCAR`（绝不触碰 `POTCAR`/`WAVECAR`/`CHGCAR`/`CHG`），
接受 `workspace_id`、`calculation_path`（默认 `.`）、`start_frame`（默认 1）、`end_frame`（默认末帧）、
`stride`（默认 1）、`include_sites`（默认 `false`）、`site_indices`（仅 `include_sites=true` 时允许，1–128 个不同位点）
及通用分页参数 `offset`/`limit`/`expected_id`。`include_sites=false` 返回紧凑逐帧审计行；
`include_sites=true` 按最多 128 位点分块返回笛卡尔坐标与逐原子受力，保留 VASP 原始 `in kB` 应力符号与三套独立能量定义。
拼接多次运行返回 `CALCULATION_INVALID/frames_multiple_runs`；详见 [ADR 0027](adr/0027-vasp-mlip-extxyz-export.md) ·
[数据契约](DATA_SCHEMA.md#离子帧读取) · [命令示例](CLI.md#离子帧读取)。

### 结构分析

`vasp.read_structure` 和 `structure_analysis.*` 均接受 `calculation_path`（默认 `.`）。
距离、近邻和结构读取使用 `source=POSCAR|CONTCAR`，默认 POSCAR。松弛检查取同目录两个文件。
结构读取、近邻和松弛检查支持 `limit`（1–256，默认 64）、`offset`（默认 0）和
`expected_id`。续页传前页的 `next_offset` 和 `dataset_id`，可改页长。保留其他参数。
文件、分析选择或布局变化返回 `CALCULATION_INVALID/dataset_changed`，应从第一页重读。

分析接受 `periodic_axes=abc|ab|ac|bc|a|b|c|none`，默认为 abc。距离和近邻的位点号从 1 开始。
距离可选 `image` 为三个 −100 至 100 的整数，非周期方向必须为零，同一位点要求显式非零平移。
近邻要求 `cutoff_a` 在 10⁻⁶–50 Å 内。松弛检查接受 `constraint_tolerance`，范围 0–0.1，默认 10⁻⁶。
松弛检查的 `check_site_order` 为可选布尔值，默认 false。设为 true 时还会比较同元素位点的一对一
最小均方位移配对，保留原始文件顺序、约束与位移。初末元素序列仍须相同。该检查只供复核，
不能据此改写轨迹或认定发生了原子交换。续页需保留这一选择，原文件顺序导出不增加此选项。
详见[几何定义](DATA_SCHEMA.md#结构几何与松弛)与[使用示例](CLI.md#结构分析)。

### 跨目录收敛分析

`convergence.analyze` 由可选 `convergence` 插件提供。提交同一已注册工作区的
2–20 个相对目录，`scan_type` 选 `encut`、`kmesh` 或 `lattice`。`energy_tolerance_mev_per_atom` 为
0–1,000,000 meV/atom 的有限数。可选 `energy_quantity` 沿用比较工具的三种定义，
默认 `free_energy_TOTEN_eV`。工具以只读方式汇总现有计算，逐点保留来源和缺项。

计算跨点差值要求整组满足用途可比性、静态三轴收敛和末步能量证据条件。
检测到损坏的末步能量或选值与末步记录不符时，对应扫描值留空。比较工具的告警按条数汇总。
ENCUT 和 k-mesh 的判定针对采样范围内至少三个点的高精度尾段。晶格扫描使用
均匀缩放条件下的体积轴，评估最低采样点与两侧相邻点。阈值根据所需物理量设置，
同组计算只使用同一种能量定义。详见 [DATA_SCHEMA](DATA_SCHEMA.md#54-跨目录收敛分析)
和 [VASP ENCUT](https://vasp.at/wiki/ENCUT)。

晶格扫描可选 `fit_lattice`，默认 `false`。通过原有证据门槛后，工具要求唯一最低点两侧各有两个采样点、二次曲率为正、顶点位于相邻体积之间，且五点最大残差不超过所请求能量阈值。通过这些检查的拟合仅描述所提交样本的局部能量曲线。ENCUT 或 k-mesh 扫描启用此参数时返回 `ARGUMENT_INVALID`。

## 3. 本地管理面

CLI 提供 doctor、workspace add/list/remove、plugins list/enable/disable、tools list、starter init 及 knowledge 管理子命令；这些不是额外 MCP 工具。starter 需要显式新空 home，拒绝 config override，见 [DELIVERY](DELIVERY.md)。

VASP 作业的配置、站点检查、批准与 SSH 操作通过受信本机 CLI `dftw compute` 完成。`dftw compute settings` 从本机桌面打开配置窗口。`dftw compute check PROFILE` 在登记输入前即可检查站点，可加 `INPUT_SET` 同时检查已登记的输入集合。`compute_jobs` 的三个 Runtime 工具使用站点和输入别名以及本地 `run_id`，执行离线准备与本地状态读取。使用本机 `dftw --json compute sync RUN_ID` 查询当次队列详情，或使用 `dftw --json compute watch RUN_ID [RUN_ID ...]` 持续跟踪已提交的作业。[VASP 作业工作流](COMPUTE_JOBS.md) · [队列和跟踪字段](DATA_SCHEMA.md#vasp-作业与-slurm-观测)

`dftw compute analyze-scan` 在本机核验已发布归档，随后用临时只读工作区调用 `convergence.analyze`。CLI 将作业号作为相对计算路径，科学参数使用现有工具声明验证。调用期间的工作区仅供这次本机分析使用。[用法](COMPUTE_JOBS.md#按作业号分析收敛扫描) · [结果和错误](DATA_SCHEMA.md#vasp-作业与-slurm-观测)

本机 `dftw --json compute list-scan-reports` 返回当前输出根中的报告摘要，支持用 `--after NAME` 翻页。将返回的报告名传给 `dftw compute verify-scan-report NAME` 可核验完整报告，加 `--verify-inputs` 时也核对本机作业归档。[查找报告](COMPUTE_JOBS.md#查找扫描报告) · [返回字段](DATA_SCHEMA.md#扫描报告schema-10)

受信本机 `dftw workflow`（`prepare`、`approve`、`reject`、`run`、`review`、`link-run`、`status`、`list`、`verify`）编排版本化确定性科研工序并维护 `runs/<task>/` 研究任务看板；写操作与审批跃迁不注册为 MCP 模型工具。如需模型只读观察任务板与暂停门禁，可显式启用默认禁用的 `workflow_board` 插件（仅 `list`/`status`）。[确定性工序](WORKFLOWS.md) · [ADR 0028](adr/0028-engineered-workflows-and-policy-seam.md) · [ADR 0030](adr/0030-readonly-mcp-workflow-board.md)

`compute analyze-scan --watch` 可先按现有作业回执跟踪和取回。只有整组作业完成并通过归档验证后才调用科学分析。JSON 同时返回跟踪摘要和科学信封。[跟踪分析用法](COMPUTE_JOBS.md#按作业号分析收敛扫描)

本机 CLI 的 `--report NAME` 可保存科学信封、采样点 CSV 及输入输出校验清单。[保存扫描报告](COMPUTE_JOBS.md#保存扫描报告)

knowledge 插件另外注册下列 Runtime 命令，`w.call(...)` 可在受信本地使用。它们没有 tools.toml 声明，所以不享有模型工具那套完整参数 Schema；调用者仍须遵守服务层校验与维护授权。

| 本地命令 | handler 参数/默认值 | 行为 |
|---|---|---|
| `knowledge.status` / `knowledge.sources` | 无 | 配置/索引/目录观测 |
| `knowledge.fetch` | document_ids/source_id/topic/collection_id/limit 可选；force=false、rebuild=true | 只处理登记来源，可能联网、写快照/规范化内容/索引 |
| `knowledge.rebuild` | incremental=false | 单写者构建与发布新 generation |
| `knowledge.tombstone` | document_id、reason；restore=false | 撤回或恢复，持久 deny 与发布顺序有失败关闭约束 |
| `knowledge.unlock` | reason；older_than_seconds=3600 | 显式锁恢复，不得用于抢占活跃维护 |
| `knowledge.verify` | 无 | 核验活动代次、快照、修订文件与全部片段，生成[本地报告](DATA_SCHEMA.md#知识库完整性报告)。完成核验后按 `data.ok` 判断是否通过，专用 CLI 在 false 时退出 1 |
| `knowledge.bench` | queries_path；repeats=5、synthetic_sizes 可选、limit=5（1–20） | 本地 metric v2.0 标注评测；报告含 answerable-only MRR/Hit、A/N/U 分母、有效撤回状态与 run 身份，合成性能数据隔离 |

`knowledge.bench` 的报告把 `mrr_answerable` 保留为带 `cutoff_k` 的兼容别名；`hit_at_5_answerable` 和 deprecated Recall alias 只在 k=5 有值，其他 cutoff 或零 answerable 样本为 null。无 no-answer 样本时 `no_answer_accuracy` 为 null。metric v1 历史报告不会原地重写，v1/v2 不作直接质量提升比较。CLI 的 `--document/--collection/--chunk/--older-than` 等名称会映射到对应 Python 参数，不要照搬字段名作为 CLI flag；具体语法运行 `dftw knowledge SUBCOMMAND --help`。不存在独立 knowledge.import 命令，本地资料通过已登记 local_path 的 fetch 读取。

bench 的 `identity.run_state` 使用有效 deny 文档 ID 集合的规范化 hash 与计数；不记录撤回原因或 ID 正文。检查时已观察到索引/撤回身份变化（含撤回文件采集期间变化）以 `KNOWLEDGE_INDEX_BUSY` 失败；撤回状态无法读取/解析以 `KNOWLEDGE_SCHEMA_INVALID` 失败，二者的 hash/计数均为 null。catalog、active 指针与 tombstone 分时读取，并非跨文件原子快照；最终身份检查和报告写入之间仍有窗口。稳定身份下的预期搜索错误仍进入 A/N/U 分母。bench/verify 报告保存失败也统一返回 `KNOWLEDGE_SCHEMA_INVALID`。

因身份检查失败的 bench 报告保留初始 `identity`，并增加只属于本次调用的 `failure_observation`，其中含阶段、实际安全状态、固定比较/错误码/原因和停止时 `run_state`。采集期间变化或不可读时撤回 hash/计数为 null；稳定但不同的状态如实记录为 `verified`，比较值为 `differs_from_initial_identity`。无法重新采集时使用 `unavailable` 与 null 字段及固定原因。普通 evaluator 错误不带前一 run 的观测；不记录异常文本、路径、撤回原因或正文。

quality/latency 搜索响应的 generation/index revision 若与初始身份不一致，失败观测标记 `source="search_response"` 和实际阶段，并记录该阶段排序后首个不一致的安全 `search_response_identity`（`selection="first_sorted_mismatch"`）；它不关联具体查询/时刻，也不伪装成运行时文件状态（`run_state=null`）。quality 阶段发现差异后不再运行 latency；响应字段无效时值保持 null 并使用固定原因。

## 4. 结果、错误与兼容性

ResultEnvelope 的字段是 schema_version、command、status、data、warnings、errors、provenance；模型和 JSON 例子见 [DATA_SCHEMA](DATA_SCHEMA.md)，实际定义在 [models.py](../src/dft_workbench/core/models.py)。先看 status/warnings，再解释 data。

CLI 的共享 JSON dumper 对非 ASCII 字符使用 JSON `\u` 转义。此格式用于 `--json`，也用于部分非 `--json` 数据显示（例如 `dftw call` 输出的 `data`）；这是展示字节的变化，JSON 解码后的字符串值保持不变。

| status | 含义 | CLI call / MCP |
|---|---|---|
| ok | 该命令完整成功 | 通常退出 0 / isError=false。专用本地检查命令可按检查结果退出 1，见 [CLI](CLI.md#全局选项与退出码) |
| partial | 可用但有缺失/警告 | 退出 0 / isError=false |
| unknown | 证据不足 | 退出 0 / isError=false |
| invalid | 请求/输入校验失败 | 退出 2 / isError=true |
| error | 执行、配置、插件或其他失败 | 退出 2 / isError=true |

doctor 失败退出 1，参数解析失败退出 2，用户中断退出 130。MCP 完整帧超限等 transport 错误可使用 JSON-RPC 错误/关闭连接，不一定有业务信封；见 MCP。

错误码与 `invalid` 映射唯一在 [errors.py](../src/dft_workbench/core/errors.py)。例如参数/路径输入失败常为 invalid；未知 Runtime 命令 `COMMAND_UNKNOWN` 当前为 error，MCP 未暴露工具则为 invalid；`KNOWLEDGE_REVISION_UNAVAILABLE` 当前为 error，并在 `errors[].details.status` 说明 unavailable/tombstoned。`PLATFORM_UNSUPPORTED` 是入口级 error，在配置读取或命令分派前返回，不产生业务信封。不要从英文错误名自行推断信封状态。缺知识索引为 error，无命中是 ok + hits=[]，unknown 版本命中可能是 partial。

预期 WorkbenchError 的公开消息必须安全。模型错误结果不回传 worker stdout/stderr、源文件正文、密钥或内部 traceback；knowledge.search/read 的有界规范化正文和引用遵守 SECURITY 第 8 节，日志不得记录正文。失败结果的 `errors[].details.event_id` 可关联结构化本地审计事件；该随机字段在 CLI、Python 和 MCP 的独立调用间不同，不影响错误码/status 契约。未知 Runtime command/tool 使用固定 `unregistered` envelope command；未知参数 key 使用固定错误消息，不回显原名称。日志与历史记录边界见 SECURITY §7/§11。缺失数值不填零；业务完成、科学收敛、文件完整、数值回读、视觉审核是不同结论。

命令名、参数语义、结果字段/单位、Schema 与稳定错误码均是兼容性审查对象。新增参数先改唯一 TOML 声明和相应实现/测试；重命名/删除命令或错误需 ADR，重大格式变化需明确版本及旧格式处理。同步本页的入口索引、相应专题文档、CHANGELOG；发布与实际宿主/科学验收不能仅靠接口单元测试替代。
