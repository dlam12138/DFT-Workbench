# ADR 0014 — Windows-Only Local Host

- 状态：Superseded by [ADR 0026](0026-cross-platform-local-host.md)（2026-12-14）；原文作为 2026-11-25 历史决策保留。
- 日期：2026-11-25
- 关联：ADR 0003、ADR 0004、ADR 0005、ADR 0012；AGENTS、ARCHITECTURE、SECURITY、MCP、COMPUTE_JOBS、DELIVERY

## 背景

产品实际开发、安装和验收环境一直是 Windows x64。此前的本地实现仍保留了若干
POSIX 后备：MCP worker 的父存活管道与 `killpg`、`compute.toml` 写入的 `fcntl`
锁、Linux 风格默认 home、Windows 结果发布的逐文件后备，以及
`scripts/install-skills.sh`。这些分支没有对应的平台验收，扩大了维护面和错误面。
与此同时，Windows 客户端必须继续经 OpenSSH 驱动远端 POSIX/Bash Slurm 站点，
归档/manifest 也继续使用 POSIX 风格相对路径。需要把“本机宿主”和“远端协议”
明确分开，避免把 Windows-only 误读为删除远端 POSIX 支持。

## 决定

1. **统一入口检查。** 在 Core 集中定义宿主判定与 `PLATFORM_UNSUPPORTED` 错误码。
   `Config.load` 在读取配置文件前、`Runtime.__init__` 在创建 home 前、
   `dftw`/`python -m dft_workbench` 在分派命令前调用同一检查。检查使用
   `sys.platform == "win32"`；不支持的本机平台得到简明诊断、CLI 非零退出，
   且不读取/写入配置、不创建 home、不启动子进程。MCP stdio 入口失败时
   stdout 必须为空，即使显式传了顶层 `--json` 也只写 stderr；普通 `--json`
   命令仍输出 JSON 错误。
2. **删除本机 POSIX 后备。** 删除 MCP worker 的 watcher、父存活管道、
   `start_new_session` 与 `killpg`，只保留 Windows Job Object：先创建 Job 再启动
   worker，分配失败时直接终止惰性进程，关闭句柄杀树，排空 stdout 并等待后代
   清零。`compute.toml` 写入只保留同一锁文件上的 `msvcrt.LK_NBLCK`、`seek(0)`
   和 revision 校验。`ComputeService._download` 只使用已验证 staging 的同卷
   `os.rename` no-replace 发布，删除逐文件/manifest-last 后备。删除
   `scripts/install-skills.sh`；PowerShell 安装器和开发脚本在操作前检查 Windows，
   并保持 Windows PowerShell 5.1 兼容。
3. **默认路径。** `default_home()` 依次使用 `DFTW_HOME`、`%APPDATA%`、
   `Path.home()/AppData/Roaming`，不再使用 `~/.config`。`--home`、`--config`
   和 `DFTW_CONFIG` 的原有优先级不变。`core/security.py` 去掉平台分派，
   只保留 Windows 8.3 长路径解析与既有 canonical/根包含守卫。
4. **制品身份。** `pyproject.toml` 增加
   `Operating System :: Microsoft :: Windows`。固定 Hatchling 1.27.0 的单个
   wheel build hook 在标准 wheel 构建时用当前解释器的
   `sysconfig.get_platform()` 生成 `py3-none-win_amd64` 等平台标签；普通和
   editable 构建在非 Windows 上都在开始时拒绝。Hatchling 会把 editable 标签
   重置为 `py3-none-any`，因此只为标准发布 wheel 承诺平台标签，Windows
   `pip install -e` 开发入口保留。锁定离线交付在创建输出前额外检查
   `sys.platform == "win32"` 和 `sysconfig.get_platform() == "win-amd64"`。
5. **保留的 POSIX 协议。** 远端 Slurm 固定 `sh`/Bash 脚本、LF、远端 POSIX
   路径、OpenSSH 选项和 Git Bash 集成测试继续保留。归档/manifest 的 POSIX
   风格语法、`data_export` 的 V2 逐文件 no-replace、starter 的不可覆盖提交、
   `safe_relative_path` 的正反斜杠/设备名规则、junction 与根包含检查均不删除。
6. **文档与 CI 边界。** 活跃文档改为 Windows 本机宿主表述；历史设计、冻结
   验收记录和旧阶段统计保持原日期与内容。未来 CI 目标只写 Windows；当前没有
   已建立的 CI，不能把规划写成已启用。

## 备选与理由

保留全部跨平台后备可以维持表面可移植性，但这些分支没有平台验收，且两套锁、
进程树和发布路径会持续分叉。仅增加 classifier 不足以阻止 pip 在其他平台安装
`py3-none-any` wheel；自定义构建后端则增加与固定 Hatchling 的长期耦合。集中在
入口判定、使用固定后端的单个 hook 和 Windows 平台标签，改动最小且可在现有
Windows 开发/交付流程中验证。远端 POSIX 支持属于线上协议而非本机实现，因此
不随本机删减。

## 后果与边界

- 非 Windows 本机不是支持目标，入口和构建会提前失败；不宣称 POSIX 本机
  运行、测试或视觉验收。模拟非 Windows 拒绝不等于在 POSIX 主机实测。
- 标准 wheel 的平台标签来自构建解释器，本轮锁定交付只验证 Windows x64
  （`py3-none-win_amd64`）。editable 安装仍为 `py3-none-any`，仅用于 Windows
  源码开发。
- 远端站点和其后端环境不受此决定影响；Windows 客户端与远端脚本之间仍依赖
  OpenSSH、Git Bash 测试环境和站点提供的 Slurm/VASP。
- Windows Job Object、`msvcrt` 锁和同卷 rename 的既有边界（崩溃恢复、共享
  冲突、网络文件系统等）继续按 SECURITY、MCP、COMPUTE_JOBS 的记录执行，本
  决定不扩大其保证。
