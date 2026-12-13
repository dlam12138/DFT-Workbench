# ADR 0015 — Native VASP Electronic Readers and Phase 3 Boundaries

- 状态：Accepted
- 日期：2026-11-26
- 关联：ADR 0001–0005、0007、0008、0010、0012、0014；API、ARCHITECTURE、DATA_SCHEMA、SECURITY、MCP、P0_STATUS

## 背景

VASP 的 DOSCAR、EIGENVAL 和 PROCAR 尚无独立原生读取命令。Sumo 的 XML 工作流不能替代这些文件的读取，也不能作为格式失败时的隐式后备。现有 `VaspService.inspect` 会检查 P0 文件并读取 POTCAR 的 TITEL/ENMAX 元数据，因此新读取器必须有自己的固定文件清单和逐文件守卫，不能复用会遍历 POTCAR 的入口。

Phase 3 分两个 PR：PR 1 增加只读原生读取器、受限上下文和安全分页；PR 2 增加 `electronic_structure` 分析插件及 `data_export.export_electronic`。本 ADR 记录并接受两个 PR 的分层、分析、导出和验证边界。

## 决定

### 分层职责

| 层 | 职责 | 边界与理由 |
|---|---|---|
| `vasp` | 读取受守卫的原文件、执行参数、结构、原始数值、维度和来源身份。DOSCAR 位点 PDOS 坐标为 (E, ion, orbital, spin)，单位 states/eV；PROCAR 权重坐标为 (k, band, ion, orbital, spin)，无量纲 | 原生流式读取器在分配大结构前校验头、维度、行数、字节和布局。每个支持布局都需要正反例；pymatgen 只作为独立参考。按需复用现有 POSCAR、INCAR、KPOINTS 解析能力 |
| `electronic_structure` | 仅通过 `PluginContext.call("vasp.…")` 读取规范化分页与上下文，执行选择、聚合、能量平移、带边判定和积分 | 一份算法服务 CLI、Python、MCP 与导出。由 PROCAR 权重展宽生成 DOS 会额外引入展宽、k 权重和归一化假设；本版 PDOS 与 d 带中心只使用 DOSCAR 位点谱 |
| `data_export` | 通过固定的 `PluginContext.call("electronic_structure.…")` 读取页，负责 CSV/JSON、V2 manifest、发布和磁盘回读 | 复用本地 NTFS 发布协议；新数据类型的校验与序列化归 exporter，分析插件不写文件 |
| Sumo / Origin / Python | Sumo 按既有约定从 XML 等输入驱动固定绘图和 bandstats；Origin 与外部 Python 可消费新表 | 绘图、能量参考和后端依赖保持现有契约。XML/Sumo 不作为原生读取失败后的数值回退 |

### 公共调用和安全输入

1. 所有公开调用从 `Runtime.call` 进入，并使用各 owner 唯一的 `tools.toml` 参数声明。`PluginContext.call` 通过 `Runtime.call_native` 共用 registry 与参数校验，返回 handler 原值或业务异常。新读取 handler 返回 `ResultEnvelope`；调用方必须检查 status、warnings 和 payload shape，并保留上游失败原因。
2. 不新增平行 CLI 参数 schema、模型提供的回调、跨插件内部 import 或整块数组通道。VASP 读取器只接受固定 basename 的未压缩文本，模型不能传文件名、字节偏移或解析器。
3. 新上下文只读取其声明的 POSCAR、INCAR、KPOINTS、OUTCAR 和所需的 vasprun.xml 元数据。DOSCAR、EIGENVAL、PROCAR 命令读取各自指定原生文件，并从固定白名单内的 INCAR 请求参数、OUTCAR/vasprun.xml 执行参数交叉核对 ISPIN、LORBIT 与 SOC/非共线/hybrid 模式标志；INCAR 请求 ISPIN 不能替代执行 ISPIN。数值行视图必须有 OUTCAR 或 vasprun.xml 实际报告的 ISPIN=1/2；缺少执行 ISPIN 时拒绝数值视图，但 summary 保留文件头/通道布局观察与缺失证据。每个文件独立经 `WorkspaceRegistry.resolve` 与大小守卫，所有实际读取的执行证据进入 `source_files` 和 `dataset_id`。
4. 新入口不得调用会遍历 P0 文件或读取 POTCAR 的 `VaspService.inspect`、`check_convergence` 或 `compare` 路径。禁止读取、散列、搜索或交给上游自动发现 POTCAR、WAVECAR、CHG、CHGCAR、LOCPOT。既有 P0 命令的文件集、字段和兼容签名保持不变。

### PR 1 原生读取范围

