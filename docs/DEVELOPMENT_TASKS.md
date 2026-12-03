# 开发路线图与后续计划

[← README](../README.md) · [简体中文说明](README.zh-CN.md) · [当前验证范围](P0_STATUS.md) · [项目规范](../PROJECT_SPEC.md) · [ADR 索引](adr/README.md)

> [!IMPORTANT]
> 本页记录 **v0.1.0 之后的演进方向与当时的短板**。当前实现、版本进展和制品身份见 [P0_STATUS](P0_STATUS.md#当前范围)。涉及安全边界或既有架构决定变更的事项（例如恢复非 Windows 宿主支持），实施前须先立项对应 ADR 并获显式授权。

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
   - 公开通用 `skills/vasp-research-workflow/` 和清单安装器已加入。Codex、DSH 和 Claude Code 的加载方式见 [Agent 兼容性](AGENT_COMPATIBILITY.md#3-skill-发现与同步)。
3. **Slurm 作业流增强**
   - 本机 `compute watch` 支持一批已提交作业的前台跟踪，各作业独立提醒和取回。跨站改派仍待设计。[长时间排队](COMPUTE_JOBS.md#长时间排队)
   - 已提交的扫描作业可用 `compute analyze-scan --watch` 跟踪、取回并分析。已有归档可直接按 `run_id` 核验和分析，两种用法都可用 `--report NAME` 保存 CSV、分析 JSON 和校验清单。[按作业号分析](COMPUTE_JOBS.md#按作业号分析收敛扫描)
   - `result_set="band"` 的 schema 3.0 取回清单包含七个基础文件及 `EIGENVAL`、`PROCAR`，受每文件及站点总量上限约束。既有线路径作业通过九文件取回、二次复用和投影回读。[现场验收](P0_STATUS.md#slurm-现场验收)
   - `vasp.check_stage_handoff` 可核对松弛 `CONTCAR` → 静态 `POSCAR` 的结构字节、收敛和参数证据。[使用方式](CLI.md)

---

### 阶段 B（中期规划）：跨平台、扩大 VASP 覆盖与科研分析

*目标：将适用人群从「Windows + VASP 6.5.0 GaAs」扩展到更广泛的计算材料与催化科研群体。*

4. **跨平台本机宿主支持（macOS / Linux / WSL）** *（须先立项新 ADR 修订 ADR 0014）*
   - 重新设计并实测 POSIX 进程组/进程树生命周期回收、文件锁与同卷原子 no-replace 发布路径。
   - 恢复并规范 Linux/macOS 默认 home 目录与路径守卫测试（含真实符号链接测试）。
   - 建立 Windows + Linux + macOS 三平台 CI 矩阵与跨平台发布流程，评估放宽 Python `>=3.13` 版本支持。
5. **扩大 VASP 版本与真实体系科学回归**
   - `v0.3.0` 纳入 VASP `6.4.0`–`6.4.3` 版本门禁并回读真实共线自旋与表面算例。[验收范围](P0_STATUS.md#v030-收口验收)
   - 后续评估 `6.3.x`、`5.4.4`、选择性动力学及吸附/催化 slab，以及 SOC/非共线、HSE06 和跨目录 Sumo 联图的真实算例。
6. **受控派生输入生成与多步科研工作流** *（须先立项新 ADR，严守原目录只读与人工审批）*
   - 面向「帮我做 ENCUT/k-mesh 收敛测试」「帮我计算某体系结合能/吸附能」等自然语言目标，在**全新派生目录**（不覆盖已有目录）下自动生成类型化、可审阅的 `INCAR`/`POSCAR`/`KPOINTS`、Slurm 批量脚本及 `input_manifest.json`（记录来源结构哈希与每个参数的设定依据）。
   - `POTCAR` 继续禁止进入模型上下文或仓库，仅通过**元素→站点势变体别名映射**在获授权站端绑定并核验 `TITEL`/`ENMAX` 与哈希。
   - 复用人工审批闸门（审阅输入参数、势映射与资源上限后批准）→ 自动提交、跟踪、取回 → 自动执行收敛检查、可比性门禁与公式汇总，并将最终图表/表格交付到 `deliverables/`。
7. **核心科研分析插件（延续 [PROJECT_SPEC](../PROJECT_SPEC.md) §8 规划）**
   - `catalysis`：吸附能（$E_{\mathrm{ads}}$）、反应能与能垒整理；强制校验多计算目录参考态、泛函与收敛一致性，禁止自由拼目录排序。
   - `thermodynamics`：ZPE、振动熵与 Gibbs 自由能修正；显式标记温度、压力与缺失修正项，不伪造高精度值。
   - `structure_analysis`：键长、配位环境、松弛前后几何位移与选择性动力学约束核查。
   - `convergence`：首版提供跨目录 ENCUT、无偏移规则 Γ 网格及均匀晶格扫描的能量点汇总与阈值判定。入口见 [CLI](CLI.md#跨目录收敛分析)，当前实测见 [P0_STATUS](P0_STATUS.md)。

---

### 阶段 C（中远期 · v0.4+）：数据生态、高保真知识库与多引擎

*目标：支持更大数据量、更复杂文献和 VASP 之外的第二计算引擎。*

8. **轨迹、受控电荷分析与列式导出**
   - 有界分页读取分子动力学/优化轨迹（如 `XDATCAR` / 逐步结构序列）。
   - `data_export` 增加 `Parquet` 输出格式，服务大电子结构网格与多步序列分析。
   - 增加受控电荷分析结果读取（如 Bader 后处理 `ACF.dat` 摘要），区别于原始二进制 `CHGCAR` 直接进入模型上下文。
9. **知识库保真度与检索生态深化**
   - 改进 PDF 表格与数学公式的结构化提取与原页回查能力（解决当前 OCR 跳过表格/公式、不能作参数依据的局限）。
   - 扩展公开可分发的社区知识卡（常见报错、表面催化、磁性、声子、光学），并建立公开可复现的检索评测集。
   - 完善扫描指纹、重复计算识别与冷缓存容量评估。
10. **多 Agent 宿主验收与第二 DFT 引擎**
   - 适配并回归新版 MCP Python SDK，建立覆盖 Codex / Claude Code / DSH / Cursor 的取消、断连恢复与端到端科研任务基准。
   - 接入第二个 Engine Plugin（例如 **Quantum ESPRESSO** 或 **CP2K**），端到端验证 Core 的引擎无关架构。

---

## 四、当前明确非目标（需独立 ADR 与用户显式授权）

以下能力当前仍处于严格范围之外，不会在常规迭代中隐式加入：

- 静默原地覆盖或篡改用户已有的原始计算目录（派生输入只能写入全新隔离目录并经用户审阅批准）。
- 远程 HTTP MCP 服务、多租户云端暴露或凭据代管。
- 第三方不可信动态插件加载。
- 向模型上下文或日志直接暴露 `POTCAR` 正文、原始 `WAVECAR`/`CHGCAR` 正文或内部 traceback。
- 将全布里渊区带边极值、未经实测的 SOC/hybrid/声子结果或未目视检查的图像自动标记为科学/视觉验收通过。
