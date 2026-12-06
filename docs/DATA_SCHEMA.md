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
| `version_evidence` | Safe numeric tokens from OUTCAR run headers and parsed XML, with source role, relative path and SHA-256. Marker counts retain evidence for unrecognized tokens. |
| `energy_evidence` | Selected compatibility value/source plus source availability, all finite observations and final-step alignment for each selected energy definition |
| `kpoints` | KPOINTS comment/style/kpts/shift |
| `potcar_metadata` | 仅 TITEL/ENMAX，不含正文 |
| `energies` | `free_energy_TOTEN_eV`、`energy_without_entropy_eV`、`energy_sigma_to_zero_eV`，以及来源明确时的 `vasprun_final_energy_eV` |
| `force_summary` | `max_force_eV_per_A`、`rms_force_eV_per_A`、原子数 |
| `stress` | kBar 和 GPa |
| `magnetization` | 电子数/总磁矩（可得时） |
| `convergence` | `electronic`、`ionic`、`completed`、`evidence` 与 `evidence_conflicts`。冲突轴为 `unknown` |
| `completion` | `reached_required_accuracy`、timing 块、elapsed time |
| `source_files` | 相对路径、角色、大小、SHA256 |
| `parser` | parser 名称和 pymatgen 版本 |
| `warnings` | 缺失文件、解析限制、固定 OUTCAR 诊断文案 |

## 5.1 原生电子结构读取结果（Phase 3 PR 1）

`vasp.read_electronic_context` 提供 summary、POSCAR `sites` 和 line-mode KPOINTS `kpath`。summary 将 INCAR 请求、XML/OUTCAR 报告、版本证据、晶格、费米能观察和电子/离子/完成三轴状态分开保留；费米观察的 `resolution_eV` 记录原始数字的末位分辨率，供跨来源一致性核对。执行参数同时合并 XML 与 OUTCAR 报告；`parameters.evidence.source_agreement` 报告请求值与执行值的差异，`execution_parameter_conflicts` 列出 XML/OUTCAR 执行证据间的冲突。电子收敛采用 OUTCAR 最后一次 EDIFF/NELM 事件，并在 OUTCAR/XML 状态冲突时报告 `unknown` 与 `convergence.evidence_conflicts`。不使用 DOSCAR 费米能替换 XML/OUTCAR 的计算上下文观测。位点记录保留 1 起的 POSCAR 顺序和分数坐标，kpath 保留分段端点、标签、坐标制和每段点数。

电子上下文的 `version_evidence.reported_versions` 记录 OUTCAR run header 与 XML 顶层 `modeling/generator` 中完整的数字版本号。不同版本返回 `conflicting`。出现无法识别的值且没有已知版本冲突时返回 `unresolved`。`outcar_unrecognized_count` 与 `xml_unrecognized_count` 记录无法识别的值的个数。`observed_supported` 表示得到 `6.4.0` 至 `6.4.3` 或 `6.5.0` 之一，真实数据验收范围由 [P0_STATUS](P0_STATUS.md) 记录。

