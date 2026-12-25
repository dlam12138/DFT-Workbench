# ADR 0032 — 催化静态协议 v2、CI-NEB 路径读取、鞍点联动与反应自由能 ΔG

- **状态** Accepted
- **日期** 2026-12-25
- **关联** 扩展 [ADR 0018](0018-static-chemistry.md)（静态能量审计与表面反应）与 [ADR 0019](0019-vibration-thermochemistry.md)（OUTCAR 振动与热力学校正）；无被替代决定。

## 背景

在完成 [ADR 0026](0026-cross-platform-local-host.md)–[ADR 0031](0031-slurm-site-runtime-adaptation.md) 的跨平台底座、MLIP `extxyz` 治理、确定性科研工序、受控派生输入生成与真实 Slurm 闭环后，对主线功能缺口执行收敛裁剪，优先补齐直接服务于非均相催化科研审计与自由能核算的两大核心缺口：

1. **静态催化与过渡态审计过于狭窄**：既有 `neutral-static-pbe-v1` 仅放行非自旋极化（`ISPIN=1`）、无色散（`IVDW=0`）、无偶极修正（`LDIPOL=F`）、`ISMEAR=0`、`ALGO=Normal` 的单点；真实催化表面体系普遍涉及共线自旋极化（`ISPIN=2`）、DFT-D2/D3 色散修正、偶极修正及金属 Methfessel–Paxton 展宽。同时 `catalysis.barrier` 仅做三单点静态能量差，无法读取 CI-NEB 路径或联动振动唯一虚频核查一阶鞍点，也缺乏过渡金属磁矩/自旋态异常突变告警。
2. **热力学校正与催化自由能脱节**：`thermodynamics` 尚不支持软模低频熵截断（Truhlar 熵底），也缺乏将静态电子反应能与逐项谐振/理想气体自由能校正受控组合为反应自由能 $\Delta G$ / 活化自由能 $\Delta G^\ddagger$ 的公共入口。

其余缺口按差异化主线边界收敛：Slurm 跨站改派保留为后续高优候选项（ADR 0033，受信本机 CLI + 显式审批，不增 MCP 工具）；轨迹深化仅保留显式多段重启衔接与中间帧原子交换核验（ADR 0034，裁剪无依据扩散系数拟合）；带电表面、隐式溶剂、全布里渊区声子积分、跨组成 `LDA+U` 与 VTST Dimer 暂缓。

## 决定

在不新增内置插件（保持 **12 个**）、不新增 wheel 非 `.py` 运行资源（保持 **37 项**）、不修改 `pyproject.toml`/`scripts/build_delivery.py` 的前提下，新增 2 个公开只读工具（总公开工具 **57 → 59**，默认加载 **23 → 24**，starter 保持 **3**），并扩展既有 6 个只读工具的可选向后兼容参数：

