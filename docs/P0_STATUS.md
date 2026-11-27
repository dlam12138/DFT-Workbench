# 当前实现与验证矩阵

更新于 2026-11-27。本文件是**唯一当前实现与验证状态矩阵**。阶段 2、阶段 3 和 Sumo 的历史证据继续绑定各自的冻结身份，原始记录独立保存。
实现存在、测试通过、宿主调用通过、文件验证、视觉检查和科学适用性分别记录。

## 当前范围

| 能力 | 实现 | 已有验证与证据 | 限制 |
|---|---|---|---|
| Core、配置、命令总线、内置插件、CLI/Python | 已实现 | 2026-11-23 当前源码回归，另有阶段 2 独立历史验收 | 仅内置插件；无第三方动态加载、远程服务 |
| 工具输入与审计 | 有限数值检查、固定审计字段与失败 `event_id` | F02/F04 独立三入口反例、实际 JSONL 和 worker 诊断检查 | 新写入使用安全字段，历史日志沿原样保留 |
| VASP 基础读取：OUTCAR、OSZICAR、vasprun.xml、INCAR、KPOINTS、POSCAR、CONTCAR；POTCAR 元数据 | 已实现 | 本地 VASP 6.5.0 GaAs，30/30 完整计算与 XML 深检，另列 4 个容器；原始 210 个 P0 文件哈希不变 | 当前目标固定为精确 `6.5.0`，基础读取真实数据证据限 GaAs。读取 POTCAR 元数据，不读取其正文、WAVECAR、CHG/CHGCAR |
| 原生电子结构读取与分析：电子上下文、DOSCAR、EIGENVAL、PROCAR、DOS/PDOS、bands、带隙、d 带中心 | PR 1 提供四个只读读取命令；PR 2 新增四条只读分析命令及 `data_export.export_electronic` 的四种 V2 数据集和独立校验 | 合成输入覆盖受支持布局、四类电子导出和独立校验。真实 VASP 6.5.0 GaAs 对照覆盖 DOS/PDOS、d 带积分、SCF 零点平移、bands、投影、采样路径带隙及 CSV/JSON 回读，原始文件哈希不变 | 真实数据仅覆盖 VASP 6.5.0 GaAs，实测 ISPIN=1、无 SOC/hybrid；其他版本、体系、布局及更广科学适用性未接受。新提交未重新构建洁净安装制品 |
| 收敛证据、序列、可比性 | 已实现，比较采用 R1 用途与逐字段证据 | 原始 GaAs/pymatgen 历史交叉核对。F01 新增合成三入口、精确版本字节和全部记录对验证 | 作业完成后仍需判断科学收敛。静态离子为 `not_applicable`，无效力/应力为 null。ENCUT/晶格有限扫描取决于证据。公开严格能量排名遇到已知冲突为 `not_comparable`，缺执行绑定势身份且无已知冲突时为 `unknown` |
| Slurm 上的 VASP 作业 | 可选 `compute_jobs` 插件准备脚本与计划、读取本地状态。`dftw compute` 提供桌面服务器设置、只读站点检查、逐作业批准、SSH 提交、查询和取回 | Windows 安装包验证了设置保存与独立进程重开回读。离线测试覆盖三入口和预检的成功与失败路径。同一 Slurm 站点通过全部 14 项预检，完成 GaAs 静态与 H/H₂ 三阶段作业的批准、提交、同步、取回及收敛回读。[现场验收](#slurm-现场验收) | 设置窗口需要 Tk 和桌面会话。现场证据限于同一 Slurm 站点上的 VASP 6.5.0 GaAs 静态与 H/H₂ 作业。运行需要站点输入及可用的 VASP 启动环境。可选 DOSCAR 取回的现场验证覆盖一次 GaAs 静态作业和总 DOS 导出。[作业工作流](COMPUTE_JOBS.md) |
| CSV/JSON + manifest + 回读 | V2 逐文件发布与回读，兼容 V1 与旧 V2 校验；PR 2 增加电子结构 V2 固定列、分析元数据和语义验证 | F03 独立合成六组合、本地 NTFS 竞争与强制终止、Python/CLI/MCP 验证；PR 2 覆盖四数据集 × CSV/JSON、投影 bands、null 中心、独立进程 validate 与语义篡改反例，定向公开 **257 passed / 1 skipped**、完整公开 **996 passed / 50 skipped** | 同卷 hard link，manifest 最后提交。中断后可能只留下数据。旧 V1/旧 V2 严格读取器需升级才可读新 kind。`verified=true` 表示文件检查通过，可与数据 `partial` 共存 |
| Sumo 六操作与旧 XML 五图 | 六操作及旧五图均已实现，可选外部环境 | 旧五图 GaAs / 阶段 2 宿主证据；Sumo 3 v1、v2、v3 独立结果分别绑定各自 freeze，v3 冻结源码层工程验收已完成，见 [Sumo 工作流](SUMO_WORKFLOW.md) | 旧真实数据科学证据限 VASP 6.5.0、ISPIN=1、non-SOC/nonhybrid GaAs；声子/投影等能力与其科学接受范围分别记录；不外推全区极值 |
| Origin 交接 | 已有本地交接证据 | 2026-11-09 教程图 PNG/PDF/OPJU、回读、独立重开与源哈希；见历史证据 | 可选外部应用；非工作台运行依赖；中文上划线问题未关闭 |
| knowledge search/read、FTS5、来源/适用性/引用 | 已实现 | 阶段 1 一致性加固及阶段 2 真实索引宿主查询；旧质量/容量报告保留历史 | 不把命中当科学结论；unknown 不提升为版本确认 |
| 本地 knowledge 评测 | metric 2.0、A/N/U 分组、显式分母与运行身份 | 2026-11-26 对当时 121 道标注题和索引复算。答得出题的 Hit@5 为 106/109，MRR@5 为 0.8829。12 道无答案题均正确处理 | 绑定该索引及题集；用户实际检索、新入库语料和端到端 Agent Benchmark 各需独立验收 |
| knowledge 不可变修订与当前选择 | 已实现 | 完整 pipeline policy + 最终正文哈希、state/current.json、A→B→A 与失败 orphan 回归 | 旧 manifest/text 不可改；observed_at 与首次 fetched_at 分开；legacy 基线来自活动索引 |
| knowledge 撤回/恢复与历史 fallback | 已实现 | 当前 catalog + 持久 tombstone 实时 deny；失败重建仍禁读、恢复先发布后解除 deny 的回归 | 历史 chunk 也受当前访问守卫；不可用时不换相似段落 |
| PDF 原生提取 + 固定离线 OCR | 已实现，可选外部环境 | 本地 native/mixed/scanned 样本与模型身份核验；见 [OCR 后端](../knowledge/OCR_BACKEND.md) | 公式、下标、符号、数字不可靠；OCR 段落不能作参数值依据；平台/依赖范围有限 |
| MinerU PDF 与扫描页 OCR | 可选 MinerU 4.2.3，本机 Windows 的独立 Python 进程与已校验的本地 CPU/ONNX 模型 | 原生、混合和中文扫描合成样本经过 fetch、rebuild、search、read 和 verify，覆盖页码引用、缺模型和页面上限。双栏、表格和公式样本完成正文与页码回读 | 实测文档为合成样本。索引保留可定位的正文，跳过结构化表格和 OCR 公式块。原生提取可能丢失公式上标，精确公式及表格值应回原 PDF 核对。部署用法见 [KNOWLEDGE](KNOWLEDGE.md) |
| MCP 服务端限额与生命周期 | 已实现 | 阶段 2 完整回归覆盖消息边界、busy、启动竞争、超时、标准取消、EOF、服务死亡与后代回收 | Windows / Python 3.13.3 / mcp 2.3.0；本机其他平台不支持，其他 SDK 未验；终止不等于副作用回滚 |
| 已安装 DSH bridge / Codex app-server | 限定调用路径已验 | 阶段 2，见 [MCP 契约](MCP.md) | 该阶段证据限直接调用；Codex direct API 无 cancel；断连后旧 thread 失败，新 thread/连接恢复，非自动重连 |
| Codex Desktop 随附引擎的模型调用 | 使用安装包的 MCP stdio 入口 | 应用版本 `26.1120.5083.0` 随附引擎在隔离 `codex exec` 回合调用 `knowledge_search` 和 `knowledge_read`，中文答复与六卡 starter 的文档、修订和段落 ID 一致。 | 范围为当时的安装包及一次 starter 知识检索 |
| Codex 桌面聊天 | Windows 本机项目使用安装包的 MCP stdio 入口 | 在 `26.1120.5083.0` 的测试项目发起普通聊天。同一回合的工具面板显示 `core.echo` 返回 `ok`，界面答复与返回的校验串、runtime 一致，本机审计也记录该调用；本机验收记录已留档。 | 范围限于当时的安装包、测试项目和一次连接验证。见下文科学任务实测；取消和其他权限模式仍待验 |
| starter、wheel/sdist、源码外干净安装、重复构建 | 已实现 | 历史冻结输入通过可复现构建和两路源码外洁净安装。[交付说明](DELIVERY.md) | 洁净安装仅 core + MCP + 六张本地卡 starter；Sumo/OCR/私有 GaAs 需另配。文档变更后的制品需按新提交 SHA 重建和复验，身份以该次构建记录为准。 |
| 本机宿主平台边界 | Windows-only 入口/构建守卫已实现；标准 wheel 带 Windows 平台标签 | 定向测试覆盖在读配置、创建 home 或启动子进程前拒绝及 MCP stdout 纯净性；模拟平台不等于 POSIX 实测 | 非 Windows 本机不是支持目标；远端 POSIX/Bash Slurm 协议保留。[ADR 0014](adr/0014-windows-host-only.md) |
| H 原子与 H₂ 流程 | H 原子静态、H₂ 定胞松弛及接续静态 | 离线模拟覆盖作业全流程、8 份 CSV/JSON 导出回读及失败反例。同一 Slurm 站点实算通过三个阶段，接续静态的 POSCAR 与真实松弛 CONTCAR 的 SHA-256 一致。 [现场验收](#slurm-现场验收) | 10 Å 盒长、400 eV 截断能尚未做系统收敛测试。实算验收覆盖运行、收敛及接续，导出回读数字来自离线演练 |
| Windows CI | 已实现 | Windows x64 / CPython 3.13.3。托管 CI 覆盖 Ruff、公开测试、执行 POSIX shell 的合成 Slurm 测试、锁定双构建和两路源码外洁净安装 | CI 仅上传六份报告；五件包尚未基于实际包独立重哈希。科学后端、私有材料与真实站点另需独立验收 |
| Windows NTFS 双主体与链接守卫 | 已实现 | 两个独立非管理员主体的真实 ACL 矩阵 56/56，包含真实文件符号链接及目录 junction。ACL 已恢复，临时账号和配置文件已清理。[现场验收](#2026-11-27-桌面acp-与-ntfs-现场验收) | 证据限本机 NTFS 与已列矩阵。其他文件系统及权限组合各需独立验证 |

## 2026-11-23 P0 可信性修复

F02、F04、F05、F01、F03 五项本地源码工程验收全部通过；F03 v2 的 204 份冻结输入与快照逐字节核对。运行环境为 Windows 11/NTFS、CPython 3.13.3 与 MCP SDK 2.3.0。各项的独立 tester/reviewer、兼容性和历史偏差随接受记录保留；范围、实际结果与边界如下。

| 项目 | 验收范围 | 实际结果与边界 |
|---|---|---|
| F02 有限数值 | 工具参数与声明的有限数值校验 | 54 项既有回归和 33 项有限数值回归通过；有限 int/float 正常，NaN、±Inf、数组项及非法声明按固定错误拒绝。三入口正常参数仅到预期工作区守卫，不代表科学后端成功。  |
| F04 审计与诊断 | 固定审计字段、失败 `event_id`、MCP 边界与 worker 诊断 | v4 独立定向 22 项、未知工具/参数 1 项、v5 Runtime 探针及 1 项窄 Knowledge 回归通过；实际 JSONL 未出现正文、路径或 traceback。旧日志保留原字节，不迁移。首次 tester 身份 JSON 被更正运行覆盖，保留为留存偏差。  |
| F05 检索评测 | metric 2.0、A/N/U 分组、显式分母与运行身份 | 44 项 bench 和 7 项 Runtime 定向回归通过；九例精确 MRR 为 1/3，序列化为 0.3333。旧 metric 报告按原版本保存，不能与 v2 直接比较；生产检索质量和正式 Agent Benchmark 未验。  |
| F01 用途比较 | R1 用途、逐输入/逐对证据和版本边界 | v5 独立 241 passed、1 项 symlink skip；256 种单字节后缀、20 个畸形 UTF-8 位置、特殊/混合版本边界及六个三入口场景通过。公开严格能量排名缺执行绑定势身份仍为 `unknown`，已知阻断为 `not_comparable`。早期失败启动的 HOME 隔离偏差保留在验收记录中。  |
| F03 数据发布 | V2 严格 manifest、逐文件 no-replace 发布、回读与 V1 兼容 | v2 独立 124 passed、0 skipped、1 条夹具解码警告；六个合成文件对、真实进程终止后的两种磁盘状态及 Python/CLI/MCP 回读通过。新版读取器可校验 V1 并返回 `legacy_untracked`，旧 V1 严格读取器需升级才可读 V2。历史 stage-readback 共享原件缺失；断电、跨卷、其他文件系统和完整 ACL 未验。  |

- 隔离全库回归合计 **602 passed、15 skipped、0 warnings**。首轮因 OCR 模拟超时用例的路径前置条件失败，修订运行单跑该用例，其余测试在禁用可选后端的环境中复跑。两个子集互不重叠。跳过项来自 PDF/OCR、私有 GaAs/GaAs-Sumo opt-in 和本机 symlink 权限。
- `src tests` Ruff 通过。全仓 Ruff 仍报 Origin 技能既有脚本 14 条诊断。
- 本轮范围限本地源码、合成输入与已列出的磁盘证据。真实科学/可选后端、实际宿主 UI、视觉、新制品、断电、其他文件系统和完整 ACL 各需独立证据。 [验证方法](VALIDATION.md)



## Slurm 现场验收

2026-11-25，Windows 安装候选以 OpenSSH 公钥认证连接 Slurm 站点，通过全部 14 项 `dftw compute check` 只读检查。

经逐作业批准，提交的短作业使用 1 个计算节点和 2 个 MPI 进程，申请每节点 2 GiB 内存和 5 分钟时限。`sacct` 记录为 `COMPLETED`，退出码 `0:0`，耗时 144 秒。取回的 7 个文件共 373,236 字节，逐项通过大小和 SHA-256 核验。

VASP 6.5.0 对 8 原子 GaAs 执行静态 SCF。回读确认电子收敛为 `converged`，离子收敛为 `not_applicable`。解析状态为 `partial`，保留两条 `kinetic energy error` 告警。

2026-11-27，Windows 源码候选在同一 Slurm 站点运行 H 静态、H₂ 定胞松弛和 H₂ 接续静态。三套输入均通过 14 项预检。三个 Slurm 作业 依次以 `COMPLETED / 0:0` 结束，每项取回 7 个文件并核验大小及 SHA-256。H 静态电子收敛，净磁矩为 1.00 μB。H₂ 松弛电子和离子收敛，H–H 距离为 0.75086 Å，最大力为 0.000454 eV/Å。接续静态电子收敛，其 POSCAR 与松弛 CONTCAR 哈希一致。

H 静态的前两次作业在首次电子迭代段错误，失败证据保留。在单 MPI 进程、相同 VASP 6.5.0 程序与输入下，专用启动脚本将该进程的软栈上限从 8192 KiB 调至站点硬上限，随后运行收敛。三个成功作业均采用 1 节点、1 MPI 进程、每进程 1 线程、2 GiB 内存和 10 分钟时限。该结果验证同一 Slurm 站点配置下的流程，其他站点和资源组合未验。

2026-11-27，使用 Windows 源码候选，在同一 Slurm 站点上使用既有 GaAs 静态输入实测 `result_set=dos`。14 项预检通过，作业以 `COMPLETED / 0:0` 结束，用时 78 秒。schema 2.0 结果清单完整，八个文件的大小和 SHA-256 与站端独立回读一致，包括 11,073 字节的 DOSCAR。VASP 6.5.0 的 ISPIN=1 电子收敛，静态离子收敛为 `not_applicable`。收敛回读保留两条 `kinetic energy error` 告警。取回目录按文件能量参考导出总 DOS，共 301 行，回读值一致，独立 `data_export.validate` 返回 `verified=true`。第二次取回复用已发布结果。

## 2026-11-27 桌面、ACP 与 NTFS 现场验收

| 场景 | 已有验证 | 限制 |
|---|---|---|
| Codex Desktop 科学聊天 | Desktop `26.1120.6357.0` 加载当时的安装包，真实工具回合的 GaAs 已采样路径直接带隙为 0.156039 eV，`partial`。工具结果与独立 CLI 一致，15 个存在的源文件哈希不变。 | 单回合及当时显示的 Full Access 模式。带隙结论限已采样路径 |
| DSH ACP 科学导出 | DSH `0.2.2-rc.1` 在隔离环境使用当时的源码，真实模型回合导出 GaAs 总 DOS，回读 `verified=true`，CSV 与独立 CLI 逐字节一致。 | 模型首次传入多余参数后纠正，另有工具探查调用，最终答复对工具次数的描述有偏差 |
| OSZICAR 同主体拒读 | 在真实 NTFS `ReadData` 拒绝下，Python、CLI、MCP 的 SCF/ionic 提取与导出 12 次均返回 `FILE_UNREADABLE`，审计关联完整，拒读阶段无发布产物。 | 单独拒绝 `ReadAttributes` 未触发 OS 拒读，元数据拒绝分支采用注入测试 |
| NTFS 双主体 | 56 项真实矩阵全部通过。覆盖两个非管理员主体互访、链接边界、导出与 manifest 回读。原 ACL 已恢复，两个临时账号和配置文件经复核均已移除。 | 原运行因残留配置文件退出码为 1，独立清理退出码为 0 |

## 历史与范围依据

开发期间的冻结构建、宿主和真实数据证据独立保存。这里的结果适用于各自使用的环境、输入和实现版本。
[验证方法](VALIDATION.md)、[交付协议](DELIVERY.md) 与 [Sumo 工作流](SUMO_WORKFLOW.md) 说明如何复验对应范围。
