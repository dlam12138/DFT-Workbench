# ADR 0027 — VASP 离子帧只读读取与可信 `extxyz` 导出（MLIP 数据治理）

- 状态为 Accepted，日期为 2026-12-22。
- 增补 [ADR 0007](0007-dataset-export-and-manifest.md)、[ADR 0012](0012-data-export-publication.md)、[ADR 0015](0015-electronic-structure-phase3.md)、[ADR 0020](0020-xdatcar.md) 与 [ADR 0023](0023-scientific-table-export.md)，保留 [ADR 0003](0003-workspace-and-path-security.md)、[ADR 0004](0004-result-envelope-and-error-codes.md)、[ADR 0005](0005-interface-parity-and-mcp-transport.md) 与 [ADR 0026](0026-cross-platform-local-host.md) 的全部契约，不替代既有决定。

## 背景

面向机器学习原子间势（MLIP，如 MACE/ASE）的训练数据清洗需要按离子步对齐晶胞、笛卡尔坐标、逐原子受力、精确能量定义、应力张量、电子收敛状态与磁矩证据。

既有能力无法完整支撑该闭环：

1. `vasp.inspect_calculation` 只返回末步汇总力统计与末步能量，不包含逐帧逐原子受力与中间步收敛状态。
2. `vasp.read_xdatcar` 只读取 `XDATCAR` 中的保存帧分数坐标，不包含能量、受力、应力、电子收敛或磁矩。
3. 直接让 `data_export` 读取 `OUTCAR` 会违反单业务实现与禁止跨插件内部导入的工程规则。

同时，2026-12-21 对公开催化归档的压测表明，真实 `OUTCAR` 常伴随旧版本、缺失 `POSCAR` 元素行、`****`/`NaN` 数值溢出、未完成截断尾步或缺失 `stress and forces` 可信度等脏数据情况，必须在源头以有界、诚实、可追溯的方式逐帧标记。

## 决定

采用严格分层的两增量架构，拆分为「只读离子帧读取」与「受门禁清洗导出」两层：

### 增量 1（本次实施）：`vasp.read_ionic_frames`

在 `vasp` 插件内新增固定单文件只读命令 `vasp.read_ionic_frames`：

1. **单一源文件与安全边界**：经 `table_reader.py` 复用 `WorkspaceRegistry` 与 `BoundedLineReader`，仅读取选定计算目录的 `OUTCAR`；绝不打开、枚举或散列 `POTCAR`、`WAVECAR`、`CHGCAR`、`CHG` 或其他伴随文件。
2. **资源预算与多运行拒绝**：单文件上限取 `min(128 MiB, security.max_file_size_bytes)`，最多 `2,000,000` 行、`16,384` 帧、`512,000` 个原子-步记录、`4,096` 原子。检测到多个 `vasp.` 行首运行头时直接以 `CALCULATION_INVALID (frames_multiple_runs)` 拒绝，要求用户先拆分拼接运行。
3. **逐帧语义与原始符号约定**：
   - 保留三套独立能量定义（`free_energy_TOTEN_eV`、`energy_without_entropy_eV`、`energy_sigma_to_zero_eV`），缺失或溢出保持 `null`，禁止相互回退。
   - `stress_kbar` 保留 VASP `OUTCAR` `in kB` 原始六分量顺序（`[xx, yy, zz, xy, yz, zx]`）与原始符号约定，不在读取层隐式改号或换算。
   - 仅当 `VRHFIN` 与 `ions per type` 在序言中完整匹配且总和等于 `NIONS`、符号均属已知元素表时标记 `species_verified = true`；否则保持 `elements = null` 并写入 `species_unverified`。
   - 脏帧绝不静默丢弃：力块含 `*`/`NaN`/`Inf`/平方溢出、原子数不匹配、或出现 `stress and forces are not correct` 时扣留对应数组/应力为 `null`，并逐帧记录封闭词表 `dirty_reasons`。
   - 记录电子收敛（`EDIFF` → `true`、`NELM` → `false`、未知 → `null`）、总磁矩（共线标量或 spinor 三分量向量）与截断尾步标记 `truncated_final_step`。
4. **调用期缓存与整行分页**：沿用 `table_reader.py` 的单次顶层调用缓存与 `core/pagination.py` 的 `paged_result`。`include_sites=false` 返回紧凑逐帧审计行；`include_sites=true` 按最多 128 位点分块返回笛卡尔坐标与逐原子受力，且受 `192 KiB` 页字节上限约束。

### 增量 2（已实施，2026-12-23）：`data_export.export_extxyz` 与独立回读

在 `data_export` 插件内新增 `data_export.export_extxyz`（`extxyz.py` 与 `publication.py:publish_extxyz`），并扩展 `data_export.validate` 支持 `mlip.vasp_extxyz` V2 清单与 Extended XYZ 语义回读：

1. 仅通过 `PluginContext.call` 消费 `vasp.read_ionic_frames` 公共页，禁止导入 `vasp` 内部解析器。
2. 施加显式可配置的清洗门禁（例如 `require_electronic_converged`、`require_valid_forces`、`require_valid_stress`、`max_force_eV_per_A`、能量与自旋范围）。
3. 在导出层显式将 VASP `in kB` 应力转换为 ASE/MACE 惯例的 `eV/Å³`（系数 `-0.1 / 160.2176634`），并在清单中记录能量定义、转换公式与单位。
4. 沿用 [ADR 0012](0012-data-export-publication.md) 的 manifest-last no-replace 发布协议，在 V2 清单中完整保存来源 SHA-256、门禁阈值、保留/剔除帧明细及剔除原因统计；由 `data_export.validate` 独立回读核验文件哈希、帧数、元素、晶胞与能量/受力语义。

## 备选与理由

- **在 `data_export` 内直接解析 `OUTCAR`**：会造成两套解析实现并突破插件隔离边界，违反单一业务实现原则，故放弃。
- **在读取层直接丢弃脏帧或自动把 `stress_kbar` 改号为 `eV/Å³`**：会破坏原始读取与清洗转换的职责边界，也掩盖未收敛帧、溢出帧与截断尾步证据；因此由读取层保留原始符号并显式标注 `dirty_reasons`，把筛选与单位换算集中到导出层。
- **仅依赖 `vasprun.xml`**：部分公开与本地催化归档仅保留 `OUTCAR`（或 XML 缺失/损坏）；先完成只读 `OUTCAR` 离子帧读取可覆盖更广场景，后续仍可用 XML 做独立交叉核对。

## 后果与边界

- 新增公开只读工具 `vasp.read_ionic_frames`（增量 1）与导出工具 `data_export.export_extxyz`（增量 2），总公开工具数增至 **55**，默认加载增至 **23**，三入口（Python/CLI/MCP）自动保持同路。
- 本决定不扩大现行 `6.4.0`–`6.5.0` 版本比较门禁矩阵；`vasp.read_ionic_frames` 与 `data_export.export_extxyz` 遇旧版本帧时诚实保留 `vasp_version_status = "unsupported"` 并标记 `partial`，不赋予比较准入或 MLIP 训练科学合格结论。
