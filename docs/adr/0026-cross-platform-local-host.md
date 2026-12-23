# ADR 0026 — 跨平台本机宿主支持（Windows、Linux 与 macOS）

- 状态：Accepted（替代 [ADR 0014](0014-windows-host-only.md)）
- 日期：2026-12-14
- 关联：ADR 0003、ADR 0004、ADR 0005、ADR 0012、ADR 0013、ADR 0016；AGENTS、ARCHITECTURE、SECURITY、MCP、COMPUTE_JOBS、DELIVERY

## 背景

[ADR 0014](0014-windows-host-only.md) 将本机宿主收敛为仅支持原生 Windows，删除了当时未验收的 POSIX 后备分支，并集中保护 Core、MCP、工作区与打包边界。这一阶段完成了 v0.1–v0.4 的稳定交付，但也把 Linux 工作站、WSL2、集群登录节点和 macOS 研究者挡在门外。

现在需要在**不妥协既有安全不变量、不弱化 Windows 既定行为**的前提下，系统性地支持 Windows、Linux 和 macOS 三类受支持本机宿主，并在实测范围内给出与 Windows 同等可审计的进程树回收、文件锁、无覆盖发布、路径防逃逸与可复现分发机制。

## 决定

1. **受支持宿主集合与统一门禁。**
   - 在 `core/config.py` 定义 `SUPPORTED_PLATFORMS = frozenset({"win32", "linux", "darwin"})`，并新增 `running_on_supported_platform()` 与 `require_supported_platform()`（`running_on_windows()` 保留为 Windows 专项辅助）。
   - `Config.load`（读配置前）、`Runtime.__init__`（建 home 前）、`dftw`/`python -m dft_workbench`（分派命令前）及 `setup_admin` / `workspace_layout` 均调用 `require_supported_platform()`。
   - 任何非 `{win32, linux, darwin}` 的本机宿主仍以 `PLATFORM_UNSUPPORTED` 提前失败：不读取或写入配置、不创建 home、不启动子进程；`mcp serve` 失败时即使传了 `--json` 也只写 stderr、stdout 保持为空。

2. **三平台默认配置目录（`default_home()`）。**
   - 优先级保持：`--home` > `DFTW_HOME` > 平台默认位置；`--config` > `DFTW_CONFIG` > `<home>/config.toml`。
   - Windows（`win32`）：`%APPDATA%\dft-workbench`，缺失时回退 `Path.home() / "AppData" / "Roaming" / "dft-workbench"`。
   - macOS（`darwin`）：`(Path.home() / "Library" / "Application Support" / "dft-workbench").resolve()`。
   - Linux（`linux`）：遵循 XDG Base Directory 规范，仅当 `XDG_CONFIG_HOME` 为绝对路径时使用 `$XDG_CONFIG_HOME/dft-workbench`，否则回退 `(Path.home() / ".config" / "dft-workbench").resolve()`。

3. **受控进程树隔离（`core/process.py` 与 `core/_posix_guardian.py`）。**
   - `create_process_containment()` 按平台返回 `WindowsJob` 或 `PosixProcessGroup`。
   - Windows 继续使用父进程独占且不可继承的 `WindowsJob`（`KILL_ON_JOB_CLOSE` + `CREATE_NO_WINDOW`），不退回后台线程。
   - Linux 与 macOS 使用 `PosixProcessGroup`：以 `start_new_session=True` 创建独立进程组（`pgid == pid`），由 `os.killpg(pgid, signal.SIGKILL)` 回收整棵进程树；同时启动仅依赖标准库的隔离父进程守护进程 `core/_posix_guardian.py`（`python -I -B -S`），通过专用管道保持父进程存活检测与显式 `1` 字节 `b"D"` 解除武装协议：
     - 正常收尾调用 `close()` / `close_async()` 时先向守护进程写入 `b"D"` 令其立即退出，避免进程组回收后的 PID 复用误杀；
     - 若父进程被 `SIGKILL` 强杀导致管道 EOF（非 `b"D"`），守护进程立即向该 `pgid` 发送 `SIGKILL` 直至组内无存活进程或权能边界停止。
   - 无法初始化或确认守护进程就绪时拒绝执行工作任务并清理孤立进程。MCP 待命 worker 预热与 MinerU 隔离 worker 共用同一 `create_process_containment()` 抽象。

