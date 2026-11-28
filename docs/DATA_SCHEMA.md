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
| `version_evidence` | Complete safe numeric tokens from line-start OUTCAR run headers, marker/unrecognized counts and guarded relative source path/role/SHA256; body `vasp.` references are ignored, malformed token text is not echoed, and no filename, package or default inference is used |
| `energy_evidence` | Selected compatibility value/source plus source availability, all finite observations and final-step alignment for each selected energy definition |
| `kpoints` | KPOINTS comment/style/kpts/shift |
| `potcar_metadata` | 仅 TITEL/ENMAX，不含正文 |
| `energies` | `free_energy_TOTEN_eV`、`energy_without_entropy_eV`、`energy_sigma_to_zero_eV`，以及来源明确时的 `vasprun_final_energy_eV` |
| `force_summary` | `max_force_eV_per_A`、`rms_force_eV_per_A`、原子数 |
| `stress` | kBar 和 GPa |
| `magnetization` | 电子数/总磁矩（可得时） |
| `convergence` | electronic/ionic/completed 三分 + evidence |
| `completion` | `reached_required_accuracy`、timing 块、elapsed time |
| `source_files` | 相对路径、角色、大小、SHA256 |
| `parser` | parser 名称和 pymatgen 版本 |
| `warnings` | 缺失文件、解析限制 |

## 5.1 原生电子结构读取结果（Phase 3 PR 1）

`vasp.read_electronic_context` 提供 summary、POSCAR `sites` 和 line-mode KPOINTS `kpath`。summary 将 INCAR 请求、XML/OUTCAR 报告、版本证据、晶格、费米能观察和电子/离子/完成三轴状态分开保留；费米观察的 `resolution_eV` 记录原始数字的末位分辨率，供跨来源一致性核对。执行参数同时合并 XML 与 OUTCAR 报告；`parameters.evidence.source_agreement` 报告请求值与执行值的差异，`execution_parameter_conflicts` 列出 XML/OUTCAR 执行证据间的冲突。电子收敛采用 OUTCAR 最后一次 EDIFF/NELM 事件，并在 OUTCAR/XML 状态冲突时报告 `unknown` 与 `convergence.evidence_conflicts`。不使用 DOSCAR 费米能替换 XML/OUTCAR 的计算上下文观测。位点记录保留 1 起的 POSCAR 顺序和分数坐标，kpath 保留分段端点、标签、坐标制和每段点数。

DOSCAR、EIGENVAL、PROCAR 数值读取会在固定白名单内分别读取 INCAR 请求和存在的 OUTCAR/vasprun.xml 执行证据；INCAR 的 ISPIN 请求值不能替代执行报告。所有 `total/site/states/weights` 数值行视图均要求 OUTCAR 或 vasprun.xml 实际报告 ISPIN=1/2；数据布局须与执行 ISPIN 一致，单通道对应 ISPIN=1，双通道对应 ISPIN=2。缺少执行 ISPIN（包括仅有 INCAR、执行文件没有 ISPIN、或仅有 EIGENVAL 文件头）时数值视图返回 `CALCULATION_INVALID/unsupported_layout`，不得返回 `spin=sum`。summary 仍可用，并以 `spin_evidence` 分开报告 `incar_requested_ispin`、`execution_ispin`、`execution_ispin_sources`、`file_ispin_observed` 和 `file_evidence`；缺少执行值为 null，来源为空列表。EIGENVAL 首行第 4 字段 ISPIN 必须与执行值和能带列一致。SOC、非共线或 hybrid 标志只要在 INCAR/OUTCAR/XML 任一来源出现即拒绝；请求与执行 ISPIN 冲突、执行来源相互冲突或执行值与文件布局冲突时也拒绝。每个实际读取的证据文件均列入 `source_files` 并绑定 `dataset_id`。

