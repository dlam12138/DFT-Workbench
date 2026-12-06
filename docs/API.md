# 公共 API 与调用契约

本文描述当前源码接口，不代替 [P0_STATUS](P0_STATUS.md) 的验证矩阵。参数类型、枚举、默认值、长度及数量上限以各 `tools.toml` 为唯一机器声明；这里提供稳定入口、命令索引、关键含义与失败约定。所有示例从仓库根运行，业务数据示例须替换成已登记的真实 workspace/相对路径。

## 1. 三个入口

| 入口 | 公开用法 | 实现来源 |
|---|---|---|
| CLI | `dftw [--home HOME] [--config FILE] [--json] call COMMAND --params JSON` | [cli.py](../src/dft_workbench/interfaces/cli.py)，更多管理选项见 [CLI](CLI.md) |
| Python | `from dft_workbench import Workbench` | [python_api.py](../src/dft_workbench/interfaces/python_api.py) |
| MCP | `dftw [--home HOME] [--config FILE] mcp serve`，`tools/list` / `tools/call` | [MCP](MCP.md)，本地 stdio；工具名将命令的 `.` 换成 `_` |

科学调用的公共执行路径是 `Runtime.call`。Python/CLI 可以访问已注册的本地管理命令；MCP 只能调用当前工具声明中的命令，不开放通用 `call` 工具。插件间 `PluginContext.call(name, **params)` 经 `Runtime.call_native` 共用 registry/参数规范化，返回 handler 原值，不保证一定是 ResultEnvelope。插件作者另读 [PLUGINS](PLUGINS.md)。

三个入口的本机宿主都只支持原生 Windows（CPython 3.13）。`Config.load` 在读取配置文件前、
`Runtime.__init__` 在创建 home 前、CLI/MCP 在分派前统一检查平台；其他平台返回稳定错误码
`PLATFORM_UNSUPPORTED`，不读取或写入配置、不创建 home、不启动子进程。MCP stdio 入口失败时
stdout 为空（含显式顶层 `--json`），普通 `--json` 调用仍得到 JSON 错误对象。该限制只针对
本机实现；远端 Slurm 仍通过 Windows OpenSSH 使用 POSIX/Bash 脚本。[ADR 0014](adr/0014-windows-host-only.md)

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

`--config` / Python config_path 优先于 `DFTW_CONFIG`；home 显式参数优先于默认 home 选择。显式 config 与 home 可以同时指定：前者决定读取文件，后者决定运行数据基准。省略 home 时依次使用 `DFTW_HOME`、`%APPDATA%\dft-workbench`、`Path.home()/AppData/Roaming/dft-workbench`；不再使用 `~/.config`。不要在一次性验证中无意复用生产 home。

模型源文件参数使用 `workspace_id` 加相对路径；允许根目录的字段用 `.`，文件字段需具体文件。所有返回的 output/manifest 路径相对 `security.output_root`，不是 cwd。工作区注册/插件启停是受信本地管理流程，不能从模型工具扩权。各路径守卫和限额见 [SECURITY](SECURITY.md)。

## 2. 当前模型工具索引

七个内置插件全部启用时，此表对应 34 个工具。默认配置启用 vasp/data_export，共 15 个工具并包含四个 VASP 原生读取工具、阶段交接检查及电子导出入口。`electronic_structure` 和 `convergence` 的分析工具由配置启用。starter 提供 knowledge 的两个模型工具和 `core.echo`，共 3 个。客户端通过 `tools/list` 获取当前启用的工具。

