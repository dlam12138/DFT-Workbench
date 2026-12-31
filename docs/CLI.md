# CLI

[← README](../README.md) · [简体中文说明](README.zh-CN.md) · [公共 API](API.md) · [MCP 接入](MCP.md) · [当前验证范围](P0_STATUS.md)

> [!NOTE]
> 本机宿主支持原生 Windows、Linux 与 macOS（CPython 3.13）。CLI 在分派命令、读取配置或创建 home 前检查平台；其他操作系统以 `PLATFORM_UNSUPPORTED` 退出 2。`mcp serve` 入口失败时 stdout 保持为空，即使显式传入顶层 `--json` 也只写 stderr；普通 `--json` 命令的平台拒绝仍输出 JSON 错误对象。省略 `--home` 时先查 `DFTW_HOME`，再按 OS 选择 Windows `%APPDATA%\dft-workbench`、macOS `~/Library/Application Support/dft-workbench` 或 Linux `$XDG_CONFIG_HOME/dft-workbench`（回退 `~/.config/dft-workbench`）。远端 Slurm 仍通过本机 OpenSSH 使用 POSIX/Bash 脚本。[ADR 0026](adr/0026-cross-platform-local-host.md)（取代 [ADR 0014](adr/0014-windows-host-only.md)）

从源码开始体验时，[公开 Si 演示](MCP.md#合成硅算例的交付验证)可选 `--with-mcp`，在两个独立服务间传递并核验坐标表。该选项属于示例脚本。

## 核心与工作区

```powershell
dftw doctor
dftw plugins list
dftw plugins enable vasp
dftw plugins disable vasp

dftw workspace add --name catalyst-project --path "D:\DFT\project"
dftw workspace list
dftw workspace remove catalyst-project

dftw tools list
dftw --json call core.echo --params '{"message":"hello"}'
dftw --json call vasp.scan_workspace --params '{"workspace_id":"catalyst-project"}'
dftw mcp serve
```

`workspace add` 是由本机受信用户执行的管理操作；Agent 不应获得任意路径注册能力。科学插件调用经 `Runtime.call` 共享实现，不在 CLI 中重复 VASP 解析逻辑。工作区工具使用 `workspace_id` 和相对路径。

独立用户工作区使用三分区布局：`inbox` 放在 `security.output_root` 之外，`runs` 和 `deliverables` 位于输出根目录内。省略 `--inbox-root` 时，inbox 使用仓库中被 Git 忽略的 `user-workspace/<id>/inbox`；指定时可选择其他本机目录，但仍须与输出根物理分离。命令形式为 `dftw workspace init --id ID [--name NAME] [--inbox-root PATH]`：

```powershell
dftw workspace init --id catalyst --name "Catalyst project" --inbox-root "D:\DFT\inbox"
dftw workspace paths catalyst
dftw workspace collect catalyst --task static-review --run-id RUN_ID
dftw workspace collect catalyst --task plots --sumo-manifest "sumo/RUN_ID/manifest.json"
```

`workspace collect` 只复制经核验的已发布结果，写入 no-replace 的 `collection_manifest.json`；`--run-id` 与 `--sumo-manifest` 必须且只能指定一个来源。路径和清单 schema 见 [DATA_SCHEMA](DATA_SCHEMA.md)，安全边界见 [SECURITY](SECURITY.md)。

冷启动诊断和 Sumo 配置引导是受信本机命令，不进入模型工具列表：

```powershell
dftw setup check
dftw setup check --component compute --profile SITE_ID
dftw setup check --component sumo
dftw setup sumo --python-executable "D:\sumo-env\Scripts\python.exe" --output-root "D:\DFT\output" --timeout-seconds 30
```

`setup check` 可在不存在或空 home 上先于 `starter init` 运行且零写入；退出码 `0` 表示就绪或允许跳过可选项，`1` 表示发现可修复问题，`2` 表示参数、平台或主配置错误。Sumo 检查使用隔离的临时配置。compute 检查在本地离线核对 SSH 主机公钥记录和身份文件元数据，并提示缺少已登记输入集合的站点。`setup sumo` 必须提供 `--python-executable PATH`，并可选传入 `--output-root PATH`、`--timeout-seconds INT` 或 `--no-probe`。

## VASP 读取与比较

```powershell
dftw --json call vasp.scan_workspace --params '{"workspace_id":"catalyst-project"}'
dftw --json call vasp.scan_workspace --params '{"workspace_id":"catalyst-project","relative_path":"archive","fingerprint":"p0_sha256"}'
dftw --json call vasp.compare_calculations --params '{"workspace_id":"catalyst-project","calculation_paths":["calc-001","calc-002"],"purpose":"encut_convergence"}'
dftw --json call vasp.read_doscar --params '{"workspace_id":"catalyst-project","calculation_path":"calc-001","view":"total","limit":64}'
dftw --json call vasp.read_eigenval --params '{"workspace_id":"catalyst-project","calculation_path":"calc-001","view":"states","limit":64}'
dftw --json call vasp.check_stage_handoff --params '{"source_workspace_id":"catalyst-project","source_calculation_path":"relax","target_workspace_id":"catalyst-project","target_calculation_path":"static"}'
```

第一条命令只查看目录、名称与大小。对已停止写入的归档，可用第二条命令检查重复的 P0 文件集。
将 `archive` 换成工作区下的目录，或省略 `relative_path` 扫描整个登记目录内允许的深度。
先检查 `truncated` 和 `fingerprints.skipped`。如果结果或 512 MiB 读取量超限，请缩小到子目录再查。
`fingerprints.identical_p0_groups` 只列本次成功读取中重复的组，缺件和未比较的文件仍需另行核对。
[指纹与跳过原因](DATA_SCHEMA.md#归档指纹)

`vasp.check_stage_handoff` 比较松弛阶段 `CONTCAR` 与静态阶段 `POSCAR` 的受限交接证据，并报告收敛和参数差异；字节相同不证明几何等价。

`vasp.compare_calculations` 默认使用 `settings_audit`，也可请求 `encut_convergence`、`kmesh_convergence`、`lattice_scan` 或 `energy_ranking`。能量定义和扫描协议以 Schema 声明值为准。命令记录证据和限制，不执行能量排序；公开 R1 的 `energy_ranking` 在缺少 execution-bound potential identity 时保持 `unknown`。完整输出和容差见 [API](API.md) 与 [DATA_SCHEMA](DATA_SCHEMA.md)。

比较适用性要求行首 OUTCAR 运行头中的完整版本号，同时核对解析到的 XML 版本。支持精确的 `6.4.0`、`6.4.1`、`6.4.2`、`6.4.3` 和 `6.5.0`。存在无法识别的 header 时，适用性保持 `unknown`。同一目录内的版本冲突产生 `version.source_conflict`，两目录版本不同产生 `version.mismatch`。收敛扫描随即停在单点回读，跨点能量差与拟合保持空值。比较 active-U 数组还要求证明结构元素顺序与 TITEL 元数据行的对应关系，并逐个独立检查子数组。ENCUT 扫描点使用 XML 优先的比较值。能量来源只有在定义相同且末步可证明对齐时才比较。字段解释见 [API](API.md) 与 [DATA_SCHEMA](DATA_SCHEMA.md)。

## 结构分析

先用默认 VASP 插件的 `read_structure` 确认元素和位点序号。结构读取需要现有的 pymatgen 环境。
以下示例在已登记的 `catalyst-project` 中检查 `relax` 目录。结构参数 `source` 默认是
`POSCAR`。查看松弛后结构请明确选择 `CONTCAR`。位点从 1 开始。

```powershell
dftw --json call vasp.read_structure --params '{"workspace_id":"catalyst-project","calculation_path":"relax","source":"CONTCAR","limit":10}'
dftw plugins enable structure_analysis
dftw --json call structure_analysis.distance --params '{"workspace_id":"catalyst-project","calculation_path":"relax","source":"CONTCAR","site_a":1,"site_b":2}'
dftw --json call structure_analysis.neighbors --params '{"workspace_id":"catalyst-project","calculation_path":"relax","source":"CONTCAR","site_index":1,"cutoff_a":3.0,"periodic_axes":"ab"}'
dftw --json call structure_analysis.relaxation --params '{"workspace_id":"catalyst-project","calculation_path":"relax","constraint_tolerance":0.000001}'
```

例中的 3 Å 是几何截断示例，请按实际材料选择。薄层示例假设真空沿第三条晶格方向，故选
`ab`。孤立分子可选 `none`，默认 `abc` 保留三个周期方向。比较松弛前后时先确认原子顺序未变。
`constraints.violated_components` 按初始结构的直接坐标约束计数，独立检查收敛请用
`vasp.check_convergence`。[几何定义](DATA_SCHEMA.md#结构几何与松弛)

怀疑同种原子的编号变化时，可在原有松弛检查中开启位点顺序核查。

```powershell
dftw --json call structure_analysis.relaxation --params '{"workspace_id":"catalyst-project","calculation_path":"relax","periodic_axes":"ab","check_site_order":true}'
```

比较 `rms_displacement_A` 与 `site_order_check.minimum_rms_displacement_A`。
例如两个 Si 的编号互换可能降低几何匹配后的位移。遇到 `lower_rms` 时按
`site_index` 和 `geometric_final_site` 查对源文件及过程帧。遇到 `ambiguous` 时
按 `ambiguous_elements` 核实，保留未知位点。约束和表格导出始终使用原始编号。
规模超过限制时去掉 `check_site_order` 可单独检查原始位移和约束。

## Quantum ESPRESSO

已有 PWSCF 文本时，先在本机启用 `qe`。沿用已登记的工作区，例如 `project`。
下面的静态算例位于 `scf/pw.out`。不需要安装或运行 Quantum ESPRESSO。

```powershell
dftw plugins enable qe
dftw --json call qe.inspect_calculation --params '{"workspace_id":"project","calculation_path":"scf"}'
dftw --json call qe.read_scf --params '{"workspace_id":"project","calculation_path":"scf","view":"iterations","limit":20}'
dftw --json call qe.read_forces --params '{"workspace_id":"project","calculation_path":"scf","cycle_index":1}'
```

变胞例子使用 `cell/aiida.out`。仅在已确认输入目标为 0 kbar 时传入下例数值。
不知道目标时省略该参数，仍可查看各轮的压力和能量记录。

```powershell
dftw --json call qe.inspect_calculation --params '{"workspace_id":"project","calculation_path":"cell","source":"aiida.out","target_pressure_kbar":0}'
```

核对 `optimization.geometry_checks` 中优化结束轮和复算轮的检查结果。若有 `force_mask_possible`，
要查原计算的坐标约束。若末轮缺力，可通过 `qe.read_scf` 找到有力的轮次后显式选取。
保留所选轮次，不能用较早的力代替末轮数据。跨计算比较前须另行核对赝势、组分和物理设置。
[完整参数](API.md#quantum-espresso)

## Bader 积分

先读取已有的 ACF.dat。检查 `charge_balance`、`vacuum_charge` 和 `reported_total`。
如果尚不清楚生成该表的密度和长度单位，请保留无归属的原始积分。

```powershell
dftw --json call vasp.read_bader --params '{"workspace_id":"project","calculation_path":"static"}'
```

以下示例假定已独立确认输入为电子密度，表中坐标单位为 Å，CONTCAR 是同一计算的有序结构。

```powershell
dftw plugins enable structure_analysis
dftw --json call structure_analysis.bader_sites --params '{"workspace_id":"project","calculation_path":"static","source":"CONTCAR","density_kind":"electron_density","length_unit":"angstrom"}'
```

`element_integrals` 按元素汇总原子分区积分，真空项单列。若返回 `unknown`，先看 `blocking_reasons`。
例如 `positions_mismatch` 时核对结构版本与原子次序，`volume_mismatch` 时核对单位、晶胞和真空体积。
不可凭拟合成功倒推输入单位，也不可将积分直接作为原子净电荷。
[参数](API.md#bader-积分) · [数据契约](DATA_SCHEMA.md#bader-积分)

## 轨迹检查

选择已有的 XDATCAR 目录。以下示例查看从第一帧起每隔十帧保存的第 1、2 号位点坐标，
然后逐帧计算所有原子的位移并跟踪这两个位点的最短距离。

```powershell
dftw --json call vasp.read_xdatcar --params '{"workspace_id":"project","calculation_path":"md","site_indices":[1,2],"stride":10,"limit":20}'
dftw plugins enable structure_analysis
dftw --json call structure_analysis.trajectory --params '{"workspace_id":"project","calculation_path":"md","pair":[1,2],"periodic_axes":"abc"}'
```

先看 `frame_count` 和打印的 `configuration_number`。若只检查一段，传入从 1 开始的
`start_frame`、`end_frame`。`site_indices` 也会改变位移统计的范围。
`step.rms_A` 是相对上一保存帧的均方根位移，`pair.distance_A` 是当前帧的配对距离。
检查晶胞变化、周期方向和采样密度。薄层若需忽略第三方向的周期性，传 `periodic_axes="ab"`。
`trajectory_sequence` 表示编号发生重复或回退，应选择单个连续计算归档。
显式衔接多段重启目录或核验中间帧原子交换时，使用以下可选参数（不推断时间步或扩散系数，见 [ADR 0034](adr/0034-trajectory-restart-linking-and-exchange-verification.md)）：

```powershell
dftw --json call structure_analysis.trajectory --params '{"workspace_id":"project","segment_paths":["md-part1","md-part2"],"deduplicate_overlap":true,"check_site_exchange":true,"periodic_axes":"abc"}'
```

[参数](API.md#轨迹检查) · [计算定义](DATA_SCHEMA.md#轨迹检查)

## 离子帧读取

按离子步读取单个 `OUTCAR` 的能量、受力、应力、电子收敛、磁矩与脏帧标记，用于 MLIP 数据清洗前审计：

```powershell
# 紧凑逐帧审计（不含逐原子数组）
dftw --json call vasp.read_ionic_frames --params '{"workspace_id":"project","calculation_path":"relax"}'
# 按 128 位点分块读取笛卡尔坐标与受力
dftw --json call vasp.read_ionic_frames --params '{"workspace_id":"project","calculation_path":"relax","include_sites":true,"start_frame":1,"end_frame":5,"limit":2}'
```

先核对 `dirty_frame_count`、`truncated_final_step`、`species_verified` 与每帧 `dirty_reasons`。
`stress_kbar` 保留 VASP 原始 `in kB` 符号；如需 `extxyz` 训练导出须待 ADR 0027 增量 2。
[参数](API.md#离子帧读取) · [数据契约](DATA_SCHEMA.md#离子帧读取)

## 振动与热力学

首先检查 OUTCAR。确认计算结束、电子收敛、质量和 Hessian 覆盖，再选择模型。
下面用受限位移的吸附物和气相双原子分子演示，目录名和刚性模式序号需按自己的计算替换。

```powershell
dftw --json call vasp.read_vibrations --params '{"workspace_id":"project","calculation_path":"ads-vib"}'
dftw plugins enable thermodynamics
dftw --json call thermodynamics.harmonic --params '{"workspace_id":"project","calculation_path":"ads-vib","temperature_k":298.15}'
dftw --json call vasp.read_vibrations --params '{"workspace_id":"project","calculation_path":"gas-H2"}'
dftw --json call thermodynamics.ideal_gas --params '{"workspace_id":"project","calculation_path":"gas-H2","temperature_k":298.15,"pressure_pa":100000,"geometry":"linear","symmetry_number":2,"electronic_degeneracy":1,"rigid_modes":[2,3,4,5,6]}'
```

气相示例假定第 1 个模式是伸缩，2–6 是已核对的刚性运动。不要照序号盲删低频。
`pressure_pa` 为分压，1 bar 等于 100000 Pa。简谐模型的 0 K 结果可用于提取零点能。
若出现 `imaginary_modes_remaining` 或 `zero_modes_remaining`，先核查结构、力和模式。
`rigid_projection_incomplete` 表示刚性子空间覆盖不足，需复核原始计算。
若 `blocking_reasons` 含 `missing_mass_evidence`，优先寻找带运行质量汇总的原始 OUTCAR。
若短输出只有完整势头、`mass_evidence.defaults_available` 为 true，且已另行核实没有改写质量，
在读取和校正的参数中都加入 `"assume_default_masses":true`。先重新检查刚性投影再指定模式。
报告时注明 `assumed_potential_defaults` 及实际采用的质量，勿用于同位素替换。

[输入范围](API.md#振动与热力学) · [数值语义](DATA_SCHEMA.md#振动与热力学)

## 静态能量与催化分析

先确认已登记的同一工作区内有可核查的单点计算。每项需要 POSCAR、INCAR、KPOINTS、OUTCAR 和
vasprun.xml。若有 CONTCAR 或 OSZICAR 也会核对。以下示例以洁净表面 *、吸附态 H* 和 H₂ 为例，
均使用同一能量定义。运行前核对 H₂ 是所需参考态，薄层覆盖度和真空符合研究目的。

```powershell
dftw --json call vasp.audit_static_terms --params '{"workspace_id":"catalyst-project","calculation_paths":["H-on-slab","clean","H2"],"roles":["periodic","periodic","isolated"]}'
dftw plugins enable catalysis
dftw --json call catalysis.adsorption_energy --params '{"workspace_id":"catalyst-project","adsorbed_path":"H-on-slab","clean_path":"clean","reference_path":"H2","reference_kind":"half_diatomic","adsorbate_count":1}'
dftw --json call catalysis.reaction_energy --params '{"workspace_id":"catalyst-project","calculation_paths":["H-on-slab","clean","H2"],"roles":["periodic","periodic","isolated"],"coefficients":[2,-2,-1]}'
dftw --json call catalysis.barrier --params '{"workspace_id":"catalyst-project","initial_path":"initial","transition_path":"candidate","final_path":"final"}'
dftw --json call vasp.read_neb --params '{"workspace_id":"catalyst-project","calculation_path":"neb"}'
dftw --json call catalysis.barrier --params '{"workspace_id":"catalyst-project","initial_path":"initial","transition_path":"candidate","final_path":"final","protocol":"catalysis-static-pbe-v2","neb_path":"neb","vibration_path":"ts-vib"}'
dftw plugins enable thermodynamics
dftw --json call catalysis.free_energy --params '{"workspace_id":"catalyst-project","calculation_paths":["H-on-slab","clean","H2"],"roles":["periodic","periodic","isolated"],"coefficients":[2,-2,-1],"temperature_k":298.15,"thermal_models":["harmonic","none","ideal_gas"],"vibration_paths":["ads-vib",null,"gas-H2"],"excluded_modes_specs":["","","2,3,4,5,6"],"pressures_pa":[null,null,100000],"geometries":[null,null,"linear"],"symmetry_numbers":[null,null,2],"electronic_degeneracies":[null,null,1],"protocol":"catalysis-static-pbe-v2","low_frequency_cutoff_cm_inverse":100}'
```

第二个计算示例使用整条反应 2* + H₂ → 2H*，反应能是上述单个 H 吸附能的两倍。
候选能垒另需三个结构的独立静态计算；如需联动鞍点验证与磁性/色散/偶极审计，显式指定
`protocol="catalysis-static-pbe-v2"` 及 `neb_path`/`vibration_path`。`catalysis.free_energy`
按需调用 `thermodynamics` 合成反应自由能（`low_frequency_cutoff_cm_inverse` 仅作用于正实频熵项）。

查看 `audit.conflicts`、`audit.unknowns` 和 `chemistry_conflicts`。例如 `geometry.periodic_cell`
表示需核对周期晶胞，`method.default_pbe` 表示证据不足以确认支持的 PBE 分支。
若出现 `geometry.repeated_state`，请检查所选状态是否仅原子排序或整体平移不同。
`elements_unbalanced` 时请核对参考类型、系数和每晶胞吸附物个数。不要将不同网格的表面改标为
孤立分子。只有 partial 结果才含条件性的能量差，仍需复核参考态。
[明确适用条件](DATA_SCHEMA.md#静态能量与催化分析)

## 跨目录收敛分析

对同一工作区内已有的计算目录启用 `convergence`，并指定能量阈值，单位为 meV/atom。

```powershell
dftw plugins enable convergence
dftw --json call convergence.analyze --params '{"workspace_id":"catalyst-project","calculation_paths":["cutoff-400","cutoff-450","cutoff-500","cutoff-550"],"scan_type":"encut","energy_tolerance_mev_per_atom":1}'
```

`scan_type` 还可选 `kmesh`（无偏移规则 Γ 网格）和 `lattice`（固定分数坐标的均匀晶胞缩放）。使用 `energy_quantity` 选择一种明确的能量定义。判定限于传入样本及其可比性证据，输出保留缺失值和不满足判定的原因。示例阈值由调用者按研究目标指定。见 [数据契约](DATA_SCHEMA.md#54-跨目录收敛分析)。

`lattice` 可附加 `fit_lattice: true` 请求五点局部二次拟合。拟合使用同一请求能量阈值限制最大残差，并要求唯一采样最低点两侧各有两个样本及有效的局部曲率与顶点。结果限于提交的局部能量曲线。其他扫描类型启用此参数时返回 `ARGUMENT_INVALID`。

## 导出科学数据表

先确认工作区已登记，数据源可单独读取。使用默认插件就能导出一张原始结构表。以下 PowerShell 示例假定已有对应文件。

```powershell
dftw --json call data_export.export_table --params '{"workspace_id":"project","calculation_path":"relax","dataset":"structure","source":"CONTCAR","format":"csv","output_path":"tables/final.csv"}'
dftw --json call data_export.validate --params '{"manifest_path":"tables/final.csv.manifest.json"}'
```

如已启用 `structure_analysis`，可选定保存帧并追踪位点对。已有 PWSCF 输出且启用 `qe` 时，也可导出各轮电子步。
每次选一个数据集，工具内部处理翻页。切换筛选条件时指定新文件名。

```powershell
dftw --json call data_export.export_table --params '{"workspace_id":"project","calculation_path":"md","dataset":"trajectory","pair":[1,2],"start_frame":2,"end_frame":10,"format":"json","output_path":"tables/pair-1-2.json"}'
dftw --json call data_export.export_table --params '{"workspace_id":"project","calculation_path":"pw","dataset":"qe_iterations","source":"scf.out","format":"csv","output_path":"tables/scf.csv"}'
```

查看返回的 `output_path` 和 `manifest_path`，两者都相对配置的输出根。
再次核验时保留相邻文件和相对路径。核验的 `data.verified=true` 只说明文件关系及可重建的列关系通过，
仍需查 `data.status` 和原清单的 `warnings`。出现 `OUTPUT_EXISTS` 时先核对已有产物，另选新路径。
超限可缩小帧区间或位点选择。缺少科学证据时检查对应[上游命令与选项](API.md#科学数据表导出)。

## 受门禁导出 Extended XYZ（MLIP）

启用默认 `vasp` 与 `data_export` 插件即可从只读 `OUTCAR` 清洗并导出 Extended XYZ，应力自动从 VASP `in kB` 转换为 ASE/MACE `eV/Å³`（`-0.1 / 160.2176634`）：

```bash
dftw --json call data_export.export_extxyz --params '{"workspace_id":"project","calculation_path":"relax","energy_quantity":"energy_sigma_to_zero_eV","energy_key":"REF_energy","forces_key":"REF_forces","stress_key":"REF_stress","max_force_ev_per_a":5.0,"require_valid_stress":true,"output_path":"mlip/relax.extxyz"}'
dftw --json call data_export.validate --params '{"manifest_path":"mlip/relax.extxyz.manifest.json"}'
```

存在被过滤帧、非受支持 VASP 版本或部分缺失应力时，导出返回 `status="partial"` 并在清单中保留 `rejected_frames` 与 `rejection_counts`。[参数契约](API.md#受门禁-extxyz-导出) · [清单结构](DATA_SCHEMA.md#受门禁-extxyz-导出)

## 电子结构分析与导出

VASP 的 `read_electronic_context`、`read_doscar`、`read_eigenval` 和 `read_procar` 提供有界原始数据页。启用可选 `electronic_structure` 后，可通过共享 Runtime 调用 DOS/PDOS、bands、带隙和 d 带中心分析。

电子上下文的 summary 包含 OUTCAR 报告的单值或三分量总自旋磁矩及基底。[结果字段](DATA_SCHEMA.md#51-原生电子结构读取结果phase-3-pr-1)

如果 POSCAR 缺少可靠元素名，摘要返回 `partial`，命令退出码为 0。此时请查看警告和 `vasp.inspect_calculation` 结构的 `source_file`。需要元素名的 `view="sites"` 返回 `unsupported_layout`，退出码为 2。

```powershell
dftw --json call vasp.read_electronic_context --params '{"workspace_id":"catalyst-project","calculation_path":"calc-001"}'
dftw --json call vasp.read_electronic_context --params '{"workspace_id":"catalyst-project","calculation_path":"calc-001","view":"site_magnetization"}'
dftw --json call vasp.read_electronic_context --params '{"workspace_id":"catalyst-project","calculation_path":"soc-band","view":"spinor_projections","limit":64}'
dftw plugins enable electronic_structure
dftw --json call electronic_structure.dos --params '{"workspace_id":"catalyst-project","calculation_path":"calc-001","energy_reference":"calculation_fermi","limit":64}'
dftw --json call electronic_structure.d_band_center --params '{"workspace_id":"catalyst-project","calculation_path":"calc-001","e_min":-6,"e_max":0,"energy_reference":"calculation_fermi"}'
dftw --json call data_export.export --params '{"workspace_id":"catalyst-project","calculation_path":"calc-001","series_name":"ionic_energy","format":"csv"}'
dftw --json call data_export.export_electronic --params '{"workspace_id":"catalyst-project","calculation_path":"calc-001","dataset":"pdos","elements":["Ga"],"orbitals":["d"],"format":"csv"}'
```

分析续页使用返回的 `dataset_id` 作为 `expected_id`。`data_export.export_electronic` 负责 CSV/JSON 和独立回读；它通过公共命令按需调用 `electronic_structure`，但后者不是 `data_export` 的硬依赖。若分析插件未启用或未能加载，导出会在 staging 前返回 `PLUGIN_DEPENDENCY_MISSING`。布局、参考能量、分页和响应预算见 [ADR 0015](adr/0015-electronic-structure-phase3.md)。

> [!IMPORTANT]
> 导出不会默认覆盖已有数据文件或 manifest。重试前检查残留产物；取消或失败不承诺已完成写入回滚。

`data_export.export` 保留既有 CSV/JSON 名称、格式和 JSON 数据正文 schema `1.0`。新 manifest 使用 schema `2.0`；validate 将缺少版本或精确为 `1.0` 的旧 manifest 作为 legacy V1 读取，拒绝未知版本。完成 staged read-back 后，通过同卷 no-replace 操作先发布数据文件、最后发布 manifest。该过程是可恢复的两文件序列，不是原子文件对：中断可能留下只有数据文件的状态和 recovery record。选择新输出路径重试前，先对现有 manifest 调用 `data_export.validate`；命令不会自动删除最终文件，也不会续跑中断的发布。路径预检可能先创建配置的 output root 和父目录。

## 新空 home 的本地 starter

> [!NOTE]
> `NEW` 必须为空或不存在；不要先对它运行 `doctor` 等会创建文件的命令。若当前 PowerShell 终端设置了 `DFTW_CONFIG`，初始化前先运行 `Remove-Item Env:DFTW_CONFIG`。不要用清理已有 home 的方式满足初始化条件。

```powershell
dftw --home NEW starter init
dftw --home NEW knowledge fetch
dftw --home NEW knowledge search "ENCUT" --limit 3
# 将 search 返回的 chunk_id 代入下条命令
dftw --home NEW knowledge read --collection starter --chunk ck_...
```

`starter init` 是受信本地管理入口，不进入模型工具列表；它拒绝 `--config`、`DFTW_CONFIG` 和非空 home。该命令导出六张自有卡片到 `output/starter/topics`，并创建 `catalog/starter.toml`、`catalog/vocabulary.toml` 和 manifest，注册 `starter` workspace，仅启用 knowledge。starter 的 fetch 只读本地卡片，不接受 URL；目标版本保持 `unknown`。构建、安装和验收边界见 [DELIVERY](DELIVERY.md)。

## 科研资料库（knowledge）

```powershell
# 状态、来源清单、入库与重建
dftw --json knowledge status
dftw --json knowledge sources
dftw --json knowledge fetch --topic convergence
dftw --json knowledge fetch --document vasp-wiki-encut
dftw --json knowledge rebuild [--incremental]
dftw --json knowledge verify
dftw knowledge unlock --reason "stale after crash" --older-than 3600
dftw knowledge tombstone --document vasp-wiki-encut --reason "superseded"
dftw knowledge tombstone --document vasp-wiki-encut --reason "restore" --restore

# 只读检索与引用
dftw --json knowledge search "ENCUT 收敛" --target-version 6.5 --limit 5
dftw --json knowledge read --collection vasp-preparation --chunk ck_...
dftw --json knowledge bench --queries "DFT-Workbench/knowledge/evaluation/queries.toml" --synthetic "10000,100000"
# 等价通用入口
dftw --json call knowledge.search --params '{"query":"ENCUT","limit":3}'
```

`knowledge fetch` 只处理配置 catalog 中已登记的来源，不接受任意 URL；完整 catalog 为 `knowledge/catalog/sources.toml`，starter catalog 为 `catalog/starter.toml`。抓取、本地文件入库、重建、撤回、校验和评测均为本地维护操作，不注册为模型工具。没有单独的 `knowledge.import` 命令。OCR 由本地配置项 `[plugins.knowledge]` 控制，包括 `ocr_enabled`、`ocr_python_executable`、`ocr_site_packages`、`ocr_model_manifest`、`ocr_dpi` 和 `ocr_max_pages`；设置步骤见 [OCR_BACKEND](../knowledge/OCR_BACKEND.md)。

运行 `dftw --json knowledge verify` 核对活动代次全部修订和片段。退出码 `0` 表示核验通过，`1` 表示核验完成但有缺项或不一致，`2` 表示无法完成。已完成时请看 `data.ok`、`data.failure_counts` 和[明细](DATA_SCHEMA.md#知识库完整性报告)。顶层 `status` 表示命令执行结果。先保留报告和受影响修订，不要用重抓或覆盖原件代替检查。

检索返回 `match_mode=term_coverage` 时，部分英文词没有命中。请阅读对应片段并核对限定条件。游标升级到 v4 后，旧游标需要从第一页重新查询。

`knowledge bench` 报告采用 metric v2.0。`mrr_at_k_answerable` 与 `hit_at_k_answerable` 仅以 answerable 案例为分母；`expect` 表示可替代的支持文档集合，不是标准 Recall 标注。`mrr_answerable` 是带 cutoff 说明的兼容别名；`hit_at_5_answerable` 和 deprecated Recall alias 仅在 `limit=5` 时填写，其他 cutoff 为 `null`。没有 no-answer 样本时 `no_answer_accuracy` 为 `null`。

报告以新 UUID 保存 A/N/U 分母、执行错误、查询/索引/代码身份，以及有效撤回 ID 集合的 hash 和计数；不保存撤回原因或 ID 正文。bench 在搜索前和完整报告写入前核验身份；身份改变时以 `KNOWLEDGE_INDEX_BUSY` 返回 failed 报告，报告保存失败时返回 `KNOWLEDGE_SCHEMA_INVALID`。旧 metric v1 报告不覆盖，也不与 v2 直接比较。`hit_rate` 和 `forbidden_hits`（撤回文档泄漏）仍单独报告。

维护锁不会按时间自动失效。只有确认没有维护进程时，才使用带原因和最小年龄的 `unlock` 恢复；年轻锁仍返回 `KNOWLEDGE_INDEX_BUSY`：

```powershell
dftw --home $dftwHome knowledge unlock --reason "stale after crash" --older-than 3600
```

## Slurm 计算作业

`compute` 子命令使用与 `dftw call` 相同的 Workbench home。桌面环境使用 `dftw compute settings` 填写 SSH、Slurm 和输入配置；手动维护时，使用 `dftw compute init` 创建配置模板。

| 入口 | 行为 |
|---|---|
| `dftw compute settings` | 打开本机服务器设置窗口，保存站点并运行只读预检 |
| `dftw compute init` | 在本机独占创建服务器配置模板 |
| `dftw compute check PROFILE [INPUT_SET]` | 经 SSH 检查站点、分区、队列和记账。可加输入集合别名检查站端输入 |
| `dftw compute check-potcar PROFILE LIBRARY --alias ALIAS [...]` | 只读检查站端 `potcar_libraries` 别名，仅返回 `sha256`/`enmax`/`titel`/`vrhfin` 元数据（绝不回传 `POTCAR` 正文） |
| `dftw compute prepare-derived WORKSPACE --task TASK --profile PROFILE --potcar-library LIBRARY --nodes N --mpi-ranks R --threads-per-rank T --memory-mib-per-node M --walltime-min W [--result-set basic|dos|band] [--case-id ID ...]` | 从已归档且核验通过的 `derived_inputs` 工序批量生成 schema `4.0` 计算计划（提交时在站端装配 `POTCAR`） |
| `dftw compute reassign SOURCE_RUN_ID --to-profile TARGET [--input-set SET | --potcar-library LIB] [--nodes N --mpi-ranks R --threads-per-rank T --memory-mib-per-node M --walltime-min W] [--result-set basic|dos|band] [--reason TEXT] [--check-site] [--check-potcar] [--allow-active-source]` | 从冻结源计划生成全新未批准的目标站点计划与本地谱系（不自动提交或取消原作业，[ADR 0033](adr/0033-slurm-cross-site-reassignment.md)） |
| `dftw call compute_jobs.prepare --params JSON` | 使用已启用的 `compute_jobs` 插件离线生成脚本和计划；`result_set=basic` 为 7 个基础文件，`dos` 增加 `DOSCAR`，`band` 增加 `EIGENVAL` 和 `PROCAR`（schema 3.0） |
| `dftw compute approve RUN_ID` | 在本机终端审阅并批准具体作业 |
| `dftw compute submit RUN_ID` | 使用已批准的计划提交 Slurm 作业 |
| `dftw compute sync RUN_ID` | 查询已知作业及回执，更新本地状态。匹配排队记录时显示原因、已等待时间和 Slurm 估时 |
| `dftw compute watch RUN_ID [RUN_ID ...] [--interval-seconds 300] [--timeout-minutes 1440] [--fetch]` | 在前台跟踪当前 home 内的 1–20 个已提交作业，分别提醒并按需取回 |
| `dftw compute fetch RUN_ID` | 取回已确认进入终态的作业结果并核验完整性 |
| `dftw compute analyze-scan RUN_ID [RUN_ID ...] --scan-type TYPE --energy-tolerance-mev-per-atom VALUE [--watch] [--report NAME]` | 分析 ENCUT、k 网格或晶格扫描。`--watch` 先跟踪和取回，`--report` 保存分析报告 |
| `dftw compute list-scan-reports [--after NAME]` | 只读列出当前输出根下保存的扫描报告 |
| `dftw compute verify-scan-report NAME [--verify-inputs]` | 离线校验已保存的扫描报告，可同时核对本机作业归档 |

`compute check` 退出码 `0` 表示所有检查通过，`1` 表示已收到检查结果且至少一项失败，`2` 表示参数、配置、连接或响应错误。使用 `dftw --json compute check PROFILE [INPUT_SET]` 时，JSON 包含 `ok`、`profile_id`、`input_set_id` 和逐项 `checks`，也可能返回标准 CLI 错误对象。省略输入集合时，`input_set_id` 为 `null`，结果仅包含九项站点检查。详细流程见 [Slurm 作业工作流](COMPUTE_JOBS.md)。

`dftw --json compute sync RUN_ID` 在匹配到 `PENDING` 队列记录时附带 `queue`。用于回读已保存状态的 `compute_jobs.status` 仅返回账本字段与脱敏后的改派谱系（`reassigned_from` / `reassigned_to`，不含私有 `reason`）。[队列字段](DATA_SCHEMA.md#vasp-作业与-slurm-观测) · [长时间排队处置](COMPUTE_JOBS.md#长时间排队)

`watch` 的轮询间隔至少为 60 秒，跟踪窗口为 1 至 10080 分钟。同一命令中的作业号必须互不相同。单作业返回一个跟踪摘要，多作业返回按参数排序的 `runs`。每个作业的查询和取回各自处理错误与重试。`outcome` 区分确认终态、窗口到期和跟踪错误。全部作业已确认终态或等到窗口到期时返回 0。有跟踪或取回错误时返回 2，Ctrl+C 返回 130。`--json` 在结束时向 stdout 写一个对象，排队提醒和重试提示实时写 stderr。[跟踪结果字段](DATA_SCHEMA.md#vasp-作业与-slurm-观测)

`analyze-scan` 接受当前 home 下 2–20 个互不相同的 Workbench 作业号。可选 `--energy-quantity` 和 `--fit-lattice`。分析返回 `convergence.analyze` 的结果，扫描点按传入顺序保留作业号。归档核验失败时退出 2 并指出对应作业。[按作业号分析](COMPUTE_JOBS.md#按作业号分析收敛扫描)

`analyze-scan --watch` 沿用 `watch` 的查询间隔和窗口。JSON 包含逐作业跟踪结果和收敛分析结果。窗口到期、作业失败或归档核验失败时，分析为空、退出码为 2。[跟踪分析结果](DATA_SCHEMA.md#vasp-作业与-slurm-观测)

`--report NAME` 可与离线分析或 `--watch` 同用。成功时将 CSV、JSON 和校验清单保存到输出根下的 `compute_jobs/scan_reports/NAME/`。文本模式将相对路径提示写入 stderr，`--json` 沿用原输出结构。保存失败时退出 2。[保存扫描报告](COMPUTE_JOBS.md#保存扫描报告)

`list-scan-reports` 按报告名排序。用顶层 `--json` 获取报告摘要、逐项问题和下一页游标。列表成功退出 0，配置、游标或集合读取失败时退出 2。[查找扫描报告](COMPUTE_JOBS.md#查找扫描报告)

`verify-scan-report` 复用保存时的报告名。加 `--verify-inputs` 会同时核对报告记录的本机作业和归档文件。使用顶层 `--json` 输出校验摘要。失败时退出 2，归档阶段还会指出失败作业的 `run_id`。[校验扫描报告](COMPUTE_JOBS.md#校验扫描报告)

## 确定性科研工序与任务看板

受信本机 `dftw workflow` 管理版本化复合工序（`relax_to_static`、`electronic_bundle`、`derived_inputs`）、事前审批、判断工位审阅、哈希链任务看板与独立回读核验；不注册为 MCP 模型工具。详见 [WORKFLOWS](WORKFLOWS.md)、[ADR 0028](adr/0028-engineered-workflows-and-policy-seam.md)、[ADR 0029](adr/0029-controlled-derived-input-generation.md) 与 [ADR 0035](adr/0035-derived-inputs-catalysis-freq-and-chaining.md)。

```powershell
dftw --json workflow prepare <workspace_id> --task <task> --recipe relax_to_static --relax-path relax --static-path static --require-approval
dftw --json workflow prepare <workspace_id> --task <task> --recipe derived_inputs [--source-path <dir> | --source-run-id <RUN_ID> [--allow-unconverged-source]] --calc-type static|relax|cell_relax|dos|freq --scan-mode single|encut|kmesh|lattice --potcar-alias EL=ALIAS [--ivdw 10|11|12|202] [--magmom ...] [--nupdown ...] [--ldipol --idipol 1..4 [--dipol x,y,z]] [--nfree 2|4 --potim 0.015] [...]
dftw --json workflow approve <workspace_id> --task <task> --spec-sha256 <SPEC_SHA256>
dftw --json workflow run <workspace_id> --task <task> [--resume]
dftw --json workflow review <workspace_id> --task <task> --gate diagnosis|visual_review|input_review --decision approved|approved_with_caveats|rejected --note "<summary>"
dftw --json workflow link-run <workspace_id> --task <task> --run-id <RUN_ID>
dftw --json workflow status <workspace_id> --task <task>
dftw --json workflow list <workspace_id>
dftw --json workflow verify <workspace_id> --task <task> [--verify-exports]
```

## 全局选项与退出码

| 选项 | 说明 |
|---|---|
| `--home` | 覆盖 `DFTW_HOME` 及系统默认用户目录（`%APPDATA%` / `~/Library/Application Support` / `$XDG_CONFIG_HOME` 或 `~/.config`） |
| `--config` | 指定 `config.toml` |
| `--json` | 输出机器可读 JSON；共享 dumper 会将非 ASCII 字符写成 `\u` 转义 |

共享 JSON dumper 的输出可按 UTF-8 解码。非 ASCII 字符会以 `\u` 转义写出，JSON 解码后字符串值不变。部分非 `--json` 命令的数据部分（例如 `dftw call` 的 `data`）也使用这一 dumper，因此对应文本的字节表示会变化；纯文本行仍由控制台编码处理。

| 退出码 | 含义 |
|---|---|
| `0` | 成功 |
| `1` | `doctor`、`compute check`、`knowledge verify` 或 `setup check` 完成检查并发现问题 |
| `2` | 业务/参数错误，或 `setup check` 的参数、平台、主配置错误 |
| `130` | 用户中断 |

CLI 不实现 VASP 解析。科学插件命令经 `Runtime.call` 与 Python API/MCP 共用实现；workspace、config、starter 等受信本地管理流程不暴露为模型工具。
