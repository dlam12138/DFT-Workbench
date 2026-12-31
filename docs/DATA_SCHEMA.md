# 数据模型与 Schema

## 1. 统一状态

| status | 含义 | Agent 动作 |
|---|---|---|
| `ok` | 完整成功 | 可使用结果 |
| `partial` | 核心数据可用，但存在缺失/警告 | 必须阅读 `warnings` |
| `unknown` | 证据不足，不能判断 | 不得把“未知”当成“通过” |
| `invalid` | 输入/请求结构不合法 | 修正参数或文件 |
| `error` | 执行/配置/插件失败 | 查看稳定错误码，不重试无界 |

## 2. 数值来源

每个结果字段应标记：

- `read`：直接从文件读取。
- `computed`：按明确公式计算。
- `interpreted`：基于证据的解释，不是原始值。

P0 输出中的结构、参数、能量、力、应力、磁矩均标为 `read`。`max_force` 和
`RMS` 是由力向量计算的派生量，文档中必须说明其公式。

## 3. 单位

| 物理量 | 标准单位 |
|---|---|
| 能量 | eV |
| 长度 | Å |
| 力 | eV/Å |
| 应力 | kBar 和 GPa（同时保留换算） |
| 磁矩 | μB |
| 角度 | degree |
| Sumo XML DOS | states/eV，注明归一化口径 |

原始单位转换记录在字段说明或 Manifest 中。禁止无记录混用单位。

## 4. ResultEnvelope

```json
{
  "schema_version": "1.0",
  "command": "vasp.inspect_calculation",
  "status": "partial",
  "data": {},
  "warnings": ["Missing P0 files: vasprun.xml."],
  "errors": [],
  "provenance": null
}
```

## 归档指纹

`vasp.scan_workspace` 默认 `fingerprint="none"`，只枚举目录、文件名和大小，保持原有响应。
`max_depth` 从 `relative_path` 指定的目录开始计，0 只查该目录。响应中的深度为实际使用的上限。
达到记录上限且仍有待查目录时 `truncated=true`。即使未截断，扫描范围也受目录、深度和访问权限限制。

显式请求 `fingerprint="p0_sha256"` 时，`data.calculations[]` 增加 `p0_fingerprint`。
其中 `status` 为下表中的一个值，只有 `hashed` 带有小写十六进制 `sha256`，其余为 `null`。

| 状态 | 含义 |
|---|---|
| `hashed` | 该组通过内容读取与身份复查 |
| `no_run_output` | 未观察到非空 OUTCAR、OSZICAR 或 vasprun.xml |
| `unexpected_entry` | P0 名单不符，如大小写不符、同名目录或新增文件 |
| `unsafe_entry` | 发现不安全的文件类型、链接或路径 |
| `unreadable` | 不能核实大小、解析路径或读取文件 |
| `size_limit` | 超出本地单文件上限 |
| `budget_exceeded` | 该组无法完整放入剩余字节预算 |
| `source_changed` | 文件身份、大小或时间变化，或最终复核失败 |

`data.fingerprints` 包含 `scheme`、`hashed` 和 `skipped` 计数、`bytes_read`、`byte_limit`、
`identical_p0_groups` 及范围说明 `scope`。两个计数之和等于 `data.count`。每组含 `sha256` 和至少两项
`calculation_paths`，按路径顺序收集，只在本次成功记录中比较。有记录且存在扫描警告、跳过或截断时为
`partial`，无记录为 `unknown`，其余为 `ok`。

方案 `p0_sha256_v1` 从 CONTCAR、INCAR、KPOINTS、OSZICAR、OUTCAR、POSCAR、vasprun.xml 中
取实际存在的文件，按文件名 ASCII 升序生成 `[name,size_bytes,sha256_hex]` 列表 `rows`。
单文件按原字节求 SHA-256，用小写十六进制表示。组摘要的 Python 等价式如下。

```python
encoded = json.dumps(["p0_sha256_v1", rows], separators=(",", ":")).encode("ascii")
digest = hashlib.sha256(encoded).hexdigest()
```

相同的缺件集合也能参与分组。结合 `files_present`、`files_missing` 和 `p0_complete` 判断覆盖范围。
路径、时间和 P0 之外的文件不进入摘要。相同摘要不能证明归档完整、物理等价、计算收敛或可以删除。

## 5. P0 `inspect_calculation` 数据字段

| 字段 | 内容 |
|---|---|
| `workspace_id` | 注册的 Workspace ID |
| `calculation_path` | 相对计算目录 |
| `files` | 七个 P0 文件的 present/size |
| `structure_initial` | POSCAR 或 vasprun 初始结构 |
| `structure_final` | CONTCAR 或 vasprun 最终结构 |
| `parameters` | 兼容字段：非空 INCAR 参数优先；INCAR 为空时回退到 vasprun.xml parameters |
| `parameters_source` | `INCAR` 或 `vasprun.xml`，无参数时为 `null` |
| `parameter_evidence` | 每个已解析字段的 INCAR 请求与 XML 报告值、单位、适用性、来源身份、比较选择及两来源一致性 |
| `version_evidence` | Complete numeric or recognized legacy build tokens from OUTCAR run headers and parsed XML, with source role, relative path and SHA-256. Marker counts preserve the presence of unrecognized tokens. |
| `energy_evidence` | Selected compatibility value/source plus source availability, all finite observations and final-step alignment for each selected energy definition |
| `kpoints` | KPOINTS comment/style/kpts/shift |
| `potcar_metadata` | 仅 TITEL/ENMAX，不含正文 |
| `energies` | `free_energy_TOTEN_eV`、`energy_without_entropy_eV`、`energy_sigma_to_zero_eV`，以及来源明确时的 `vasprun_final_energy_eV` |
| `force_summary` | `max_force_eV_per_A`、`rms_force_eV_per_A`、原子数 |
| `stress` | kBar 和 GPa |
| `magnetization` | OUTCAR 的 `number_of_electron`、标量 `total_magnetization_muB`、三分量 `total_magnetization_vector_muB` 和 `magnetization_vector_basis`，磁矩单位为 μB/胞 |
| `convergence` | `electronic`、`ionic`、`completed`、`evidence` 与 `evidence_conflicts`。冲突轴为 `unknown` |
| `completion` | `reached_required_accuracy`、timing 块、elapsed time |
| `source_files` | 相对路径、角色、大小、SHA256 |
| `parser` | parser 名称和 pymatgen 版本 |
| `warnings` | 缺失文件、解析限制、固定 OUTCAR 诊断文案 |

结构的 `source_file` 标明 `POSCAR`、`CONTCAR` 或 `vasprun.xml`。若 pymatgen 无法从元素行或坐标后的元素标签确认名称，P0 给出文件级警告，舍弃该文件的占位元素与结构。有可用的 XML 结构时沿用 XML 回退，否则相应结构为 `null`。不得据占位元素判断组成是否一致。

## 5.1 原生电子结构读取结果（Phase 3 PR 1）

POSCAR 存在且几何可读、元素名缺失时，`summary` 的 `formula` 为 `null`，保留 `lattice` 与 `nions`，状态为 `partial` 并附警告。`sites` 返回 `CALCULATION_INVALID/unsupported_layout`，不生成元素行。缺少 POSCAR 文件时，`sites` 仍返回 `missing_source`。原生电子读取不从 POTCAR 补齐元素。

`vasp.read_electronic_context` 提供 `summary`、POSCAR `sites`、line-mode KPOINTS `kpath`、OUTCAR `site_magnetization` 和 XML `spinor_projections`。summary 将 INCAR 请求、XML/OUTCAR 报告、版本证据、晶格、费米能观察和电子/离子/完成三轴状态分开保留；费米观察的 `resolution_eV` 记录原始数字的末位分辨率，供跨来源一致性核对。执行参数同时合并 XML 与 OUTCAR 报告；`parameters.evidence.source_agreement` 报告请求值与执行值的差异，`execution_parameter_conflicts` 列出 XML/OUTCAR 执行证据间的冲突。电子收敛采用 OUTCAR 最后一次 EDIFF/NELM 事件，并在 OUTCAR/XML 状态冲突时报告 `unknown` 与 `convergence.evidence_conflicts`。不使用 DOSCAR 费米能替换 XML/OUTCAR 的计算上下文观测。位点记录保留 1 起的 POSCAR 顺序和分数坐标，kpath 保留分段端点、标签、坐标制和每段点数。

电子上下文的 `version_evidence.reported_versions` 记录 OUTCAR run header 与 XML 顶层 `modeling/generator` 中的完整版本标识。可识别的 `5.4.4.18Apr17` 版本和构建后缀按原值保留为 `unsupported`。不同标识返回 `conflicting`。出现无法识别的值且没有已知版本冲突时返回 `unresolved`。`outcar_unrecognized_count` 与 `xml_unrecognized_count` 记录无法识别的值的个数。`observed_supported` 表示得到 `6.4.0` 至 `6.4.3` 或 `6.5.0` 之一。各版本实测范围见 [P0_STATUS](P0_STATUS.md)。