1. **Opt-in 静态协议 `catalysis-static-pbe-v2` 与 `spin_audit`**（`vasp.audit_static_terms`，透传至 `catalysis.*`）
   - 默认仍为 `neutral-static-pbe-v1`，原有契约、错误码与阻断行为逐字保持不变。
   - 显式传 `protocol="catalysis-static-pbe-v2"` 时，在保留版本门禁（`6.4.3`/`6.5.0` 默认 PBE XC 投影）、单步收敛、电中性、势标题/价电子核对、晶胞与网格一致性和严禁读取 `POTCAR`/`WAVECAR`/`CHGCAR`/`CHG`/`LOCPOT` 的前提下，受控放行：
     - 共线自旋极化 `ISPIN=2`（`NUPDOWN=-1` 或非负整数且与 OUTCAR 总磁矩差 ≤0.1 μB）、合法长度 `MAGMOM`、以及通过 `BoundedLineReader` 从同一 `OUTCAR` 读出的共线原子投影磁矩（纳入同一组 TOCTOU 复核）；
     - DFT-D2/D3 色散修正 `IVDW` ∈ `{0, 10, 11, 12}`（兼容真实 VASP 6.4.3/6.5.0 将 `IVDW` 置于 `<incar>` 和 `OUTCAR` `IVDW = N specifies the selected vdW correction` 而非 `<parameters>` 的行为），且要求全组一致；
     - 偶极修正 `LDIPOL`/`IDIPOL`/`DIPOL`（周期项仅允许单轴 `IDIPOL` ∈ `{1, 2, 3}` 且全组一致，孤立项允许 `{1, 2, 3, 4}`；`LDIPOL=F` 时忽略真实 VASP XML `<parameters>` 默认占位 `DIPOL=[-100, -100, -100]`）；
     - `ISMEAR` ∈ `{0, 1, 2}`（孤立项强制 `ISMEAR=0`；周期项间要求 `ISMEAR`/`SIGMA` 一致，孤立项间要求 `SIGMA` 一致）；
     - `ALGO` ∈ `{"Normal", "Fast", "All", "Damped"}` 并与 XML `IALGO` ∈ `{38, 68, 58, 53}` 逐项核对。
   - 新增 `spin_audit` 结构化摘要（可配置 `magnetization_jump_threshold_mub`，默认 `0.5`）：检测孤立分子非整数磁矩、周期项间总磁矩突变/变化、同序或洁净表面前缀下的过渡金属（3d/4d/5d 与镧系）磁矩突变及自旋翻转，并记录缺失/损坏原子磁矩诊断与警告。
   - 仍拒绝带电体系、`LSOL`、`LUSE_VDW`、`EFIELD != 0`、`LDAU`、杂化、SOC/非共线与 `I_CONSTRAINED_M != 0`。

2. **新增只读 `vasp.read_neb`（默认加载）**
   - 仅经 `WorkspaceRegistry` 与白名单读取根 `INCAR`（必需，`IMAGES` 1–32）、可选根 `KPOINTS` 及 `00`..`{N+1:02d}` 子目录下的 `POSCAR`/`CONTCAR`/`OUTCAR`/`OSZICAR`；严禁探查或打开 `POTCAR`/`WAVECAR`/`CHG`/`CHGCAR`/`LOCPOT`。
   - 实施 symlink/junction/硬链接拒绝、256 MiB 组合字节预算及读前后 `(st_dev, st_ino, st_size, st_mtime_ns)` 与 SHA-256 TOCTOU 校验。
   - 核验全部 `N+2` 个图像共享原子数、有序物种与晶格（容差 `1e-4` Å），计算相邻 MIC 路径步长与累积反应坐标；提取 VTST NEB 投影/力/角度或原生 VASP `CHAIN + TOTAL` 受力块（按 `VTST > CHAIN > force_summary` 优先级确定 `effective_max_force_eV_per_A`），交叉核对 `OSZICAR` 能量与各图像 VASP 版本；在 `ISPIN=2` 时检测相邻图像总磁矩突变。
   - 仅在无阻断冲突、全图像能量可用且最高像不低于端点时计算正逆能垒与反应能；`vasp.read_neb` 自身 `transition_state_verified` 恒为 `false`。

3. **升级 `catalysis.barrier` 的鞍点与路径联动**
   - 保持向后兼容，新增可选 `protocol`、`magnetization_jump_threshold_mub`、`vibration_path`/`reaction_coordinate`/`assume_default_masses`/`min_imaginary_wavenumber_cm_inverse` 与 `neb_path`/`neb_climbing_image`。
   - 跨插件仅经 `PluginContext.call` 调用 `vasp.audit_static_terms`、`vasp.read_structure`、`vasp.read_vibrations` 与 `vasp.read_neb`（零跨插件静态 import）。
   - 验证 `vibration_path` 几何与 `transition_path` 一致、完成且无诊断告警，排除刚性平移后按阈值区分显著虚频与小虚频噪声；验证 `neb_path` 全部中间图像收敛且 `00`、`{N+1:02d}` 与攀升像几何分别绑定 `initial_path`、`final_path`、`transition_path`。
   - 输出 `saddle_verification_level`（`"none"` / `"neb_path_linked"` / `"local_first_order_saddle"` / `"neb_and_unique_imaginary_verified"`）与 `spin_state_consistent`；仅当收敛 CI-NEB 与唯一显著虚频均经几何绑定核验、且无冲突/未知项时置 `transition_state_verified=true`（仍附带弱势身份与 IRC/连接性需独立复核警告）。