| 命令 | Schema 必填参数 | 返回与重要约定 |
|---|---|---|
| `core.echo` | 无 | data 含 message/runtime；message 默认 pong，1–500 字符 |
| `vasp.plugin_info` | 无 | 插件版本、实际 P0 capabilities/files |
| `vasp.scan_workspace` | workspace_id | 文件名/大小/缺失线索；relative_path 默认 `.`，max_depth 0–32 且受配置约束 |
| `vasp.inspect_calculation` | workspace_id | 参数、结构、能量、力/应力、三轴收敛和 source_files；calculation_path 默认 `.` |
| `vasp.check_convergence` | workspace_id | electronic/ionic/completed 各自状态、证据与警告 |
| `vasp.extract_series` | workspace_id, series_name | ionic_energy/scf_energy/force_summary；缺失或不可信 series 可为 null |
| `vasp.compare_calculations` | workspace_id, calculation_paths | 2–20 个目录；可选 purpose/energy_quantity/scan_protocol；报告可比性与证据限制，不执行或输出能量排序 |
| `convergence.analyze` | workspace_id, calculation_paths, scan_type, energy_tolerance_mev_per_atom | 可选 convergence，按指定能量定义整理 2–20 个静态计算的扫描点，并评估采样范围内的能量阈值 |
| `vasp.check_stage_handoff` | source_workspace_id, source_calculation_path, target_workspace_id, target_calculation_path | 检查松弛 CONTCAR 到静态 POSCAR 的字节交接、源收敛证据及参数差异；`handoff_type` 默认 `relax_to_static`，几何等价保持未验证 |
| `vasp.read_electronic_context` | workspace_id | summary/sites/kpath 上下文；有限页、来源身份；不触碰 POTCAR |
| `vasp.read_doscar` | workspace_id | summary/total/site；site 视图还要求 site_index；分别返回 states/eV 的总 DOS 或位点 PDOS |
| `vasp.read_eigenval` | workspace_id | summary/states；保留原始占据值和 k/band/spin 顺序 |
| `vasp.read_procar` | workspace_id | summary/weights；无量纲位点权重，明确区分 ion 与 block_total 行 |
| `electronic_structure.dos` | workspace_id | `kind=dos/pdos`；DOSCAR 总 DOS 或选择聚合位点谱，支持零点、能窗、自旋、组别及通用分页 |
| `electronic_structure.bands` | workspace_id | 完整验证 line-mode 路径后按 k/band 范围分页；仅显式请求投影时读取 PROCAR |
| `electronic_structure.band_gap` | workspace_id | 所有采样带/自旋上的 `majority_v1` 带边，报告 `scope=sampled_path`；占据数逐 k 汇总为有界摘要，完整响应 ≤192 KiB |
| `electronic_structure.d_band_center` | workspace_id, e_min, e_max | 受限 d 谱分组与 piecewise-linear M₀/M₁/中心；缺定义时保持 null/reason |
| `data_export.export` | workspace_id, series_name, format | 三类序列，csv/json；output_path 可选；返回 manifest、行数与回读结果 |
| `data_export.export_electronic` | workspace_id, dataset, format | 导出 dos/pdos/bands/d_band_center_summary；类型化分析参数按 dataset 选择，csv/json + 严格 V2 manifest |
| `data_export.validate` | manifest_path | manifest 结构及输出文件 size/SHA256，verified 与科学 status 分开 |
| `sumo.capabilities` | 无 | 安装后端、固定 API 签名/参数 disposition、code/input 范围与限制 |
| `sumo.plot` | workspace_id, plot_types | 旧五图；band_path/dos_path/scf_path 按请求组合要求；原公共 SCF/显式参考契约 |
| `sumo.validate` | manifest_path | 分流验证 legacy schema 1.0 和 operation schema 2.0，无物理重算 |
| `sumo.bandplot` | workspace_id, filenames | bands、VASP 投影、支持的 band+DOS；匹配 code/companions |
| `sumo.dosplot` | workspace_id, filename | 总/元素/轨道/原子/spin DOS；默认参考按实际 reader 语义 |
| `sumo.phonon_bandplot` | workspace_id | filename/force-data/overlay 等按操作组合约束；不能只因 Schema 必填少就省略实际数据 |
| `sumo.optplot` | workspace_id, filenames | 六种光学 modes、codes、gap markers 与有界逐 mode 轴限 |
| `sumo.bandstats` | workspace_id, filenames | 带边/有效质量拟合；temperature 未实现而不暴露 |
| `sumo.kgen` | workspace_id, filename | 新 run 中生成 k 点文件；make_folders 固定 false，不改源 KPOINTS |
| `knowledge.search` | query | query 1–512 字符、最多 64 词项；limit 默认 5，范围 1–20；返回 hits/cursor/引用线索 |
| `knowledge.read` | collection_id, chunk_id | ck_ + 24 hex；offset 默认 0、max_chars 默认 6000，范围 100–16000；正文/历史 citation/适用性/catalog_metadata |
| `compute_jobs.profiles` | 无 | 已配置站点与输入集合的别名，及作业资源上限 |
| `compute_jobs.prepare` | profile_id, input_set_id, memory_mib_per_node, walltime_min | 离线生成 Slurm 脚本、计划和本地作业号。`result_set=basic` 为 7 个基础文件（schema 1.0）；`dos` 在基础集合上增加 `DOSCAR`（schema 2.0）；`band` 增加 `EIGENVAL`、`PROCAR`（schema 3.0） |
| `compute_jobs.status` | run_id | 本地已保存的作业状态与调度观测 |

