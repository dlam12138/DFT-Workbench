# 开发路线图与后续计划

[← README](../README.md) · [简体中文说明](README.zh-CN.md) · [当前验证范围](P0_STATUS.md) · [项目规范](../PROJECT_SPEC.md) · [ADR 索引](adr/README.md)

> [!IMPORTANT]
> 本页规划 **v0.1.0 公开之后的演进方向与已知短板补齐计划**，**不代表以下功能已实现或已验收**。当前已实现能力与实测范围唯一以 [P0_STATUS](P0_STATUS.md) 为准。涉及安全边界或既有架构决定变更的事项（例如恢复非 Windows 宿主支持），实施前须先立项对应 ADR 并获显式授权。

---

## 一、v0.1.0 已交付基线（简述）

截至 2026-11-27，项目已完成以下核心模块并完成首个公开版本整理（详细验证边界见 [P0_STATUS](P0_STATUS.md)）：

- **Core 与三入口**：统一 `Runtime.call` 命令总线、严格 `tools.toml` Schema、只读 `WorkspaceRegistry` 与路径守卫、安全审计与受限 MCP stdio worker（CLI / Python / MCP 共用实现）。
- **VASP 读取与电子结构**：P0 基础文件读取、三轴收敛证据、用途化可比性门禁、原生 `DOSCAR`/`EIGENVAL`/`PROCAR`/电子上下文分页读取、可选 `electronic_structure` 分析插件与 `data_export`（严格 V2 manifest + 回读核验）。
- **可选扩展**：`sumo` 六操作与旧五图适配、`knowledge` 本地可引用检索（SQLite FTS5 + 可选 PyMuPDF/RapidOCR/MinerU）、`compute_jobs` 离线 Slurm 计划与本机受信 `dftw compute` 作业全流程（含可选 `DOSCAR` 取回）以及离线 `starter`。

---

## 二、当前核心短板（v0.1.0 现实瓶颈）

面向社区真实推广与日常科研复用，当前版本存在四个必须正视的瓶颈，后续计划优先围绕它们展开：

| 短板 | 当前现状 | 对用户的实际影响 |
|---|---|---|
| **1. 本机仅支持原生 Windows + Python 3.13** | 受 [ADR 0014](adr/0014-windows-host-only.md) 约束，非 Windows 入口提前返回 `PLATFORM_UNSUPPORTED` | 计算材料科研群体中大量使用 macOS、Linux 工作站或 WSL/集群登录节点，首日即被挡在门外 |
| **2. VASP 版本与真实体系覆盖偏窄** | 版本门禁固定精确 `6.5.0`，真实数据验收集中于非自旋极化 GaAs（`ISPIN=1`、无 SOC/hybrid） | 使用 VASP 5.4.4/6.3/6.4 或磁性催化、SOC、HSE06 的用户难以直接获得完整实测背书 |
| **3. 可选重型链路冷启动成本偏高** | Sumo 独立 venv、MinerU/OCR 本地模型与 Slurm SSH/`known_hosts` 均需多步手工配置 | 除离线 6 卡 `starter` 外，初次体验完整科学绘图或集群作业链路的门槛仍偏高 |
| **4. 缺少直观 Demo 与视觉展示** | 文档结构完整，但缺少可公开运行的微型算例与真实操作截图/动图 | 新访客难以在 10 秒内直观看到「用 Agent 打开项目目录完成分析与出图」的实际效果 |

---

## 三、分阶段开发路线图

### 阶段 A（近期 · v0.2）：降低冷启动门槛、补齐 Demo 与体验闭环

*目标：在不破坏现有架构边界的前提下，让新用户 5 分钟内跑通真实可见的 Agent 工作流。*

1. **公开演示算例与视觉素材**
   - 提供可公开分发的轻量标准算例（如 Si / H₂ 合成或公开小体系），附端到端复现脚本与预期输出摘要。
   - 在中英文 README 补充真实展示图（Agent 调出收敛检查 + 电子结构/Sumo 联图、`dftw compute settings` 桌面配置窗）。
   - 基于最终 `AGPL-3.0` 源码重新执行锁定构建并发布正式 GitHub Release `v0.1.0`（附 wheel/sdist 与校验清单）。
2. **冷启动与环境引导优化**
   - 增加一键诊断/引导命令，辅助检查与配置 Sumo 独立环境、SSH `known_hosts` 与 `compute.toml` 常见错误。
   - 整理完全脱敏、仅基于公开 VASP 官方文档的通用研究 Skill，提供清晰的跨 Agent 发现与加载指引。
