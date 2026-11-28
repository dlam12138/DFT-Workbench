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