`vasp.extract_series` 的 `scf_energy` 和 `ionic_energy` 在 OSZICAR 存在但因权限拒绝无法读取时返回
`FILE_UNREADABLE`，失败信封含 Runtime 生成的 `errors[].details.event_id`。缺失文件或读取阶段确认文件已消失，
以及可读但没有相应记录，仍按无记录处理：SCF 保持 `unknown`/null；`ionic_energy` 继续回退到 OUTCAR、再到 `vasprun.xml`。
`data_export.export` 传播该读取错误，且不会发布数据文件或 manifest。`vasp.inspect_calculation` 保留逐来源读取状态，
仍可返回 OUTCAR 等独立来源的数据。

四个原生 reader 仅支持 ADR 0015 列出的布局与边界；共用 `view`、`offset`、`limit`、`expected_id` 参数定义以 VASP `tools.toml` 为准。数值行视图 DOSCAR `total/site`、EIGENVAL `states` 与 PROCAR `weights` 必须有 OUTCAR 或 vasprun.xml 实际报告 ISPIN=1/2；INCAR 中的 ISPIN 只作为请求值，不能授权读取。缺执行 ISPIN 时数值视图返回 `CALCULATION_INVALID/unsupported_layout`，summary 仍可用，并在 `spin_evidence` 中报告请求值、执行值及来源、文件头/布局观察；EIGENVAL 首行第 4 字段必须与执行 ISPIN 和行列布局一致。所有实际读取的证据文件计入 `source_files` 和 `dataset_id`；不支持模式或证据冲突也返回该稳定错误。DOSCAR 和 `electronic_structure.dos` 可请求每页最多 1,024 行，默认 64 行。分页按包含全部元数据的完整 UTF-8 响应 192 KiB 预算缩页；kpath 每页都含坐标制与每段点数。续页必须带上一页返回的 `dataset_id` 作为 `expected_id`。这些命令提供原始数据和上下文，不做高层分析；分析结果由独立 `electronic_structure` 插件经 `PluginContext.call` 读取，且不接触文件系统。`vasp.check_convergence` 与电子上下文使用 OUTCAR 最新运行和末步的 EDIFF/NELM、离子精度和计时证据。更新的运行或步骤尚未完成时，旧伴随文件不能建立收敛。OUTCAR 与 XML 的电子或离子证据相反时，对应轴为 `unknown`，并列入 `convergence.evidence_conflicts`。

`electronic_structure.dos` 的 `kind=pdos` 是对 DOSCAR 位点谱的选择/求和，不保证投影总和等于 TDOS。三个能量参考固定为 `file`、`calculation_fermi`、`scf_fermi`；SCF 零点要求执行来源报告 ICHARG 0/1/2，单有 INCAR 请求不足以证明实际执行方式。所有 ICHARG≥10、INCAR/执行证据冲突均拒绝，缺少执行证据保持 unknown。`bands` 只接受与 EIGENVAL 顺序可核验的 reciprocal line-mode KPOINTS；带隙只描述采样路径，不推断全布里渊区极值。带隙输出占据分类/热尾计数及 ISMEAR/SIGMA 证据，并要求每自旋占据带数、带序和本次费米分割一致；缺失/不一致时不返回可信带边或带隙。电子收敛为 `not_converged/unknown` 或 MD 预测本征值时，带隙与 d 带中心为 unknown；原始只读页仍可读取。d-band center 采用 `piecewise_linear_moments_v1`，缺谱/零权重/负谱不伪造中心。分析和导出的详细字段、容差及状态见 [DATA_SCHEMA](DATA_SCHEMA.md) 与 [ADR 0015](adr/0015-electronic-structure-phase3.md)。

