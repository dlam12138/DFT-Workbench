# 架构决策索引

ADR 记录决定及其范围；当前产品实现/验收仍只看 [P0_STATUS](../P0_STATUS.md)，当前模块和数据流看 [ARCHITECTURE](../ARCHITECTURE.md)。旧 ADR 中“未验证”等时态属于原日期，不是新版本状态。

| ADR | 决定 | 当前解释 / 关联 |
|---|---|---|
| [0001](0001-plugin-runtime-and-command-bus.md) | 单一运行时/命令总线与内置插件边界 | 接受；Sumo 的限定子进程例外见 0008，MCP worker 现行为见 MCP |
| [0002](0002-plugin-manifest-and-tool-schema.md) | Manifest/owner、单一扁平工具 Schema | 接受；权限为声明，不是通用沙箱 |
| [0003](0003-workspace-and-path-security.md) | 注册工作区、逐文件路径/大小/输出保护 | 接受；现实现限制另见 SECURITY |
| [0004](0004-result-envelope-and-error-codes.md) | 结果信封与稳定错误码 | 接受；实际状态映射由 errors.py 维护 |
| [0005](0005-interface-parity-and-mcp-transport.md) | CLI/Python/MCP 同路与本地 stdio | 接受；限额、worker 生命周期与限定宿主证据在 MCP/P0_STATUS |
| [0006](0006-skill-adaptation.md) | 公开研究与绘图 Skill 的分发边界 | 接受；manifest 安装器及宿主加载边界见 0006 |
| [0007](0007-dataset-export-and-manifest.md) | CSV/JSON、manifest、回读和插件调用 | 接受；原有仅合成样本的验证叙述为历史，真实范围查状态矩阵 |
| [0008](0008-sumo-plotting-adapter.md) | 可选隔离 Sumo XML 五图 adapter | 基线继续有效；spin/SOC/hybrid 拒绝与操作范围由 0010 扩展/替代 |
| [0009](0009-knowledge-corpus.md) | 本地引用语料、不可变修订、FTS5、单写者 | 接受；2026-11-13 澄清已包含 current/withdrawal/citation，原版本有历史快照 |
| [0010](0010-sumo-public-operations.md) | 六个固定公开操作与产物/科学边界 | 接受 adapter 设计；v3 源码工程接受不扩为全面科学/制品/宿主接受 |
| [0011](0011-agent-native-documentation.md) | 单一根路由、显式模块指南和验证分层 | 本次文档治理决定；不改变运行时/插件/API |
| [0012](0012-data-export-publication.md) | data_export 严格 V2 manifest 与 manifest-last no-replace 发布 | 接受。实现验收见 [P0_STATUS](../P0_STATUS.md) |
| [0013](0013-vasp-compute-jobs.md) | 按需生成 VASP 脚本、经 SSH 提交 Slurm 作业并接回结果 | 接受首版 Slurm over SSH 设计。实测范围见 [P0_STATUS](../P0_STATUS.md) |
| [0014](0014-windows-host-only.md) | 本机宿主仅支持原生 Windows；远端 POSIX 协议与安全发布保留 | Superseded by [0026](0026-cross-platform-local-host.md)（2026-12-14）。该阶段入口/build 拒绝非 Windows；历史边界见 [P0_STATUS](../P0_STATUS.md) |
| [0015](0015-electronic-structure-phase3.md) | Phase 3 分层、VASP 原生电子结构读取、调用期临时索引、安全分页、电子分析与严格导出 | Accepted；PR 1 reader/context 与 PR 2 分析/导出边界按本 ADR 实施；真实数据和交付接受范围见 P0_STATUS |
| [0016](0016-user-workspace.md) | 面向用户的三分区隔离工作区（原件 `inbox` 与派生 `runs`/`deliverables` 物理分根、只增不覆盖收集） | Accepted；v0.2 实施，保留 `WorkspaceRegistry`、`sumo` 隔离与 ADR 0012 发布契约 |
| [0017](0017-structure-analysis.md) | 单文件结构页与几何分析 | Accepted。周期镜像、位点顺序及直接坐标约束检查 |
| [0018](0018-static-chemistry.md) | 中性静态能量审计和表面反应配平 | Accepted。按共有元素核对势证据，单独检查化学计量与候选能垒 |
| [0019](0019-vibration-thermochemistry.md) | OUTCAR 振动模式与热力学校正 | Accepted。保留虚频和零值，按显式选择及质量加权投影核查刚性自由度 |
| [0020](0020-xdatcar.md) | 轨迹页和按保存帧计算的内部位移 | Accepted。完整读取、逐帧晶格、共享周期搜索预算，保留采样与解包限制 |
| [0021](0021-bader-tables.md) | 既有 Bader 表和有条件的位点归属 | Accepted。显式密度类型与单位，核对打印精度、位置和体积，保留积分语义 |
| [0022](0022-qe-pwscf.md) | Quantum ESPRESSO PWSCF 独立文本引擎 | Accepted。单文件自洽轮、原子力和带目标压力的变胞终态核对 |
| [0023](0023-scientific-table-export.md) | 科学数据表的受限导出与独立回读 | Accepted。固定页与列、调用内复用、V2 表证据和独立语义核对 |
| [0024](0024-archive-fingerprints.md) | 扫描时识别重复归档 | Accepted。显式读取已观察的 P0 文件，按字节摘要分组并保留跳过原因 |
| [0025](0025-relaxation-site-order.md) | 同元素松弛位点顺序核查 | Accepted。显式比较最小均方位移配对，保留原始约束及歧义 |
| [0026](0026-cross-platform-local-host.md) | 跨平台本机宿主支持（Windows、Linux 与 macOS） | Accepted；替代 [0014](0014-windows-host-only.md)，支持三平台本机运行、POSIX 进程组/flock/`RENAME_NOREPLACE` 与通用 `py3-none-any` 构建；实测范围见 [P0_STATUS](../P0_STATUS.md) |
| [0027](0027-vasp-mlip-extxyz-export.md) | VASP 离子帧只读读取与可信 `extxyz` 导出（MLIP 数据治理） | Accepted；两层架构，增量 1（`vasp.read_ionic_frames`）与增量 2（`data_export.export_extxyz` 及独立语义回读）均已实现；边界见 [P0_STATUS](../P0_STATUS.md) |
| [0028](0028-engineered-workflows-and-policy-seam.md) | 确定性科研工序、研究任务看板、治理承重审查与统一审批闸 | Accepted；受信本机 `workflows/` 包与 `dftw workflow` CLI（不新增 MCP 插件/写工具），首批 `relax_to_static` / `electronic_bundle`，`runs/<task>/` 哈希链事件流与 Policy Seam；实测范围见 [P0_STATUS](../P0_STATUS.md) |
| [0029](0029-controlled-derived-input-generation.md) | 受控派生输入生成与多步工作流 | Accepted；复用 `workflows/`、`compute_admin/` 与 `dftw workflow/compute`（零新增插件/MCP 写工具），增量 1（离线 `derived_inputs` 生成、双闸审批与独立语义回读）与增量 2（`potcar_libraries`、`check-potcar`、远端 `POTCAR` 装配及 schema `4.0` 批量闭环）均已实现；真实集群联调边界见 [P0_STATUS](../P0_STATUS.md) |
| [0030](0030-readonly-mcp-workflow-board.md) | 可选只读 MCP 研究任务看板投影插件（`workflow_board`） | Accepted；默认禁用，仅暴露 `workflow_board.list` 与 `workflow_board.status` 两个 `read_only=true` 工具，强制冻结快照隔离并过滤人类备注与本机绝对路径；总插件 12 / 工具 57 / 默认 23 / starter 3 |
| [0031](0031-slurm-site-runtime-adaptation.md) | Slurm 站点运行环境适配（`mpirun`、环境脚本、栈限制与 `scontrol_marker`） | Accepted；受信本机 `compute.toml` 新增 4 个向后兼容可选字段，不改动插件或 `tools.toml`；实测边界见 [P0_STATUS](../P0_STATUS.md) |
| [0032](0032-catalysis-ts-spin-free-energy.md) | 催化静态协议 v2、CI-NEB 路径读取、鞍点联动与反应自由能 ΔG | Accepted；扩展 `0018`/`0019`，新增 `vasp.read_neb` 与 `catalysis.free_energy`、opt-in `catalysis-static-pbe-v2`（`ISPIN=2`/`IVDW`/偶极与磁矩突变审计）及 Truhlar 低频熵底；总插件 12 / 工具 59 / 默认 24 / starter 3 |
| [0033](0033-slurm-cross-site-reassignment.md) | Slurm 跨站改派（`dftw compute reassign`） | Accepted；受信本机 CLI 专属，零新增插件/MCP 工具/SSH 脚本，支持 schema `1.0`–`4.0`、源状态门禁、可选只读 `--check-site`/`--check-potcar` 预检、向后兼容 `ReassignmentLineage` 与 SQLite `reassignments` 表及 `compute_jobs.status` 脱敏谱系投影；保持总插件 12 / 工具 59 / 默认 24 / starter 3 |
| [0034](0034-trajectory-restart-linking-and-exchange-verification.md) | 显式多段 `XDATCAR` 重启衔接与中间帧原子交换核验 | Accepted；扩展 `0020`/`0025`，仅在既有 `structure_analysis.trajectory` 上新增 4 个 opt-in 参数（`trajectory-2`、接缝分类/受控去重、`check_site_exchange` 六档判定），明确裁剪时间推断与扩散拟合；保持总插件 12 / 工具 59 / 默认 24 / starter 3 |
| [0035](0035-derived-inputs-catalysis-freq-and-chaining.md) | 受控派生输入 v1.1：催化标签、`freq` 与上游已取回作业串联 | Accepted；扩展 `0029`/`0032`，在受信本机 `derived_inputs` 新增 `IVDW=10`、偶极修正、`MAGMOM`/`NUPDOWN`、`freq` 有限差分振动与 `source_run_id` 上游收敛串联（兼容 `1.0`）；保持总插件 12 / 工具 59 / 默认 24 / starter 3 |

追加决定用下一个空闲编号，避免多人/Agent 同时占号。写明状态（Proposed/Accepted/Superseded/Deprecated 或其明确中文）、日期、背景、决定、备选、理由、后果、替代关系。修订或替代现有决定时保留旧文和指向新决定的说明，不重写历史；普通 Bug、临时测试结果不建 ADR。