电子上下文的 XML 来源摘要绑定完整 `vasprun.xml` 的字节数和 SHA-256，包含执行证据之外的电子数组。读取器校验这些数组的 XML 语法。DOS、能带和投影的数值记录分别来自 DOSCAR、EIGENVAL 和 PROCAR。[XML 数组限额](adr/0015-electronic-structure-phase3.md#电子数组限额)

`total_magnetization_muB_per_cell` 优先使用 OUTCAR 末次显式总磁矩，其次使用末次 `number of electron … magnetization` 的行末标量。缺标量证据时为 null。`kpath` 保留坐标后的端点标签，支持直接标签和 `!`、`#` 分隔形式。共线双自旋 PROCAR 可以在第二个完整序列前重复相同维度头，序列完整性和位点、k 点与能带索引检查仍适用。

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

`parameter_evidence.<tag>` 分开记录 `incar_request` 与 `xml_reported`，其中包含是否可用、值、受守卫的相对文件路径/角色/SHA256、证据类型、单位、读取状态和 policy version。`comparison_value` 在 XML 值存在时优先选择 XML，否则选择 INCAR；`source_agreement` 独立报告 `agree`、`conflict`、`single_source` 或 `unknown`，因此来源优先级不会掩盖冲突。`energy_evidence` retains the selected source and additionally stores every finite observation from OUTCAR, OSZICAR and vasprun.xml with source identity and step/count alignment. 文件哈希用于来源追溯，不能证明 POTCAR 执行身份；POTCAR 仍仅读取 TITEL/ENMAX 元数据。

`present` 表示解析后的来源是否含该字段，`available` 表示是否取得可用值。
只有 `read_status=parsed` 且具备来源路径和哈希时，缺项才可用于判断参数未出现。
比较保留 `PREC` 在两侧的原值，并按相同精度处理 `Accurate` 与 `Accura`。
`potcar_metadata.evidence_kind=outcar_potcar_headers_weak` 标识 POTCAR 缺失时采用的 OUTCAR 势头，
同时返回其 `source_role`、`source_file` 和 `sha256`。该证据只支撑弱势元数据比较。

数值参数、k 点与权重使用各字段声明单位下 1e-8 绝对容差且零相对容差。固定晶格矩阵元素使用 1e-4 Å，周期分数坐标差使用 1e-4。每一对已知值都会比较，未知不作为相等。电子态 `not_converged` 对所有科学用途都是阻断项。Energy ranking 的公开 R1 结果因缺少 execution-bound potential identity 保持 `unknown` / `NOT_YET_TRUSTED`，有已知阻断项时为 `not_comparable`。ENCUT、无偏移规则 Γ 网格及固定分数坐标均匀缩放扫描在其余必要证据完备、POTCAR 元数据一致时可得到 `partially_comparable`，表明有条件可用。


Applicability boundaries: LDAU methods 1/2/4 only are reviewed with the original ordered `LDAUL`/`LDAUU`/`LDAUJ` arrays and an ordered mapping from contiguous structure species groups to fully parsed TITEL element labels. Reversed, missing, duplicate same-element, ambiguous or unparseable mappings remain unknown. Each child array is validated and compared independently; an invalid sibling does not suppress conflicts among other valid records. Method 3 (linear response) and other/invalid values are policy unknown, with arrays retained and no U-J reduction. `ISPIN` is compared only in proven collinear pairs; noncollinear source evidence remains visible and its reviewed ISPIN=2/MAGMOM/LNONCOLLINEAR legality check is separate. `SIGMA` is not applicable only for version-bound `ISMEAR=-4/-5`; unreviewed ISMEAR modes remain unknown. Only exact `ICHARG` integers 0/1/2 are treated as supported self-consistent modes; 10/11/12 are fixed-charge blockers for scientific energy purposes (descriptive in `settings_audit`) and others are unknown.

Energy observations are compared only for the same quantity and demonstrably aligned final records. A difference above 1e-5 eV (zero relative tolerance) is an engineering consistency limitation for rounded text sources, not a physical or convergence threshold; different definitions or steps are never called physical conflicts. `vasprun_final_energy_eV` is separate and never substitutes for a selected quantity. ENCUT scan points use the policy `comparison_value` and expose source agreement; failed rows have no fabricated value. If an independent unknown accompanies a blocker, the comparison is `not_comparable` and the envelope is `partial`.

`energy_evidence.<quantity>.alignment.selected_record_matches_final` 独立记录选值是否有同来源末步记录支撑。已核对相符为 true，未能将已选值绑定到末步为 false，缺少选值时为 null。末步损坏且仍有其他有效记录的来源记为 `invalid_final_record`，仅有无效观测时保留 `nonfinite_only`。已核对的来源差异保留 `contradictory`，即使选值缺乏末步支撑。

OUTCAR 依迭代行、能量汇总标题及重新开始的能量标签顺序识别区段。区段可辨认时，`is_final_record=true` 要求该能量定义在最后区段内有观测。早期观测保留原有记录序号和值。最后区段缺少该定义时，基于早期观测的选值缺乏末步支撑。

可核实的物理步与标签计数分别记录。能量观测保留 `record_ordinal` 和 `record_count`，
另含 `ionic_step_index`、`ionic_step_count` 和 `ionic_step_sequence_complete`。
来源对齐检查同时保留各侧标签数和离子步数，物理步的末步序号及完整序列用于判定能量是否可对齐。

当前比较策略为 `vasp-comparison-r1.8`。`kmesh` 是 `KPOINTS` 中三个正整数细分数，`kmesh_convergence` 要求规则 Γ 网格、零点数声明和零偏移。`kmesh_source` 为 `KPOINTS` 或 null。网格和晶格 `scan_points[].axis_source` 在有来源身份时包含 `role`、工作区相对 `path` 及 `sha256`。晶格记录沿用比较时选取的结构。来源缺失时为 null。固定的 Γ 或 Monkhorst-Pack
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

离子收敛按任务语义判断：`NSW=0` 或 `IBRION=-1`（不更新离子）为
`not_applicable`，即使 VASP 因 `NSW>0` 打印了重复静态循环；`completed=converged`
仅表示 general timing 正常结束，不是科学收敛结论。`force_summary`/`stress` 在
OUTCAR 报告 `stress and forces are not correct` 时为 `null`，不得填零。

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

`sumo.validate` dispatches by manifest kind: it accepts legacy schema 1.0
`sumo.plot` manifests and typed-operation schema 2.0 manifests. It verifies files
and recorded numeric evidence without rerunning Sumo. For the spin/SOC/hybrid legacy
route, the schema 1.0 wrapper also records component schema 2.0 manifests; both the
wrapper copies and component runs must verify.

## 知识库增量（2026-11-10）

### 规范化文件

```text
security.output_root/knowledge/
  raw/<document_id>/<revision_id>/content.<ext>   原始快照（只读保留）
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

`extraction.method` 为 `ocr`、`native+ocr` 或 `mixed` 时，search/read 都会附加“OCR 文本，
公式/下标/符号/数字可能误读”的警告；该警告与来源版本状态相互独立。

`knowledge.read` 返回 `text`、`offset`、`max_chars`、`truncated`、`next_offset`、
`citation{revision_id,content_sha256,fetched_at,reviewed_at,parser,url,local_path}`、
`applies_to`、`catalog_metadata`、`extraction`、`stale` 和警告。默认 6000 字符，单次最多 16000 字符。

`citation`/来源/`applies_to` 从该修订 immutable manifest 读取；`catalog_metadata` 单列当前目录的 source_id/source_type/reviewed_at/适用性，不覆盖历史引用；顶层 title 是当前目录的显示标题。
`state/current.json` schema 1.0 为 `{schema_version, documents:{document_id:{revision_id,observed_at}}}`，记录最近成功观测；首次 fetched_at 留在不可变 manifest。legacy 基线与失败 orphan 处理见 [KNOWLEDGE](KNOWLEDGE.md)。
实时 catalog+tombstone deny 同样作用于历史 fallback，撤回先 deny 后重建，恢复先发布后解除 deny。`source_type` 过滤使用当前目录。`target_version` 过滤检查目录和 immutable manifest，任一明确不兼容即排除。`effective_version_status` 取引用修订与当前目录中较弱的状态（`unknown`、`declared`、`verified`），未指定目标版本时为 null。返回页含 `unknown` 时结果为 `partial`。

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

本机 `dftw --json compute check PROFILE INPUT_SET` 返回 `profile_id`、`input_set_id`、`ok` 和 `checks`。`checks` 是固定字段的对象，状态取 `ok`、`failed` 或 `skipped`。只有输入目录检查失败时，四个输入文件项为 `skipped`。所有项均为 `ok` 时整体 `ok=true`。[检查项定义](COMPUTE_JOBS.md)

`run_id` 是 32 位小写十六进制本地作业标识，贯穿计划、批准、提交、观测和结果清单。计划绑定站点与输入别名、配置摘要、脚本 SHA-256、资源和固定的 `result_files`。基础计划和结果清单使用 schema `1.0`，文件范围为七个基础文件。DOS 计划和结果清单使用 schema `2.0`，在基础文件后追加 `DOSCAR`。`band` 计划和结果清单使用 schema `3.0`，追加 `EIGENVAL` 与 `PROCAR`，共九个固定文件。EIGENVAL/PROCAR 沿用每文件 512 MiB 限制，并同时受站点取回总量上限约束。旧版基础计划、批准和结果清单可继续使用。MPI 进程数为总数，线程按每个进程计，内存单位为每节点 MiB，时间单位为分钟。

提交回执包含 Slurm 作业号和可选集群标识。刷新状态时使用已保存的回执，以调度器观测、退出码与观测时间表示作业进度。回执缺失或观测不确定时保留待核实状态。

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

`dftw setup check` 返回 `schema_version`、`ok`、`exit_code`、`component` 与 `checks[]`。每项检查含固定 `id`、组件、`status`（`ok|warn|error|skipped`）、原因码和建议操作码，不返回本地路径、凭据或异常文本。退出码 `0` 表示就绪或可选项已跳过，`1` 表示发现可修复问题，`2` 表示参数、平台或主配置错误。不存在或空 home 可在 `starter init` 前零写入诊断。此结果是受信本机 CLI 的管理摘要，不是 MCP 工具结果。

## 三分区用户工作区与 collection manifest（schema 1.0）

`dftw workspace init/paths` 返回 schema `1.0` 的布局摘要：`workspace_id`、`name`、`inbox_path`、`runs_path`、`deliverables_path`、`runs_relative`、`deliverables_relative` 和 `created_at`。`inbox` 必须与 `security.output_root` 物理分离；`runs` 与 `deliverables` 位于输出根目录下。

`collection_manifest.json` 包含 `schema_version`、`workspace_id`、`task_name`、来源标识（`source_run_id` 或 `source_manifest_path`）、`files[]` 与时间字段。文件项记录 `source_relative_path`、目标 `relative_path`、`size_bytes` 和 SHA-256；Sumo 收集还记录被校验源 manifest 的 `source_manifest_sha256`。收集目标采用 no-replace 发布；重试只复用内容完全相符的既有清单和文件。

## `vasp.check_stage_handoff`

返回字段包括 `verdict`（`match|mismatch|unknown`）、`structure_handoff`、`source_convergence`、`parameter_checks`、`conflicts`、`differences`，并附带源/目标计算身份、阶段角色、`source_files` 与 warnings。结构字节一致不等同于几何等价；缺失关键证据保留 `unknown`，冲突列入 `conflicts`，参数差异列入 `differences`。