2026-12-03 增补 `site_magnetization` 视图。OUTCAR x/y/z 三表属于此只读上下文的固定布局。使用原生 reader 的同一行、离子数、分页和来源身份约束。按运行、迭代和磁矩组边界读取，分量保留 VASP spinor 基底下的原始 `tot` 值。[字段契约](../DATA_SCHEMA.md#51-原生电子结构读取结果phase-3-pr-1)

- 增加 `vasp.read_electronic_context`、`vasp.read_doscar`、`vasp.read_eigenval`、`vasp.read_procar` 四个只读命令。
- DOSCAR 将总 DOS 与按位点 DOSCAR 投影分开表示；EIGENVAL 保留 `occupation_raw`；PROCAR 权重无量纲，并用 `row_kind=ion/block_total` 区分离子行与块汇总行。打印的汇总行仅用于核对，不能再次加到离子或轨道和中。
- 支持有执行证据的 ISPIN=1 spin-summed 与 ISPIN=2 共线 up/down；INCAR 的 ISPIN 只是请求值，不能单独授权数值行视图。所有 DOSCAR total/site、EIGENVAL states 和 PROCAR weights 数值行视图都要求 OUTCAR 或 vasprun.xml 报告 ISPIN=1/2；单通道必须与执行 ISPIN=1 对应，双通道必须与执行 ISPIN=2 对应。EIGENVAL 首行第 4 字段仍必须与执行 ISPIN 及能带行列一致。缺少执行 ISPIN 时数值视图拒绝；summary 允许解析文件，并在 `spin_evidence` 返回 `incar_requested_ispin`、`execution_ispin`、`execution_ispin_sources`、`file_ispin_observed` 和 `file_evidence`，未知执行证据为 null/空列表。请求 ISPIN 与执行 ISPIN 冲突、多个执行来源冲突、执行 ISPIN 与文件布局冲突，以及任一 INCAR/OUTCAR/XML 指示的不支持模式，均拒绝为 `CALCULATION_INVALID/unsupported_layout`。支持 LORBIT=10 的 s/p/d、LORBIT=11 的 lm 顺序和实际列能证明的 s、sp 子集。PROCAR 规范已知别名（包括 `x2-y2`），同时保留打印标签映射。f、相位、四分量磁化/SOC、非共线、hybrid 特殊路径及未知布局拒绝。
- 原生文件使用二进制有界 `readline(16384+1)`。每行最多 16 KiB、每文件最多 2,000,000 行；最多 4096 ions、200,000 NEDOS、50,000 k 点、8192 bands、每视图 2,000,000 个规范记录、每次顶层调用 32,000,000 个输入数值、单文件受 `security.max_file_size_mb` 限制且唯一输入总量不超过 512 MiB。维度在分配前校验；检查列、块头、索引顺序、有限性、能网和文件尾。
- `vasprun.xml` 只窄取版本、指定参数、费米能和收敛标志，按流处理，拒绝 DTD/实体和外部引用，深度不超过 64，单个选取文本不超过 4,096 个字符。PR 1 的总元素上限为 1,000,000，现行预算见[电子数组限额](#电子数组限额)。OUTCAR 只流式提取有限的版本、参数、费米能和收敛证据。
- `vasp.read_electronic_context` 的 summary/sites/kpath 视图分别给出来源约束的上下文、POSCAR 位点页和 KPOINTS line-mode 端点/标签。每个 kpath 页面都返回 `coordinate_system` 与 `points_per_segment`，且这两个字段计入 192 KiB 响应预算。OUTCAR 与 XML 的费米能观察独立返回，附原始 token 的 `resolution_eV`；DOSCAR 费米能仅在其自身摘要出现。请求值与执行报告分开，保留冲突与未知；跨来源费米核对按两端各半个打印单位之和执行。OUTCAR 与 XML 报告的执行参数合并后保留来源冲突；XC 名称比较忽略大小写。OUTCAR 电子收敛按 EDIFF/NELM 事件在文件中的最后顺序判定；XML 与 OUTCAR 的电子收敛证据冲突时返回 `unknown` 并在 `convergence.evidence_conflicts` 中列出 `electronic`。

### PR 2 分析与电子导出

- 新增可选内置 `electronic_structure` analysis 插件，`api_version="1"`、`version="0.1.0"`，唯一硬依赖为 `vasp`。插件不直接访问文件或网络，不导入 VASP 私有模块；DOS/PDOS、bands、band gap 与 d-band center 均经 `PluginContext.call("vasp.…")` 获取有界规范页和上下文，并在同一顶层调用内复用 reader 的临时缓存。四个公开命令只读，参数只在其 `tools.toml` 声明。
- DOS/PDOS 保留源单位和自旋符号，选择器交集、重叠、无效通道及展开组数均有界校验。`energy_reference` 固定为 `file/calculation_fermi/scf_fermi`；跨计算 SCF 参考须核对结构、电子数、电荷/自旋、关键 Hamiltonian、电子收敛和静态常规网格 SCF 证据。SCF ICHARG 必须由 XML/OUTCAR 执行来源报告为 0/1/2；只有 INCAR 请求不足以证实实际执行，缺失或无法确认时兼容性 unknown。所有 ICHARG≥10 固定电荷值拒绝，INCAR 与执行证据冲突也拒绝。
- bands 首版仅接受可证明与 EIGENVAL 顺序一致的 reciprocal line-mode KPOINTS，保留重复端点/标签并按倒格矢在段内累计距离。EIGENVAL 所有通道（含 `spin=sum`）使用 `[0,1]` 满占据；仅在已核实的非自旋 PROCAR `[0,2]` 与 EIGENVAL 对齐时除以 2。普通 bands 不读 PROCAR；显式投影逐键核对 `(spin,k,band,ion)`、坐标、权重、能量和占据。band gap 使用整条采样路径和 `majority_v1`，逐自旋核对所有 k 点占据带数、带序、价导覆盖及本次费米分割；输出满/空/部分/热尾计数和 ISMEAR/SIGMA 证据。缺失或矛盾时带隙/直接性为 null/unknown，但存在连续段穿越证据仍记录 `metal_on_path`。报告范围为 `sampled_path`，不外推全布里渊区。
- 已知电子未收敛或收敛 unknown、以及 MD 预测本征值（`IBRION=0` 且执行离子步）不用于可信的带隙或 d-band-center 判据；VASP 原始只读页仍可返回。d-band center 使用固定 `piecewise_linear_moments_v1`：在闭窗端点线性插值，按分段线性谱解析积分 M₀/M₁ 并以 M₁/M₀ 求中心。零权重、缺 d 分解和负谱保留 null 中心及固定原因；不得以零或其他谱替代。
- `data_export.export_electronic` 固定按需调用 `electronic_structure`，不在 `data_export` manifest 中增加硬依赖。分析插件关闭/不可用时必须在 staging 前返回 `PLUGIN_DEPENDENCY_MISSING`。分析页和导出均使用同一顶层调用的公共命令，不复制算法或 parser。
- 新导出 kind 使用严格 manifest V2 `analysis` 元数据和四组固定列；最多 50,000 行、单数据文件不超过 `min(16 MiB, max_file_size_bytes)`、manifest 不超过 `min(192 KiB, max_file_size_bytes)`。发布前按规范化目标祖先链拒绝写入工作区中的任意原始计算目录，并保留输出根内派生兄弟目录。validate 在 JSON 解析前 stat 和有界检查清单；超限电子 kind 立即拒绝，P0/V1/旧 V2 仍走兼容验证。沿用 staging、读回、同卷 hard-link no-replace、manifest-last 发布。独立 `validate` 校验结构、来源角色、组/段和行覆盖，并验证可从表格重建的能量平移、中心比值及窗界。
- 构建资源清单加入插件的 `plugin.toml`、`tools.toml`、`agent.md`。wheel/sdist 运行资源白名单为 19 项（含 Core Schema）；starter 仍仅有原八项资源且只启用 knowledge 的三个工具。

### 调用期临时索引和分页

1. Core 在 `Runtime.call` 创建按顶层调用、Runtime 隔离的上下文存储；嵌套 `call_native` 继承。每个插件通过自身 `PluginContext` 只访问 owner 分区。顶层请求结束时以 `finally` 释放；Core 不知道或依赖 VASP 业务。
2. VASP 在该临时区缓存完整校验产生的稀疏块偏移、块摘要、文件身份及解析上下文；owner 临时状态最多 32 MiB，超额失败。请求间不保存游标或数值数组；后续顶层请求重新守卫和校验来源身份。
3. 行视图使用 `offset=0`、`limit=64`（1–256），续页带 64 位小写 SHA-256 `expected_id`。`dataset_id` 绑定工作区、规范计算目录、使用文件的 role/相对路径/size/SHA-256、布局策略、视图与选择器，不绑定页码。页包含 `dataset_id`、`total_rows`、`returned_rows`、`next_offset`、完整 `rows`、`source_files`、`units` 和 `layout_version`。
4. 完整紧凑 UTF-8 结果目标不超过 192 KiB。按完整行缩小页并据实际行数设置 next_offset；单行仍超限时用短错误结束，不能返回零进度页。该预算为 MCP 完整帧（默认 2 MiB，含换行、双 payload、转义及协议字段）留余量。
5. 即使首页很小，也必须扫描并验证完整文件及坏尾。续页只使用本次顶层调用中已验证的稀疏索引与块摘要；跨顶层请求由内容身份和 expected_id 阻止混页。

### 错误与审计

参数、页和选择错误为 `ARGUMENT_INVALID/invalid`；缺失源、格式/维度/语义错误、非有限值、源变化或记录预算耗尽为 `CALCULATION_INVALID/invalid`，使用固定原因 `missing_source`、`shape_mismatch`、`unsupported_layout`、`non_finite`、`source_changed`、`record_limit`。文件大小超限使用 `FILE_TOO_LARGE/invalid`，路径错误沿用现有稳定码，必要的科学依赖缺失为 `PLUGIN_DEPENDENCY_MISSING/error`。继续使用固定审计字段、随机 event_id 和既有 sink 失败语义，不记录参数、页、路径、数值、文件正文或异常文本。

## 备选与理由

把原生读取交给 Sumo/Pymatgen 的整块 reader 会耦合 XML 绘图或大数组行为，难以在分配前实施统一边界，也会让格式失败隐式换来源。把所有分析和发布一并塞入 VASP 插件会混合解析、科学算法与文件写入。分两次交付并让下游只消费受限公共命令，能保持单一实现、明确单位/身份和可独立验证的边界。

## 后果与范围

- PR 1 与 PR 2 各自具有独立实现、公开合成回归和真实数据边界；reader 接受不自动扩大为其他 VASP 版本、材料或自旋布局的科学接受。
- 分析和导出遵循固定选择、能量参考、占据、积分、行预算、列和 manifest 契约；它们不改写 VASP 输入，不在计算目录发布文件，不把模拟路径极值当作全布里渊区结论。
- 原生 reader 可提供原始电子结构数据和来源身份，不代表跨版本/材料/自旋布局的科学接受。版本目标与真实数据覆盖只由 [P0_STATUS](../P0_STATUS.md) 记录。
- 可选 pymatgen 只用于既有的结构/输入解码，不变成 raw electronic reader 的后备；缺依赖时按稳定错误返回。
- 每种新增格式都必须保持固定文件 allowlist、完整尾部校验、有限值/维度/字节预算、来源身份和完整行分页；新增格式或放宽物理布局需另行评审。

## 2026-12-03 补记

`vasp.read_doscar` 和 `electronic_structure.dos` 的页上限增至 1,024 行，默认 64 行。页在 192 KiB 内按完整行截取，首次扫描仍验证全文件和坏尾。位点谱的首扫验证数值，但只在取页时为选中行构建轨道字段。

电子上下文和 P0 收敛检查使用 OUTCAR 最新运行的末步证据。OUTCAR 与 XML 的电子或离子证据相反时，相应轴为 `unknown`。两种导出在创建派生路径前核对计算目录，旧 V1 目标文件受同一全局读取上限约束。[数据契约](../DATA_SCHEMA.md)

## 电子数组限额

原生电子读取器按文件分别计数。下表路径中，`array` 后恰好有指定层数的 `set`，其下无属性的 `r` 共用 2,000,000 行上限。其他元素共用 1,000,000 个上限。

| 路径 | `set` 层数 |
|---|---:|
| `modeling/calculation/eigenvalues/array` | 3 |
| `modeling/calculation/projected/eigenvalues/array` | 3 |
| `modeling/calculation/projected/array` | 4 |
| `modeling/calculation/dos/total/array` | 2 |
| `modeling/calculation/dos/partial/array` | 3 |

扫描持续到文件末尾，逐字节计算 SHA-256，并在读取后复核文件身份。解析器对所有节点检查 XML 语法和深度，继续提取数组之后的版本、执行参数、费米能和收敛标志。summary 跳过数组数值。DOSCAR、EIGENVAL 和 PROCAR 各自校验实际返回的数值记录。

### Spinor 轨道投影

`read_electronic_context(view="spinor_projections")` 复用上述 XML 流式检查，要求单个 `calculation`、执行 `LNONCOLLINEAR=T`、明确 SOC 状态、`LHFCALC=F`、`LORBIT=11` 和有限非零 `SAXIS`。主投影数组须有 ion/band/kpoint/spin 四个维度、完整的九个 s/p/d 轨道列与 `spin1` 至 `spin4` 四组。每组逐行核对 k 点、带和离子计数，校验全部数值，并仅保留请求页内的投影记录。每页附原始 `SAXIS` 和 spinor 基底。多次计算、杂化、`KPOINTS_OPT` 和其他投影布局继续按不支持处理。科学覆盖以真实样本记录为准。[字段契约](../DATA_SCHEMA.md#51-原生电子结构读取结果phase-3-pr-1)

## 2026-12-12 补记

[ADR 0023](0023-scientific-table-export.md) 把同一调用内的私有缓存、行预算和验证协议扩展到结构、轨迹、
Bader、振动与 PWSCF 的固定表。新表以 `table.*` 标识，清单与电子分析的 `analysis` 字段互斥。
四种电子数据集的选择、列和数值语义保持不变。