| 命令/视图 | 行字段 | 口径 |
|---|---|---|
| `vasp.read_doscar` / `total` | `energy_index`, `energy_raw_eV`, `spin`, `dos_states_per_eV`, `integrated_states` | DOSCAR 原始能量；密度 states/eV，积分量 states。ISPIN=1 为 `sum`，ISPIN=2 为 `up/down` |
| `vasp.read_doscar` / `site` | `energy_index`, `energy_raw_eV`, `orbital`, `spin`, `pdos_states_per_eV` | 一个 1 起 site_index 的位点；PDOS 为 states/eV。DOSCAR 的轨道分量与位点总列不混加 |
| `vasp.read_eigenval` / `states` | `k_index`, `band_index`, `spin`, `energy_eV`, `occupation_raw`, `kx_fractional`, `ky_fractional`, `kz_fractional`, `k_weight` | 顺序为 k、band、spin；占据值按文件原样保留，不推断归一化 |
| `vasp.read_procar` / `weights` | `row_kind`, `site_index`, `spin`, `k_index`, `band_index`, `energy_eV`, `occupation_raw`, `orbital_weights`, `reported_total` | 轨道权重无量纲。`ion` 是单离子打印值；`block_total` 是独立的 PROCAR 汇总校验行，site_index 为 null，不得重复累加 |

所有行视图含 `dataset_id`、`total_rows`、`offset`、`returned_rows`、`next_offset`、`rows`、`source_files`、`units` 和 `layout_version`。默认每页 64 行，limit 范围 1–256；续页须附上一页 `dataset_id` 为 `expected_id`。标识绑定本次选择和已读源文件内容，不含页偏移。响应按完整 UTF-8 信封 192 KiB 目标上限缩小到完整行；首扫仍验证文件尾部。布局、拒绝条件和解析预算以 [ADR 0015](adr/0015-electronic-structure-phase3.md) 为准。这些命令只读取/归一化原始记录；高层分析由独立的 `electronic_structure` 插件处理。

### R1 比较证据

Comparison version evidence is parsed from OUTCAR only and carries the source role, guarded relative path and SHA256. A version candidate must start a physical line with optional ASCII space/tab and the `vasp.` run-header marker; `vasp.` references in prose, URLs, copyright text or compatibility notes are not version evidence. The parser accepts only the whole bounded numeric token immediately after that header; exact `6.5.0` alone enters reviewed conditional rules. Extra numeric components remain complete unsupported tokens. Multiple run headers are retained, so distinct versions conflict. Attached suffixes, malformed or overlong header tokens are represented by a fixed unrecognized-marker count, never raw marker text; if an unrecognized header coexists with `6.5.0`, applicability remains unknown. `version_evidence` reports `marker_count` and `unrecognized_marker_count` alongside safe `reported_versions` and observations. Conditional activity is per calculation, and known-active record pairs are still compared when another row has an unknown parent. The public tool keeps its existing three parameters and does not accept execution-bound potential identity.


`vasp.compare_calculations` 保留 `calculations` 的兼容字段，并添加
`purpose`、`energy_quantity`、`scan_protocol`、`policy_version`、逐项 `checks`、
`allowed_variations`、`unknowns`、`conflicts`、`failed_inputs`、`coverage` 和适用时的
`scan_points`。目录按请求顺序记录；规范路径重复会以 `ARGUMENT_INVALID` 拒绝，读取失败仍占据请求组并且不能由可读子集代替。

`parameter_evidence.<tag>` 分开记录 `incar_request` 与 `xml_reported`，其中包含是否可用、值、受守卫的相对文件路径/角色/SHA256、证据类型、单位、读取状态和 policy version。`comparison_value` 在 XML 值存在时优先选择 XML，否则选择 INCAR；`source_agreement` 独立报告 `agree`、`conflict`、`single_source` 或 `unknown`，因此来源优先级不会掩盖冲突。`energy_evidence` retains the selected source and additionally stores every finite observation from OUTCAR, OSZICAR and vasprun.xml with source identity and step/count alignment. 文件哈希用于来源追溯，不能证明 POTCAR 执行身份；POTCAR 仍仅读取 TITEL/ENMAX 元数据。

