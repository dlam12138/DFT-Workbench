# 当前实现与验证矩阵

更新于 2026-12-31。本文件记录当前实现与验证范围。每项证据只覆盖相应版本、输入和调用路径。

## 当前范围

`0.5.2` 为当前发布版本，采用 [MIT License](../LICENSE)；上一公开正式版本为 [v0.5.1](https://github.com/dlam12138/DFT-Workbench/releases/tag/v0.5.1)。系统规模为 **12 个内置插件、59 个公开工具（默认 24 个、starter 3 个）、37 项 wheel 运行资源、8 项 starter 资源与 35 份 ADR**。

| 能力 | 实现 | 验证与证据 | 限制 |
|---|---|---|---|
| Core、插件运行时、CLI/Python/MCP | 三入口共用 Runtime（12 个内置插件、59 个公开工具；默认 24、starter 3）。支持原生 Windows、Linux 与 macOS（CPython 3.13） | 核心接口、配置、生命周期、实际 stdio、MCP standby worker 预热、`PosixProcessGroup` + `_posix_guardian.py`、入站 `MAX_JSON_DEPTH = 128` 守卫均有自动化测试；[公开 Si 双服务交付演示](MCP.md#合成硅算例的交付验证) | Windows x64、`ubuntu-24.04` 与 `macos-15` 已完成本地与公开 CI 验证；MCP 固定 2.3.0；断开/取消不保证回滚已写输出 |
| VASP 基础读取、收敛与比较 | 支持 6.4.0–6.4.3 和 6.5.0 的精确版本证据、七类 P0 输入、逐文件守卫、三轴收敛检查、脏数据溢出/`NaN`/空力块加固与可选 `p0_sha256` 归档指纹 | 合成三入口回归、阶段交接、公开催化归档压测与真实归档范围见下节 | 已知异版阻断能量比较。缺失或冲突证据保留其状态；相同指纹不代表物理等价 |
| 电子结构读取与分析 | 电子上下文（含自旋轨道角动量与旋量投影页）、DOSCAR、EIGENVAL、PROCAR 只读读取。分析插件支持 DOS/PDOS、能带、采样路径带隙和 d 带中心 | 既有 6.5.0 GaAs 与公开薄层/杂化/SOC/`KPOINTS_OPT` 归档覆盖见下节 | 原生页拒读 SOC/非共线/HSE06 布局，带隙限实际采样路径。未覆盖设置各需对应算例验收 |
| MLIP 离子帧读取与 `extxyz` 导出 | `vasp.read_ionic_frames` 与 `data_export.export_extxyz`（`mlip.vasp_extxyz` / `extxyz-1.0`），支持显式清洗门禁、应力换算与 `data_export.validate` 独立语义回读 | 多帧公开归档逐帧 XML 交叉核对及 macOS arm64 合成三入口、脏帧过滤、分页与篡改回读；见 [ADR 0027](adr/0027-vasp-mlip-extxyz-export.md) | 不扩大 `6.4.0`–`6.5.0` 比较矩阵；不构成 MLIP 训练适用性验收；真实公开 `extxyz` 科学回放待执行 |
| 确定性科研工序与审批闸 | 受信本机 `src/dft_workbench/workflows/` 与 `dftw workflow`（`relax_to_static`、`electronic_bundle`），`runs/<task>/` 哈希链事件流、统一 Policy Seam 与治理承重审查（`LOAD_BEARING_AUDIT.md`、`tests/test_governance_audit.py`） | macOS arm64 合成全链路、失败留痕与 `--resume`、篡改检测、subprocess CLI 及治理审查测试；见 [ADR 0028](adr/0028-engineered-workflows-and-policy-seam.md) | 零新增 MCP 插件或写工具；Sumo 分支测试使用替身，不构成真实 Sumo 绘图或视觉验收 |
| 受控派生输入生成与站端装配 | `derived_inputs` `v1.1`（兼容 `v1.0`，[ADR 0035](adr/0035-derived-inputs-catalysis-freq-and-chaining.md) 补齐 `freq`、`IVDW=10`、偶极修正、`MAGMOM` RLE、`NUPDOWN` 及 `source_run_id` 上游收敛串联）+ `compute.toml` `potcar_libraries`、`dftw compute check-potcar`、`prepare-derived` 与 schema `4.0` | macOS arm64 合成双闸、300 原子分页、本地 POSIX shell 闭环与 `tests/test_derived_inputs_adr0035.py` 回归；真实 Slurm 站点 A/B 预检、`POTCAR` 别名核验与站点 B schema `4.0` VASP `6.4.2` `relax → freq` / `relax → static` 串联闭环（`7/7` 取回、`vasp.read_vibrations` + `thermodynamics.ideal_gas` 独立闭式误差 `0.0`、`MAGMOM` RLE/偶极/`IVDW=12` 回读与 3/3 `workflow link-run`）；见 [ADR 0029](adr/0029-controlled-derived-input-generation.md)、[ADR 0035](adr/0035-derived-inputs-catalysis-freq-and-chaining.md) | 尚缺自洽配对的 VASP `6.4.3` 催化反应+CI-NEB+TS 振动 → `catalysis.free_energy` / `transition_state_verified=true` 真机全正向闭环；`derived_inputs` 规范重写 `POSCAR` 使 `check_stage_handoff` 字节核对报 `byte_equal=false`（解析几何差 `0.0`） |
| 结构、轨迹、Bader 与热力学 | `vasp.read_structure` / `structure_analysis`（几何距离、配位、松弛约束与可选同元素位点顺序）、`read_xdatcar` / `trajectory`（含 [ADR 0034](adr/0034-trajectory-restart-linking-and-exchange-verification.md) 显式多段重启衔接 `trajectory-2` 与中间帧原子交换核验）、`read_bader` / `bader_sites`、`read_vibrations` / `thermodynamics`（含 Truhlar 低频熵底） | 公开结构、XDATCAR、13 组 ACF+CONTCAR 与 pyiron ACF、phonopy/atomate2 振动、CC BY 4.0 8 分子条件热力学回放、真实 Slurm 站点 B 三段重启 VASP `6.4.2` AIMD（60 帧、独立复算误差 `<= 1.47e-16`、三入口一致）与 NOMAD 大体系预算/漂移回放、真实 OH 吸附振动 Truhlar 低频熵底回放（独立闭式误差 `1.33e-15 eV`）及 ADR 0034 合成/三入口回归 | 明确裁剪时间步推断与扩散系数拟合（`elapsed_time_fs=null`），不自动发现重启目录；纳米颗粒整体平移/旋转需结合几何/视觉复核；Bader 不给净电荷转移；气相热力学缺运行质量默认拒算 |
| 静态化学与催化分析 | `vasp.audit_static_terms`（默认 `neutral-static-pbe-v1` + opt-in `catalysis-static-pbe-v2`）、默认只读 `vasp.read_neb`（含 VTST 4.2 `FORCES: max atom, RMS` 兼容修复与 `OSZICAR` `E16.8` 交叉核对）与可选 `catalysis` 四命令（含 `barrier` 鞍点联动与 `free_energy` 按需调用 `thermodynamics`） | 合成三入口正反例、ADR 0032 合成回归、公开 `atomate2` Au₁₆O 归档拒算、NOMAD `ftrquiNWRX6gRLnhmQfbxQ` VASP `6.4.3` + VTST `4.2` 双位点磁性 CI-NEB 回放（14/14 图像能量误差 `0.0 eV`）及 `vasp-comparison-r1.10` 下 `qYvYUDCFRwq285EvdSzP7g` `IVDW=12` 正向 `v2` 反应能回放（`z-0→z-30` `+0.66927349 eV`，`z-0→z-60` `+0.80126663 eV`，`v1` 仍拒判） | 尚缺自洽配对的 VASP `6.4.3` 磁性/色散/偶极表面+吸附态+气相+CI-NEB+TS 振动 → `catalysis.free_energy` / `transition_state_verified=true` 全正向闭环；不支持带电表面、`LSOL`、跨组成 `LDA+U` 与 VTST Dimer |
| Quantum ESPRESSO | 独立只读 `qe` 引擎检查 PWSCF 文本、`qe.inspect_calculation`、`qe.read_scf` 与 `qe.read_forces` | 50 份公开 AiiDA/`qe-tools` PWSCF 输出与 12 份同目录 XML 独立数值核对及三入口测试 | 限有界文本，不运行 PWSCF，不在工具中读取 XML、输入或赝势，不提供跨引擎比较 |
| CSV/JSON、科学表与 manifest | 逐文件无覆盖发布、manifest 最后写入、V1/V2 校验、电子结构 V2 数据集与 `data_export.export_table` 十类固定科学表 | 合成并发、独立进程校验、语义篡改检查与十类表两格式回读；真实薄层导出见下节 | 中断时可能只留下数据；未提供 Parquet 或来源签名；`verified=true` 可与 `partial` 共存 |
| Sumo 六操作与旧 XML 五图 | `sumo.capabilities`、六个固定 typed 操作与兼容 `sumo.plot` / `sumo.validate`，支持 `KPOINTS_OPT` | 工程测试覆盖输入映射、单位与回读；公开 5.4.4 / 6.3.x / SOC / HSE06 / o-B14 样本核对见下节 | 外部后端独立配置，接受范围按实际输入限定；堆叠自旋投影有上游 TODO |
| Knowledge 检索、修订、卡示例 | FTS5、不可变修订、引用、撤回守卫、全量 `knowledge verify` 与游标 v4 双语匹配。公开源码含七张版本卡、五张补充卡及 12 张离线工作流卡示例 | 隔离测试覆盖修订身份、全量校验、检索、撤回及恢复；工作流卡 66 题双语评估可离线复验 | starter 提供六张初级卡；版本参考与解析适用性分别核对；离线工作流卡不等于真实外部盲测 |
| PDF、OCR 和 MinerU | 原生 PDF 提取、可选离线 OCR 和 MinerU worker | 原生和扫描页、页码引用、缺模型和输入上限回归 | OCR 文本不能确立公式或参数事实 |
| Slurm 作业、band 与派生结果集 | 本机桌面设置、无输入集站点预检、运行环境适配（[ADR 0031](adr/0031-slurm-site-runtime-adaptation.md)）、受控跨站改派（[ADR 0033](adr/0033-slurm-cross-site-reassignment.md)）、逐作业批准、SSH 提交、查询与取回。schema 3.0 含 EIGENVAL/PROCAR，schema 4.0 绑定站端势库装配与 `derived_inputs` | 合成传输（POSIX sh / Git Bash `sh.exe`）、预检、批量 `watch`、`check-potcar`/`prepare-derived`、`reassign`（含旧库只读兼容与本地 POSIX shell 闭环）与扫描报告生命周期回归；真实 Slurm 站点 A → 站点 B schema `4.0` 跨站改派闭环（远端双元素 `POTCAR` 装配、`<300s` `scontrol` 窗口内终态读取、`7/7` 取回、脱敏双向谱系与 `completed` 拒改派） | 作业完成后仍需检查科学收敛；反向站点 B → 站点 A 仅完成预检与脚本重绑定（未向拥堵站点提交）；各站点科学数据验收仍需独立执行 |
| 批量跟踪与跨目录收敛 | `compute watch` 跟踪至多 20 个作业，终态后可按需取回。`convergence.analyze` 支持 ENCUT、无偏移规则 Γ 网格和均匀晶格扫描 | 合成测试覆盖异版与不可比拒绝、批量失败隔离、重试和终态取回 | 只有采样点可比且证据充分时才给出相应差值、阈值判断或拟合 |
| 扫描报告 | `compute analyze-scan --report NAME` 保存采样点、分析和输入身份。`list-scan-reports` 查找，`verify-scan-report` 可复验报告和本机输入 | 合成生命周期、篡改拒绝和无覆盖发布测试 | 科学结论取决于实际扫描数据和可比性证据 |
| 三分区工作区与公开 Skills | `workspace init/paths/collect` 管理只读 inbox、派生 runs 和 deliverables。公开分发三套研究和绘图 Skill（含 `install-skills.ps1` 与 `install-skills.sh`） | 路径测试、Skill 清单和本地链接检查 | 其他权限组合及各 Agent 宿主发现需独立验证 |
| 只读任务板 MCP 投影（`workflow_board`） | 默认禁用，仅暴露 `workflow_board.list` / `workflow_board.status`（[ADR 0030](adr/0030-readonly-mcp-workflow-board.md)） | macOS arm64 完成单测、CLI/MCP stdio 同参核对、敏感备注/绝对路径零泄露及启动后新增工作区隔离回归（`tests/test_workflow_board_plugin.py`） | 仅只读投影，不替代 `dftw workflow verify --verify-exports` 或人工审阅；零写操作与审批跃迁 |
| 跨平台本机交付 | 通用纯 Python `py3-none-any` wheel（37 项运行资源和 8 项 starter 资源），三平台锁定 `requirements-smoke.lock` | Windows x64、Linux x86_64 与 macOS arm64 完成本地与公开 CI 双构建及两路源码外洁净安装 | 可选科学后端单独配置；Windows 与 POSIX wheel 内容逐文件一致，ZIP 头元信息存在平台差异 |

### `v0.5.2` 实机与公开数据验收收口及派生输入 `v1.1`

`v0.5.2` 在保持 **12 个内置插件、59 个公开工具（默认 24 个、starter 3 个）、37 项 wheel 运行资源、8 项 starter 资源**与 MIT 协议不变的前提下，扩展 ADR 0035 并完成 ADR 0032–0035 实机/公开数据验收收口与测试告警清理（ADR **34 → 35**）：

- **VTST 4.2 `vasp.read_neb` 兼容修复**：清理版本尾标点并解析 `FORCES: max atom, RMS` 投影力行（畸形行重置为 `null`）；在公开 NOMAD `ftrquiNWRX6gRLnhmQfbxQ`（VASP `6.4.3` + `VTST 4.2`、`ISPIN=2`、`IMAGES=5`、`LCLIMB=.TRUE.`）完成双位点 CI-NEB 回放（14/14 图像能量误差 `0.0 eV`、Fe-rich 位点磁矩突变 `1.145 μB`、CLI 一致）。
- **`vasp-comparison-r1.10`**：`INCAR` `LREAL`（`Auto`/`A`/`On`/`O`）与 `vasprun.xml` `<parameters>` 布尔 `true` 单向投影且保留 `INCAR` 原值于 `comparison_value`；仅对含 8 位科学计数 `OSZICAR` `E16.8` token 的比较对启用 `effective_tolerance_eV = max(1e-5, 0.5 * printed_resolution_eV + 1e-8)`（`OUTCAR` vs `vasprun.xml` 保持严格 `1e-5 eV`）。公开 NOMAD `qYvYUDCFRwq285EvdSzP7g`（`IVDW=12`）在 `v2` 下获 `z-0→z-30` `+0.66927349 eV`、`z-0→z-60` `+0.80126663 eV`（`v1` 仍拒判，`barrier` 拒判 `candidate_below_endpoint`）。
- **[ADR 0035](adr/0035-derived-inputs-catalysis-freq-and-chaining.md) `derived_inputs` `v1.1`**：向后兼容 `v1.0`，新增 `calculation_type="freq"`、催化标签（`IVDW=10`、`LDIPOL`/`IDIPOL`/`DIPOL`、`MAGMOM` RLE 绑定 `atom_count`、`NUPDOWN`）与受控 `source_run_id` 上游已取回作业串联（纯本地核验、白名单暂存、收敛门禁、脱敏 `source_compute_run` 与 TOCTOU 复核）。
- **真实 Slurm 站点与公开数据闭环**：完成站点 A → 站点 B ADR 0033 schema `4.0` 跨站改派（远端双元素 `POTCAR` 装配、`scontrol` 窗口内终态读取、`7/7` 取回、脱敏双向谱系与 `completed` 拒改派；反向站点 B → 站点 A 仅预检与脚本重绑定）；站点 B 三段重启 VASP `6.4.2` AIMD（ADR 0034，`60` 帧、独立复算误差 `<= 1.47e-16`、三入口一致）与 NOMAD 大体系预算/漂移回放；真实 OH 吸附振动 Truhlar 低频熵底回放（独立闭式误差 `1.33e-15 eV`）；站点 B VASP `6.4.2` ADR 0035 `relax → freq` / `relax → static` 串联闭环（`7/7` schema `4.0` 取回、`vasp.read_vibrations` + `thermodynamics.ideal_gas` 独立闭式误差 `0.0`、`MAGMOM` RLE/偶极/`IVDW=12` 回读与 3/3 `workflow link-run`）。
- **测试 XML 告警清理**：`tests/compute_jobs_fixtures.py`（`_complete_files`）将 `vasprun.xml` 占位字节改为合法空 XML `<modeling/>\n`，消除闭环计算/工作流套件中的 `pymatgen` 畸形 XML `UserWarning`（0 warnings）。
- **验证边界**：尚缺自洽配对的 VASP `6.4.3` 催化反应+CI-NEB+TS 振动 → `catalysis.free_energy` / `transition_state_verified=true` 真机全正向闭环；`derived_inputs` 规范重写 `POSCAR` 导致 `vasp.check_stage_handoff` 字节核对报 `byte_equal=false`（解析几何差 `0.0`）；带电表面、`LSOL`、跨组成 `LDA+U`、VTST Dimer 及可选外部 Sumo/OCR 仍待独立验证。

### `v0.5.1` 主线缺口收敛与站点闭环修复

`v0.5.1` 在保持 **12 个内置插件、37 项 wheel 运行资源、8 项 starter 资源**与 MIT 协议不变的前提下，完成四大主线缺口收敛与真实 Slurm 站点运行环境适配（总公开工具 **57 → 59**、默认 **23 → 24**、ADR **30 → 34**）：

- **ADR 0031 — Slurm 站点运行环境适配与闭环修复**：受信本机 `compute.toml` 新增 `mpi_launcher`、`env_setup_script`、`stack_limit` 与 `accounting_mode="scontrol_marker"`（原子 `dftw.exit` 标记与 `scontrol` 回退）；同步修复 `workflows/policy.py` 允许 `fetched -> fetched` 多运行关联自环，以及 `comparison_evidence.py`（`vasp-comparison-r1.9`）允许已绑定 `INCAR` 省略 `LHFCALC` 并配已绑定 XML `LHFCALC=false`。已在真实 Slurm 站点 A/B 完成只读预检与 `POTCAR` 别名核验，并在站点 B 跑通 schema `4.0` 远端双元素装配、`MinJobAge` 过期后 `dftw.exit` 恢复与离线扫描回放（弱势元数据下 `partially_comparable`/`CONDITIONALLY_USABLE`，不构成物理收敛验收）。
- **ADR 0032 — 催化静态协议 v2、CI-NEB、鞍点联动与反应自由能 ΔG**：新增默认加载只读 `vasp.read_neb` 与 `catalysis.free_energy`（按需调用 `thermodynamics`），opt-in `catalysis-static-pbe-v2`（`ISPIN=2`/`spin_audit`、`IVDW` ∈ `{0,10,11,12}`、偶极修正、`ISMEAR` 与 `ALGO`/`IALGO` 匹配）、`catalysis.barrier` 联动 `neb_path` + `vibration_path` 与 Truhlar 低频熵底（`low_frequency_cutoff_cm_inverse`）；仍暂缓带电体系、`LSOL`、跨组成 `LDA+U` 与 VTST Dimer。
- **ADR 0033 — Slurm 跨站改派（`dftw compute reassign`）**：零新增插件/MCP 工具/SSH 脚本，支持 schema `1.0`–`4.0` 与源站点 `compute.toml` 解耦、源状态 fail-closed 门禁（活跃/未知状态须显式 `--allow-active-source` 且绝不自动取消，`completed` 始终拒绝）、可选只读 `--check-site`/`--check-potcar` 预检、向后兼容 `ReassignmentLineage` 与 SQLite `reassignments` 表，以及 `compute_jobs.status` 脱敏只读谱系投影（严禁暴露私有 `reason`）。
- **ADR 0034 — 显式多段 `XDATCAR` 重启衔接与中间帧原子交换核验**：仅在既有 `structure_analysis.trajectory` 上新增 4 个 opt-in 参数（`segment_paths`、`seam_overlap_tolerance_a`、`deduplicate_overlap`、`check_site_exchange`），输出 `trajectory-2` 接缝四分类与受控去重及六档原子交换判定（单步 128 位点/32,768 对、全轨迹 131,072 评估预算）；保持单段默认 `trajectory-1` 字节不变，明确裁剪时间步推断与扩散系数拟合（`elapsed_time_fs=null`）。
- **验证边界**：真实跨站改派（站点 A ↔ 站点 B）联调、真实 CI-NEB/磁性色散催化配对样本、真实多段重启 MD 集群归档回放及可选外部后端（Sumo / OCR / 私有数据）仍待独立验证。

### `v0.5.0` 跨平台与核心演进

- **开源协议切换（2026-12-23）**：经显式确认，项目协议由 `AGPL-3.0-only`（商业双许可）切换为 [MIT License](../LICENSE)（同步更新 `pyproject.toml` 与中英文 README）。
- **ADR 0026 — 跨平台本机宿主支持**：在 Windows、Linux 与 macOS（CPython 3.13）上提供 `default_home`、`PosixProcessGroup` + `_posix_guardian.py`、`fcntl.flock` / `msvcrt` 锁、`renameat2` / `renamex_np` 无替换目录发布、POSIX `dir_fd` (`O_NOFOLLOW`) 固定、`scripts/install-skills.sh`、通用 `py3-none-any` wheel 与 `.github/workflows/posix-ci.yml`。三平台本地全量回归与离线双构建均已通过；公开仓 `acb3119`（[run 51263078407](https://github.com/dlam12138/DFT-Workbench/actions/runs/51263078407)）通过 `ubuntu-24.04` 与首次托管 `macos-15`，`055b169` 通过 `windows-2025`（[run 51267421833](https://github.com/dlam12138/DFT-Workbench/actions/runs/51267421833)）与 `ubuntu-24.04`（[run 51267421754](https://github.com/dlam12138/DFT-Workbench/actions/runs/51267421754)）。
- **公开催化归档压测与脏数据防护**：完成 5 组 CC BY 4.0 NOMAD 催化归档（36 个纯文本文件、64,261,739 字节，前后 SHA-256 一致）只读回放，加固 `OUTCAR`/`OSZICAR`/`vasprun.xml` 对溢出、`NaN` 与空力块的处理，并新增零原始数据的 [examples/catalysis_audit/](../examples/catalysis_audit/README.md) 与最小脱敏回归 `tests/test_vasp_catalysis_stress.py`。
- **ADR 0027 — VASP 离子帧与受门禁 `extxyz` 导出**：增量 1 新增只读 `vasp.read_ionic_frames`（多组公开催化归档与本地优化归档共 332 帧逐帧 XML 交叉核对）；增量 2 新增 `data_export.export_extxyz`（`mlip.vasp_extxyz` / `extxyz-1.0`、显式清洗门禁、应力换算 `-0.1 / 160.2176634`、manifest-last no-replace 发布）与 `data_export.validate` 独立语义回读，并修复多离子步共线磁矩清空时序缺陷。
- **ADR 0028 — 确定性科研工序、任务看板与 Policy Seam**：落地 `src/dft_workbench/workflows/` 与 `dftw workflow`（`relax_to_static`、`electronic_bundle`、`runs/<task>/` 哈希链事件流、断点 `--resume` 与人工/视觉审批闸），收束 Skills 职责并新增 [LOAD_BEARING_AUDIT](LOAD_BEARING_AUDIT.md) 与 `tests/test_governance_audit.py`。
- **ADR 0029 — 受控派生输入生成与站端 `POTCAR` 装配**：增量 1 落地离线 `derived_inputs` v1.0 配方（生成前 `pending_approval` 与生成后 `input_review` 双闸、`potcar_file_present=false` 与独立语义验证器）；增量 2 新增 `compute.toml` `potcar_libraries`、只读 `dftw compute check-potcar`、`prepare-derived`、站端按序拼接 `POTCAR`（仅回传元数据与 SHA-256）及 `ComputePlan`/`ResultManifest` schema `4.0` 批量闭环（真实远程 Slurm + PAW 势库联调待独立环境验证）。
- **ADR 0030 — 只读 MCP 任务看板插件（`workflow_board`）**：新增默认禁用插件（总插件 **12**、总公开工具 **57**、默认 **23**、starter **3**、wheel 运行资源 **37**），仅暴露 `workflow_board.list` 与 `workflow_board.status`；强制冻结工作区快照隔离、过滤人类 `reason`/`note` 及本机绝对路径，并在 `include_events=true` 时核验哈希链与状态链尾。
- **Skill 强化**：公开 `vasp-research-workflow` 升级至 `0.3.0`，新增阴性反例解读指南、BibTeX 引用与许可/凭据边界文档。

### v0.4.0 收口与公开归档复验

`v0.4.0` 在私有主线合入 Phase 4 科研分析、独立 `qe` 引擎、十类科学表导出、归档指纹、MCP standby worker 与目标插件惰性加载、核心/插件架构拆解及 pytest 分层，并在公开仓同步发布，制品 SHA-256 与对应 Windows CI 记录见 [v0.4.0 发布页](https://github.com/dlam12138/DFT-Workbench/releases/tag/v0.4.0)。

- **PWSCF 公开归档**：基于 [AiiDA Quantum ESPRESSO](https://github.com/aiidateam/aiida-quantumespresso/tree/22f978c1008b1b1e25c84f988776d7c97c60da20ff/tests/parsers/fixtures/pw) 与 [qe-tools](https://github.com/aiidateam/qe-tools/tree/b757f9be49b1e79214b086d9cea35eaad6966a20/tests/outputs/fixtures/pw) 共 50 份公开 PWSCF 文本（49 个不同 SHA-256）及 12 份同目录 XML 核对 SCF 历史、力、应力与变胞复算（不代表独立运行 PWSCF 或材料级准入）。
- **Bader、振动与分子条件热力学**：核对 13 组公开 `ACF.dat` + `CONTCAR` 坐标与积分（改用 `bohr` 后按体积拒绝）及 [pyiron ACF.dat](https://github.com/pyiron/pyiron_atomistics/blob/46b27b8dd32b2c3acf98798b9c9206b126562286/tests/static/dft/bader_files/ACF.dat) 单表拒绝位点归属；核对 [phonopy NaCl](https://github.com/phonopy/phonopy/blob/7f4a219e8bb538f74a720a5c2baed2bee6615ad9/example/NaCl-VASPdfpt/OUTCAR) 与 [atomate2 Si](https://github.com/materialsproject/atomate2/blob/58046d90b51032059ecbfd4a8f0293de3582f75/tests/test_data/vasp/Si_elph_renorm/supercell_electron_phonon_displacements/outputs/OUTCAR.gz) 的谐振模式与 ZPE/F/U/S/Cv；核对 CC BY 4.0 [Data_autoSKZCAM](https://github.com/benshi97/Data_autoSKZCAM/tree/b12d5017b4126b08d5541a62db6880120341bf82/Data/06-Etherm_and_EZPV_DFT/MgO) 8 份分子 OUTCAR 缺质量拒算及显式假设下的刚性投影与 Gibbs 数值公式。
- **静态化学与结构边界**：基于 [atomate2 Au adsorption](https://github.com/materialsproject/atomate2/tree/58046d90b51032059ecbfd4a8f0293de3582f75/tests/test_data/vasp/Au_adsorption) 验证元素/电子/晶胞守恒与跨策略拒算（仍无正向催化实算验收）；扩展合成测试覆盖斜晶胞、XDATCAR 位移、同元素位点重排歧义 withhold 与十类表 CSV/JSON 跨列核对。
- **电子结构与 Sumo 公开覆盖**：按当前边界分别记录 VASP `5.4.4`/`6.3.x` 线模能带、`SAXIS` 旋量投影、`KPOINTS_OPT` 独立路径与金属路径诊断；公开演示 `examples/si650 --with-mcp` 通过双本地 stdio MCP 服务（第二服务无源工作区）核对坐标导出与独立 `validate`。
- **离线工作流卡与双语检索**：源码示例 [workflow_cards](../knowledge/workflow_cards/README.md) 包含 12 张原创卡与 66 题双语检索评估，离线检索回归与全量 `knowledge verify` 均在独立测试工作区运行（不构成外部盲测或生产语料验收）。

### v0.3.1 真实归档验收

24 原子的静态共线双自旋样本（`ISPIN=2`、`LORBIT=11`）已用原始 85,546,877 字节的 `vasprun.xml` 复验。Python、CLI 和实际 MCP 的电子上下文与 P0 收敛检查一致，电子、离子和完成分别为 `converged`、`not_applicable`、`converged`。OUTCAR 与 XML 均报告 `6.4.0`，8 个归档文件的 SHA-256 前后一致。[NOMAD 算例](https://nomad-lab.eu/prod/v1/gui/entry/id/Jf0UpqPkOmsHbrb4EbjgOsyesVfJ)

三入口的总 DOS 和 Ir d PDOS 各 602 行与独立 DOSCAR 读取相符。四份 DOS/PDOS CSV/JSON 均逐值回读并通过独立 CLI 校验，来源绑定完整 XML。按 DOSCAR 费米能的相对区间 [−8, 0] eV 独立积分，Ir d 带中心为 −3.001036 / −3.001018 eV（上 / 下）。OUTCAR 与 XML 的费米读数超出打印容差，默认零点为 `unknown`。该样本的线模能带、Sumo 图形与跨目录比较需要各自的验收证据。

### v0.3.0 收口验收

比较策略 R1.7 使用精确版本证据。合成三入口回归覆盖 6.4.2 和 6.4.3 的同版比较及已知异版拒绝。异版扫描保留各自的能量点，跨点差值和阈值判断保持不可用。`v0.3.0` 的 `6.4.0` 覆盖为工程回归，其后实测见 [v0.3.1 验收](#v031-真实归档验收)。5.4.4 和 6.3.x 的知识卡提供官方版本参考，解析适用性仍待验。

五个公开 VASP 归档经只读回放，电子和完成轴均为 `converged`。结构与数值使用独立读取和导出回读核对。

| 版本与样本 | 核对结果 | 样本边界 |
|---|---|---|
| 6.4.2 纤锌矿 Mn₈S₈ 薄层 | `ISPIN=2`、`LORBIT=11`，离子收敛。总 DOS 和 Mn d PDOS 各 602 行，总磁矩 −0.1866444 μB/胞。费米零点下 [−8, 0] eV 的 Mn d 带中心为 −3.4668357610 / −3.5890238816 eV | 缺 KPOINTS。[NOMAD 算例](https://nomad-lab.eu/prod/v1/gui/entry/id/2C8ic43NmMRrqmjWwRCbkPU7CGyj) |
| 6.4.2 岩盐 Mn₁₄S₁₆ 薄层 | `ISPIN=2`、`LORBIT=11`，静态离子 `not_applicable`，总磁矩 −0.0000801 μB/胞。总 DOS 和 Mn d PDOS 各 602 行 | 缺 KPOINTS。费米读数冲突，以文件能量回读。[NOMAD 数据集](https://doi.org/10.17172/NOMAD/2025.12.19-1) |
| 6.4.3 Ti₃C₂ 和 Ti₃C₂O₂ 薄层 | `ISPIN=1`、`LORBIT=0`，离子收敛，分别核对 301 行总 DOS | 费米读数冲突，以文件能量回读。[Ti₃C₂](https://nomad-lab.eu/prod/v1/gui/entry/id/CS_2fbpgn4yeN8_Bl9qqVZXqbR46) · [Ti₃C₂O₂](https://nomad-lab.eu/prod/v1/gui/entry/id/DR6GAZ0fk96irZxxlh4D2g8vPB0b) |
| 6.4.1 Ni–TCNQ 单层 | `ISPIN=2`、`LORBIT=11`，静态离子 `not_applicable`。60 个 k 点，每个自旋取第 39–45 带，840 行投影能带与 EIGENVAL、PROCAR 相符 | IBRION 证据冲突，带隙保持 `unknown`。OUTCAR 报告力和应力无效。[NOMAD 算例](https://nomad-lab.eu/prod/v1/gui/entry/id/4nrZFL0bPQ59aVh4t_rfAi3YhEBL) |

五例共 14 份 CSV/JSON 逐行核对并通过 `data_export.validate`，45 个源文件哈希前后一致。Sumo 3.0.0 的三组 DOS/PDOS 或能带图通过回读和 PNG 目视核对。既有 6.5.0 GaAs 的 40 项只读回归通过，包括原生电子读取、导出回读和 Sumo 五图。其他自旋布局、混合泛函、吸附能与全区带边各需对应证据。

Windows x64 的发行制品、SHA-256 与对应提交的 CI 记录见 [v0.3.0 发布页](https://github.com/dlam12138/DFT-Workbench/releases/tag/v0.3.0)。

### v0.2 工程验收与公开发行

发布前的历史定向检查为 257 passed / 3 skipped。Ruff、文档和分发范围检查通过。v0.2.0 的正式制品和 CI 分别见 [发布页](https://github.com/dlam12138/DFT-Workbench/releases/tag/v0.2.0) 和 [对应 CI](https://github.com/dlam12138/DFT-Workbench/actions/runs/46128109063)。

## Slurm 现场验收

早期 band 结果集取回八个文件，清单记录缺失的 PROCAR。后续线路径作业取回全部九个文件，复验了二次取回复用和投影能带回读。基于已有成功作业及本地归档回放，核对了终态取回、批量复用和跨目录扫描。报告保存、列表与篡改拒绝由独立合成测试覆盖。

## 验证边界

具体命令和接受条件见 [VALIDATION](VALIDATION.md)、[DELIVERY](DELIVERY.md) 和 [CONTRIBUTING](CONTRIBUTING.md)。