3. **Slurm 作业流增强**
   - 在现有 `result_set = "basic" | "dos"` 基础上，按需增加受限电子结构取回集合（例如 `band` 集合按上限取回 `EIGENVAL`/`PROCAR`）。
   - 提供多阶段接续辅助校验（如松弛 `CONTCAR` → 静态 SCF `POSCAR` 的哈希与参数一致性核对），并扩展多站点现场实测。

---

### 阶段 B（中期 · v0.3）：打破最大扩散瓶颈（跨平台 + 宽 VASP 覆盖 + 催化/热力学插件）

*目标：将适用人群从「Windows + VASP 6.5.0 GaAs」扩展到更广泛的计算材料与催化科研群体。*

4. **跨平台本机宿主支持（macOS / Linux / WSL）** *（须先立项新 ADR 修订 ADR 0014）*
   - 重新设计并实测 POSIX 进程组/进程树生命周期回收、文件锁与同卷原子 no-replace 发布路径。
   - 恢复并规范 Linux/macOS 默认 home 目录与路径守卫测试（含真实符号链接测试）。
   - 建立 Windows + Linux + macOS 三平台 CI 矩阵与跨平台发布流程，评估放宽 Python `>=3.13` 版本支持。
5. **扩大 VASP 版本与真实体系科学回归**
   - 扩展版本识别与条件分支审查至 VASP `6.4.x`、`6.3.x` 及常用 `5.4.4`（各版本单独记录证据边界）。
   - 补齐真实磁性体系（`ISPIN=2`）、表面吸附/催化 slab（选择性动力学）、SOC/非共线与 HSE06 杂化泛函的真实计算数据回归与 Sumo 联图科学核对。
6. **核心科研分析插件（延续 [PROJECT_SPEC](../PROJECT_SPEC.md) §8 规划）**
   - `catalysis`：吸附能（$E_{\mathrm{ads}}$）、反应能与能垒整理；强制校验多计算目录参考态、泛函与收敛一致性，禁止自由拼目录排序。
   - `thermodynamics`：ZPE、振动熵与 Gibbs 自由能修正；显式标记温度、压力与缺失修正项，不伪造高精度值。
   - `structure_analysis`：键长、配位环境、松弛前后几何位移与选择性动力学约束核查。
   - `convergence`：跨多目录 ENCUT / k-mesh / 晶格扫描的自动化收敛曲线整理与判定汇总。

---

### 阶段 C（中远期 · v0.4+）：数据生态、高保真知识库与多引擎

*目标：支持更大数据量、更复杂文献和 VASP 之外的第二计算引擎。*

7. **轨迹、受控电荷分析与列式导出**
   - 有界分页读取分子动力学/优化轨迹（如 `XDATCAR` / 逐步结构序列）。
   - `data_export` 增加 `Parquet` 输出格式，服务大电子结构网格与多步序列分析。
   - 增加受控电荷分析结果读取（如 Bader 后处理 `ACF.dat` 摘要），区别于原始二进制 `CHGCAR` 直接进入模型上下文。
8. **知识库保真度与检索生态深化**
   - 改进 PDF 表格与数学公式的结构化提取与原页回查能力（解决当前 OCR 跳过表格/公式、不能作参数依据的局限）。
   - 扩展公开可分发的社区知识卡（常见报错、表面催化、磁性、声子、光学），并建立公开可复现的检索评测集。
   - 完善扫描指纹、重复计算识别与冷缓存容量评估。
9. **多 Agent 宿主验收与第二 DFT 引擎**
   - 适配并回归新版 MCP Python SDK，建立覆盖 Codex / Claude Code / DSH / Cursor 的取消、断连恢复与端到端科研任务基准。
   - 接入第二个 Engine Plugin（例如 **Quantum ESPRESSO** 或 **CP2K**），端到端验证 Core 的引擎无关架构。

---

## 四、当前明确非目标（需独立 ADR 与用户显式授权）

以下能力当前仍处于严格范围之外，不会在常规迭代中隐式加入：

- 自动修改用户原始计算输入文件（`INCAR`、`POSCAR`、`KPOINTS`、`POTCAR`）。
- 远程 HTTP MCP 服务、多租户云端暴露或凭据代管。
- 第三方不可信动态插件加载。
- 向模型上下文或日志直接暴露 `POTCAR` 正文、原始 `WAVECAR`/`CHGCAR` 正文或内部 traceback。
- 将全布里渊区带边极值、未经实测的 SOC/hybrid/声子结果或未目视检查的图像自动标记为科学/视觉验收通过。