比较容差是字段比较规则，不是 VASP 精度目标：数值参数、k 点与权重使用各字段声明单位下 1e-8 绝对容差且零相对容差；固定晶格矩阵元素使用 1e-4 Å；周期分数坐标差使用 1e-4。每一对已知值都会比较，未知不作为相等。电子态 `not_converged` 对所有科学用途都是阻断项。Energy ranking 的公开 R1 结果因缺少 execution-bound potential identity 保持 `unknown` / `NOT_YET_TRUSTED`；有已知阻断项时为 `not_comparable`。ENCUT 与固定分数坐标均匀缩放扫描只有在其余必要证据完备、弱 POTCAR 元数据一致时才可为条件性 `partially_comparable`。


Applicability boundaries: LDAU methods 1/2/4 only are reviewed with the original ordered `LDAUL`/`LDAUU`/`LDAUJ` arrays and an ordered mapping from contiguous structure species groups to fully parsed TITEL element labels. Reversed, missing, duplicate same-element, ambiguous or unparseable mappings remain unknown. Each child array is validated and compared independently; an invalid sibling does not suppress conflicts among other valid records. Method 3 (linear response) and other/invalid values are policy unknown, with arrays retained and no U-J reduction. `ISPIN` is compared only in proven collinear pairs; noncollinear source evidence remains visible and its reviewed ISPIN=2/MAGMOM/LNONCOLLINEAR legality check is separate. `SIGMA` is not applicable only for version-bound `ISMEAR=-4/-5`; unreviewed ISMEAR modes remain unknown. Only exact `ICHARG` integers 0/1/2 are treated as supported self-consistent modes; 10/11/12 are fixed-charge blockers for scientific energy purposes (descriptive in `settings_audit`) and others are unknown.

Energy observations are compared only for the same quantity and demonstrably aligned final records. A difference above 1e-5 eV (zero relative tolerance) is an engineering consistency limitation for rounded text sources, not a physical or convergence threshold; different definitions or steps are never called physical conflicts. `vasprun_final_energy_eV` is separate and never substitutes for a selected quantity. ENCUT scan points use the policy `comparison_value` and expose source agreement; failed rows have no fabricated value. If an independent unknown accompanies a blocker, the comparison is `not_comparable` and the envelope is `partial`.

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
V1 检查文件存在、大小和 SHA256，V2 还检查上述数据关系。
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
`extraction`、`warnings`）、`next_cursor`、`candidate_count`、`truncated`、`warnings`。

`extraction.method` 为 `ocr`、`native+ocr` 或 `mixed` 时，search/read 都会附加“OCR 文本，
公式/下标/符号/数字可能误读”的警告；该警告与来源版本状态相互独立。

`knowledge.read` 返回 `text`、`offset`、`max_chars`、`truncated`、`next_offset`、
`citation{revision_id,content_sha256,fetched_at,reviewed_at,parser,url,local_path}`、
`applies_to`、`catalog_metadata`、`extraction`、`stale` 和警告。默认 6000 字符，单次最多 16000 字符。

`citation`/来源/`applies_to` 从该修订 immutable manifest 读取；`catalog_metadata` 单列当前目录的 source_id/source_type/reviewed_at/适用性，不覆盖历史引用；顶层 title 是当前目录的显示标题。
`state/current.json` schema 1.0 为 `{schema_version, documents:{document_id:{revision_id,observed_at}}}`，记录最近成功观测；首次 fetched_at 留在不可变 manifest。legacy 基线与失败 orphan 处理见 [KNOWLEDGE](KNOWLEDGE.md)。
实时 catalog+tombstone deny 同样作用于历史 fallback，撤回先 deny 后重建，恢复先发布后解除 deny。target_version 过滤同时检查目录与 immutable manifest，任一明确不兼容即排除，unknown 不升级。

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
search 返回 `partial`，并明确提示“这不是 6.5 的确认表述”。

2026-11-14 文档核对：unavailable/tombstoned 在 `errors[].details.status`，不替代顶层 envelope status。错误到 invalid/error 的唯一映射是 `core/errors.py::INVALID_ERROR_CODES`；此处修正原文，不改变代码/API。完整调用入口和错误语义见 [API](API.md)。

## VASP 作业与 Slurm 观测

本机 `dftw --json compute check PROFILE INPUT_SET` 返回 `profile_id`、`input_set_id`、`ok` 和 `checks`。`checks` 是固定字段的对象，状态取 `ok`、`failed` 或 `skipped`。只有输入目录检查失败时，四个输入文件项为 `skipped`。所有项均为 `ok` 时整体 `ok=true`。[检查项定义](COMPUTE_JOBS.md)