4. **热力学 Truhlar 低频熵底**（`thermodynamics.harmonic` 与 `thermodynamics.ideal_gas`）
   - 新增可空参数 `low_frequency_cutoff_cm_inverse`（`1.0..500.0` cm⁻¹，省略时保持纯谐振）。
   - 启用时仅在振动熵 $S_{\text{vib}}$ 求和项中以 $\max(\varepsilon_i, \varepsilon_{\text{cut}})$ 替代小于截断值的正实频量子，保持 `zpe_eV`、`thermal_vibrational_energy_eV`、`vibrational_internal_energy_eV` 与 `vibrational_heat_capacity_eV_per_K` 不变，并同步更新 `vibrational_TS_eV`、`vibrational_helmholtz_eV` 及 `gibbs_correction_eV`。
   - 保持 `data["vibrations"]` 原有 7 键契约不变；截断元数据（`low_frequency_cutoff_cm_inverse`、`low_frequency_treatment`、`clamped_low_frequency_modes`、`unclamped_vibrational_entropy_eV_per_K`）置于响应顶层。
   - **零频与虚频仍严格阻断**，绝不因开启截断而自动吞并或剔除。

5. **新增只读 `catalysis.free_energy`（按需调用 `thermodynamics`）**
   - 维持 `catalysis/plugin.toml` 中 `depends = ["vasp"]` 不变；对需要热修正的项按需经 `PluginContext.call` 调用 `thermodynamics.harmonic` 或 `thermodynamics.ideal_gas`（插件未启用时以 `PLUGIN_DEPENDENCY_MISSING` 失败）。
   - 在 `core/tool_schema.py` 现有扁平 Schema 约束下使用等长平行一维数组与逗号分隔 `excluded_modes_specs`，逐项核验角色/模型配对、化学/晶胞/电子守恒及振动输入与静态结构的几何绑定。
   - 允许显式选择 `"none"`（零修正并记录 `explicitly_omitted=true` 与刚性基底抵消假设警告）；任意项静态审计或热修正未决时返回 `unknown` 且全部反应增量置 `null`。`solvation_correction_eV` 恒为 `null`。

## 备选方案与取舍

- **拒绝直接放宽 `neutral-static-pbe-v1`**：既有契约与历史测试绑定严格非磁性/无色散/无偶极语义；采用显式 opt-in `catalysis-static-pbe-v2` 保证零回归与审阅透明。
- **拒绝修改 `core/tool_schema.py` 支持嵌套对象**：扁平 Schema 是 Tier 1 公共契约与 MCP 兼容性保证；平行数组足以表达 2–8 项反应方程。
- **拒绝把 `thermodynamics` 设为 `catalysis` 硬依赖**：按需调用（沿用 `data_export -> electronic_structure` 模式）允许仅做静态审计的部署不加载 `thermodynamics`。
- **拒绝以低频截断放行零频/虚频**：Truhlar 近似仅用于抑制正实频软模对谐振熵的发散，不能掩盖未收敛结构或真实反应坐标。

## 安全与验证边界

- 静态依赖隔离：`catalysis` 绝不静态导入 `vasp` 或 `thermodynamics` 内部模块（受 `tests/test_governance_audit.py` 自动检查）。
- 零敏感正文泄露：所有新增读取路径严守允许文件名白名单与 `POTCAR`/`WAVECAR`/`CHGCAR`/`CHG`/`LOCPOT` 零接触约束。
- 实施与合成回归测试（`test_vasp_neb.py`、`test_catalysis_adr0032.py` 等）验证契约与数值公式；真实集群 CI-NEB 与磁性/色散/偶极催化体系的科学验收仍需在独立数据上完成并单独记录于 [P0_STATUS](../P0_STATUS.md)。

关联文档：[API](../API.md) · [DATA_SCHEMA](../DATA_SCHEMA.md) · [PLUGINS](../PLUGINS.md) · [DEVELOPMENT_TASKS](../DEVELOPMENT_TASKS.md) · [P0_STATUS](../P0_STATUS.md)