电子上下文和三个原生数值读取器完整扫描已读取的 `vasprun.xml`。已知电子数组行单独计数，读取器继续处理文件末尾的执行证据和语法检查。任一 XML 记录预算耗尽时返回 `CALCULATION_INVALID/record_limit`。[XML 数组限额](adr/0015-electronic-structure-phase3.md#电子数组限额)

电子上下文从 OUTCAR 读取末次报告的标量 `total magnetization`，也可使用 `number of electron … magnetization` 行末的标量。共线双自旋 PROCAR 可在两个完整序列之间重复相同维度头。线路径 KPOINTS 接受点数行的注释，端点标签可以紧跟坐标，或使用 `!`、`#` 分隔。

`data_export.export_electronic` 在 data_export 已启用时可发现；它按需调用 `electronic_structure`，因此不把该插件设为 data_export 的硬依赖。禁用或未能加载分析插件时，导出在 staging 前返回 `PLUGIN_DEPENDENCY_MISSING`。四类电子 kind 的列、预算、V2 `analysis` 元数据和独立校验语义见 [DATA_SCHEMA](DATA_SCHEMA.md)。

当电子结构分析使用另一计算的 `scf_fermi`，两目录需要同一已观测的支持版本。已知版本不同会返回 `CALCULATION_INVALID/vasp_version_mismatch`。版本缺失、冲突或超出支持范围时，版本兼容性保持 `unknown`，零点保持 null。

### Dataset export publication

`data_export.export` keeps its existing arguments, the three VASP series, CSV/JSON data
formats, final filenames, and JSON data body schema `1.0`. New manifests use the strict
manifest schema `2.0`; a missing manifest version or exact `1.0` is read as legacy V1 and
reported as `legacy_untracked`. Unknown versions are rejected. V1 validation applies the configured file limit to each output before reading it. Both export routes guard registered raw calculation directories under the output root. Export validates rows
and source metadata before staging, reads staged numeric values back, then publishes the data
file and finally the manifest using same-volume hard links with no replacement. Publishing
the manifest commits the operation. An interruption between the two publications can leave
only the data file. The recovery record can lag the file state on disk. `validate` rechecks
the committed V2 manifest/data relationship and numeric rows without rerunning VASP.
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

Sumo 的结构化选择器、spin、共享能量参考、单位、上游排除项和产物读回见 [SUMO_AGENT_GUIDE](SUMO_AGENT_GUIDE.md)。capabilities 只是发现；legacy 五图与六操作的实际科学接受范围分开。`knowledge.search` 按当前目录分类筛选。指定版本时，`effective_version_status` 记录目录和引用修订共同支持的级别。知识库的分页、实时访问拒绝、不可变历史与双侧版本过滤见 [KNOWLEDGE](KNOWLEDGE.md)。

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
branch unknown. The parser uses the
complete bounded numeric token immediately after a line-start OUTCAR run-header
`vasp.` (optional ASCII space/tab); body references in URLs, copyright or
compatibility text are ignored. `6.5.0.1` remains that full unsupported token,
while attached suffixes, overlong tokens and other malformed headers are
represented only by a fixed unrecognized-marker count. A valid header and an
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
or `6.5.0`, nonhybrid settings in both sources and bound scalar 1 observations for each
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
definition. Only aligned final records of the same definition are compared; a
difference beyond the 1e-5 eV text-source consistency tolerance adds an unknown
limitation, while differing steps or unproven alignment are not called physical
conflicts. `vasprun_final_energy_eV` is a separate definition. ENCUT scan points
use the same XML-first `comparison_value` as policy and retain source agreement.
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

VASP 作业的配置、站点检查、批准与 SSH 操作通过受信本机 CLI `dftw compute` 完成。`dftw compute settings` 从本机桌面打开配置窗口。`compute_jobs` 的三个 Runtime 工具使用站点和输入别名以及本地 `run_id`，执行离线准备与本地状态读取。使用本机 `dftw --json compute sync RUN_ID` 查询当次队列详情，或使用 `dftw --json compute watch RUN_ID [RUN_ID ...]` 持续跟踪已提交的作业。[VASP 作业工作流](COMPUTE_JOBS.md) · [队列和跟踪字段](DATA_SCHEMA.md#vasp-作业与-slurm-观测)

`dftw compute analyze-scan` 在本机核验已发布归档，随后用临时只读工作区调用 `convergence.analyze`。CLI 将作业号作为相对计算路径，科学参数使用现有工具声明验证。调用期间的工作区仅供这次本机分析使用。[用法](COMPUTE_JOBS.md#按作业号分析收敛扫描) · [结果和错误](DATA_SCHEMA.md#vasp-作业与-slurm-观测)

本机 `dftw --json compute list-scan-reports` 返回当前输出根中的报告摘要，支持用 `--after NAME` 翻页。将返回的报告名传给 `dftw compute verify-scan-report NAME` 可核验完整报告，加 `--verify-inputs` 时也核对本机作业归档。[查找报告](COMPUTE_JOBS.md#查找扫描报告) · [返回字段](DATA_SCHEMA.md#扫描报告schema-10)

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
| `knowledge.verify` | 无 | 完整性/源哈希/定位核验；会生成本地报告 |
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
| ok | 该命令完整成功 | 退出 0 / isError=false |
| partial | 可用但有缺失/警告 | 退出 0 / isError=false |
| unknown | 证据不足 | 退出 0 / isError=false |
| invalid | 请求/输入校验失败 | 退出 2 / isError=true |
| error | 执行、配置、插件或其他失败 | 退出 2 / isError=true |

doctor 失败退出 1，参数解析失败退出 2，用户中断退出 130。MCP 完整帧超限等 transport 错误可使用 JSON-RPC 错误/关闭连接，不一定有业务信封；见 MCP。

错误码与 `invalid` 映射唯一在 [errors.py](../src/dft_workbench/core/errors.py)。例如参数/路径输入失败常为 invalid；未知 Runtime 命令 `COMMAND_UNKNOWN` 当前为 error，MCP 未暴露工具则为 invalid；`KNOWLEDGE_REVISION_UNAVAILABLE` 当前为 error，并在 `errors[].details.status` 说明 unavailable/tombstoned。`PLATFORM_UNSUPPORTED` 是入口级 error，在配置读取或命令分派前返回，不产生业务信封。不要从英文错误名自行推断信封状态。缺知识索引为 error，无命中是 ok + hits=[]，unknown 版本命中可能是 partial。

预期 WorkbenchError 的公开消息必须安全。模型错误结果不回传 worker stdout/stderr、源文件正文、密钥或内部 traceback；knowledge.search/read 的有界规范化正文和引用遵守 SECURITY 第 8 节，日志不得记录正文。失败结果的 `errors[].details.event_id` 可关联结构化本地审计事件；该随机字段在 CLI、Python 和 MCP 的独立调用间不同，不影响错误码/status 契约。未知 Runtime command/tool 使用固定 `unregistered` envelope command；未知参数 key 使用固定错误消息，不回显原名称。日志与历史记录边界见 SECURITY §7/§11。缺失数值不填零；业务完成、科学收敛、文件完整、数值回读、视觉审核是不同结论。

命令名、参数语义、结果字段/单位、Schema 与稳定错误码均是兼容性审查对象。新增参数先改唯一 TOML 声明和相应实现/测试；重命名/删除命令或错误需 ADR，重大格式变化需明确版本及旧格式处理。同步本页的入口索引、相应专题文档、CHANGELOG；发布与实际宿主/科学验收不能仅靠接口单元测试替代。