`run_id` 是 32 位小写十六进制本地作业标识，贯穿计划、批准、提交、观测和结果清单。计划绑定站点与输入别名、配置摘要、脚本 SHA-256、资源和固定的 `result_files`。基础计划和结果清单使用 schema `1.0`，文件范围为七个基础文件。DOS 计划和结果清单使用 schema `2.0`，在基础文件后追加 `DOSCAR`。`band` 计划和结果清单使用 schema `3.0`，追加 `EIGENVAL` 与 `PROCAR`，共九个固定文件。EIGENVAL/PROCAR 沿用每文件 512 MiB 限制，并同时受站点取回总量上限约束。旧版基础计划、批准和结果清单可继续使用。MPI 进程数为总数，线程按每个进程计，内存单位为每节点 MiB，时间单位为分钟。

提交回执包含 Slurm 作业号和可选集群标识。刷新状态时使用已保存的回执，以调度器观测、退出码与观测时间表示作业进度。回执缺失或观测不确定时保留待核实状态。终态作业清单的 `files` 记录取回文件的名字、字节数和 SHA-256，`missing_files` 记录已确认缺失的文件，`unfetched_files` 记录额度耗尽后尚未检查的文件。这三个列表合起来覆盖该计划请求的文件，每个文件恰好出现一次。科学收敛使用 VASP 的 `electronic`、`ionic` 和 `completed` 证据。[作业工作流](COMPUTE_JOBS.md)

| 错误码 | 含义 |
|---|---|
| `COMPUTE_JOB_NOT_FOUND` | 本地作业计划不存在 |
| `COMPUTE_APPROVAL_REQUIRED` | 作业缺少可用批准，或提交权已被认领 |
| `COMPUTE_PLAN_CHANGED` | 配置、计划或脚本的绑定校验失败 |
| `COMPUTE_SSH_FAILED` | SSH、调度查询或回执处理失败。提交阶段出现此错误后应刷新作业状态查看回执 |
| `COMPUTE_RESULT_INVALID` | SSH 响应、结果传输或本地结果清单未通过完整性校验 |

## 受信本机 Setup 检查（schema 1.0）

`dftw setup check` 返回 `schema_version`、`ok`、`exit_code`、`component` 与 `checks[]`。每项检查含固定 `id`、组件、`status`（`ok|warn|error|skipped`）、原因码和建议操作码，不返回本地路径、凭据或异常文本。退出码 `0` 表示就绪或可选项已跳过，`1` 表示发现可修复问题，`2` 表示参数、平台或主配置错误。不存在或空 home 可在 `starter init` 前零写入诊断。此结果是受信本机 CLI 的管理摘要，不是 MCP 工具结果。

## 三分区用户工作区与 collection manifest（schema 1.0）

`dftw workspace init/paths` 返回 schema `1.0` 的布局摘要：`workspace_id`、`name`、`inbox_path`、`runs_path`、`deliverables_path`、`runs_relative`、`deliverables_relative` 和 `created_at`。`inbox` 必须与 `security.output_root` 物理分离；`runs` 与 `deliverables` 位于输出根目录下。

`collection_manifest.json` 包含 `schema_version`、`workspace_id`、`task_name`、来源标识（`source_run_id` 或 `source_manifest_path`）、`files[]` 与时间字段。文件项记录 `source_relative_path`、目标 `relative_path`、`size_bytes` 和 SHA-256；Sumo 收集还记录被校验源 manifest 的 `source_manifest_sha256`。收集目标采用 no-replace 发布；重试只复用内容完全相符的既有清单和文件。

## `vasp.check_stage_handoff`

返回字段包括 `verdict`（`match|mismatch|unknown`）、`structure_handoff`、`source_convergence`、`parameter_checks`、`conflicts`、`differences`，并附带源/目标计算身份、阶段角色、`source_files` 与 warnings。结构字节一致不等同于几何等价；缺失关键证据保留 `unknown`，冲突列入 `conflicts`，参数差异列入 `differences`。
