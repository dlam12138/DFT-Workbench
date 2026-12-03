# ADR 0013 — VASP 计算脚本与服务器作业

- **状态** Accepted，首版 Slurm over SSH
- **日期** 2026-11-23
- **关联** [插件运行时](0001-plugin-runtime-and-command-bus.md)、[工作区安全](0003-workspace-and-path-security.md)、[本地 MCP](0005-interface-parity-and-mcp-transport.md)

## 背景

DFT Workbench 目前从已有的 VASP 计算结果开始。用户希望按计算目标和资源要求生成可审阅的脚本，在授权服务器上运行计算，并复用现有的检查、分析、导出和绘图流程。

## 决定

1. **离线生成脚本**。用户在本机 `compute.toml` 登记 SSH 地址、用户、主机密钥文件、Slurm 分区、资源上限、VASP 程序、远端作业根和已备输入集合。Agent 使用配置和输入的别名。内置可选 `compute_jobs` 插件生成固定 Slurm 脚本及关联计划，并在 `security.output_root` 下保存它们。CLI、Python 和 MCP 共用列表、生成和本地状态工具。
2. **逐作业授权并提交**。用户在受信本机入口审阅并批准具体作业。批准与脚本内容、资源及站点配置绑定，本机账本在发出请求前原子认领提交。固定 SSH 操作在专用目录中准备一份作业输入，通过 Slurm 提交并保存作业回执。断开后查询远端回执，结果仍不确定时保留待核实状态供用户对账。
3. **查询和接回结果**。通过已保存的作业号查询 `squeue` 和可用的 `sacct`，保留观测状态及退出码。终态可取回固定结果文件，进行字节数及哈希校验并发布本地清单。结果目录可登记为只读工作区，交给现有 `vasp.inspect_calculation` 和 `vasp.check_convergence`。调度状态和科学收敛须各自核实。参数与调用见 [VASP 作业工作流](../COMPUTE_JOBS.md) 与 [公共 API](../API.md)。

配置、批准、提交、刷新和取回通过本机 `dftw compute` 入口。支持受信本机命令的 Agent 可在用户批准后按本地作业号发起固定操作。SSH 使用用户预先核验的主机密钥和本地认证。原始输入按只读规则保护，站端 VASP 使用站点预置的势文件。信任边界见 [安全模型](../SECURITY.md)。

## 备选方案与影响

首版选择 Slurm 与 OpenSSH，面向单个已登记站点上的普通批作业。PBS 或其他直接启动方式需要额外适配，采用固定指令便于验证资源映射、作业归属和断线恢复。远端依赖站点提供 Linux、Slurm 命令、校验工具和可用的 VASP 启动环境。[OpenSSH 使用手册](https://man.openbsd.org/ssh.1) · [Slurm 提交手册](https://slurm.schedmd.com/sbatch.html) · [Slurm 记账手册](https://slurm.schedmd.com/sacct.html)

## 实施和验收

- 先实现离线脚本，验证输入校验、资源映射、产物复现及输出路径边界。使用模拟后端覆盖提交回执丢失、并发重试和结果校验失败。
- 在获准的测试站点提交低成本作业前，核对 SSH 主机身份、Slurm 版本、分区与资源额度、运行目录及站端输入。现场联调核对作业回执、状态、断线恢复与结果读取。
- 真实 VASP 作业检验计算环境与结果。科学验收以文件、输入版本和收敛证据为准。验证结果回填 [P0_STATUS](../P0_STATUS.md)。

2026-11-24 增加本机 `dftw compute check`，使用配置别名和相同的 SSH 认证执行登录节点预检。它只查询目录、权限及调度状态，可以在创建作业计划前运行。[站点检查](../COMPUTE_JOBS.md)

2026-11-24 增加桌面入口 `dftw compute settings`。用户通过表单管理同一份 `compute.toml`，保存使用原子文件替换和配置修订核对，预检调用同一受信本机服务。[服务器设置](../COMPUTE_JOBS.md)

## 2026-11-27 补记

`compute_jobs.prepare` 新增 `result_set="band"`，采用 schema `3.0`，在七个基础取回文件后追加 `EIGENVAL` 与 `PROCAR`。文件集合仍固定且受每文件 512 MiB 和站点总量上限约束。受信本机 `workspace collect --run-id` 在归档前调用纯本地只读的已发布结果核验，再以 no-replace 方式收集产物；该流程不发起 SSH。真实新站点和真实 band 计算仍需单独验收。

## 2026-12-01 补记

受信本机 `compute watch` 按现有作业回执低频刷新，并在等待满 2 小时和 24 小时时提示复核。显式指定 `--fetch` 时，沿用账本终态和原计划的取回契约。关闭后可按同一 `run_id` 恢复前台查询。自动跨站改派仍待设计。[长时间排队](../COMPUTE_JOBS.md#长时间排队)

同日补充同一前台命令内的批量跟踪。调用方显式给出有限组 `run_id`，按顺序共享一个跟踪窗口。终态证据、重试次数和取回批准按作业分别处理。[批量跟踪](../COMPUTE_JOBS.md#长时间排队)

## 2026-12-02 补记

受信本机 `compute analyze-scan` 以已成功结束的作业归档为输入。核验计划、批准、终态账本及清单后，仅将通过校验的基础文件纳入本次调用的临时工作区。这样可按作业号复用 `convergence.analyze`，并把实际分析字节绑定到归档清单。工作区随本次命令结束，模型工具仍从自身已登记的工作区读取。[归档分析](../COMPUTE_JOBS.md#按作业号分析收敛扫描)

同日增加显式 `compute analyze-scan --watch`。它在连接站点前校验扫描请求，随后复用现有批量跟踪、取回和归档核验。逐作业摘要随结果返回，所有作业均以 `COMPLETED / 0:0` 结束且归档通过校验才调用科学分析。[一条命令跟踪并分析](../COMPUTE_JOBS.md#按作业号分析收敛扫描)

本机 `compute analyze-scan --report NAME` 将采样点 CSV、完整分析和校验清单作为一个目录发布。写入和回读使用调用期独占暂存目录。清单绑定本次核验的归档输入，发布复用 Windows 同卷无覆盖重命名。[保存扫描报告](../COMPUTE_JOBS.md#保存扫描报告)

已发布的扫描报告可通过受信本机入口 `compute verify-scan-report NAME` 独立回读。校验范围是输出根下的报告文件、记录的摘要及报告内部关系。[校验扫描报告](../COMPUTE_JOBS.md#校验扫描报告)

该入口显式加 `--verify-inputs` 时还复用按作业号的本机归档验证，核对报告所记的作业身份和基础文件摘要。[输入归档复核](../COMPUTE_JOBS.md#校验扫描报告)

## 2026-12-03 补记

离线结果校验绑定冻结计划、已消费批准、终态账本和结果清单，与当前 `compute.toml` 解耦。在线查询、取回和提交继续使用原计划绑定的站点设置。

正式回执缺失时，同一作业的完整临时回执可供 `sync` 只读恢复。`sacct` 短时失败返回 `COMPUTE_STATUS_UNAVAILABLE`，`watch` 在既有次数和时间预算内重试查询。回执和结果的格式错误继续按校验失败处理。[作业工作流](../COMPUTE_JOBS.md)
