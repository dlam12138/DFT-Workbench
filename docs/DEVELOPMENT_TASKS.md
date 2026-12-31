# 开发路线图与后续计划

[← README](../README.md) · [简体中文说明](README.zh-CN.md) · [当前验证范围](P0_STATUS.md) · [项目规范](../PROJECT_SPEC.md) · [ADR 索引](adr/README.md)

> [!IMPORTANT]
> 本页记录 **v0.1.0 之后的演进方向与当时的短板**。当前实现、版本进展和制品身份见 [P0_STATUS](P0_STATUS.md#当前范围)。涉及安全边界或既有架构决定变更的事项（例如 [ADR 0026](adr/0026-cross-platform-local-host.md) 落地跨平台宿主支持或后续受控派生输入生成），实施前须先立项对应 ADR 并获显式授权。

历史任务记录不属于本公开目录；未完成事项应以当前路线与状态矩阵为准。

---

## 一、v0.1.0 已交付基线（简述）

截至 2026-11-27，项目已完成以下核心模块并完成首个公开版本整理（详细验证边界见 [P0_STATUS](P0_STATUS.md)）：

- **Core 与三入口**：统一 `Runtime.call` 命令总线、严格 `tools.toml` Schema、只读 `WorkspaceRegistry` 与路径守卫、安全审计与受限 MCP stdio worker（CLI / Python / MCP 共用实现）。
- **VASP 读取与电子结构**：P0 基础文件读取、三轴收敛证据、用途化可比性门禁、原生 `DOSCAR`/`EIGENVAL`/`PROCAR`/电子上下文分页读取、可选 `electronic_structure` 分析插件与 `data_export`（严格 V2 manifest + 回读核验）。
- **可选扩展**：`sumo` 六操作与旧五图适配、`knowledge` 本地可引用检索（SQLite FTS5 + 可选 PyMuPDF/RapidOCR/MinerU）、`compute_jobs` 离线 Slurm 计划与本机受信 `dftw compute` 作业全流程（含可选 `DOSCAR` 取回）以及离线 `starter`。

---

## 二、v0.1.0 发布时的核心短板

后续路线优先解决 v0.1.0 推广和科研复用时遇到的四项短板。

| 短板 | v0.1.0 发布时的状况 | 对用户的实际影响 |
|---|---|---|
| **1. 本机仅支持原生 Windows + Python 3.13** | 受 [ADR 0014](adr/0014-windows-host-only.md) 约束，非 Windows 入口提前返回 `PLATFORM_UNSUPPORTED` | 计算材料科研群体中大量使用 macOS、Linux 工作站或 WSL/集群登录节点，首日即被挡在门外 |
| **2. VASP 版本与真实体系覆盖偏窄** | 版本门禁固定精确 `6.5.0`，真实数据验收集中于非自旋极化 GaAs（`ISPIN=1`、无 SOC/hybrid） | 使用 VASP 5.4.4/6.3/6.4 或磁性催化、SOC、HSE06 的用户难以直接获得完整实测背书 |
| **3. 可选重型链路冷启动成本偏高** | Sumo 独立 venv、MinerU/OCR 本地模型与 Slurm SSH/`known_hosts` 均需多步手工配置 | 除离线 6 卡 `starter` 外，初次体验完整科学绘图或集群作业链路的门槛仍偏高 |
| **4. 缺少直观 Demo 与视觉展示** | 文档结构完整，但缺少可公开运行的微型算例与真实操作截图/动图 | 新访客难以在 10 秒内直观看到「用 Agent 打开项目目录完成分析与出图」的实际效果 |

---

## 三、分阶段开发路线图

### 阶段 A（v0.2）：降低冷启动门槛、补齐 Demo 与体验闭环

*目标：在不破坏现有架构边界的前提下，让新用户 5 分钟内跑通真实可见的 Agent 工作流。*

1. **公开演示算例与视觉素材**
   - 已在 `examples/si650/` 提供可公开分发的合成 Si（VASP 6.5.0 格式）演示脚本与预期摘要；它不是 VASP 实算或硅材料科学验收。
   - 中英文 README 引用的三张展示图已目视检查。设置窗口显示隔离临时配置中的示例值。
2. **面向用户的隔离工作区与冷启动引导**
   - 三分区用户工作区已落地：`inbox/` 与 `security.output_root` 物理分离并只读，`runs/` 与 `deliverables/` 位于输出根下；Slurm/Sumo 收集使用已核验清单和 no-replace 发布。
   - `dftw setup check` 与 `dftw setup sumo` 已落地；Setup 检查可在空 home 零写入，compute SSH 预检离线检查本机 known_hosts。
   - 公开通用 `skills/vasp-research-workflow/` 与清单安装器、Codex/DSH/Claude Code 显式加载说明已加入；宿主发现与正文加载的当前证据见 [P0_STATUS](P0_STATUS.md#v02-工程验收与公开发行)。
3. **Slurm 作业流增强**
   - 本机 `compute watch` 支持一批已提交作业的前台跟踪，各作业独立提醒和取回。跨站改派已按 [ADR 0033](adr/0033-slurm-cross-site-reassignment.md) 落地为受信本机 `dftw compute reassign`（无自动重提或自动 `scancel`）。[长时间排队](COMPUTE_JOBS.md#长时间排队)
   - 已提交的扫描作业可用 `compute analyze-scan --watch` 跟踪、取回并分析。已有归档可直接按 `run_id` 核验和分析，两种用法都可用 `--report NAME` 保存 CSV、分析 JSON 和校验清单。[按作业号分析](COMPUTE_JOBS.md#按作业号分析收敛扫描)
   - `result_set="band"` 的 schema 3.0 取回清单包含七个基础文件及 `EIGENVAL`、`PROCAR`，受每文件及站点总量上限约束。既有线路径作业完成 9/9 取回、二次复用和线路径投影回读。当前证据及 `sampled_path` 边界见 [P0_STATUS](P0_STATUS.md#slurm-现场验收)。
   - `vasp.check_stage_handoff` 已提供松弛 `CONTCAR` → 静态 `POSCAR` 的结构字节、收敛和参数证据核对。归档回放结果及现场验收范围见 [P0_STATUS](P0_STATUS.md#v02-工程验收与公开发行)。

---

### 阶段 B（中期规划）：跨平台、扩大 VASP 覆盖与科研分析

*目标：将适用人群从「Windows + VASP 6.5.0 GaAs」扩展到更广泛的计算材料与催化科研群体。*

4. **跨平台本机宿主支持（Windows / Linux / macOS）** *（[ADR 0026](adr/0026-cross-platform-local-host.md) 于 `0.5.0.dev0` 实施）*
   - 已落地并验证 POSIX 进程组与 `_posix_guardian.py` 父存活守护回收、`fcntl.flock` 文件锁、`rename_directory_no_replace`（Linux `renameat2` / macOS `renamex_np`）、POSIX `dir_fd` (`O_NOFOLLOW`) 无替换发布及 `BoundInput` 统一深度限制。
   - 已恢复 Linux/macOS 默认 home 目录、POSIX 符号链接/权限测试、`install-skills.sh`，以及通用 `py3-none-any` 构建与三平台 `requirements-smoke.lock`。
   - Windows x64、WSL2 Ubuntu-24.04 Linux x86_64 与 macOS arm64 已完成本地验证，托管 `.github/workflows/posix-ci.yml` 的 `macos-15` runner 亦已在 `v0.5.0`/`v0.5.1` 公开 CI 中验证（当前证据见 [P0_STATUS](P0_STATUS.md)）；Python 版本范围放宽仍待后续确认。
5. **扩大 VASP 版本与真实体系科学回归**
   - `v0.3.0` 纳入 VASP `6.4.0`–`6.4.3` 版本门禁并回读真实共线自旋与表面算例。[验收范围](P0_STATUS.md#v030-收口验收)
   - 后续评估 `6.3.x`、`5.4.4`、选择性动力学及吸附/催化 slab，以及 SOC/非共线、HSE06 和跨目录 Sumo 联图的真实算例。
6. **受控派生输入生成与多步科研工作流** *（已立项 [ADR 0029](adr/0029-controlled-derived-input-generation.md)，严守原目录只读与双闸人工审批）*
   - **增量 1 已完成（2026-12-23）**：复用受信本机 `src/dft_workbench/workflows/` 与 `dftw workflow` 新增 `derived_inputs` v1.0 配方（零新增插件/MCP 写工具），在 `runs/<task>/recipe/derived_inputs/` 下离线生成类型化、可审阅的 `POSCAR`/`INCAR`/`KPOINTS`、可选 Slurm `run.sh` 预览与 `input_manifest.json`/`bundle_manifest.json`（含逐参数 `source`/`rationale` 与 `potcar_aliases`，本地永不生成或读取 `POTCAR`），强制生成前 `pending_approval` 与生成后 `input_review` 双闸及独立语义篡改校验。
   - **增量 2 已完成（2026-12-23）**：已实现 `compute.toml` 站端 `potcar_libraries` 映射、远端只读 `dftw compute check-potcar`（仅回传 `sha256`/`enmax`/`titel`/`vrhfin` 元数据）、远端提交时按序拼接 `POTCAR`（单次 `awk` 拆包 + 四份 `sha256sum` 校验），以及 `ComputePlan` / `ResultManifest` schema `4.0` 与 `dftw compute prepare-derived`（衔接 `approve`/`submit`/`fetch`/`analyze-scan`/`verify-scan-report`/`workflow link-run`）；后续真实 Slurm 站点联调已记录于 [P0_STATUS](P0_STATUS.md)。
7. **核心科研分析插件（延续 [PROJECT_SPEC](../PROJECT_SPEC.md) §8 规划）**
   - `catalysis`：中性非磁性 PBE 静态表面反应、吸附参考和候选能垒见 [CLI](CLI.md#静态能量与催化分析)。继续验证真实配对的洁净表面、吸附态和参考分子，再评估自旋、色散、偶极修正与过渡态验证。
   - `thermodynamics` 首版支持[零点能、振动熵和分子理想气体校正](CLI.md#振动与热力学)。已验证[短输出下的分子条件校正](P0_STATUS.md#v040-收口与公开归档复验)。后续补齐含运行质量汇总的分子和过渡态，评估低频处理、固体全布里渊区积分以及与静态参考态的绑定。
   - `structure_analysis`：位点距离、截断配位、松弛位移与选择性动力学约束核查见 [CLI](CLI.md#结构分析)。已支持[轨迹检查](CLI.md#轨迹检查)（含 [ADR 0034](adr/0034-trajectory-restart-linking-and-exchange-verification.md) 显式多段重启衔接与中间帧原子交换核验）。松弛端点可按需复核同元素位点的最小位移配对。
   - `convergence`：首版提供跨目录 ENCUT、无偏移规则 Γ 网格及均匀晶格扫描的能量点汇总与阈值判定。入口见 [CLI](CLI.md#跨目录收敛分析)，当前实测见 [P0_STATUS](P0_STATUS.md)。

---

### 阶段 C（中远期 · v0.4+）：数据生态、高保真知识库与多引擎

*目标：支持更大数据量、更复杂文献和 VASP 之外的第二计算引擎。*

8. **轨迹、受控电荷分析与列式导出**
   - 已支持 [XDATCAR 有界分页、位移、显式多段重启衔接与中间帧原子交换核验](CLI.md#轨迹检查)（[ADR 0034](adr/0034-trajectory-restart-linking-and-exchange-verification.md)）。明确裁剪缺乏已验证 `POTIM`/采样/统计依据的物理时间推断与扩散系数拟合。
   - [科学数据表](CLI.md#导出科学数据表)支持十种固定 CSV/JSON 表和独立回读。后续评估 `Parquet` 输出、跨实现校验和大电子结构网格分批读取。
   - 已支持[既有 Bader ACF.dat 积分与位点核对](CLI.md#bader-积分)。后续可扩展可审计的密度来源和价电子参考。
9. **知识库保真度与检索生态深化**
   - 改进 PDF 表格与数学公式的结构化提取与原页回查能力（解决当前 OCR 跳过表格/公式、不能作参数依据的局限）。
   - [独立工作流卡与复验入口](../knowledge/workflow_cards/README.md)覆盖排错、表面催化、磁性、振动、光学等。后续扩充独立标注与外部盲测，核对公开分发范围。
   - [归档指纹](DATA_SCHEMA.md#归档指纹)可识别已观察 P0 文件逐字节一致的组。后续评估独立存储上的冷缓存容量，以及跨批归档的证据合并。
10. **多 Agent 宿主验收与第二 DFT 引擎**
   - [合成 Si 交付示例](MCP.md#合成硅算例的交付验证)可在两个本机 stdio 进程间验证坐标表和清单。
   - 适配并回归新版 MCP Python SDK，建立覆盖 Codex / Claude Code / DSH / Cursor 的取消、断连恢复与端到端科研任务基准。
   - 第二个引擎 [Quantum ESPRESSO PWSCF](CLI.md#quantum-espresso) 已通过独立启用、三入口和[公开文本回放](P0_STATUS.md#pwscf-公开归档回放)。后续验证未经删节的计算归档、固定坐标证据及更多版本，评估 XML 配对与 CP2K。

---

### 阶段 D（0.5.0.dev0 校准与催化/MLIP 聚焦，2026-12-21 记录）

*背景基线（本轮仅做规划记录，不涉及代码、ADR、协议或公开仓库变更）：相较早期 `v0.2.x` 快照，跨平台本地宿主支持已通过 [ADR 0026](adr/0026-cross-platform-local-host.md) 在 `0.5.0.dev0` 落地（当次仅完成 Windows x64 与 WSL2 Linux x86_64 验证，`.github/workflows/posix-ci.yml` 的 `macos-15` 实机验证随后已在 `v0.5.0`/`v0.5.1` 补齐，详见 [P0_STATUS](P0_STATUS.md)）；`vasp.read_bader`、`vasp.read_vibrations`、`vasp.read_xdatcar` 以及 `catalysis`、`thermodynamics`、`structure_analysis` 初始工具已合入 `main`（当前共 11 个插件、53 个公开工具，详细验收状态仍以 [P0_STATUS](P0_STATUS.md) 为准）。*

#### 四项关键校准

1. **真实公开催化原始数据验证不足与 VASP 版本边界**
   - 当前公开演示仍以合成 Si（[examples/si650/run.py](../examples/si650/run.py)）为主，真实 VASP 覆盖偏体相半导体。
   - 引入公开催化原始目录压测时，需明确区分现行 `6.4.0`–`6.5.0` 已审计口径与大量 `5.4.4`/`6.1`–`6.3` 公开催化算例：先验证未知/旧版本被诚实标为 `unknown` 或拒绝混比，再评估是否另立 ADR 扩展版本兼容面。
2. **「催化过渡态审计 + VASP → MLIP 可信数据清洗」核心缺口**
   - 当前 `catalysis.barrier` 仅做三单点静态能量差（见 [CLI](CLI.md#静态能量与催化分析)），不验证 CI-NEB/Dimer 路径或过渡态唯一虚频，也缺少过渡金属磁矩/自旋态异常突变告警。
   - `data_export` 目前仅输出 CSV/JSON，尚无经收敛/受力/自旋门禁过滤并附带完整 provenance manifest 的标准 `extxyz`（面向 MACE/ASE 训练）导出流水线。
3. **收束战线，控制功能与工具膨胀**
   - 仓库现已扩展至 11 个插件、53 个公开工具；后续将 `qe`、`knowledge`（本地 PDF/OCR）等边缘支线冻结于维护态，不再盲目横向扩品类，将研发精力聚焦于核心 VASP 审计护栏、催化分析与 MLIP 数据治理主线。
4. **开源协议定位已确认（2026-12-23）**
   - 经用户显式确认，项目开源协议已由原 `AGPL-3.0-only`（及商业双许可说明）切换为 `MIT`（同步更新 [LICENSE](../LICENSE)、[pyproject.toml](../pyproject.toml) 与中英文 README）。

#### 三项后续执行主线（规划待实施）

11. **公开真实催化原始数据压测与 Case Study（零机时试金石）**
    - **首轮已完成（2026-12-21）**：已完成 5 组 CC BY 4.0 NOMAD 催化归档（36 个纯文本文件、64,261,739 字节，前后 SHA-256 一致）的只读回放与交叉核对，同步完成 `outcar.py`/`oszicar.py`/`vasprun.py` 溢出/`NaN`/空力块状态机加固、脱敏最小回归 `tests/test_vasp_catalysis_stress.py` 与零原始数据案例 `examples/catalysis_audit/`（`--mode synthetic` 与 `--mode nomad`）；具体边界、未放宽的 `XDATCAR` 契约与 `6.4.0`–`6.5.0` 非扩面说明见 [P0_STATUS](P0_STATUS.md#050dev0-跨平台与核心演进)。
    - 后续仍可继续扩展更大规模公开催化语料（含更多 `LDA+U`、截断 `OUTCAR` 与多阶段吸附算例），保持严禁将第三方原始数据提交进 Git 的约束。
12. **补齐「催化 + MLIP」闭环能力** *（每项实施前均须先立项独立 ADR）*
    - **方向 A：受控 `VASP 审计 → extxyz` 可信 MLIP 数据清洗导出**（已立项 [ADR 0027](adr/0027-vasp-mlip-extxyz-export.md)）：
      - **增量 1 已完成（2026-12-22）**：已实现只读 `vasp.read_ionic_frames`（总公开工具 54、默认加载 22），并通过 4 组 CC BY 4.0 NOMAD 催化归档与本地多帧优化归档共 332 帧的逐帧 XML 交叉核对；详见 [P0_STATUS](P0_STATUS.md#050dev0-跨平台与核心演进)。
      - **增量 2 已完成（2026-12-23）**：已实现 `data_export.export_extxyz`（总公开工具 55、默认加载 23，经 `PluginContext.call` 消费 `vasp.read_ionic_frames`、显式清洗门禁、VASP `in kB` → `eV/Å³` 换算 `-0.1 / 160.2176634`、ADR 0012 manifest-last no-replace 发布与保留/剔除帧明细）及 `data_export.validate` 的独立 `extxyz` 语义回读校验；详见 [P0_STATUS](P0_STATUS.md#050dev0-跨平台与核心演进)。
    - **方向 B：催化过渡态与自旋审计**：扩展 CI-NEB / Dimer 路径读取，将候选势垒与唯一虚频振动分析联动校验（明确区分既有三单点 `catalysis.barrier`），并补充过渡金属体系磁矩与自旋态异常突变告警。
    - **工程化编排与治理底座（已立项 [ADR 0028](adr/0028-engineered-workflows-and-policy-seam.md)，2026-12-22）**：在不新增 MCP 插件与写工具的前提下落地受信本机 `src/dft_workbench/workflows/` 与 `dftw workflow`（`relax_to_static`、`electronic_bundle` 确定性配方、`runs/<task>/` 研究任务看板与哈希链事件流、统一审批闸 Policy Seam），并同步收束 Skills 与建立 [三层治理承重审查](LOAD_BEARING_AUDIT.md) 及 `tests/test_governance_audit.py`。
13. **对外展示收口、公开仓库同步与协议确认**
    - **已完成（2026-12-23）**：已切换为 MIT 协议、完成 [ADR 0030](adr/0030-readonly-mcp-workflow-board.md) 只读 MCP 任务板投影插件、收口中英文 README 叙事并准备 `v0.5.0` 正式版本与公开 GitHub Release（`windows-2025`、`ubuntu-24.04` 与 `macos-15` CI 证据见 [P0_STATUS](P0_STATUS.md) 与外置交付报告）。

#### 核心主线缺口收敛矩阵（2026-12-25 确认）

针对既有四大主线缺口完成范围裁剪，避免无序横向扩张：

| 缺口方向 | 决策 | 收敛范围与边界 |
|---|---|---|
| **1. 催化过渡态与自旋/色散/偶极审计** | **本轮落地（[ADR 0032](adr/0032-catalysis-ts-spin-free-energy.md)）** | Opt-in `catalysis-static-pbe-v2`（`ISPIN=2`/`NUPDOWN`/`MAGMOM` 与过渡金属/总磁矩异常审计、`IVDW` ∈ `{0,10,11,12}`、`LDIPOL`/`IDIPOL`/`DIPOL`、`ISMEAR` ∈ `{0,1,2}`、`ALGO`/`IALGO` 匹配）、只读 `vasp.read_neb`、`catalysis.barrier` 联动 `neb_path` + `vibration_path` 核验一阶鞍点。暂缓带电体系、`LSOL`、跨组成 `LDA+U` 与 VTST Dimer |
| **2. 热力学低频截断与反应自由能 ΔG** | **本轮落地（[ADR 0032](adr/0032-catalysis-ts-spin-free-energy.md)）** | `thermodynamics.harmonic`/`ideal_gas` 支持可选 Truhlar 低频熵底（`low_frequency_cutoff_cm_inverse`，零/虚频仍严格阻断），新增 `catalysis.free_energy`（按需调用 `thermodynamics`，组合静态能与逐项热修正）。暂缓全布里渊区声子积分与隐式溶剂化 |
| **3. Slurm 跨站改派** | **本轮落地（[ADR 0033](adr/0033-slurm-cross-site-reassignment.md)）** | 受信本机 CLI（`dftw compute reassign`），零新增插件/MCP 工具/SSH 脚本，支持 schema `1.0`–`4.0`、源状态门禁、可选只读 `--check-site`/`--check-potcar` 与 `config_digest`/目标运行环境重绑定、向后兼容谱系记录及脱敏只读投影；不做无人值守自动重提或自动 `scancel` |
| **4. 轨迹与多结构深化** | **本轮落地（[ADR 0034](adr/0034-trajectory-restart-linking-and-exchange-verification.md)）** | 在既有 `structure_analysis.trajectory` 上落地显式多段 `XDATCAR` 重启衔接（`trajectory-2`、接缝分类与受控去重）与中间帧原子交换核验（六档判定与全轨迹评估预算）；明确裁剪缺乏已验证 `POTIM`/采样/统计依据的扩散系数拟合 |

---

## 四、当前明确非目标（需独立 ADR 与用户显式授权）

以下能力当前仍处于严格范围之外，不会在常规迭代中隐式加入：

- 静默原地覆盖或篡改用户已有的原始计算目录（派生输入只能写入全新隔离目录并经用户审阅批准）。
- 远程 HTTP MCP 服务、多租户云端暴露或凭据代管。
- 第三方不可信动态插件加载。
- 向模型上下文或日志直接暴露 `POTCAR` 正文、原始 `WAVECAR`/`CHGCAR` 正文或内部 traceback。
- 将全布里渊区带边极值、未经实测的 SOC/hybrid/声子结果或未目视检查的图像自动标记为科学/视觉验收通过。
- 与 VASPKIT 等既有成熟 VASP 前后处理工具横向拼后处理菜单数量（如弹性常数、功函数/`LOCPOT` 平面平均、差分电荷密度/ELF、能带反折叠等通用衍生性质菜单）；后续演进聚焦差异化主线——Agent 安全护栏与可审计契约、催化过渡态/自旋审计、受门禁的 MLIP 数据治理与可审批工作流，而非重复造轮子（2026-12-23 记录）。