4. **跨进程配置文件与工作区注册锁。**
   - `core/workspace.py`（`workspace_registry_lock`）与 `compute_admin/config.py`（`_config_write_lock`）继续保留进程内 `RLock`（工作区锁）和不可为符号链接的锁文件节点校验。
   - Windows 继续使用 `msvcrt.locking(..., LK_NBLCK/LK_UNLCK)`；Linux 与 macOS 使用 `fcntl.flock(..., LOCK_EX | LOCK_NB)`（绑定打开文件描述 OFD，避免 `fcntl.lockf` 同进程任一 fd 关闭即释放锁的陷阱），并在冲突时统一返回稳定错误码。

5. **原子无覆盖发布与目录链接/锚定语义。**
   - **`data_export` 与 `starter`**：全平台保持同卷 `os.link` no-replace 发布，绝不回退为覆盖写入。
   - **目录无覆盖重命名（`core/security.py: rename_directory_no_replace`）**：`compute_admin` 结果发布与扫描报告发布拒绝静默覆盖已有空目录、非空目录或文件——Windows 使用 `os.rename`；Linux 通过 `libc.renameat2(AT_FDCWD, src, AT_FDCWD, dst, RENAME_NOREPLACE=1)`；macOS 通过 `libc.renamex_np(src, dst, RENAME_EXCL=4)`。若宿主机或文件系统不支持对应内核原语，直接失败关闭（`ENOSYS`/`OSError`），绝不降级为竞态 `exists()` + `rename()`。
   - **`workspace_layout` 目录钉住与临时文件清理**：
     - Windows 保留省略 `FILE_SHARE_DELETE` 的 `CreateFileW` 目录链句柄锁定与 `SetFileInformationByHandle(FileDispositionInfo)` 同句柄清理。
     - POSIX 采用逐段 `os.open(..., os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=...)` 锚定从根到目标的目录文件描述符并在清理阶段再次核对 `(st_dev, st_ino)` 后以 `os.unlink(name, dir_fd=parent_fd)` 删除自有临时文件；不同时假设 POSIX 能像 Windows `FILE_SHARE_DELETE` 那样阻止同 UID 外部进程并行重命名祖先目录，清理前必须以身份重检确认归属。

6. **POSIX 符号链接与虚拟环境真实布局处理。**
   - **macOS 系统根别名**：`core/security.py: is_os_root_alias` 仅对 macOS 下的 `/tmp`、`/var`、`/etc` 且严格指向 `/private/<name>` 的符号链接作为**严格祖先路径**放行；所有用户数据、工作区根目录及相对路径中的任意符号链接/junction 继续严格拒绝。
   - **外部可选 Python 解释器路径**：在 POSIX 上，venv 内的 `bin/python` 通常是指向基解释器的符号链接且依靠未解析的 `venv/bin/python` 路径定位 `pyvenv.cfg`。因此 `setup_admin._valid_interpreter` 与 `mineru._valid_interpreter` 在 POSIX 下允许叶节点 `python` 为指向常规可执行文件的符号链接，但仍严格拒绝父目录链中的任何符号链接（macOS 系统根别名除外），并保留 `<resolved_parent>/<name>` 作为启动路径；所有配置、凭据、模型、工作区和数据文件继续禁止叶节点符号链接。
   - **Sumo `site-packages` 探测**：支持 Windows `Lib/site-packages` 与 POSIX `lib/pythonX.Y/site-packages`。

