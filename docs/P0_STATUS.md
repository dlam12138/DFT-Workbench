# 当前实现与验证矩阵

更新于 2026-12-03。本文件记录当前实现与验证范围。每项证据只覆盖相应版本、输入和调用路径。

## 当前范围

| 能力 | 实现 | 验证与证据 | 限制 |
|---|---|---|---|
| Core、插件运行时、CLI/Python/MCP | 三入口共用 Runtime。本机入口和构建支持原生 Windows | 核心接口、配置、生命周期和实际 stdio 均有自动化测试 | 本机支持 Windows x64 / CPython 3.13。MCP 验证固定为 2.3.0 |
| VASP 基础读取、收敛与比较 | 支持 6.4.0–6.4.3 和 6.5.0 的精确版本证据、七类 P0 输入、逐文件守卫和三轴收敛检查 | 合成三入口回归与真实数据范围见下节 | 已知异版阻断能量比较。缺失或冲突证据保留其状态 |
| 电子结构读取与分析 | 电子上下文、DOSCAR、EIGENVAL、PROCAR 只读读取。分析插件支持 DOS/PDOS、能带、采样路径带隙和 d 带中心 | 既有 6.5.0 GaAs 与五个新薄层算例覆盖的功能见下节 | 带隙限实际采样路径。SOC、非共线和 HSE06 尚待对应算例验收 |
| CSV/JSON、manifest 与回读 | 逐文件无覆盖发布、manifest 最后写入、V1/V2 校验和电子结构 V2 数据集 | 合成并发、独立进程校验和语义篡改检查。真实薄层导出回读见下节 | 中断时可能只留下数据。verified 表示文件检查通过 |
| Sumo 六操作与旧 XML 五图 | 固定 typed 操作兼容旧入口 | 工程测试覆盖输入映射和回读。新样本的科学与视觉检查见下节 | 外部后端独立配置，接受范围按实际输入限定 |
| Knowledge 检索、修订和引用 | FTS5、不可变修订、引用和撤回守卫。公开源码含七张版本卡和覆盖八类主题的五张补充卡 | 隔离测试覆盖修订身份、检索、撤回及恢复 | starter 提供六张初级卡。版本参考与解析适用性分别核对 |
| PDF、OCR 和 MinerU | 原生 PDF 提取、可选离线 OCR 和 MinerU worker | 原生和扫描页、页码引用、缺模型和输入上限回归 | OCR 文本不能确立公式或参数事实 |
| Slurm 作业、band 结果集 | 本机桌面设置、只读预检、逐作业批准、SSH 提交、查询与取回。schema 3.0 含 EIGENVAL 与 PROCAR | 同一站点验证缺 PROCAR 的八文件取回与线路径的九文件取回、复用和投影回读 | 作业完成后仍需检查科学收敛。第二站点的科学数据待验 |
| 批量跟踪与跨目录收敛 | `compute watch` 跟踪至多 20 个作业，终态后可按需取回。`convergence.analyze` 支持 ENCUT、无偏移规则 Γ 网格和均匀晶格扫描 | 合成测试覆盖异版与不可比拒绝、批量失败隔离、重试和终态取回。既有现场和归档回放见下文 | 只有采样点可比且证据充分时才给出相应差值、阈值判断或拟合 |
| 扫描报告 | `compute analyze-scan --report NAME` 保存采样点、分析和输入身份。`list-scan-reports` 查找，`verify-scan-report` 可复验报告和本机输入 | 合成生命周期、篡改拒绝和无覆盖发布测试 | 科学结论取决于实际扫描数据和可比性证据 |
| 三分区工作区与公开 Skills | `workspace init/paths/collect` 管理只读 inbox、派生 runs 和 deliverables。公开分发三套研究和绘图 Skill | 现场归档、路径测试、Skill 清单和本地链接检查 | 其他权限组合及各 Agent 宿主发现需独立验证 |
| 本机交付 | Windows x64 wheel 含 22 项运行资源和 8 项 starter 资源 | 发布页记录对应标签的构建、两路安装、Windows CI 和 SHA-256 | 可选科学后端单独配置 |

### v0.3.1 真实归档验收

新增 24 原子的 IrPS₄ 静态归档，OUTCAR 与 XML 生成器独立确认 VASP `6.4.0`。七个原生文本文件的 Workbench 回放读到 `ISPIN=2`、`LORBIT=11`，电子与完成轴为 `converged`，离子轴为 `not_applicable`。总磁矩按 OUTCAR 打印值为 0 μB/胞。以 DOSCAR 文件能量核对总 DOS、Ir d PDOS 各 602 行，CSV 和 JSON 四份导出逐值吻合且通过独立校验。以 DOSCAR 费米读数为积分上端的 [−8, 0] eV 相对区间，Ir d 带中心为 −3.001036 / −3.001018 eV（上 / 下）。[NOMAD 算例](https://nomad-lab.eu/prod/v1/gui/entry/id/Jf0UpqPkOmsHbrb4EbjgOsyesVfJ)

Python、CLI 和 MCP 的三轴收敛状态一致。完整归档的 85,546,877 字节 XML 触发电子上下文的元素预算限制 `record_limit`。上述分析使用同一归档独立取回的文本子集，八个完整归档文件与七个子集文件的 SHA-256 复验一致。这个样本的验收覆盖原生读取、收敛、分析与导出回读，Sumo 或其他 XML 布局仍需独立验收。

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