电子上下文的 XML 来源摘要绑定完整 `vasprun.xml` 的字节数和 SHA-256，包含执行证据之外的电子数组。读取器校验这些数组的 XML 语法。`read_doscar`、`read_eigenval` 和 `read_procar` 的数值记录分别来自同名原始文件。[XML 数组限额](adr/0015-electronic-structure-phase3.md#电子数组限额)

`vasp.read_electronic_context` 的 `total_magnetization_muB_per_cell` 保存单值总自旋磁矩。`total_magnetization_vector_muB_per_cell` 保存完整的三个分量，顺序为 `[σ₁, σ₂, σ₃]`，`magnetization_vector_basis` 为 `vasp_spinor`。分量保持 OUTCAR 的原始顺序和符号，坐标方向由运行的 `SAXIS` 决定。矢量记录的标量字段为 null。[VASP 的 SAXIS 定义](https://vasp.at/wiki/SAXIS)

两个入口均使用最新 OUTCAR 运行的末次迭代。显式 `total magnetization` 优先于同一迭代末次 `number of electron … magnetization` 行的有效值。缺失、非有限、截断的记录对应字段为 null。运行已报告 SOC、非共线或三分量布局时，单值不能作为完整记录。P0 在电子数与磁矩均缺失时将整个 `magnetization` 设为 null。

`site_magnetization` 仅用 OUTCAR 的最新物理运行、末次迭代和最后一组 x/y/z 表。每行的 `site_index` 为 1 起的 OUTCAR 离子编号，`magnetization_vector_muB` 依次保留三个分量表该离子的 `tot` 值，单位为 `muB/site`。每页的 `magnetization_vector_basis` 为 `vasp_spinor`，`spin_axis_euler_angles_rad` 返回组前已报告的 `{alpha, beta}` 或 null。解释这些分量时使用运行的自旋轴方向。每页绑定完整 OUTCAR 的 SHA-256。续页通过 `expected_id` 核对来源。

三表须共享相同列头和 `NIONS`，每张表有连续离子编号、有限数值及完整汇总行。单离子表允许省略汇总行。OUTCAR 缺失返回 `CALCULATION_INVALID/missing_source`，共线单轴表或缺少磁矩表返回 `unsupported_layout`，三轴记录存在但截断、轴顺序或行列不一致时返回 `shape_mismatch`。非有限值返回 `non_finite`。用 summary 或 `vasp.check_convergence` 单独读取收敛证据。

`spinor_projections` 读取单次计算的 `calculation/projected/array`，按 `k_index`、`band_index`、`site_index` 的 XML 顺序分页，三个编号均从 1 开始。`orbital_projections` 用 XML 的 `s`、`py`、`pz`、`px`、`dxy`、`dyz`、`dz2`、`dxz`、`x2-y2` 作为键，每个键的四个无量纲值按 `component_order=["weight","x","y","z"]` 排列。`weight` 来自第一组总轨道权重，`x/y/z` 来自其余三组投影，保留原始符号与尺度。每页包含 `dimensions`、`projection_basis="vasp_spinor"`、XML 执行参数报告的原始 `saxis` 和布尔值 `spin_orbit_coupling`。[VASP 的 SAXIS 定义](https://vasp.at/wiki/SAXIS)

该视图仅打开 `vasprun.xml`，以 XML 内的 k 点表、`NBANDS` 和原子数核对每一组投影。XML 缺失返回 `CALCULATION_INVALID/missing_source`。执行证据缺失、布局不支持、杂化或 `KPOINTS_OPT` 分支返回 `unsupported_layout`。行列、索引或完整性不符返回 `shape_mismatch`，非有限投影返回 `non_finite`。页内数值用于原始投影读取，收敛判断由 summary 或 `vasp.check_convergence` 提供。[受支持布局](adr/0015-electronic-structure-phase3.md#spinor-轨道投影)

`kpath` 保留坐标后的端点标签，支持直接标签和 `!`、`#` 分隔形式。共线双自旋 PROCAR 可以在第二个完整序列前重复相同维度头，序列完整性和位点、k 点与能带索引检查仍适用。

DOSCAR、EIGENVAL、PROCAR 数值读取会在固定白名单内分别读取 INCAR 请求和存在的 OUTCAR/vasprun.xml 执行证据；INCAR 的 ISPIN 请求值不能替代执行报告。所有 `total/site/states/weights` 数值行视图均要求 OUTCAR 或 vasprun.xml 实际报告 ISPIN=1/2；数据布局须与执行 ISPIN 一致，单通道对应 ISPIN=1，双通道对应 ISPIN=2。缺少执行 ISPIN（包括仅有 INCAR、执行文件没有 ISPIN、或仅有 EIGENVAL 文件头）时数值视图返回 `CALCULATION_INVALID/unsupported_layout`，不得返回 `spin=sum`。summary 仍可用，并以 `spin_evidence` 分开报告 `incar_requested_ispin`、`execution_ispin`、`execution_ispin_sources`、`file_ispin_observed` 和 `file_evidence`；缺少执行值为 null，来源为空列表。EIGENVAL 首行第 4 字段 ISPIN 必须与执行值和能带列一致。SOC、非共线或 hybrid 标志只要在 INCAR/OUTCAR/XML 任一来源出现即拒绝；请求与执行 ISPIN 冲突、执行来源相互冲突或执行值与文件布局冲突时也拒绝。每个实际读取的证据文件均列入 `source_files` 并绑定 `dataset_id`。

| 命令/视图 | 行字段 | 口径 |
|---|---|---|
| `vasp.read_doscar` / `total` | `energy_index`, `energy_raw_eV`, `spin`, `dos_states_per_eV`, `integrated_states` | DOSCAR 原始能量；密度 states/eV，积分量 states。ISPIN=1 为 `sum`，ISPIN=2 为 `up/down` |
| `vasp.read_doscar` / `site` | `energy_index`, `energy_raw_eV`, `orbital`, `spin`, `pdos_states_per_eV` | 一个 1 起 site_index 的位点；PDOS 为 states/eV。DOSCAR 的轨道分量与位点总列不混加 |
| `vasp.read_eigenval` / `states` | `k_index`, `band_index`, `spin`, `energy_eV`, `occupation_raw`, `kx_fractional`, `ky_fractional`, `kz_fractional`, `k_weight` | 顺序为 k、band、spin；占据值按文件原样保留，不推断归一化 |
| `vasp.read_procar` / `weights` | `row_kind`, `site_index`, `spin`, `k_index`, `band_index`, `energy_eV`, `occupation_raw`, `orbital_weights`, `reported_total` | 轨道权重无量纲。`ion` 是单离子打印值；`block_total` 是独立的 PROCAR 汇总校验行，site_index 为 null，不得重复累加 |

所有行视图含 `dataset_id`、`total_rows`、`offset`、`returned_rows`、`next_offset`、`rows`、`source_files`、`units` 和 `layout_version`。默认每页 64 行，DOSCAR 的 `limit` 范围 1–1,024，其余为 1–256；续页须附上一页 `dataset_id` 为 `expected_id`。标识绑定本次选择和已读源文件内容，不含页偏移。响应按完整 UTF-8 信封 192 KiB 目标上限缩小到完整行；首扫仍验证文件尾部。布局、拒绝条件和解析预算以 [ADR 0015](adr/0015-electronic-structure-phase3.md) 为准。这些命令只读取/归一化原始记录；高层分析由独立的 `electronic_structure` 插件处理。

### R1 比较证据

Comparison version evidence requires OUTCAR and also records an available parsed vasprun.xml version. Both observations carry the source role, guarded relative path and SHA-256. After optional ASCII space or tab, the physical line must begin with the `vasp.` run-header marker followed by a complete bounded numeric token. The reviewed set is `6.4.0`, `6.4.1`, `6.4.2`, `6.4.3` and `6.5.0`. Extra numeric components remain part of the unsupported token. Distinct versions within one OUTCAR or between OUTCAR and XML yield `version.source_conflict`. Unrecognized XML version tokens are counted in `xml_unrecognized_count`. Attached suffixes and other malformed or overlong tokens are counted in `unrecognized_marker_count`. An unrecognized header keeps applicability unknown. `version_evidence` also retains the safe `reported_versions`, version observations and `marker_count`. The policy records a blocking `version.mismatch` with the relevant `input_indices` for each pair with different source-bound versions. Missing or unresolved versions retain `version.branch` unknown evidence. Conditional activity is assessed per calculation, including when another row has an unknown parent. Execution-bound potential identity is unavailable through the public tool.


`vasp.compare_calculations` 保留 `calculations` 的兼容字段，并添加
`purpose`、`energy_quantity`、`scan_protocol`、`policy_version`、逐项 `checks`、
`allowed_variations`、`unknowns`、`conflicts`、`failed_inputs`、`coverage` 和适用时的
`scan_points`。目录按请求顺序记录；规范路径重复会以 `ARGUMENT_INVALID` 拒绝，读取失败仍占据请求组并且不能由可读子集代替。

`parameter_evidence.<tag>` 分开记录 `incar_request` 与 `xml_reported`，其中包含是否可用、值、受守卫的相对文件路径/角色/SHA256、证据类型、单位、读取状态和 policy version。`comparison_value` 在 XML 值存在时优先选择 XML，否则选择 INCAR；唯一例外是 `LREAL`：当 `INCAR` 为 `Auto`/`A`/`On`/`O` 且 XML `<parameters>` 将其折叠为布尔 `true` 时，二者判为单向 `agree`，同时 `comparison_value` 保留 `INCAR` 原值，以免跨计算混淆 `Auto`、`On` 与 `.TRUE.`（`Auto`↔`A`、`On`↔`O` 对称相等，而 `Auto` 与 `On` 或 `true` 仍判冲突）。`source_agreement` 独立报告 `agree`、`conflict`、`single_source` 或 `unknown`，因此来源优先级不会掩盖冲突。`energy_evidence` retains the selected source and additionally stores every finite observation from OUTCAR, OSZICAR and vasprun.xml with source identity and step/count alignment. 文件哈希用于来源追溯，不能证明 POTCAR 执行身份；POTCAR 仍仅读取 TITEL/ENMAX 元数据。

`present` 表示解析后的来源是否含该字段，`available` 表示是否取得可用值。
只有 `read_status=parsed` 且具备来源路径和哈希时，缺项才可用于判断参数未出现。
比较保留 `PREC` 在两侧的原值，并按相同精度处理 `Accurate` 与 `Accura`。
`potcar_metadata.evidence_kind=outcar_potcar_headers_weak` 标识 POTCAR 缺失时采用的 OUTCAR 势头，
同时返回其 `source_role`、`source_file` 和 `sha256`。该证据只支撑弱势元数据比较。

数值参数、k 点与权重使用各字段声明单位下 1e-8 绝对容差且零相对容差。固定晶格矩阵元素使用 1e-4 Å，周期分数坐标差使用 1e-4。每一对已知值都会比较，未知不作为相等。电子态 `not_converged` 对所有科学用途都是阻断项。Energy ranking 的公开 R1 结果因缺少 execution-bound potential identity 保持 `unknown` / `NOT_YET_TRUSTED`，有已知阻断项时为 `not_comparable`。ENCUT、无偏移规则 Γ 网格及固定分数坐标均匀缩放扫描在其余必要证据完备、POTCAR 元数据一致时可得到 `partially_comparable`，表明有条件可用。


Applicability boundaries: LDAU methods 1/2/4 only are reviewed with the original ordered `LDAUL`/`LDAUU`/`LDAUJ` arrays and an ordered mapping from contiguous structure species groups to fully parsed TITEL element labels. Reversed, missing, duplicate same-element, ambiguous or unparseable mappings remain unknown. Each child array is validated and compared independently; an invalid sibling does not suppress conflicts among other valid records. Method 3 (linear response) and other/invalid values are policy unknown, with arrays retained and no U-J reduction. `ISPIN` is compared only in proven collinear pairs; noncollinear source evidence remains visible and its reviewed ISPIN=2/MAGMOM/LNONCOLLINEAR legality check is separate. `SIGMA` is not applicable only for version-bound `ISMEAR=-4/-5`; unreviewed ISMEAR modes remain unknown. Only exact `ICHARG` integers 0/1/2 are treated as supported self-consistent modes; 10/11/12 are fixed-charge blockers for scientific energy purposes (descriptive in `settings_audit`) and others are unknown.

Energy observations are compared only for the same quantity and demonstrably aligned final records. A difference above 1e-5 eV (zero relative tolerance) is an engineering consistency limitation for rounded text sources, not a physical or convergence threshold; `OUTCAR` vs `vasprun.xml` always enforces 1e-5 eV, while pairs involving an `OSZICAR` observation with a valid finite scientific token of at least 8 significant digits (`E16.8`) record `printed_resolution_eV` and apply `effective_tolerance_eV = max(1e-5, 0.5 * printed_resolution_eV + 1e-8)` on each `alignment.comparisons[]` row (coarser tokens omit `printed_resolution_eV` and keep 1e-5 eV). Different definitions or steps are never called physical conflicts. `vasprun_final_energy_eV` is separate and never substitutes for a selected quantity. ENCUT scan points use the policy `comparison_value` and expose source agreement; failed rows have no fabricated value. If an independent unknown accompanies a blocker, the comparison is `not_comparable` and the envelope is `partial`.

`energy_evidence.<quantity>.alignment.selected_record_matches_final` 独立记录选值是否有同来源末步记录支撑。已核对相符为 true，未能将已选值绑定到末步为 false，缺少选值时为 null。末步损坏且仍有其他有效记录的来源记为 `invalid_final_record`，仅有无效观测时保留 `nonfinite_only`。已核对的来源差异保留 `contradictory`，即使选值缺乏末步支撑。

OUTCAR 依迭代行、能量汇总标题及重新开始的能量标签顺序识别区段。区段可辨认时，`is_final_record=true` 要求该能量定义在最后区段内有观测。早期观测保留原有记录序号和值。最后区段缺少该定义时，基于早期观测的选值缺乏末步支撑。

可核实的物理步与标签计数分别记录。能量观测保留 `record_ordinal` 和 `record_count`，
另含 `ionic_step_index`、`ionic_step_count` 和 `ionic_step_sequence_complete`。
来源对齐检查同时保留各侧标签数和离子步数，物理步的末步序号及完整序列用于判定能量是否可对齐。

当前比较策略为 `vasp-comparison-r1.10`。`kmesh` 是 `KPOINTS` 中三个正整数细分数，`kmesh_convergence` 要求规则 Γ 网格、零点数声明和零偏移。`kmesh_source` 为 `KPOINTS` 或 null。网格和晶格 `scan_points[].axis_source` 在有来源身份时包含 `role`、工作区相对 `path` 及 `sha256`。晶格记录沿用比较时选取的结构。来源缺失时为 null。固定的 Γ 或 Monkhorst-Pack
网格保留从 `KPOINTS` 核验的偏移。偏移无法核验时，`kpts_shift` 为 null，固定采样签名为未知。

### 能量定义

- `free_energy_TOTEN_eV`：VASP `free energy TOTEN`。
- `energy_without_entropy_eV`：`energy without entropy`。
- `energy_sigma_to_zero_eV`：`energy(sigma->0)`。
- `vasprun_final_energy_eV`：pymatgen `final_energy`，不得自动冒充上面三种定义之一。

### 力定义

```text
F_max = max_i |F_i|
F_RMS = sqrt((1/N) * sum_i |F_i|^2)
```

`F_RMS` 是原子力向量范数的 RMS，不是逐分量 RMS。

离子轴采用 OUTCAR 最新运行的 `NSW`、`IBRION` 执行报告和可用的 XML 执行证据。
缺两类执行证据时参考 INCAR 请求。无冲突的 `NSW=0` 或 `IBRION=-1` 表明
离子轴为 `not_applicable`。执行设置冲突且无法确定为静态时，离子轴为
`unknown`。`vasp.check_convergence` 还可用 OSZICAR 记录判断是否耗尽步数。
`completed=converged` 表示 general timing 正常结束。OUTCAR 报告
`stress and forces are not correct` 时，`force_summary` 与 `stress` 为 `null`。
固定诊断识别加到 `EATOM` 的原子动能修正。这项识别要求整行匹配，额外的错误信息仍触发 OUTCAR 错误告警。

## 5.2 电子结构分析结果（Phase 3 PR 2）

`electronic_structure.dos` 与 `bands` 返回有限分页行、来源、布局和分析元数据；continuation 使用同一调用内返回的 `dataset_id`，校验选择、来源和连续 offset。`band_gap` 汇总全部采样路径、自旋和带的带边/简并、基本隙与最小同 k 直接隙，固定 `scope="sampled_path"`。它还返回 `majority_v1` 的 occupied/empty/partial/thermal-tail 计数、各自旋每 k 点占据带数一致性、费米分割诊断和 ISMEAR/SIGMA 来源证据。`occupied_band_count_by_k` 是有界摘要，包含 k 点总数、最小/最大值、最多 16 个不同占据数、最多 8 个样本和不一致样本，并以 `truncated` 标识裁剪；标量带隙完整响应最多 192 KiB，超限时返回 `CALCULATION_INVALID`/`record_limit`。这些命令不把路径极值外推到完整布里渊区。

所有分析能量都以 `energy_eV = energy_raw_eV - E0` 定义。`file` 的 E0 为零；`calculation_fermi` 取当前计算已核验的费米能；`scf_fermi` 另需同 workspace、已收敛的静态常规网格 SCF，并通过 ADR 0015 的结构、电子数、charge/spin、Hamiltonian 和收敛证据门禁。SCF 的 ICHARG 必须由 XML/OUTCAR 执行来源报告为 0/1/2；只有 INCAR 请求不足以确认执行方式，缺失时兼容性为 unknown。所有 ICHARG≥10 均拒绝为固定电荷参考，INCAR 与执行证据冲突时拒绝。费米观察保留来源与 `resolution_eV`，一致性按打印分辨率比较。缺失/冲突零点保持 null/unknown，不以目录名或调用者常数补值。

bands 只接收可映射到 EIGENVAL 顺序的 reciprocal line-mode KPOINTS，保留重复端点、标签和段边界。倒格矢距离 `distance_inv_A` 只在每个连续段内累计；PROCAR 只在显式请求投影时读取并按 `(spin,k,band,ion)` 对齐。EIGENVAL 的每个通道（含 `spin=sum`）均使用 `[0,1]` 满占据；超出舍入容差的越界值拒绝。仅在已核实的非自旋 PROCAR `[0,2]` 占据与 EIGENVAL 对齐时除以 2。`band_gap` 的占据采用 `majority_v1`：归一化占据高于 `0.5+1e-6` 为占据、低于 `0.5-1e-6` 为空带候选；热尾/部分占据按固定规则保留状态。每个自旋还须满足各 k 点占据带数一致、带序完整、价导两侧均覆盖，且本次计算费米能及其打印精度能证实占据分割。缺费米能、分割冲突或电子收敛为 `not_converged/unknown` 时，带隙保持 unknown 和 null；MD 预测本征值（`IBRION=0` 且执行离子步）也不作为可信带隙。带隙计数与展宽参数证据仍用于诊断。

`d_band_center` 的能窗必须完整落在 DOSCAR 能网内，使用 `piecewise_linear_moments_v1` 的分段线性端点插值和 M₀/M₁ 解析积分。有效中心 `center_eV=M1/M0`；`zero_weight`、`missing_d_orbitals`、`negative_density` 保持 null 与固定 reason。当前计算电子收敛为 `not_converged/unknown` 或属于 MD 预测本征值时，命令整体返回 unknown 和明确原因，不给出可信中心。

## 5.3 电子结构导出列与验证

`data_export.export_electronic` 输出 JSON schema `1.0` 的 `{schema_version,dataset_kind,columns,rows}` 或首行列名 CSV，并使用严格 manifest schema `2.0`。数据 kind、列序和计量固定如下：

| dataset_kind | 固定列（按此顺序） |
|---|---|
| `electronic_structure.dos` | `energy_index, energy_raw_eV, energy_eV, spin, dos_states_per_eV, integrated_states` |
| `electronic_structure.pdos` | `energy_index, energy_raw_eV, energy_eV, group_id, spin, pdos_states_per_eV` |
| `electronic_structure.bands` | `segment_index, k_index, kx, ky, kz, distance_inv_A, k_weight, band_index, spin, energy_raw_eV, energy_eV, occupation_raw, projection_weight` |
| `electronic_structure.d_band_center_summary` | `group_id, spin, e_min_eV, e_max_eV, integral_states, moment_eV_states, center_eV, reason` |

V2 `analysis` 元数据绑定分析/原生布局版本、dataset_id、工作区/计算、能量零点、选择和归一化、spin/orbital/groups/segments、方法和容差、状态/原因、源角色和行覆盖。`validate` 独立重建期望行键与映射，并校验可从表格确定的关系（含能量平移、有限中心的 M₁/M₀ 与窗界）；不读取/重算原始 VASP 数值。原科学 `status=partial` 可与持久化 `verified=true` 共存。

电子数据最多 50,000 行；单个数据文件 ≤`min(16 MiB, security.max_file_size_bytes)`，manifest ≤`min(192 KiB, security.max_file_size_bytes)`。validate 只打开 manifest 一次，在该句柄上 fstat 普通文件与全局大小，再分块读入有界字节缓冲；读取期间增长越过全局限额立即返回 `FILE_TOO_LARGE`。超 192 KiB 时，对同一缓冲进行有界流式扫描、拒绝任意层级重复键并按顶层 `dataset_kind` 分类，不依赖字段顺序；`json.loads` 也只解析这份缓冲。解析前后复核路径所指文件身份与快照一致。超限电子清单在完整 JSON 解析前拒绝；合法的大型旧 P0/V1/V2 清单继续按模型验证。元数据最多 64 组、256 段和 32 个固定角色来源。读取、接收分页、序列化与 validate 都受这些预算约束。`data_export.validate` 仍兼容旧 P0/V1 和原有 V2 kind；新电子 V2 kind 由严格独立分支验证。

## 5.4 跨目录收敛分析

`convergence.analyze` 基于一次 `vasp.compare_calculations` 汇总同一工作区的 2–20 个计算。
`coverage` 记录请求、已读和失败数、覆盖范围及是否全部读到；`comparability`、`evidence_grade`
和 `policy_version` 来自比较工具。`unknowns` 与 `conflicts` 按原因汇总涉及的输入位置和次数。
任何目录读取失败时，已读行仍可供检查，整组保持未判定。

`scan_points` 按请求顺序返回，`requested_index` 从 1 开始。`scan_value` 是 ENCUT（eV）、
无偏移 Γ 网格的三轴细分数，或均匀缩放晶胞的体积（Å³）。`scan_source` 和
`energy_source` 保留已知的角色、工作区相对路径和 SHA-256。`energy_eV` 与
`energy_per_atom_eV` 使用同一显式能量定义。缺测、末步损坏或选值与末步未能绑定时，两项能量及差值为 null。`convergence` 保留电子、
离子和完成三轴，`energy_alignment` 记录同一能量定义的末步来源对齐状态。

评估跨点差值要求请求组完整可读、用途比较为有条件可用、各点原子数相同且为正，并有
静态收敛证据以及可追溯的扫描轴和末步能量。条件满足且扫描轴可排序时，`delta_meV_per_atom`
表示该点减参考点的每原子能量差。

- ENCUT 与 k-mesh 以最大截断能或最密网格为参考。网格须在各轴上依次不减且互异；
  重复轴或交叉加密保留未判定。两点可回报差值。至少三个点时，从最低精度到最高精度筛选
  连续至末点的尾段，采用首个至少三点且能量跨度不超过阈值的尾段。
- 晶格扫描以最低能量采样点为参考。容差内若有多个点，返回 `sampled_minimum_not_unique`。
  唯一最低点两侧均有更高能量的相邻体积时，返回 `sampled_minimum_bracketed`；
  边界最低点返回 `sampled_minimum_unbracketed`。结论限于所给样本。

可选布尔参数 `fit_lattice` 默认 false，且只用于晶格扫描。启用时结果增加
`lattice_fit`：仅在原有比较证据门槛通过、唯一采样最低点两侧各至少有两个体积样本时，
对包含最低点的五个相邻样本作局部二次最小二乘拟合。正曲率、顶点位于最低点相邻采样体积
之间、且五点最大绝对能量残差不超过请求的 `energy_tolerance_mev_per_atom`，结果状态才为
`accepted`。残差判定使用输入数值的精确有理数表示，返回时再转换为浮点数。返回拟合体积
（Å³/cell）、相对于最低采样体积的均匀线性比例、样本请求序号和残差。证据或拟合条件不足时
状态为 `not_assessed` 并给出固定原因。拟合只描述有限提交范围，
不代表 EOS 拟合或全局物理平衡；对 ENCUT/k-mesh 启用该参数返回 `ARGUMENT_INVALID`。

`assessment` 给出结论、原因、排序后的输入位置、参考和候选位置，以及参与评估的
样本数与能量跨度。阈值在输入中为 `energy_tolerance_mev_per_atom`，返回字段为
`energy_tolerance_meV_per_atom`。即使采样阈值满足，结论也只适用于当前能量定义与有限样本。

## 结构几何与松弛

`vasp.read_structure` 的 `structure-1` 返回 `source_files`（所选文件的相对路径、角色、完整字节数与
SHA-256）、`parser_version`、`formula`、`atom_count`、行向量 `lattice_A`、输入坐标制、
`selective_dynamics` 和 `constraint_basis=direct`。位点行含从 1 开始的 `site_index`、`element`、
`fractional`、`cartesian_A` 和 `movable`。位置按文件中的缩放和晶格转换，标签来自显式元素行或
位置后逐原子标签。只验证所选文件中的几何信息。元素标签不能证明执行使用的势。无选择性动力学行时
`movable=null`，显式 T T T 保留三个 true。直接坐标下 false 表示固定，即使输入位置使用 Cartesian。
见 [VASP POSCAR](https://vasp.at/wiki/POSCAR)。

`structure_analysis` 的 `geometry-1` 结果带 `source_dataset_ids`、`source_files`、周期方向和计算来源。
矩阵 A 的三行是晶格矢量，整数 `image` 施加在目标位点，位移向量为 (f₂ − f₁ + image) A。
使用对偶基给出包含球内所有整数平移的范围，逐一计算笛卡尔长度。非周期方向只取零平移。

- `distance_A` 以 Å 计。`selection=minimum_image` 返回最短距离与 `nearest_image_count`
  （绝对差 10⁻¹² Å 以内视为并列），等距时按平移字典序取一条。`explicit_image` 的并列数为 null。
- `neighbors` 按距离、位点号、平移排序，纳入距离 ≤ `cutoff_A` 的全部镜像，仅排除中心本身。
  `coordination_number`、`counts_by_element` 与 `nearest_distance_A` 针对完整邻居集，空集的最近距离为 null。
  截断计数不判断化学键。距离 ≤ 10⁻¹² Å 的重合位点返回 partial 和警告。
- `relaxation` 按元素顺序逐位点匹配，用最终晶格计算相对初始分数坐标的最小镜像位移。
  匀质晶胞形变单独反映在晶格与体积字段中。`rms_displacement_A` 是所有位移向量长度的均方根。
  `max_displacement_site` 是并列最大值中的首个位点。`fixed_delta_fractional` 按初始固定分量
  独立计算分数坐标差，周期方向减最近整数。绝对值大于容差的轴列在 `violated_axes`。
  `constraints.outcome` 为 `satisfied`、`violated` 或 `not_applicable`（无固定分量）。
  违反约束、标记变化或最小镜像方向不唯一返回 partial。端点检查无法证明同元素交换或恢复跨周期的完整轨迹。

启用 `check_site_order=true` 时，`mapping` 仍是 `file_order`。额外的 `site_order_check`
以每组同元素的最小镜像距离平方和为代价，采用共同的最终晶格和调用者指定的周期方向，
不另做整体平移、旋转或结构对齐。只比较位置，不利用动力学标记挑选位置。
`method=like_element_minimum_squared_distance_v1`，`minimum_rms_displacement_A` 是
各组最小代价相加、除以总位点数后开平方得到的全结构位移下界，单位 Å。

| `outcome` | 含义与返回 |
|---|---|
| `file_order_minimum` | 每组均有唯一最优解，且与文件顺序一致。其他检查可能仍有警告。 |
| `lower_rms` | 唯一最优解包含改配的位点，`reassigned_sites` 给出改配总数。返回 partial，请核查原子编号及是否发生交换。 |
| `ambiguous` | 至少一个元素有接近最优的其他配对，返回 partial。`ambiguous_elements` 列出这些元素，`reassigned_sites` 为 null。 |

额外行字段 `geometric_final_site` 是从 1 开始的 CONTCAR 候选位点号，`geometric_distance_A`
是对应最小镜像距离。存在歧义时该元素的两列均为 null，其他元素保持独立结果。每个元素单独判定，
若另一种配对的平方和比最优值 S 多不超过 max(10⁻¹² Å², 10⁻¹² × S)，则按歧义处理。
这与给定位点的最短镜像方向是否唯一是两个判断。未开启时无上述附加字段，原有分页标识保持不变。

分页字段为 `dataset_id/total_rows/offset/returned_rows/next_offset/rows`，末页 `next_offset=null`。
缺少续页标识或非法选择返回 `ARGUMENT_INVALID`。缺源、缺标签、约束格式错误、站点顺序不一致、
退化晶胞、镜像或近邻超限分别见 `CALCULATION_INVALID` 的 `source_missing/missing_species/invalid_constraints/`
`site_order_mismatch/singular_cell/image_limit/neighbor_limit`。同元素配对规模超限返回 `site_match_limit`。边界见 [SECURITY](SECURITY.md)。

## Quantum ESPRESSO

`qe-inspection-1`、`qe-scf-1`、`qe-forces-1` 共享单一 `pwscf_stdout` 身份
（工作区相对路径、字节数与 SHA256）、`program_version`、`conversion`、`job_done`、
`bfgs_observed`、轮次和迭代总数、用户给定的 `target_pressure_kbar`、`convergence` 与
`diagnostics`。版本是打印观察，不能替代[回放范围](P0_STATUS.md#pwscf-公开归档回放)。
`settings` 只记录已观察到的原子数、类型数、电子数、带数、打印 k 点数、波函数及密度截断和
SCF 阈值。缺失时键可缺省。每轮保存独立快照。k 点数不代表完整网格或自旋约定。

- 迭代号在每个 `Self-consistent Calculation` 后重新计数。保留普通估计与
  `marked_total`，保留精度的 `<` 或 `=`。只有在电子步及结束标志之后的 `! total energy`
  才作为该轮 `reported_total_energy_Ry`。该值是观察，可能伴随失败或缺少收敛标志。
  `eigenvalue_warning_count` 是警告行数，不能解释为独立能级数。末步仍有警告时不确认电子收敛。
- `fermi_energy_eV`、按 up/down 排列的 `spin_fermi_up_down_eV`、最高占据和最低空轨道分开记录。
  总磁矩可为标量或三分量 `magnetization_vector_muB`，绝对磁矩另列。缺失均为 null。
- `completed` 只核对正常结束标志与错误。电子证据按末轮报告，任一先前轮失败或缺总能都阻断
  最终能量。单轮完整 SCF 未见优化时，离子判定对所见轮为 `not_applicable`，不推断原输入的精确模式。
  只见非自洽、带路径、未支持的动力学、外场或额外交换优化证据时不提供最终电子总能。
- BFGS 需要打印的收敛计数、判据、结束与能量或焓，检查失败、历史重置和步数上限。
  定胞核对优化轮 E。变胞需要另一次明确的最终 SCF，按给定目标和末轮重报的体积核对
  H = E + P V，E 取优化轮的标记总能。零压下无需体积。误差界为 5.1×10⁻⁹ Ry，
  加体积末位半单位 5×10⁻⁵ bohr³ 对应的功、|PV| 的 2×10⁻⁵ 和浮点间距。
  `reported_final_energy_Ry` 和 `reported_final_enthalpy_Ry` 不代替复算轮电子总能。
  初步核对只采用打印判据，不能据此重建 BFGS 每次接受步的能量变化或完整应变约束。
- `optimization.geometry_checks` 按结束轮和复算轮核对最大绝对力分量与标量压力。
  变胞时比较 |P − 目标压力| 与 cell 阈值。分量以 5×10⁻⁹ Ry/bohr、压力以 0.005 kbar
  计打印分辨率，跨越阈值则不下结论。清晰超压且无其他矛盾时离子为 `not_converged`。
  缺目标、未确认力、约束或焓不一致时为 `unknown`。终态不满足条件时 `final_scf_energy_*` 均为 null。
- 每轮电子总能已确认才提供力和应力。取第一组按位点顺序打印的笛卡尔力，检查后续已知分项
  的行数、类型与顺序。最大力取三维模，RMS 为各位点模平方平均后开方。全分量范数和
  程序报告总力相差超过 5×10⁻⁷ + √(3N) × 5×10⁻⁹ Ry/bohr 时提示检查固定坐标。
  原子数 N 和类型索引均不构成元素身份。应力保留 Ry/bohr³ 与 kbar 两套张量，
  各分量允许绝对偏差 0.006 kbar 或相对偏差 2×10⁻⁵。压力与 kbar 对角平均允许
  0.010001 kbar。超差时不给该轮应力，独立的静态电子证据保留。
- [CODATA 2022](https://physics.nist.gov/cuu/pdf/RevModPhys.97.025002.pdf#page=45)
  取 1 Ry = 13.605693122990 eV，1 bohr = 0.529177210544 Å。原子力按两者之比换算，
  1 eV/Å³ = 1602.176634 kbar。压力另以 GPa 给出。

## Bader 积分

`bader-acf-1` 读取 `# X Y Z CHARGE MIN DIST ATOMIC VOL`、分隔线、从 1 开始的连续位点、
分隔线、可选的一对 VACUUM CHARGE 和 VACUUM VOLUME、必需的 NUMBER OF ELECTRONS。
仅接受十进制定点数，整数和小数部分各最多 12 位，须能通过 JSON 数值往返保留有效位。
每行有 `site_index`、`position`、`charge`、`minimum_distance`、`atomic_volume`。
`length_unit`、`density_kind`、`charge_transfer_e` 为空。原子总和与真空项分别列出。

- `charge_residual` 为原子积分之和加真空积分减打印总量。每项允许半个打印末位的舍入误差，
  `charge_rounding_bound` 累加所有原子、真空项和打印总量的界。体积界只累计原子和真空。
  坐标取三个分量中的最大界。固定尾零参与计算，公开页保留各项精度。
- `charge_balance` 在缺失真空项时为 `missing_vacuum`，残差绝对值超界为 `mismatch`。
  未超界但总界大于 0.05 为 `insufficient_precision`，其余为 `within_rounding`。
  未知真空不补零。表内核对不证明密度来源。
- `bader-sites-1` 需同目录和同序位点。用声明单位换算距离和体积（1 bohr = 0.529177210544 Å）。
  按周期镜像核对位置，误差与坐标三维舍入界均不得超过 0.001 Å，镜像和位点匹配必须唯一。
  每个原子体积须为正。含真空总体积与结构晶胞体积之差、体积舍入界均不得超出晶胞体积的 10⁻⁴。
  电子密度要求所有分区和真空积分非负、总量为正，自旋密度允许带符号积分。
- 全部通过才返回逐位点 `integral`、`position_error_A`、`image`、`minimum_distance_A`、
  `atomic_volume_A3` 及全表 `element_integrals`。分区积分不含真空项。
  `density_source_verified=false`，电荷转移为 null。失败时元素汇总为 null，检查
  `blocking_reasons`，如 `unverified_integral_balance`、`site_count_mismatch`、
  `ambiguous_site_match`、`electron_density_sign`。
  [ADR 0021](adr/0021-bader-tables.md) · [限制](SECURITY.md#只读结构分析)

## 轨迹检查

`xdatcar-1` 要求明确的元素与计数、单个缩放值（负值代表目标体积）、右手晶胞、从正整数
严格递增的 Direct configuration 编号。支持重复同标题、同元素组顺序与计数的晶格头。
坐标后可附与元素一致的标签。允许八位小数之间只以正负号分隔。拒绝缺编号的旧式空行分帧、
坐标截断、重启编号回退和多余记录，选区以外也校验。读者不展开跨边界坐标。

`frame_count` 是保存的总帧数，`configuration_interval` 是文件中相邻编号的固定差，
只有一帧或差值不恒定时为 null。`frame_index` 是文件帧号，`configuration_number` 保留打印值。
`selected_frame_count`、`selected_site_count` 和 `blocks_per_frame` 描述所选数据。
`total_rows` 等于选中帧数乘以每帧块数。块的 `site_offset` 是选区内从 0 起的偏移。
每块的 `site_indices`、`elements` 与 `fractional` 一一对应。`lattice_A` 是逐行晶格矢量，
`volume_A3` 为体积。原始轨迹的 `variable_cell` 针对整个文件。

`trajectory-1` 按文件中相同位点号对应两帧。对每个选定位点，以抵达帧晶格作用于分数坐标之差，
搜索指定周期方向的最短镜像。均匀晶胞变形本身不产生内部位移。仅选中区间决定分析的 `variable_cell`。

- 首帧的 `step` 为空。之后各帧按原子等权报告步长的均值、均方根、最大值（Å）和对应位点号。
  `mean_path_A` 为从起始帧逐步累加的平均路程。单帧没有行程区间，顶层路程及末帧均方位移为空。
- `unwrapped_msd_A2` 逐原子累加最短镜像位移向量，取各向量模平方的平均值，单位 Å²。
  以选区首帧为零点。从首次变胞或步进镜像并列时起为空。不校正质心漂移。
- 可选的 `pair` 逐帧报告最短距离和最近镜像数，并列时 `image` 为空。配对方向不唯一不改变位点步长。
  `ambiguous_step_count` 和 `ambiguous_pair_count` 分别统计受影响的帧数。
- 保存帧可能跳过中间运动。不能据序号推断步长、时长或扩散系数，`elapsed_time_fs` 为空。
  见 [ADR 0020](adr/0020-xdatcar.md) 与[资源限制](SECURITY.md#只读结构分析)。

**显式多段重启衔接（`trajectory-2`，[ADR 0034](adr/0034-trajectory-restart-linking-and-exchange-verification.md)）**：传入 `segment_paths`（2–16 个互异目录）时输出 `layout_version="trajectory-2"`、`source_files[]`、`source_dataset_ids[]`，逐行附加 `segment_index` 与 `segment_frame_index`（均从 1 起），`configuration_interval` 与 `elapsed_time_fs` 固定为 `null`。`segment_continuity` 汇总 `segment_count`、`seam_overlap_tolerance_A`、`deduplicate_overlap`、`segments[]` 及 `seams[]`；每处接缝含 `continuity_status`（`overlap_duplicate|continued_step|cell_change_at_seam|ambiguous_seam`）、`deduplicated`、`duplicate_source_sha256`、`configuration_relation`（`monotonic_continued|repeated_boundary_number|restarted_from_1|reset_or_nonmonotonic`）、`cell_changed`、`lattice_max_diff_A`、`volume_delta_A3`、`max_shift_A`、`rms_shift_A`、`ambiguous_sites` 与 `seam_step_frame_index`。

**中间帧原子交换核验（`check_site_exchange=true`）**：单段与多段模式均附加 `site_exchange_check`（`method="intermediate_frame_minimum_squared_distance_v1"`、`scope="all_sites"|"selected_sites"`、`steps_checked`、`reassignment_step_count`、`ambiguous_step_count`、`reassignment_events[]`、`events_truncated`、`ambiguous_step_frames[]`、`ambiguous_elements[]`、`tracked_endpoint_cycles`、`endpoint_check`、`variable_cell`）以及逐行 `exchange_step`（首帧为 `null`）。`verdict` 取六值：`not_applicable`（< 2 帧）、`ambiguous_intermediate_step`、`step_reassignment_detected`、`physical_exchange_supported`、`endpoint_ambiguous_steps_consistent` 或 `no_exchange_detected`。`reassignment_events[]` 与 `ambiguous_step_frames[]` 各最多保留 64 项，标记 `at_segment_seam`。明确不提供任何物理时间推断或扩散系数拟合。

## 离子帧读取

`ionic-frames-1` 按离子步流式解析单个 `OUTCAR`（见 [ADR 0027](adr/0027-vasp-mlip-extxyz-export.md)），
拒绝拼接的多次运行（`frames_multiple_runs`）或缺失/冲突的 `NIONS`。顶层元数据记录
`vasp_version`、`vasp_version_status`（`observed_supported` / `unsupported` / `unrecognized` / `missing`）、
`species_verified`（要求序言 `VRHFIN` 与 `ions per type` 同序且总和等于 `NIONS`）、`frame_count`、
`dirty_frame_count`、`variable_cell`、`force_stress_valid`、`run_completed`、`truncated_final_step`、
`stress_unit="kbar"` 与 `stress_convention="vasp_outcar_raw_in_kB_xx_yy_zz_xy_yz_zx"`。

- 每帧保留 `frame_index`、`ionic_step`、`scf_steps`、`electronic_converged`（`EDIFF` → `true`、`NELM` → `false`、未知 → `null`）、
  `lattice_A`、`volume_A3`、三套独立能量（`free_energy_TOTEN_eV`、`energy_without_entropy_eV`、`energy_sigma_to_zero_eV`，不相互回退）、
  原始 `stress_kbar`（保留 VASP `in kB` 符号，不做 ASE/MACE 改号或单位换算）、共线 `total_magnetization_muB` 或 spinor 三分量
  `total_magnetization_vector_muB`、`number_of_electron`、`max_force_eV_per_A`、`rms_force_eV_per_A`、`force_valid`、`stress_valid`
  及封闭词表 `dirty_reasons`。
- `dirty_reasons` 取值：`force_stress_invalidated`、`force_block_overflow`、`force_atom_count_mismatch`、`force_block_missing`、
  `stress_overflow`、`energy_missing_or_overflow`、`electronic_not_converged`、`electronic_convergence_unknown`、
  `lattice_missing_or_invalid`、`species_unverified`。
- `include_sites=true` 时按最多 128 位点分块附加 `site_offset`、`site_indices`、`elements`（`species_verified=false` 时为 `null`）、
  `positions_cartesian_A`（Å）与 `forces_eV_per_A`（eV/Å）；`force_valid=false` 时两者保持 `null`。
  `stress_valid=false` 时 `stress_kbar` 保持 `null`。
- `vasp.read_ionic_frames` 是只读审计原语；受门禁 `extxyz` 清洗导出与 V2 清单回读见下文 [受门禁 `extxyz` 导出](#受门禁-extxyz-导出)（ADR 0027 增量 2）。

## 受门禁 `extxyz` 导出

`mlip.vasp_extxyz`（`format="extxyz"`）由 `data_export.export_extxyz` 生成，沿用 `manifest-last-no-replace-v1` 协议及 16 MiB 数据 / 192 KiB 清单限额（再受 `security.max_file_size_bytes` 约束）。

- V2 清单携带 `extxyz` 字段（`schema_version="extxyz-1.0"`、`source_layout_version="ionic-frames-1"`）：记录 `vasp_version` / `vasp_version_status`、选择参数（`start_frame`/`end_frame`/`last_selected_frame`/`stride`/`energy_quantity`/`energy_key`/`forces_key`/`stress_key`/`pbc`）、门禁阈值、固定单位（`A`、`eV/A`、`eV`、`eV/A^3`、`source_stress="kbar"`）、应力转换（`factor=-0.1 / 160.2176634`、`stress_eV_per_A3 = (-0.1 / 160.2176634) * stress_kbar`、对称行主序 3×3 展开）、`atom_count`/`species_elements`/`species_counts`、保留/剔除帧统计、`rejection_counts`、`kept_frames`、`rejected_frames` 与 `scientific_status`。
- `rejected_frames[].reasons` 封闭词表：`species_unverified`、`truncated_final_step`、`lattice_missing_or_invalid`、`energy_missing_or_overflow`、`energy_out_of_range`、`electronic_not_converged`、`electronic_convergence_unknown`、`force_stress_invalidated`、`forces_invalid`、`positions_missing`、`force_exceeds_max`、`stress_invalid_or_missing`、`magnetization_missing`、`magnetization_out_of_range`。
- `data_export.validate` 在核对大小与 SHA-256 的同一有界读取中严格解析 LF UTF-8 Extended XYZ，独立核验帧数、注释键（`Lattice`/`Properties`/`pbc`/`frame_index`/能量键及可选应力键/`ionic_step`/`total_magnetization_muB`）、元素顺序、能量（`rel/abs=1e-12`）、重算最大原子力范数（`rel=1e-9, abs=1e-12`）、对称 3×3 应力及全部声明门禁。

## 振动与热力学

`vibrations-1` 从 OUTCAR 单次运行读取 IBRION 5、6、7 或 8 的动力学矩阵模式表。
首表每个模式必须含同序的 N 个位置与非零整体位移向量。若文件另有除以质量平方根的副表，
核对模式数、各频率列和位置，只计首表一次。对 IBRION 5 可按显式 DOF 读取小于 3N 的
`reported_subspace`。有限差分中选择性位移按笛卡尔分量，不能直接套用松弛的直接坐标约束。
其余情况要求 `full_3N`，不从对称性减少的实际位移次数推断模式总数。

`mode_index` 从 1 开始。`kind` 为 `real` 或 `imaginary`。四个非负数
`frequency_THz`、`angular_frequency_rad_per_ps`、`wavenumber_cm_inverse`、
`energy_meV` 交叉检查，保留打印的零值。虚频能量是幅值。源文件的完整 SHA-256、
`vasp_version`、`ibrion`、`atom_count`、`imaginary_count`、`zero_energy_count`
和 `mass_divided_repeat` 随页给出。`completed` 只表示读到计时段。
`diagnostics` 的 `nelm_reached` 和 `unreliable_forces` 均阻断校正。

读者与两个校正结果的 `mass_evidence` 逐类记录 `ions_per_type`、实际用于投影的
`species_masses_u` 和来源 `source`。采用单独的运行 POMASS 汇总时来源为 `outcar_summary`。
无汇总时默认为 `unavailable`，质量和投影为空。`defaults_available` 只说明可识别一套候选默认质量。
`assume_default_masses=true` 时，若 NIONS 之前每个 TITEL 都与唯一的 POMASS/ZVAL 记录成对、
顺序及组数符合离子计数、无后续歧义或质量不兼容提示，才可用这些默认质量替代缺失汇总。
此时来源为 `assumed_potential_defaults`，结果带假设警告。已有运行汇总优先。

存在可用质量和每种原子的数目时，按质量平方根构造三平移和绕质心的转动基，正交化后
计算归一化位移向量在相应子空间投影的模平方。`translation_fraction` 只计平移，
`rigid_motion_fraction` 计平移及转动。缺质量时均为空。`rigid_motion` 提供总质量 u、
惯量张量 u Å²、转动秩、线性分子垂轴惯量或非线性分子的三个主惯量乘积。
排除刚性运动要求完整 3N、每个所选模式的相应投影 ≥0.99。全表在目标子空间的投影外积和
与单位阵之差的 Frobenius 范数及迹的绝对值都须 ≤0.05。投影只作筛查，不能证明几何已正确展开。

两条校正命令记录 `source_dataset_id`、温度 K、分压 Pa、`requested_exclusions` 和
`unresolved_mode_indices`。保留模式必须全部是非零实频。缺计时段、无保留模式、失败的
刚性校验、未解决的虚频或零能量都导致 `unknown`。候选反应坐标需指定非零虚频，
已识别的整体平移不能充当反应坐标。`transition_state_verified` 恒为 false。

- `harmonic-1` 以报告模式为范围。用打印的 meV 换算每个量子 ε（eV），x = ε/(kᵦT)。
  `vibrations` 含 ZPE = Σ ε/2、热激发能 Σ ε/(exp(x)−1)、二者之和 U、
  熵 S = kᵦΣ[x/(exp(x)−1)−ln(1−exp(−x))]、定容热容 kᵦΣ[x²exp(−x)/(1−exp(−x))²]、
  TS 和 F = U−TS。熵和热容单位为 eV/K，能量为 eV。0 K 取热激发、熵、热容为零的极限。
- `ideal-gas-rrho-1` 在振动项上加入单分子的理想气体平移、经典刚性转动和电子基态简并度 g。
  平移配分因子为 (2πmkᵦT/h²)^(3/2) kᵦT/p。令 B = 8π²kᵦT/h²、σ 为转动对称数，
  线性转动因子为 BI/σ，非线性为 √(πB³I₁I₂I₃)/σ。因子使用 SI 单位。
  `ideal_gas` 逐项列能量、pV = kᵦT、各熵及总熵。焓校正为 U + (5+r)kᵦT/2，r 为转动秩。
  `gibbs_correction_eV` 为焓校正减去 T 乘总熵，电子熵为 kᵦ ln g。

电子能、完整 Gibbs 能和溶剂校正缺失时均为 null。没有频率缩放、晶体声子态密度积分或隐式溶剂化。
可选可空参数 `low_frequency_cutoff_cm_inverse`（1–500 cm⁻¹，见 [ADR 0032](adr/0032-catalysis-ts-spin-free-energy.md)）
启用 Truhlar 低频熵底：仅在振动熵求和中使用 `max(εᵢ, ε_cut)` 替代低于阈值的正实频量子，保持 `zpe_eV`、
`thermal_vibrational_energy_eV`、`vibrational_internal_energy_eV`、`vibrational_heat_capacity_eV_per_K`
与 `vibrations` 原有七键不变，并在响应顶层报告 `low_frequency_cutoff_cm_inverse`、`low_frequency_treatment`、
`clamped_low_frequency_modes` 与 `unclamped_vibrational_entropy_eV_per_K`。零频与虚频仍严格阻断。见 [ADR 0019](adr/0019-vibration-thermochemistry.md)。

## 静态能量与催化分析

### 静态协议审计

`vasp.audit_static_terms` 的 `neutral-static-pbe-v1` 是独立审计。每项的 `input_index` 从 1 开始。
`terms` 按请求顺序返回规范相对目录、角色、版本、元素计数字典、物种序列摘要、晶格（Å）、
Γ 网格、按元素的势元数据、部分执行设置、收敛三轴、选定的每晶胞能量（eV）、来源及对齐状态。
每项的 `source_files` 记录本次读取的文件大小、角色、相对路径与 SHA-256。`conflicts` 和
`unknowns` 按固定 `code` 合并涉及的 `input_indices`。缺少证据时不估算电荷、能量或缺失原子。

| 检查 | 当前条件 |
|---|---|
| 版本及静态 | 单次 OUTCAR 运行，XML 和 OUTCAR 精确版本相同。复用 R1 的默认 PBE 证据，当前要求 6.4.3 或 6.5.0 分支。NSW=0、IBRION=−1、单离子步、OUTCAR 与 XML 均电子收敛、离子为 not_applicable、作业完成。已识别的 OUTCAR 警告和错误须先核查。 |
| 参数 | 复用 R1 的参数与来源一致性检查，另核对 INCAR 和 XML 回显、请求截断能和 XML 执行 ENMAX。要求显式 GGA=PE、ALGO=Normal，且已绑定解析的 INCAR 显式设 LHFCALC=false 或省略 LHFCALC 并配已绑定 XML 执行报告 LHFCALC=false，执行 IALGO=38、ISPIN=1、NUPDOWN=−1、ISMEAR=0、SIGMA>0 和自洽电荷。U、杂化、SOC、非共线、活动色散或偶极等分支不放行。 |
| 能量 | OUTCAR 与 XML 必须有末步一致的同定义能量，绝对容差 10⁻⁵ eV。存在 OSZICAR 时，F 或 E0 也须相符。无熵能量不从 OSZICAR 推断。 |
| 几何与采样 | POSCAR、XML 单步结构和存在的 CONTCAR 逐位点核对。晶格分量绝对容差 10⁻⁴ Å，按周期取模的分数坐标容差 10⁻⁴。同晶格、同组成的两个状态在去掉共同平移后若可按元素逐一重合，则视为重复。各周期项晶格和无平移 Γ 网格相同。孤立项只接受 1×1×1。网格声明与 XML 报告一致。 |
| 势与电子 | OUTCAR 的有序元素块、TITEL、ENMAX、ions per type、ZVAL 须与原子序列和 XML 势标题相容。每个元素只有一个连续组，按共有元素核对 PAW_PBE 标题、势 ENMAX 与价电子数。XML NELECT 与总中性价电子数差不超过 10⁻⁶，OUTCAR 最终电子数与 NELECT 差不超过 10⁻⁴。势身份仍是弱证据。 |

重复检查先按文件顺序消除整体平移，再以数量最少的元素为锚点，尝试其同元素配对和平移。
每个轴按周期取模，直接坐标残差不超过 10⁻⁴。每个目标位点只能使用一次。两种方向均核查，
任一方向能完整配对即报告 `geometry.repeated_state`。整组共用 250,000 次索引、位点和匹配边访问，
未能完成的配对标记 `geometry.match_limit` 并阻止能量组合。此检查不涵盖旋转、点群或晶胞基变换，
不改变轨迹和候选能垒的原始位点顺序。

`protocol_status` 为 `conditional` 时返回 partial，`inconsistent` 或 `unknown` 时返回 unknown。
审计中的原始能量观察供核查，不能据此推排名。角色由调用者声明，网格检查无法证明真空充分、
分子基态、表面覆盖度或采样收敛。势的 ENMAX 与 XML 中表示执行截断能的 ENMAX 含义不同。

### 催化静态协议 v2 与自旋审计（ADR 0032）

显式传入 `protocol="catalysis-static-pbe-v2"` 时，`neutral-static-pbe-v1` 保持不变，新协议在保留版本门禁、
单步收敛、电中性、势标题/价电子核对及严禁读取 `POTCAR`/`WAVECAR`/`CHG`/`CHGCAR`/`LOCPOT` 的前提下，受控扩展：

- **自旋与磁矩审计（`spin_audit`）**：支持共线 `ISPIN=2`（`NUPDOWN=-1` 或非负整数且与 OUTCAR 总磁矩差 ≤0.1 μB）、
  合法长度 `MAGMOM` 与从 `OUTCAR` 读出的共线原子投影磁矩（纳入同一组 TOCTOU 复核）。在 `spin_audit` 中报告
  `spin.fractional_isolated_moment`、`spin.total_moment_jump`、`spin.slab_moment_change`、
  `spin.transition_metal_moment_jump`、`spin.transition_metal_spin_flip` 及 `spin.site_moments_unavailable`/
  `spin.site_moments_corrupted` 诊断（默认阈值 `magnetization_jump_threshold_mub=0.5`）。
- **色散、偶极、展宽与算法**：支持 `IVDW` ∈ `{0, 10, 11, 12}`（全组一致，兼容 `<incar>` + `OUTCAR` 报告而省略 XML `<parameters>` 的行为）；
  `LDIPOL`/`IDIPOL`/`DIPOL`（周期项仅允许单轴 `1/2/3` 且全组一致，孤立项允许 `1/2/3/4`，`LDIPOL=F` 忽略 XML 默认占位 `[-100,-100,-100]`）；
  `ISMEAR` ∈ `{0, 1, 2}`（孤立项限 `0`，周期项间 `ISMEAR`/`SIGMA` 一致）；`ALGO` ∈ `{Normal, Fast, All, Damped}` 对应 `IALGO` ∈ `{38, 68, 58, 53}`。
- 仍拒绝带电体系、`LSOL`、`LUSE_VDW`、`EFIELD != 0`、`LDAU`、杂化、SOC/非共线与 `I_CONSTRAINED_M != 0`。

### NEB 路径读取（`vasp.read_neb`，`neb-1`）

`vasp.read_neb` 读取根 `INCAR`（必需整数 `IMAGES` 1–32）、可选根 `KPOINTS` 及 `00`..`{N+1:02d}` 下白名单文件
`POSCAR`/`CONTCAR`/`OUTCAR`/`OSZICAR`（强制拒绝符号链接、硬链接、256 MiB 组合超限及读前后 TOCTOU 变更，零接触
`POTCAR`/`WAVECAR`/`CHG`/`CHGCAR`/`LOCPOT`）。输出累积 MIC 反应坐标、各图像收敛/版本/能量/OSZICAR 交叉核对、
VTST（含 `NEB: tangent force, max. force` 与 VTST 4.2 `FORCES: max atom, RMS` 投影力行，版本 token 自动去除尾部 `,;`）与原生 `CHAIN + TOTAL` 受力（按 `vtst_neb > chain_total > total_force` 选取 `effective_max_force_eV_per_A`）及
`OSZICAR` `E16.8` 打印分辨率交叉核对和 `ISPIN=2` 相邻图像总磁矩突变 `spin_jumps`。`vasp.read_neb` 自身 `transition_state_verified` 恒为 `false`。

### 化学计量与能量定义

`catalysis-static-v1`（及 v2 下的 `catalysis-static-v2`）保留完整 `audit`。化学冲突在 `chemistry_conflicts`。组合有冲突为
`INVALID_FOR_STATED_PURPOSE`，证据缺失为 `NOT_YET_TRUSTED`，两者均不给派生差值。
通过时最高为 `partial / CONDITIONALLY_USABLE`。

- 吸附和反应以精确有理数文本 `coefficient` 表示每项系数。元素余量也为有理数文本。
  `balance` 分别列元素、周期晶胞和电子余量。前两者必须严格为零，电子余量绝对值不超过 10⁻⁶。
  `reaction_energy_eV` 为整条反应式的 ΣνᵢEᵢ，产物系数为正。不会自动约分整式或按原子归一化。
- 每晶胞吸附 n 个时，`adsorption_energy_eV_per_adsorbate` 为
  (E吸附态 − E洁净表面 − n×f×E参考)/n。用原子或完整分子时 f=1，用半个同核双原子分子时 f=1/2。
  负号表示相对指定参考能量降低。分子种类、磁态和完整性仍需人工核对。
- 候选能垒的三个周期项要求同序物种且候选不低于两端。`forward_barrier_eV` 为候选减初态，
  `reverse_barrier_eV` 为候选减末态，`reaction_energy_eV` 为末态减初态。
  未同时提供并核验收敛 CI-NEB 与唯一显著虚频时 `transition_state_verified` 为 `false`。
  同时联动 `neb_path` 与 `vibration_path`（几何一致、全部中间图像收敛、唯一显著虚频且无小虚频噪声或诊断告警）时，
  `saddle_verification_level` 为 `neb_and_unique_imaginary_verified`、`transition_state_verified=true`，同时保留弱势身份与 IRC 复核警告。
  `catalysis.barrier` 另报告 `spin_state_consistent`（非自旋体系为 `null`）。
- `catalysis.free_energy`（`catalysis-free-energy-v1`）返回 `thermal_terms`（含逐项 `zpe_eV`、`enthalpy_correction_eV`、
  `entropy_eV_per_K`、`TS_eV`、`free_energy_correction_eV`、`total_free_energy_eV` 与 `explicitly_omitted`）、
  `electronic_reaction_energy_eV`、`delta_zpe_eV`、`delta_enthalpy_correction_eV`、`delta_entropy_eV_per_K`、
  `delta_TS_eV`、`thermal_free_energy_correction_eV`、`reaction_enthalpy_eV` 与 `reaction_free_energy_eV`。
  `solvation_correction_eV` 恒为 `null`。任意项静态或热修正未决时全部反应增量保持 `null`。

## 科学数据表

`data_export.export_table` 把一个[公开命令及选择](API.md#科学数据表导出)映射成固定列。
CSV 第一行列名，缺失的可空格子为空，布尔值为 `True` 或 `False`。
JSON 1.0 只含 `schema_version`、`dataset_kind`、`columns`、`rows`。JSON 中缺失值为 null，
布尔、整数和数值分别校验。列数、物理含义、单位、来源类型及顺序按
[固定列定义](../src/dft_workbench/plugins/data_export/table_columns.py)核对。无空表、自由文本列或透传的原始文件片段。

| 清单 kind | 每行的含义 | 独立回读能核对的关系 |
|---|---|---|
| `table.structure` | 一个有序位点，元素、分数坐标、笛卡尔坐标（Å）、可移动标记 | 晶格乘积、顺序及是否有声明。无标记为 null |
| `table.relaxation` | 一个同序位点，末胞内位移（Å）、像、初末标记和固定轴分数变化 | 范数、最大值、RMS、体积变化、超容差及歧义计数 |
| `table.xdatcar` | 一个保存帧的一个所选位点，分数坐标与该帧的三条晶格向量（Å） | 从每块最多 128 位点展开。检查选择次序、编号、晶格、元素与逐帧覆盖 |
| `table.trajectory` | 一个连续保存帧的步长统计、累计平均路程（Å）、均方位移（Å²）和可选位点对 | 首帧无步长，均方位移从 0 起。检查路程、镜像、变胞或歧义后的空值及末值 |
| `table.bader` | 一个原表积分，保留来源单位和舍入界 | 十进制求和、真空项和积分平衡。缺失真空项时保留未验证状态 |
| `table.bader_sites` | 已通过几何核对的一个有序积分、位置误差（Å）、体积（Å³） | 声明与源角色、位置和体积界、积分余量。密度来源仍未核实 |
| `table.vibrations` | 一个原表模式的类别、频率、角频率、波数和能量幅值，另有可空投影 | 模式次序及总数、虚频和零值计数、打印精度内的换算及质量来源 |
| `table.qe_cycles` | 一个自洽轮次的标记总能、电子证据、标量能级、力和压力摘要 | 轮次、总步数、末轮电子状态、Ry/eV 和 kbar/GPa 换算 |
| `table.qe_iterations` | 一个电子步的能量估计或标记总能、精度和磁矩 | 每轮从 1 重编号，`lt` 表示小于、`eq` 表示等于。标量与向量磁矩分开 |
| `table.qe_forces` | 指定轮次的一个原子，力的三分量和范数 | 位点顺序、Ry/bohr 与 eV/Å 换算、最大值、RMS 和原文总范数一致性标志 |

表清单为严格 V2。除[公共字段](#6-datasetmanifest)和[发布记录](API.md#dataset-export-publication)外，
仅使用 `table`，与电子分析字段 `analysis` 互斥。`parser_name` 是 `vasp` 或 `qe`，插件协议版本为 `0.1.0`。
`table` 中保存小写表名 `dataset`、公共 `command`、`layout_version`、原页 `dataset_id`、
页记录总数 `source_rows`、展开行数 `row_count`、原科学状态 `scientific_status`、显式 `selection`、
按种类限定的 `facts` 和 `binding_sha256`。缺省选择按[接口默认值](API.md#科学数据表导出)解释。
仅 XDATCAR 的块数与行数可不同。来源必须来自同一相对目录，布局、角色与文件名由表种类和选择决定。

绑定摘要对去掉自身摘要的表对象、顺序来源数组、警告数组组成的三元素数组计算 SHA-256，
随后按行更新同一个摘要，每行前加一个 LF。各段使用 UTF-8、键排序、无额外空格、不转义非 ASCII
字符的有限数 JSON，行按固定类型规范化。实现见[证据定义](../src/dft_workbench/plugins/data_export/table_contract.py)。
此摘要可公开重算。选择真实性和归档身份仍需可信外部记录。

规范行缓冲及序列化文件各不超过 16 MiB，清单不超过 192 KiB，各自再取配置上限，最多 50,000 行。
`validate` 的 `data.status` 保留清单科学状态。文件一致时可同时返回 `status=ok`、`data.verified=true`
和 `data.status=partial`。清单不合法时拒绝，数据与清单不一致时返回 `partial` 和 `verified=false`。
只核对已发布的信息，不从文件重建未导出的向量、电子设置、物理时间、价电子参考或热力学结论。

## 6. DatasetManifest

数据导出 Manifest 至少包含：

- `schema_version`, `workbench_version`
- `plugin_name`, `plugin_version`
- `parser_name`, `parser_version`
- `created_at`
- `dataset_kind`, `status`
- `columns[]`（name/unit/physical_meaning/source_type）
- `source_files[]`（relative_path/role/size_bytes/sha256）
- `assumptions[]`, `warnings[]`
- `output_files[]`（relative_path/size_bytes/sha256）

## 7. 主要模型

`Workspace`、`Calculation`、`Structure`、`CalculationParameters`、`EnergyRecord`、
`ConvergenceAssessment`、`DataSeries`、`AnalysisResult`、`DatasetManifest`、
`SourceFile` 定义在 `src/dft_workbench/core/models.py`，使用 Pydantic v2
`extra="forbid"` 的严格模型。

## 7.1 P0 导出数据

`data_export.export` 当前支持三个 P0 数据集：

| dataset_kind | 列 |
|---|---|
| `vasp.ionic_energy` | `ionic_step`, `free_energy_TOTEN_eV` |
| `vasp.scf_energy` | `ionic_step`, `scf_step`, `energy_eV` |
| `vasp.force_summary` | `block`, `max_force_eV_per_A`, `rms_force_eV_per_A`, `atom_count` |

CSV 使用 UTF-8、首行表头；JSON 为 `{schema_version, dataset_kind, columns, rows}`。
每个数据文件旁生成 `<文件名>.manifest.json`，其中 `output_files` 记录数据文件的
相对路径、大小和 SHA256。导出在返回成功前回读数据文件并与内存中的行逐值比较。
回读失败返回 `EXPORT_VERIFICATION_FAILED`。
上游 `vasp.extract_series` 返回 `FILE_UNREADABLE` 时，导出传播该错误并在发布前失败，
不创建最终数据文件或 manifest。OSZICAR 缺失/读取时消失或可读但没有记录，仍遵循
序列的无记录语义：SCF 保持 unknown/null，ionic energy 继续回退到 OUTCAR、再到 `vasprun.xml`。

数据 JSON 文件仍使用 schema `1.0`；新 manifest 使用独立的 schema `2.0`，并包含
服务生成的 `operation_id`、固定 `manifest-last-no-replace-v1` 协议、`committed`
状态和 staged numeric readback 摘要。`staged_numeric_readback` 记录格式、列顺序、行数、
回读容差、字节数与 SHA256；manifest 输出项必须指向相邻数据文件且摘要相同。
发布顺序为：独占 staging、flush/fsync/close、逐值回读、同卷 no-replace 发布数据、
再次读取最终数据，最后 no-replace 发布 manifest。manifest 发布是 commit 点；两个文件
之间不具备原子性，进程终止可能留下 data-only 文件与 recovery JSONL。失败不会自动
删除任一最终文件；仅在对象身份和内容仍匹配本次记录时清理 staging。

`data_export.validate` 对缺少 `schema_version` 或精确 `1.0` 的旧 manifest 使用
V1 结构和 hash 检查，并标记 `publication_state=legacy_untracked`，不伪造事务记录或
改写旧文件。精确 `2.0` 使用严格 V2 模型并重新核对相对路径、文件大小/hash、数据列、
行数和有限数值；其他版本拒绝。`verified` 只表示本次持久化关系检查通过，不表示
科研或视觉接受，也不代表多文件原子性或断电持久性。
V2 的格式由 manifest `format` 字段声明，验证不从调用者选择的 `output_path` 后缀推断格式。
V2 的 `output_files[].relative_path` 使用正斜杠，须与守卫解析出的 manifest 所在位置相邻。
调用 `validate` 时，`manifest_path` 可用正斜杠或 Windows 反斜杠。仅支持 V1 的旧读取器会拒绝 V2 manifest。

`data_export.validate` 的 `verified=true` 表示对应版本的持久化检查通过。
V1 检查文件存在、大小和 SHA-256，V2 同时检查上述数据关系。V1 单个目标超出 `security.max_file_size_bytes` 时，该项 `ok=false`、`reason=file_too_large`，整体验证为 `partial`、`verified=false`。
原 manifest 的 `status=partial` 保留在结果数据中，可与 `verified=true` 共存。

## 8. 错误码

错误码在 `src/dft_workbench/core/errors.py` 集中定义，例如：

`CONFIG_INVALID`、`PLUGIN_MANIFEST_INVALID`、`PLUGIN_API_INCOMPATIBLE`、
`PLUGIN_DEPENDENCY_MISSING`、`COMMAND_DUPLICATE`、`COMMAND_OWNERSHIP_VIOLATION`、
`TOOL_NOT_EXPOSED`、`ARGUMENT_INVALID`、`WORKSPACE_NOT_FOUND`、`WORKSPACE_EXISTS`、
`PATH_OUTSIDE_WORKSPACE`、`PATH_SYMLINK_DENIED`、`FILE_TOO_LARGE`、`FILE_UNREADABLE`、`OUTPUT_EXISTS`、
`CALCULATION_INVALID`、`EXPORT_MANIFEST_INVALID`、`EXPORT_VERIFICATION_FAILED`、
`INTERNAL_ERROR`。

错误码是公开契约，重命名需要 ADR。
`ARGUMENT_INVALID` 也包括声明为 `number` 的参数及其数组 item 收到 NaN 或正负无穷；
这类错误不回显提交值。该输入约束不改变 `ResultEnvelope` 字段或 schema version。

## Sumo 绘图增量（2026-11-10）

`sumo.plot` 返回 `run_id`、相对 `manifest_path`、输出文件列表、`verified`、
`science` 和 `visual_reviewed=false`。manifest 使用 `kind=sumo.plot`、schema 1.0，
记录后端版本、源/输出 SHA256、单位、能量零点公式、路径、胞折叠及警告。
`bands.csv` 保存 Sumo 分支端点与实际绘图能量；`dos.csv` 为能量与总/元素/轨道 DOS。
数值列全部有限，CSV 回读与绘图 artist 数组核对；默认能量为 `E_XML - E_F(SCF XML)`。
`sumo.validate` 不重跑物理计算，只校验文件与记录的数值证据。

新增稳定错误码：`PLOT_BACKEND_UNAVAILABLE`（缺依赖/无法启动）、
`PLOT_BACKEND_FAILED`（后端执行失败）、`PLOT_TIMEOUT`（超时）、
`PLOT_VERIFICATION_FAILED`（文件或数值校验失败）、`PLOT_MANIFEST_INVALID`（非法 manifest）。
输入/科学范围不满足继续使用 `ARGUMENT_INVALID` / `CALCULATION_INVALID`。

## Sumo fixed operations (2026-11-13)

`sumo.bandplot`, `sumo.dosplot`, `sumo.phonon_bandplot`, `sumo.optplot`,
`sumo.bandstats`, and `sumo.kgen` return a relative `manifest_path`, new `run_id`,
output paths and separate verification fields. `sumo.capabilities` returns the
installed function signatures, per-parameter disposition, supported input codes,
backend availability and evidence limits without inspecting calculation data.

Typed-operation manifests use `schema_version="2.0"` and `kind="sumo.operation"`.
They record the operation, exact declared parameters, resolved API/units, Sumo and
dependency versions, source relative paths/roles/sizes/SHA256/snapshot SHA256,
input completeness, and output relative paths/sizes/SHA256. The fixed validation
file records file/numeric readback; `scientific_status="not_assessed"` and
`visual_reviewed=false` (plots) or null (non-figures) remain distinct from
`verified=true`. A successful readback does not establish physical correctness.

The `kpoints_opt` source-file role identifies the exact optional path companion
staged for a VASP XML. The band worker checks the separate path coordinates,
spin channels and eigenvalue grid before use. For a gzip companion, `sha256`
identifies the archive and `snapshot_sha256` identifies the expanded input.
Orbital weights for a separate path come from `projected_kpoints_opt` in
the same XML recorded by the band source. The validator checks its spin,
k-point, band and ion dimensions and the declared resolved orbital columns.

When a single independent path uses the validated path Fermi observation,
`analysis.json` and `resolved_parameters` carry `band_edge_reference`.
The fields are `source="vasprun.xml:kpoints_opt_dos_fermi"`, `value_eV`,
`primary_fermi_eV` and `occupied_bands_per_spin`. The spin keys are `up`
for a single channel or `up` and `down` for collinear spin. Both Fermi
values retain their absolute XML units. The sampled gap and fits use the same
path bands. Readback checks both reference records for agreement, requires a
positive sampled gap and checks each fit against its spin's occupied-band count.

In a typed `bandplot` with `dos_file`, `plot_data.json` records axis 0 as
`electronic_band` and axis 1 as `electronic_dos`. Both panels use the same vertical
energy axis in eV. The band panel has `units.distance="1/angstrom"` for x, and
the DOS panel has `units.density="states/eV/cell"` for x.

For VASP SOC and noncollinear projected bands with a single channel, the
`channel.spin="up"` field in the plot data uses the backend spinor label.
Projected weights are summed over spinor components. The manifest and result
include a warning describing that interpretation.

`sumo.validate` dispatches by manifest kind: it accepts legacy schema 1.0
`sumo.plot` manifests and typed-operation schema 2.0 manifests. It verifies files
and recorded numeric evidence without rerunning Sumo. For the spin/SOC/hybrid legacy
route, the schema 1.0 wrapper also records component schema 2.0 manifests; both the
wrapper copies and component runs must verify.

## 知识库增量（2026-11-10）

### 规范化文件

```text
security.output_root/knowledge/
  raw/<document_id>/<content_sha256 前 16 位>/content.<ext>   只读原件，旧布局用 revision_id
  normalized/<document_id>/<revision_id>/
    manifest.json                                 来源、哈希、解析器/分段/分词版本、适用性、警告
    document.txt                                  可重建的规范化正文（char offset 基准）
    chunks.jsonl                                  每行一个段落：chunk_id/ordinal/heading/section_path/text/char_start/char_end/page/sha256
  generations/<generation_id>/{knowledge.sqlite,build.json}
  staging/                                        构建中，发布前校验
  active.json                                     当前代次指针（schema 1.0，独立于数据库 schema）
  jobs/、reports/、state/tombstones.json、state/current.json
```

`manifest.json` 记录 `content_sha256`、`document_text_sha256`、`parser`、`chunker`、
`tokenizer`（`cjk-seg-v1`）、`version_status`（`verified|declared|unknown`）、
`versions`、`version_evidence`、`topics`、`parameters`、`access`、`redistribution`。
`revision_id` 使用 document_id、原始内容哈希、完整 pipeline policy 和最终规范化正文哈希（见下式）；`chunk_id` 由
`revision_id + ordinal + 段落正文` 哈希决定，内容不变则稳定。

### SQLite（数据库 schema 1.2）

| 表 | 关键字段 | 说明 |
|---|---|---|
| `documents` | document_id、collection_id、kind、title、access、redistribution | 文档级身份 |
| `revisions` | revision_id、content_sha256、text_sha256、pipeline_fingerprint、doc_status、is_current、version_status、versions、extraction_summary | 不可变修订、流水线身份与当前修订标记 |
| `chunks` | chunk_id、revision_id、body、search_text、char_start/end、page、extraction | 段落、定位与提取方式 |
| `chunk_parameters` | chunk_id、name | 参数精确匹配 |
| `chunks_fts` | search_text（contentless FTS5） | BM25 检索，不重复保存正文 |
| `meta` | schema_version、generation_id、index_revision、strategy_version、catalog_fingerprint | 代次与构建信息 |

`revision_id = hash(document_id + 原始内容哈希 + 完整提取策略 + 最终规范化正文哈希)`。
策略包含解析器/分段/分词版本、`pdf_max_pages`、OCR 开关、DPI、最小原文字符数、OCR 页数、
逐页字符上限、渲染像素上限，以及经 probe 核对的**实际** OCR engine/runtime/config/model
哈希。因此改页限/字符限/模型，或同一来源首次 OCR 失败、下一次成功，都会得到新的修订，
而不是把旧 `chunk_id` 指向新正文。发布后的 `document.txt`/`chunks.jsonl`/manifest 不接受
覆盖；`--force` 只重读来源，同 id 且正文哈希一致时返回 unchanged，不一致则拒绝。

### 可选 MinerU PDF 修订（schema 兼容扩展）

`pdf_backend = "mineru"` 只改变显式选择时 PDF 的提取。默认 `native` 后端、所有非 PDF
格式和已发布修订的 manifest/pipeline 字段与修订身份保持不变；即使配置了 MinerU（含
`ocr_enabled=true`），非 PDF 的 legacy `ocr_identity_status/sha` 仍来自按需共用的原 OCR
身份，不会变成 `disabled`。MinerU PDF 复用同一 manifest schema，并增加：

- `pipeline.policy` 为 `mineru-1.0.0`；`pipeline.mineru` 记录 `engine`（`mineru`）、
  实际 `engine_version`/`python_version`/`dependencies`/`config`、`identity_status`/
  `identity_sha`/`model_status`、实际 `models[]`（相对路径、SHA256、字节数；OCR 关闭时
  为空）、`chunker="page-bound-1.0.0"`、`page_boundaries=true`、
  `tiers={"native":["flash","txt"],"ocr":["basic","ocr"]}`、`image_analysis=false`，以及
  进入正文的页/OCR 页/逐页字符/像素限额，以及固定的 `ocr_dpi=200`。这些值同时进入
  `pipeline.fingerprint`。MinerU 的顶层和嵌套 `ocr_dpi` 均记录 200。
  该分支顶层 `ocr_identity_status/sha` 固定为 `"disabled"`；权威身份在
  `pipeline.mineru`，不能据此把 MinerU PDF 当成 legacy OCR 结果。
- `extraction.mineru` 记录同一身份/模型就绪状态、`page_count`、`pages_processed`、
  `page_range`、`ocr_attempted`/`ocr_ok`/`ocr_error`（固定枚举）、`skipped_blocks` 和
  `complex_inline_spans`。`extraction.pages[]` 的 `page` 为原始 `page_idx+1`，
  `method` 仍为 `native|ocr|native+ocr|none`，`engine` 为 `native` 或 `mineru`，
  `confidence` 为 null。图片、表格、公式、代码等复杂块不产生正文，只计数并告警。
- `chunks.jsonl` 与 SQLite 的 `chunks.page` 使用同一 one-based 原始页码；
  `page-bound-1.0.0` 不跨物理页累积段落，也不做跨页的末尾短块合并，因此
  `location.page` 总是实际提供该文本的页面。MinerU 修订仍使用相同的
  `revision_id`/`chunk_id` 公式。
- probe 时的模型就绪状态记录在 `model_status`，OCR 前复查失败则记录在 `ocr_error`。
  模型缺失或不匹配时仍可发布仅原生文本的修订，并附明确警告。整篇无可用文本时分别返回
  `KNOWLEDGE_OCR_UNAVAILABLE` 或 `KNOWLEDGE_OCR_MODEL_MISMATCH`。引擎/Python/依赖不匹配、
  probe 不可用或作业隔离初始化失败返回 `KNOWLEDGE_PDF_UNAVAILABLE`。失败不发布
  修订、不替换 `current`/`active`，历史引用仍可读，也不回退旧 OCR。

搜索只返回 `doc_status='active' AND is_current=1` 的修订；被撤回文档保留 tombstone 状态，
`read` 返回 `KNOWLEDGE_REVISION_UNAVAILABLE`，不替换为“相近段落”。目录中
`withdrawn = true` 与本地 tombstone 状态都会使文档退出检索。

### 工具返回

`knowledge.search` 的 `data` 至少包含：`query_id`、`generation_id`、`index_revision`、
`normalized_query`、`terms{ascii,cjk,parameters,expansion_used}`、`match_mode`、
`hits[]`（`chunk_id`、`document_id`、`revision_id`、`title`、`snippet`、`location`
（`char_start/char_end/page/url/local_path`）、`applies_to`、`score{bm25,parameter_hits}`、
`effective_version_status`、`extraction`、`warnings`）、`next_cursor`、`candidate_count`、`truncated`、`warnings`。

`match_mode` 可为 `all_terms`、`relaxed_or`、`expanded`、`term_coverage` 或 `none`。`term_coverage` 表示英文问题只得到满足词项覆盖要求的候选，须看警告并复核引用。它与来源版本的 `partial` 独立。检索游标版本 4，旧游标需要从第一页重新查询。分词和修订身份不变，细则见 [匹配与扩展](KNOWLEDGE.md#7-中文与解析策略)。

`extraction.method` 为 `ocr`、`native+ocr` 或 `mixed` 时，search/read 都会附加“OCR 文本，
公式/下标/符号/数字可能误读”的警告；该警告与来源版本状态相互独立。

`knowledge.read` 返回 `text`、`offset`、`max_chars`、`truncated`、`next_offset`、
`citation{revision_id,content_sha256,fetched_at,reviewed_at,parser,url,local_path}`、
`applies_to`、`catalog_metadata`、`extraction`、`stale` 和警告。默认 6000 字符，单次最多 16000 字符。

`citation`/来源/`applies_to` 从该修订 immutable manifest 读取；`catalog_metadata` 单列当前目录的 source_id/source_type/reviewed_at/适用性，不覆盖历史引用；顶层 title 是当前目录的显示标题。
`state/current.json` schema 1.0 为 `{schema_version, documents:{document_id:{revision_id,observed_at}}}`，记录最近成功观测；首次 fetched_at 留在不可变 manifest。legacy 基线与失败 orphan 处理见 [KNOWLEDGE](KNOWLEDGE.md)。
实时 catalog+tombstone deny 同样作用于历史 fallback，撤回先 deny 后重建，恢复先发布后解除 deny。`source_type` 过滤使用当前目录。`target_version` 过滤检查目录和 immutable manifest，任一明确不兼容即排除。`effective_version_status` 取引用修订与当前目录中较弱的状态（`unknown`、`declared`、`verified`），未指定目标版本时为 null。返回页含 `unknown` 时结果为 `partial`。

### 知识库完整性报告

受信本地 `knowledge.verify` 完成时顶层 `status=ok`。`data.ok` 表示全部检查通过。仅专用 CLI `knowledge verify` 对完成但未通过的报告退出 1。报告在 `knowledge/reports/verify-<uuid>.json` 独占保存，文件另附 `run_id` 与 `report_path`。

| 字段 | 含义 |
|---|---|
| `generation_id`、`index_revision`、`db_relative_path`、`counts` | 对应活动指针与受检数据库，计数含 documents、revisions 和 chunks。当前 `catalog_documents` 另列 |
| `integrity`、`fts_integrity` | 私有快照上的 SQLite、FTS5 完整性检查，还核对外键及片段与 FTS 行号覆盖 |
| `raw_snapshots_checked` | 实际完成哈希读取的修订数，另核对原始大小、预期路径和清单身份 |
| `normalized_revisions_checked`、`legacy_revisions` | 打开规范化修订材料后进入内容核验的数量，其中旧版按修订号存原件的数量单列。现行规则重算修订号，旧规则仅核对可用的清单与索引证据 |
| `chunk_locations_checked` | 逐条配对检查的片段数，含次序、编号、散列、文字、字符范围、标题、节路径、页码和提取信息。`chunk_locations_sampled` 作为兼容字段返回相同计数，历史报告仍是抽样值 |
| `failure_counts` | 按 raw、normalized、chunk_location 统计问题数，同一修订可有多个问题。无法配对的后续片段按计数不一致记一次 |
| `raw_failures`、`normalized_failures`、`chunk_location_failures` | 每组至多 `failure_limit_per_group`（100）项，仅返回修订号、可用的片段号和固定描述 |
| `verified_at` | 完成核验的 UTC 时间 |

未发布索引返回 `KNOWLEDGE_INDEX_UNAVAILABLE`。指针与索引身份不符、数据库损坏或临时副本不可用时返回 `KNOWLEDGE_SCHEMA_INVALID`。校验末尾复查活动指针，观察到切换时返回 `KNOWLEDGE_INDEX_BUSY`。不同文件的读取及报告保存并非一个原子事务。

### Knowledge benchmark report（metric v2.0）

`knowledge.bench` 是本地维护报告，不是模型工具。质量对象记录 `metric_version`、`cutoff_k`、queries、A/N/U、`scored_queries`、`unscored_queries` 和 `execution_errors`；组分母在查询前固定，预期搜索失败保留原组并计错误。主指标为 answerable-only `mrr_at_k_answerable` 和 `hit_at_k_answerable`；`mrr_answerable` 是标注相同 cutoff 的兼容别名。`hit_at_5_answerable` 与 `recall_at_5_answerable_deprecated` 只在 k=5 有值，其他 cutoff 为 null；A=0 时所有 answerable 指标/别名为 null，N=0 时 `no_answer_accuracy` 为 null。N/U 行的 RR/Hit 为 null；Hit 按返回 chunk 位置，不去重。

报告身份绑定查询文件原始 SHA256、有效标签 SHA256、catalog fingerprint、generation/index revision/revision 集合 hash、有效 vocabulary、chunker/ranking policy、Workbench 源码/包版本和环境。`identity.run_state` 另记录本次使用的活动索引身份与有效撤回集合：tombstone 文件状态区分 `missing` 和 `present`，并记录持久 deny 数量、合并 catalog withdrawn 后的有效 deny 数量及按文档 ID 排序规范化后的 SHA256；撤回原因和 ID 正文不进入报告。`invalid_or_unreadable` 时 hash/计数为 null 并给出固定原因，run 以 `KNOWLEDGE_SCHEMA_INVALID` 失败，不把它当作空状态；检查时已观察到变化记为 `changed`，hash/计数仍为 null，并以 `KNOWLEDGE_INDEX_BUSY` 失败。catalog、active 指针和 tombstone 分时读取，不构成跨文件原子快照。bench 在开始、每次质量/延迟搜索（包括预期错误）之后及完整报告写入前检查 catalog、generation/index revision 和有效撤回身份；最后检查与报告写入之间仍有窗口。身份变化保留 failed run。索引身份稳定时，预期搜索错误仍按原 A/N/U 分母计数。

身份检查失败的报告另含每次调用独立的 `failure_observation`：`phase` 为 `identity`、`quality`、`latency` 或 `report`，并记录实际 `status`、固定 `comparison`、`error_code`、`reason` 和停止时安全 `run_state`；初始 `identity` 不被覆盖。采集期间变化或不可读时撤回 hash/计数为 null；若新状态已稳定但与初始身份不同，`status` 为 `verified`、`comparison` 为 `differs_from_initial_identity`，保留该次实际安全 hash/计数。无法取得新观测时状态为 `unavailable`，相关值为 null 并带固定原因。普通 evaluator 错误不继承此前 run 的观测；字段不含异常文本、traceback、路径、撤回原因或正文。

若 quality 或 latency 的 search 响应 generation/index revision 与初始索引身份不同，观测使用 `source="search_response"`、实际 `phase`、`status="mismatch"`、`comparison="differs_from_initial_identity"` 及 `search_response_identity={generation_id,index_revision}`，错误码固定为 `KNOWLEDGE_INDEX_BUSY`。记录的是该阶段聚合身份集合排序后的第一个差异组合（`selection="first_sorted_mismatch"`），不表示某条具体查询或时间点；`run_state=null` 且 `runtime_state_observation="not_observed"`，不得将响应身份写作完整文件状态。非法/不安全的响应字段以 null 和固定原因记录。quality mismatch 会在进入 latency 前停止并保留 `partial_quality`；latency mismatch 保留已完成的 quality/latency partial。

无法读取的其他身份字段为 null 并给出原因。每次 run 使用 UUID 报告路径和 exclusive create；已存在报告不会被覆盖。bench/verify 的报告目录创建、编码/序列化、路径守卫或独占写入失败统一返回 `KNOWLEDGE_SCHEMA_INVALID`，不回显底层路径或异常；未预期 evaluator 错误仍写 failed 记录并重新抛出。旧 metric v1 报告保持原字节和 hash，不与 v2 分数直接比较；合成容量数据与质量指标分离并使用 run-scoped 临时路径。

### 新增错误码

| 码 | 含义 | envelope |
|---|---|---|
| `KNOWLEDGE_INDEX_UNAVAILABLE` | 没有可用的已发布索引，或索引文件缺失 | `error` |
| `KNOWLEDGE_INDEX_BUSY` | 另一个维护写入者持有锁 | `error` |
| `KNOWLEDGE_REVISION_UNAVAILABLE` | chunk_id 不存在，或修订已撤回 | `error`（当前 Runtime 映射） |
| `KNOWLEDGE_QUERY_INVALID` | 查询/集合/游标不合法，或查询无有效词项 | `invalid` |
| `KNOWLEDGE_CATALOG_INVALID` | 目录/术语表不合法或不可读 | `error` |
| `KNOWLEDGE_FETCH_FAILED` | 已登记来源无法获取 | `error` |
| `KNOWLEDGE_PARSE_FAILED` | 正文无法解析或没有可索引文本 | `error` |
| `KNOWLEDGE_SCHEMA_INVALID` | 索引/代次/指针结构损坏或构建校验失败 | `error` |
| `KNOWLEDGE_PDF_UNAVAILABLE` | 未配置 PDF 后端或后端超时/缺失 | `error` |
| `KNOWLEDGE_OCR_UNAVAILABLE` | 需要 OCR 但未启用、未配置后端/模型，或扫描页无可用文字 | `error` |
| `KNOWLEDGE_OCR_MODEL_MISMATCH` | 实际 engine/runtime/config/model 哈希与登记 manifest 不符 | `error` |
| `KNOWLEDGE_OCR_FAILED` | OCR worker 返回不可用结果（逐页失败会降级为警告） | `error` |

无命中是 `ok + hits=[]`，不是解析失败；只有 `target_version` 下存在 unknown 证据时
search 返回 `partial`，并提示这类证据对请求的 `target_version` 仍待确认。

2026-11-14 文档核对：unavailable/tombstoned 在 `errors[].details.status`，不替代顶层 envelope status。错误到 invalid/error 的唯一映射是 `core/errors.py::INVALID_ERROR_CODES`；此处修正原文，不改变代码/API。完整调用入口和错误语义见 [API](API.md)。

## VASP 作业与 Slurm 观测

本机 `dftw --json compute check PROFILE [INPUT_SET]` 返回 `profile_id`、`input_set_id`、`ok` 和 `checks`。省略 `INPUT_SET` 时，`input_set_id` 为 `null`，`checks` 包含基础站点字段（默认九项；配置 `env_setup_script` 时增加 `env_setup_script`；`mpi_launcher="mpirun"` 时将 `srun` 替换为 `mpirun`；`accounting_mode="scontrol_marker"` 时将 `accounting_query` 替换为 `scontrol`）。提供 `INPUT_SET` 时，结果包含输入集合别名，并增加 `input_dir`、`INCAR`、`POSCAR`、`KPOINTS` 和 `POTCAR` 五项。站点及输入目录检查的状态取 `ok` 或 `failed`。输入目录检查失败时，四个输入文件项均为 `skipped`，其余情况取 `ok` 或 `failed`。所有返回项均为 `ok` 时整体 `ok=true`。[检查项定义](COMPUTE_JOBS.md)

`compute.toml` 支持四个向后兼容的可选运行环境字段（[ADR 0031](adr/0031-slurm-site-runtime-adaptation.md)）：`mpi_launcher`（`"srun"` 默认 / `"mpirun"`）、`env_setup_script`（规范远端绝对路径或 `null`）、`stack_limit`（`"unlimited"` 或 `8192..67108864` 整数 KiB 或 `null`）与 `accounting_mode`（`"sacct"` 默认 / `"scontrol_marker"`）。`profile_snapshot` 与 `derived_profile_snapshot` 仅在这四项偏离默认值时写入快照字典，使既有默认站点的 `config_digest` 与 `derived_config_digest` 保持逐字节不变。`scontrol_marker` 模式下，作业脚本以原子替换写入 4 行 `dftw.exit` 标记（`DFTW-SLURM-EXIT-1`、`run_id=`、`job_id=`、`exit_code=<rc>:0`），严格校验后方可作为 `source=marker` 终态依据。

`run_id` 是 32 位小写十六进制本地作业标识，贯穿计划、批准、提交、观测和结果清单。计划绑定站点与输入别名、配置摘要、脚本 SHA-256、资源和固定的 `result_files`。基础计划和结果清单使用 schema `1.0`，文件范围为七个基础文件。DOS 计划和结果清单使用 schema `2.0`，在基础文件后追加 `DOSCAR`。`band` 计划和结果清单使用 schema `3.0`，追加 `EIGENVAL` 与 `PROCAR`，共九个固定文件。派生输入批量计划与结果清单使用 schema `4.0`（[ADR 0029](adr/0029-controlled-derived-input-generation.md) 增量 2）：显式记录 `result_set`（`basic|dos|band`），在 `ComputePlan` 中绑定 `derived_input`（`DerivedPlanBinding`：`workspace_id`、`task_name`、`case_id`、`spec_sha256`、`workflow_manifest_sha256`、`input_manifest_relative_path`、`input_manifest_sha256`、`potcar_library_id`、`ordered_potcar_sequence`、`incar_sha256`、`poscar_sha256`、`kpoints_sha256`），并使用 `derived_config_digest` 绑定 `potcar_libraries` 路径；回执与 schema `4.0` `ResultManifest` 可附带仅含元数据的 `potcar_metadata`（`potcar_sha256` 与逐段 `alias`/`sha256`/`enmax`/`titel`/`vrhfin`）。EIGENVAL/PROCAR 沿用每文件 512 MiB 限制，并同时受站点取回总量上限约束。旧版基础计划、批准和结果清单可继续使用。MPI 进程数为总数，线程按每个进程计，内存单位为每节点 MiB，时间单位为分钟。

提交回执包含 Slurm 作业号和可选集群标识。刷新状态时使用已保存的回执，以调度器观测、退出码与观测时间表示作业进度。回执缺失或观测不确定时保留待核实状态。

### 跨站改派谱系（ADR 0033）

`dftw compute reassign` 为新作业生成独立 `plan.json`（保留原计划字节不变），仅在改派生成的计划中写入可选字段 `reassigned_from`（`ReassignmentLineage`；非改派 schema `1.0`–`4.0` 计划省略该键，字节与 `plan_sha256` 保持 100% 不变）：

| 字段 | 含义 |
|---|---|
| `source_run_id`、`source_profile_id`、`source_input_set_id`、`source_plan_sha256` | 冻结源计划的身份与计划摘要；`source_run_id` 必须不同于新 `run_id` |
| `source_state`、`source_slurm_state`、`source_exit_code` | 改派时刻本机账本记录的源作业状态（不含 `completed`） |
| `allow_active_source` | 若源作业处于 `submitting`/`submitted`/`queued`/`running`/`unknown` 并显式传入 `--allow-active-source`，记为 `true` |
| `site_checked`、`potcar_checked` | 是否在生成计划前通过目标站点只读 `--check-site` 或 schema `4.0` `--check-potcar` |
| `reassigned_at` | 带 UTC 偏移的 ISO 8601 时间戳 |

- **本机私有账本表 `reassignments`**（位于 `compute_jobs.sqlite3`，与 `jobs`/`approvals` 同库）：主键 `new_run_id`，含 `source_run_id`、`source_profile_id`、`target_profile_id`、`source_state`、`allow_active_source`、可选受限 `reason`（≤ 200 个可打印字符，不写入 `plan.json`）及 `created_at`。索引 `idx_reassignments_source (source_run_id, created_at, new_run_id)`。`read_only=True` 读取先探测 `sqlite_master`，对不含该表的旧账本直接返回 `None`/`[]` 且零写入、零迁移。
- **受信 CLI 返回（`dftw --json compute reassign`）**：返回 `ok`、`source_run_id`、`run_id`、`profile_id`、`input_set_id`、`schema_version`、`result_set`、`result_files`、`resources`、`job_name`、`plan_path`、`script_path`、`plan_sha256`、`script_sha256`、`config_digest`、`approval_required=true`、`reassigned_from`、`reason`、`warnings`，以及可选 `derived_input`、`site_check`、`potcar_check`。
- **模型只读投影（`compute_jobs.status`）**：返回 `reassigned_from`（原样脱敏结构或 `null`）与 `reassigned_to`（列表，每项仅含 `run_id`、`profile_id`、`source_state`、`allow_active_source`、`reassigned_at`）；**严禁包含 `reason` 或任何主机/用户名/路径**，并在存在 `reassignments` 行时校验其与 `plan.reassigned_from` 一致（不一致返回 `COMPUTE_PLAN_CHANGED`）。

本机 `dftw --json compute sync RUN_ID` 在本次查询匹配唯一一条 `PENDING` 队列记录时附带 `queue`。该对象随本次响应返回，账本保存作业状态、退出码和观测时间。

| `queue` 字段 | 含义 |
|---|---|
| `reason` | 允许返回的 Slurm 原因码。调度端缺失或未识别时为 `null` |
| `submitted_at`、`eligible_at`、`estimated_start_at` | Slurm 报告的提交、可调度及预计开跑时间，采用带 UTC 偏移的 ISO 8601 字符串。缺失或无效时为 `null` |
| `wait_seconds`、`eligible_wait_seconds` | 从对应提交或可调度时间到响应的 `observed_at` 的完整秒数。起算时间缺失或晚于该次观测时为 `null` |

本机 `dftw --json compute watch RUN_ID` 正常结束时返回以下字段。

| 字段 | 含义 |
|---|---|
| `outcome` | `terminal` 表示已确认终态，`timeout` 表示跟踪窗口结束 |
| `observation` | 最后一条 `compute sync` 摘要，含可用的排队字段。已确认终态的作业可复用账本中的观测 |
| `reminders` | 当前跟踪窗口内产生的提醒数组。每项含 `action`（`check_queue` 或 `review_queue`）、`observed_at` 和 `eligible_wait_seconds` |
| `result` | 显式指定 `--fetch` 并确认终态后的 `compute fetch` 摘要。其他情况为 `null` |

传入 2–20 个不同的 `RUN_ID` 时，`watch` 返回 `outcome` 和按参数排序的 `runs` 数组。每项包含上述四个跟踪字段，另有 `run_id` 和 `error`。跟踪或取回失败时，该项的 `outcome` 为 `error`，`error` 包含稳定的 CLI 错误 `code`、`message` 和可选 `details`。没有跟踪错误时，`error` 为 `null`。窗口内始终未取得观测时，`observation` 为 `null`。

最外层的 `outcome` 优先返回 `error`，其次为 `timeout`，全部作业确认终态且请求的取回完成时为 `terminal`。Slurm 作业执行失败也可确认终态和取回诊断，其调度状态记录在 `observation` 内。单作业跟踪错误沿用标准 CLI 错误对象。

终态作业清单的 `files` 记录取回文件的名字、字节数和 SHA-256，`missing_files` 记录已确认缺失的文件，`unfetched_files` 记录额度耗尽后尚未检查的文件。这三个列表合起来覆盖该计划请求的文件，每个文件恰好出现一次。科学收敛使用 VASP 的 `electronic`、`ionic` 和 `completed` 证据。[作业工作流](COMPUTE_JOBS.md)

`compute analyze-scan` 完成归档核验后返回 `convergence.analyze` 的标准信封。每个 `scan_points[].calculation_path` 是原始 `run_id`，来源路径相对于临时工作区。核验任一归档失败时，整组使用标准 CLI 错误对象，并在 `error.details.run_id` 指出该归档。通过核验的缺件归档保留其科学证据缺口。调度终态与科学结果各自判断。

`compute analyze-scan --watch` 在进入跟踪后，正常返回下列 JSON 对象。

| 字段 | 含义 |
|---|---|
| `watch` | 与批量 `watch --fetch` 相同的摘要，`runs` 按请求顺序保存观测、提醒、取回和逐作业错误 |
| `analysis` | 整组均以 `COMPLETED / 0:0` 结束并通过归档核验后，返回 `convergence.analyze` 标准信封。跟踪未完成、归档核验失败或报告保存失败时为 `null` |
| `error` | 跟踪结束后的调度终态、归档、暂存或报告错误，采用标准 CLI 错误字段，已定位的作业见 `details.run_id`。跟踪超时或逐作业跟踪错误见 `watch`，此字段为 `null` |

进入跟踪前的校验错误使用标准 CLI 错误对象。分析状态为 `ok`、`partial` 或 `unknown` 时 CLI 退出 0。分析缺失或返回失败信封时 CLI 退出 2。

### 扫描报告（schema 1.0）

`compute analyze-scan --report NAME` 保存三个 UTF-8 文件，成功时保留相同的 stdout JSON 结构。目录已存在时返回 `OUTPUT_EXISTS`，无效目录名返回 `PATH_INVALID`，遇到链接返回 `PATH_SYMLINK_DENIED`，写入或回读失败返回 `CONFIG_WRITE_FAILED`。保存错误退出 2，跟踪之后的保存错误保留 `watch` 摘要并将 `analysis` 置为 `null`。

- `points.csv` 每个请求作业一行。ENCUT 和晶格体积用 `scan_value`，规则 k 网格用 `kmesh_x`、`kmesh_y`、`kmesh_z`，单位取自 `scan_unit`。能量字段使用同一 `energy_quantity`，`delta_meV_per_atom` 及 `electronic`、`ionic`、`completed` 三轴直接来自分析。缺值留空。
- `analysis.json` 保存完整 `convergence.analyze` 信封。分析状态、原因、证据等级和拟合字段见[跨目录收敛分析](#54-跨目录收敛分析)。
- `manifest.json` 包含 `schema_version`、`created_at`、`analysis_status`、`request`、`runs` 和 `files`。`request` 记录扫描类型、能量定义、阈值和拟合选项。`runs` 按请求顺序记录 `run_id`、`profile_id` 及作业号、集群、终态、退出码、计划和配置摘要。每项的 `manifest_relative_path` 相对于输出根，`files` 列出实际暂存的基础文件名、字节数和 SHA-256。顶层 `files` 记录 CSV 和分析 JSON 的文件名、字节数和 SHA-256。

`dftw --json compute list-scan-reports [--after NAME]` 列表成功时退出 0，并返回下列字段。

| 字段 | 含义 |
|---|---|
| `ok` | 列表成功时为 `true`，即使本页存在逐项问题 |
| `verification` | 固定为 `not_checked`。列表阶段只检查固定文件节点和清单结构 |
| `reports` | 每项包含 `name`、带偏移的 ISO 8601 `created_at`、`scan_type`、原 `analysis_status` 和 `run_count` |
| `issues` | 每项只含报告名 `name` 和错误码 `code` |
| `next_after` | 有后续候选时为本页最后一个候选的名称，结束时为 `null` |

候选是符合报告名规则的直接子目录和链接，按名称的 ASCII 升序处理。每页最多处理 `min(100, security.max_scan_results)` 个候选。报告有问题或一个固定成员也没有的目录都占页容量。`--after` 取名称严格大于游标的候选，游标对应的目录可以已不存在。集合缺失时返回空列表和空游标。

逐项问题沿用 `PATH_SYMLINK_DENIED`、`PATH_NOT_FILE`、`FILE_UNREADABLE`、`FILE_TOO_LARGE` 和 `COMPUTE_RESULT_INVALID`。已枚举的候选目录在成员检查时消失，按该名称返回 `FILE_UNREADABLE`。游标无效、集合路径或枚举失败时返回标准 CLI 错误对象并退出 2。直接子项超过 10,000 个时，全局返回 `COMPUTE_RESULT_INVALID`，其 `error.details` 为 `{"reason":"directory_entry_limit","limit":10000}`。[查找扫描报告](COMPUTE_JOBS.md#查找扫描报告)

`dftw --json compute verify-scan-report NAME` 校验通过后退出 0，返回以下字段。

| 字段 | 含义 |
|---|---|
| `ok` | 校验成功时为 `true` |
| `report_path` | 报告目录相对于输出根的路径 |
| `schema_version` | 报告格式版本 `1.0` |
| `analysis_status` | 保存时的 `ok`、`partial` 或 `unknown` |
| `run_count` | 清单记录的请求作业数，范围 2–20 |
| `input_archives` | 默认 `not_checked`，表示本次只校验报告文件。加 `--verify-inputs` 并核对全部作业后为 `verified` |

报告中的明确评估结论需要完整的作业覆盖和逐点来源，排序须与保存的扫描轴吻合。`lattice_fit.status=accepted` 时，还须有 `sampled_minimum_bracketed` 结论、以参考点为中心的五个相邻采样引用、正的拟合体积和线性尺度，以及不超过所记录容差的非负最大残差。

`--verify-inputs` 复用本机已发布结果校验。每个已验证的作业身份和报告 `runs` 中的记录须相符，基础结果文件按文件名比较完整集合及大小和 SHA-256。若已发布结果还有 DOS 或 band 扩展文件，归档服务也校验这些文件。归档阶段失败时沿用本机归档服务的错误码，报告记录与有效归档不符时返回 `COMPUTE_RESULT_INVALID`。JSON 错误的 `error.details.run_id` 标明首个失败作业。

三个文件分别受 64 KiB（清单）、1 MiB（CSV）及 8 MiB（分析 JSON）上限约束，每项同时受 `security.max_file_size_bytes` 约束。JSON 根对象以下最多支持 32 层。报告校验失败时退出 2，返回 CLI 标准错误对象，`ok=false`。名称、越界、链接和节点类型分别沿用 `PATH_INVALID`、`PATH_OUTSIDE_WORKSPACE`、`PATH_SYMLINK_DENIED`、`PATH_NOT_DIRECTORY` 或 `PATH_NOT_FILE`。缺文件或无法读取返回 `FILE_UNREADABLE`，文件超限返回 `FILE_TOO_LARGE`，格式、文件摘要或内部关系错误返回 `COMPUTE_RESULT_INVALID`。

清单记录的是无签名的大小及 SHA-256。报告来源需要用独立可信的指纹或签名核实。[保存报告](COMPUTE_JOBS.md#保存扫描报告) · [校验报告](COMPUTE_JOBS.md#校验扫描报告)

| 错误码 | 含义 |
|---|---|
| `COMPUTE_JOB_NOT_FOUND` | 本地作业计划不存在 |
| `COMPUTE_APPROVAL_REQUIRED` | 作业缺少可用批准，或提交权已被认领 |
| `COMPUTE_PLAN_CHANGED` | 配置、计划或脚本的绑定校验失败 |
| `COMPUTE_SSH_FAILED` | SSH、调度查询或回执处理失败。提交阶段出现此错误后应刷新作业状态查看回执 |
| `COMPUTE_STATUS_UNAVAILABLE` | Slurm 记账命令暂时查询失败。前台 `watch` 在剩余窗口内按既有次数限制重试 |
| `COMPUTE_RESULT_INVALID` | SSH 响应、结果传输、本地结果清单或扫描报告未通过完整性校验 |

## 受信本机 Setup 检查（schema 1.0）

`dftw setup check` 返回 `schema_version`、`ok`、`exit_code`、`component` 与 `checks[]`。每项检查含固定 `id`、组件、`status`（`ok|warn|error|skipped`）、原因码和建议操作码，不返回本地路径、凭据或异常文本。退出码 `0` 表示就绪或可选项已跳过，`1` 表示发现可修复问题，`2` 表示参数、平台或主配置错误。缺少输入集合的站点返回 `compute.profile.<序号>.input_sets`，状态为 `warn`，原因码为 `no_input_sets_configured`，操作码为 `register_input_set`。不存在或空 home 可在 `starter init` 前零写入诊断。此结果是受信本机 CLI 的管理摘要，不是 MCP 工具结果。

## 三分区用户工作区与 collection manifest（schema 1.0）

`dftw workspace init/paths` 返回 schema `1.0` 的布局摘要：`workspace_id`、`name`、`inbox_path`、`runs_path`、`deliverables_path`、`runs_relative`、`deliverables_relative` 和 `created_at`。`inbox` 必须与 `security.output_root` 物理分离；`runs` 与 `deliverables` 位于输出根目录下。

`collection_manifest.json` 包含 `schema_version`、`workspace_id`、`task_name`、来源标识（`source_run_id` 或 `source_manifest_path`）、`files[]` 与时间字段。文件项记录 `source_relative_path`、目标 `relative_path`、`size_bytes` 和 SHA-256；Sumo 收集还记录被校验源 manifest 的 `source_manifest_sha256`。收集目标采用 no-replace 发布；重试只复用内容完全相符的既有清单和文件。

## `vasp.check_stage_handoff`

返回字段包括 `verdict`（`match|mismatch|unknown`）、`structure_handoff`、`source_convergence`、`parameter_checks`、`conflicts`、`differences`，并附带源/目标计算身份、阶段角色、`source_files` 与 warnings。结构字节一致不等同于几何等价；缺失关键证据保留 `unknown`，冲突列入 `conflicts`，参数差异列入 `differences`。

## 确定性科研工序与任务看板（schema 1.0）

位于 `<security.output_root>/user-workspace/<workspace_id>/runs/<task>/`，详见 [WORKFLOWS](WORKFLOWS.md) 与 [ADR 0028](adr/0028-engineered-workflows-and-policy-seam.md)：

- **`workflow_state.json`**：`schema_version`（`1.0`）、`workbench_version`、`workspace_id`、`task_name`、`recipe_name`（`relax_to_static|electronic_bundle|derived_inputs`）、`recipe_version`（`1.0`；`derived_inputs` 支持 `1.0` 或默认 `1.1`）、`spec_sha256`、`require_approval`、`state`（`draft|pending_approval|approved|running|fetched|pending_review|archived|failed|rejected`）、`execution_status`（`not_started|ok|partial|unknown|failed`）、`visual_reviewed`、`pending_gates[]`（`visual_review|diagnosis|input_review`）、`steps[]`、`manifest_relative_path`、`manifest_sha256`、`exported_manifests[]`、`sumo_manifests[]`、`derived_bundle_manifest`（可选，仅 `derived_inputs`）、`linked_compute_runs[]`、`approval`、`reviews[]`、`created_at`、`updated_at`、`last_event_seq`、`last_event_sha256`。
- **`events.jsonl`**：单行 append-only 记录，包含连续 `seq`、`ts`、`event_type`、`actor_kind`（`engine|trusted_local_cli|trusted_local_human`）、`from_state`、`to_state`、`spec_sha256`、可选步骤/工位/审阅摘要、`prev_event_sha256` 与 `event_sha256`（对除该字段外规范紧凑 JSON 的 SHA-256）。
- **`recipe/manifest.json`**：声明 `schema_version`、`recipe_name`、`recipe_version`、`spec_sha256`、`summary_sha256`、`execution_status`、`pending_gates[]`、`files[]`（`spec.json`、各步骤 JSON、`summary.json` 的精确大小与 SHA-256）及关联的 `exported_manifests[]`、`sumo_manifests[]`。

新增稳定错误码：`WORKFLOW_NOT_FOUND`、`WORKFLOW_STATE_INVALID`、`WORKFLOW_APPROVAL_REQUIRED`（归入 `INVALID_ERROR_CODES`）以及 `WORKFLOW_VERIFICATION_FAILED`（`status=error`）。

## 受控派生输入清单（ADR 0029 & ADR 0035）

位于 `runs/<task>/recipe/derived_inputs/`，详见 [ADR 0029](adr/0029-controlled-derived-input-generation.md) 与 [ADR 0035](adr/0035-derived-inputs-catalysis-freq-and-chaining.md)：

- **`<case_id>/input_manifest.json`（`derived-input-1.0`）**：记录 `spec_sha256`、`case_id`、`calculation_type`（`static|relax|cell_relax|dos|freq`）、`scan_mode`（`single|encut|kmesh|lattice`）、`scan_value`、`lattice_scale`、`source_structure`（原文件角色、大小与 SHA-256）、可选脱敏 `source_compute_run`（仅在指定 `source_run_id` 时写入：`run_id`/`profile_id`/`schema_version`/`plan_sha256`/`manifest_sha256`/`source_file_name`/`source_file_sha256`/`convergence`/`converged`/`require_source_converged`，严禁 `host`/`user`/`known_hosts`/`identity_file`/`result_dir`/`plan_dir`/`manifest_path`/`remote_run_root`）、`potcar_binding`（强制 `potcar_file_present=false`、`potcar_aliases`、`species_order`、`ordered_potcar_sequence`）、`poscar`、`parameters[]`（每项含 `key`/`value`/`formatted`/`source`/`rationale`；`v1.1` 支持 `IVDW=10`、`LDIPOL`/`IDIPOL`/`DIPOL`、`MAGMOM` RLE、`NUPDOWN` 及 `freq` 的 `IBRION=5`/`NSW=1`/`NFREE`/`POTIM`/`ISYM=0`）、`kpoints`、`slurm_preview`（可选，仅含 `profile_id`/`partition`/`preview_run_id`/`resources`/`script_sha256`）、`advisories[]`、`files[]`（大小与 SHA-256）及 `created_at`。
- **`bundle_manifest.json`（`derived-input-bundle-1.0`）**：记录 `spec_sha256`、`calculation_type`、`scan_mode`、`case_count`、`potcar_file_present=false`、`potcar_aliases`、可选脱敏 `source_compute_run`、`advisories[]` 与全部 `cases[]` 的 manifest 路径、大小及 SHA-256。
- **`verify_workflow_task` 语义校验**：除字节哈希外，拒绝任何 symlink/junction 与任何 `POTCAR` 文件（大小写无关），独立重解析 `POSCAR`、`INCAR`（含 `MAGMOM` RLE 展开与原子数/数值核对）、`KPOINTS` 及可选 `run.sh` 核对清单一致性，并检查 `source_compute_run` 禁用字段与摘要绑定；`derived_inputs` 归档必须存在绑定当前 `recipe/manifest.json` 的 `input_review` 批准记录。

## 只读任务板投影（`workflow_board`，ADR 0030）

默认禁用的 `workflow_board` 插件提供以下脱敏只读契约（不含 `approval.reason`、`reviews[].note`、`events[].note` 或 `inbox_path`/`runs_path`/`deliverables_path` 等本机绝对路径）：

- **`workflow_board.list`**：返回 `workspace_id`、`total_tasks`、`returned`、`offset`、`limit`、`next_offset`、`truncated`、`tasks[]`（`task_name`、`recipe_name`、`recipe_version`、`state`、`execution_status`、`require_approval`、`spec_sha256`、`manifest_sha256`、`visual_reviewed`、`pending_gates`、`updated_at`、`last_event_seq`）、`issues[]`（上限 200）、`issues_truncated`、`local_only=true`、`read_only_projection=true`；存在 `issues` 时信封为 `partial`。响应严格控制在 192 KiB UTF-8 以内。
- **`workflow_board.status`**：返回任务板白名单状态、`pause_reasons[]`、`steps[]`、`exported_manifests[]`、`sumo_manifests[]`、`derived_bundle_manifest`、`linked_compute_runs[]`、`approval`（无 `reason`）、`reviews[]`（无 `note`）、`events_verified`、`events_total`、`events_returned`、`events_truncated`、`events[]`（无 `note`；仅在 `include_events=true` 且哈希链及链尾匹配时填充）、`local_only=true`、`read_only_projection=true`。
- **`pause_reasons[]`**：结构化列出当前阻断归档/执行的门禁项，包含 `kind`（`approval_gate|judgment_gate|execution_failed|terminal_rejected`）与对应 `gate` / `spec_sha256` / `manifest_sha256` / `failed_steps` / `required_action`（仅引导至受信本机 CLI）。