7. **多平台分发、锁定依赖、技能安装与 CI。**
   - `pyproject.toml` 声明支持 Windows、POSIX Linux 与 macOS。`scripts/hatch_build.py`（`SupportedPlatformBuildHook`）拒绝非受支持平台构建，不再写入单一平台 tag，使标准发行 wheel 为纯 Python 通用包 `py3-none-any`。
   - `requirements-smoke.lock` 保留既有 Windows x64 哈希（`pywin32` 加上 `; sys_platform == "win32"` 标记），并补充经过 PyPI 官方哈希核对的 Linux x86_64 与 macOS arm64 二进制依赖哈希。
   - `scripts/build_delivery.py` 与 `scripts/smoke_delivery.py` 在三大平台运行隔离构建与源码外洁净安装冒烟，按平台使用 `Scripts/` 或 `bin/` 及隔离环境变量白名单。
   - 新增 POSIX 技能安装器 `scripts/install-skills.sh`（与 `scripts/install-skills.ps1` 对齐 `manifest.json`、LF/CRLF SHA-256、无符号链接、分阶段原子替换与回滚语义），与 `install-skills.ps1` 一并纳入 sdist。
   - 保留 `.github/workflows/windows-ci.yml`（校验 `py3-none-any`），新增 `.github/workflows/posix-ci.yml` 覆盖 `ubuntu-24.04` 与 `macos-15`。

## 备选与理由

- **继续保持 Windows-only 并建议非 Windows 用户使用虚拟机**：维持了最低维护面，但阻断了 Linux 工作站与 macOS 用户，也无法在集群登录节点运行纯本地检查。
- **使用 `os.path.exists()` 前置检查代替 `renameat2`/`renamex_np`**：在 POSIX 下无法原子阻止已有空目录被 `os.rename` 静默替换，也存在 TOCTOU 窗口；直接调用内核 `RENAME_NOREPLACE` / `RENAME_EXCL` 并对不支持的内核/文件系统失败关闭，可保持与 Windows `os.rename` 同等的无覆盖语义。
- **不使用守护进程仅在 `atexit`/`__del__` 清理 POSIX 子进程**：当父 MCP 服务器收到 `SIGKILL` 时不会执行 Python `finally`/`atexit`，将残留活跃 worker 进程树；独立 stdlib 守护进程配合 `b"D"` 解除武装协议既避免了 `SIGKILL` 后孤儿残留，又消除了正常回收后的 PID 复用误杀风险。

## 后果与边界

- **Windows、Linux 与 macOS 实测状态**：本决定落地后已在原生 Windows x64 与 WSL2 Ubuntu-24.04（原生 ext4 文件系统）上完成全套测试与离线可复现构建验收；2026-12-23 已在原生 macOS arm64（CPython `3.13.18`）完成全量公开回归、Slurm 本地传输（0 skip）、工作流卡及离线可复现双构建验收（详见 [P0_STATUS](../P0_STATUS.md)）。托管 GitHub Actions `macos-15` runner 仍待后续运行确认。
- **POSIX 与 Windows 语义差异边界**：`fcntl.flock` 为劝告锁（advisory lock），要求配合受信任本地读写入口使用；POSIX `renameat2`/`renamex_np` 与 `os.link` 要求目标文件系统支持对应原子操作，网络文件系统或只读/无硬链接挂载点将如实返回写入错误且不降级为覆盖；POSIX 上 `workspace_layout` 目录钉住无法在同 UID 下像 Windows 句柄共享标志那样内核级拦截外部重命名祖先目录，已通过 `O_NOFOLLOW` 锚定与清理前身份重检将影响限定为自有临时文件。
- **远端协议不变**：Slurm over OpenSSH 仍固定为远端 POSIX/Bash 脚本协议，不受本机跨平台变更影响；现有安全边界（只读原始目录、无模型覆盖开关、无 POTCAR 正文泄漏、无远程 HTTP MCP）全部维持不变。
