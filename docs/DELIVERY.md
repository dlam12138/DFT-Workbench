# 可复现构建、独立安装与本地 starter

[← README](../README.md) · [简体中文说明](README.zh-CN.md) · [开发与验证](CONTRIBUTING.md) · [安全边界](SECURITY.md) · [当前验证范围](P0_STATUS.md)

| 项 | 内容 |
|---|---|
| 本机交付目标 | Windows x64、Linux 与 macOS（CPython 3.13）；MCP 验证固定为 `mcp==2.3.0` |
| 产品/Runtime 版本 | `0.5.1`。标准纯 Python 通用 wheel 为 `dft_workbench-0.5.1-py3-none-any.whl` |
| 交付流程 | 固定 wheelhouse 与两份干净源码快照 → 两份 sdist / 三份 wheel → hash 与库存审计 → 两路源码外安装 smoke |
| 当前状态 | 产品实现与验收边界以 [P0_STATUS](P0_STATUS.md) 为准；历史制品身份只适用于其冻结输入 |

本页定义可复现构建与洁净交付流程。上一公开正式版本为 [v0.5.0](https://github.com/dlam12138/DFT-Workbench/releases/tag/v0.5.0)；对应版本的制品证据与 SHA-256 见外置 release manifest 与 GitHub Release `SHA256SUMS.txt`（[P0_STATUS](P0_STATUS.md)）。核心、MCP 和 starter 的安装验证使用锁定依赖。Sumo、OCR 和真实算例各有独立环境与验证记录。

> [!NOTE]
> 本机宿主、源码运行与构建支持原生 Windows、Linux 与 macOS（CPython 3.13）；远端 Slurm 由本机 OpenSSH 连接 POSIX/Bash 站点，见[作业工作流](COMPUTE_JOBS.md)与 [ADR 0026](adr/0026-cross-platform-local-host.md)。

## 流程概览

```mermaid
flowchart LR
    input["Locked Wheelhouse + Clean Source Snapshot (x2)"] --> artifacts["sdist-a / sdist-b & wheel-a / wheel-b / wheel-source"]
    artifacts --> audit["SHA-256 Reproducibility & Inventory Audit"]
    audit --> smoke["Source-External Clean Venv Smoke (CLI / Python / MCP / Starter)"]
```

## 1. 支持与固定输入

当前交付目标是受支持三平台（`win32`、`linux`、`darwin`）上的 CPython 3.13（Windows x64、`ubuntu-24.04` 与 `macos-15` 已完成本地与公开 GitHub Actions CI 验证，见 [P0_STATUS](P0_STATUS.md)），MCP 依赖固定 `mcp==2.3.0`，其他 SDK 不在已验范围。
`scripts/hatch_build.py` 的 `SupportedPlatformBuildHook` 在构建开始前校验宿主属于 `{"win32", "linux", "darwin"}` 并保持纯 Python 通用包标签 `py3-none-any`，`pyproject.toml` 声明 Windows、Linux 与 MacOS 分类器；不受支持 OS 上的构建与源码运行入口在开始时拒绝。[ADR 0026](adr/0026-cross-platform-local-host.md)（取代 [ADR 0014](adr/0014-windows-host-only.md)）
构建依赖在根目录 `requirements-build.lock`，核心/MCP smoke 依赖在 `requirements-smoke.lock`（含 Windows x64、`manylinux` 与 `macosx` 官方 wheel 的 SHA256，并将 `pywin32` 限定于 `sys_platform == "win32"`）。
构建采用固定 `hatchling==1.27.0`、`build==1.3.0`、`pip==26.0.1`，`SOURCE_DATE_EPOCH=1794528000`（2026-11-13T00:00:00Z）。
固定版本/epoch 的目的是允许逐字节复验，不意味着依赖永不升级；更改锁或实现后需重新验收。

## 2. 从 checkout 构建

在受信本地终端、仓库根目录运行。先准备 lock 中每个带 hash 的 wheel，下载步骤会访问 PyPI；starter 本身不会下载。

> [!TIP]
> 下方目录名仅作示例，实际构建应为目标提交 SHA 选用新的空输出目录。

```powershell
# Windows PowerShell：为本次构建选择新的空示例目录；不要把历史 stage3 目录作为输出。
py -3.13 -m pip download --require-hashes --only-binary=:all: --dest output/release-next/wheelhouse -r requirements-build.lock -r requirements-smoke.lock
py -3.13 -I scripts/build_delivery.py --wheelhouse output/release-next/wheelhouse --output output/release-next/release
```

```bash
# Linux / macOS
python3.13 -m pip download --require-hashes --only-binary=:all: --dest output/release-next/wheelhouse -r requirements-build.lock -r requirements-smoke.lock
python3.13 -I scripts/build_delivery.py --wheelhouse output/release-next/wheelhouse --output output/release-next/release
```

构建脚本只读源码及 wheelhouse；输出必须是新/空目录，不复用非空结果。已有历史 wheelhouse 可继续作为离线 `--wheelhouse` 输入，但它不是构建输出；不要把新 wheel 写入旧 release 目录。它用系统临时目录的独立 build/smoke venv，锁定依赖且不借用项目 venv/system-site-packages，显式固定 epoch。脚本在创建输出前额外断言 CPython 3.13 与 `sys.platform in {"win32", "linux", "darwin"}`（各平台按 `requirements-smoke.lock` 中带环境标记和平台 hash 的 wheel 锁定下载）。
脚本对两份干净源码分别生成 sdist，再分别从 sdist 构建 wheel，另从干净源码直接构建 wheel。必须核对对应制品的 SHA256 一致，保留所有命令日志；不以“同一目录连续 build”代替双干净源验证。

根 `.gitattributes` 将文本的检出换行固定为 LF，分发文本的字节因此独立于 Git 的 `core.autocrlf` 配置。构建从目标提交的新干净检出开始，以免复用规则启用前已经检出的 CRLF 文本。比较不同平台或检出配置时，使用同一提交、CPython 3.13 与锁定 wheelhouse，分别核对 sdist 与通用 wheel（`py3-none-any`）的 SHA-256。

## 3. 资源 allowlist 与排除资产

wheel/sdist 显式纳入项目 Python/插件运行文件和声明资源。当前 wheel 的非 Python runtime 资源为 `core/tools.toml` 与十二个内置插件各自的 `plugin.toml`、`tools.toml`、`agent.md`，共 37 项，逐项 force-include。分析插件与只读 `workflow_board` 由本机配置启用。`compute_jobs` 的服务器配置模板由命令在本机生成，SSH 身份和作业账本在本机保管。另有 8 项 starter 资源；inventory 拒绝未知 runtime 资源。starter 只映射仓库 `knowledge/topics/*.md` 的六张自有卡、`knowledge/catalog/vocabulary.toml` 及 `knowledge/catalog/starter.toml`（共八项），wheel 中位于 `dft_workbench/_starter_resources`。sdist 包含同一组原始输入，源码运行使用同一 allowlist fallback，避免维护另一套卡片正文。
starter catalog 是同一 allowlist 中的维护输入，初始化原样导出，只声明这六张本地 knowledge_card，无远程抓取项，版本 unknown。

公开 Si 演示与隔离宿主验收脚本显式指定各自 home 下的 `config.toml`。演示只在新工作目录中写自己的设置。
`prepare_host_acceptance.py prepare` 从 `--source-home` 下读取配置，`serve` 使用指定验收 home 的配置，两者均不借用终端设置的 `DFTW_CONFIG`。

源码分发 allowlist 包含 `examples/si650/`、`examples/catalysis_audit/`、面向公众的 `docs/` 和三套公开 Skill。三个 `docs/assets/demo/*.png` 随源码包分发。`examples/si650` 通过代码生成合成演示数据；`examples/catalysis_audit` 不含第三方原始计算文件。

以下资产不属于可安装包资源：

- 未授权培训资料、原始 VASP 计算及 POTCAR/WAVECAR/CHG/CHGCAR 文件。
- 官方网页/论坛/PDF 原始快照、规范化生产语料、SQLite 索引、jobs/reports、运行 output。
- 完整来源 catalog、GaAs 私有/案例运行证据、OCR 模型/wheel/site、Sumo/Origin 外部环境。
- .venv/.validation/.dsh、机器配置、凭证、用户 profile、已安装技能副本。

sdist 保留三套公开 Skill：VASP 研究流程、Sumo 绘图与 Origin 绘图。研究流程 Skill 由公开来源独立编写，并由 manifest 安装器（Windows `install-skills.ps1` / POSIX `install-skills.sh`）逐文件校验；构建 inventory 会审计所有实际成员。

## 4. 源码之外安装

### 自动源码外验证

- 构建脚本以 `scripts/smoke_delivery.py` 在源码之外的 cwd 运行，独立 venv 非 editable 安装，不使用 `--system-site-packages`、用户 site 或源树 PYTHONPATH。Smoke 核对十二个插件的已安装资源，并在另一个临时隔离 home 中启用 `vasp`、`electronic_structure`、`convergence` 和 `structure_analysis`，对合成 DOSCAR 完成分析调用，验证缺目录扫描的覆盖反馈和缺结构文件诊断。另用独立临时 home 仅启用 `qe`，从合成 PWSCF 文本核对总能、电子迭代和缺力响应。安装包版本同时与 Python 导出值及 CLI doctor 核对。
- 两条洁净路径分别安装 direct-source wheel 和从独立 sdist-b 重建的 wheel，验证已安装 console CLI、Python API、MCP initialize/list/call/退出和本地 starter。
- 两路均由安装环境以 `-I` 启动打包后的固定 Sumo worker，验证拆分模块能从已安装位置加载，以及未配置 Sumo 环境时返回 `sumo_distribution_missing`。
- starter 仍只启用 knowledge 并提供三个工具。
- 验证记录绑定本次目标提交与制品。可选科学后端需独立验证。

### 手工复核

手工复核时在 checkout 外运行安装。将示例中的 checkout 和输出路径替换为目标提交对应的路径，以该次构建的外置 manifest 核对 wheel 身份。下面用 `release/wheel-source` 的 direct-source wheel。另一条路径以新的独立 venv/home 安装 `release/wheel-b` 的 sdist-derived wheel。

> [!WARNING]
> `starter init` 必须使用空或不存在的 home；不要先在该 home 运行 `doctor` 等会创建文件的命令。它拒绝 `--config`、环境变量 `DFTW_CONFIG` 和非空 home；若当前终端设置了 `DFTW_CONFIG`，先将其移除。

```powershell
# Windows (PowerShell；Linux/macOS 将 Scripts/python.exe 与 Scripts/dftw.exe 替换为 bin/python 与 bin/dftw)
$dftwInstallRoot = Join-Path $env:TEMP "dftw-install"
$dftwStarterHome = Join-Path $env:TEMP "dftw-starter"
$dftwPython = Join-Path $dftwInstallRoot "Scripts/python.exe"
$dftwWheelhouse = "path/to/wheelhouse"
$dftwWheel = "path/to/dft_workbench-0.5.1-py3-none-any.whl"
$dftwSmokeLock = "path/to/requirements-smoke.lock"
py -3.13 -m venv $dftwInstallRoot
& $dftwPython -I -m pip install --no-index --find-links $dftwWheelhouse --require-hashes -r $dftwSmokeLock
& $dftwPython -I -m pip install --no-index --no-deps $dftwWheel
& $dftwPython -I -m dft_workbench --home $dftwStarterHome starter init
```

命令示例中的新 home/venv 路径是用户自行选取的本地目录，不会自动触碰已有生产 home。

初始化配置采用同目录临时文件写入/fsync 后，以同卷 hard link 原子 no-replace 发布。因此 home 所在文件系统必须支持 hard link（本次验证为 NTFS）；不支持时返回 CONFIG_WRITE_FAILED，不降级为覆盖写入。此条件不等于要求用户修改权限或文件系统。

失败恢复需要保留边界：磁盘满或文件 close 失败可能留下部分写入；安全回滚只移除仍可确认属于本次调用且 identity/hash 完整匹配的文件，部分文件或外来修改可能保留，不承诺所有 I/O 失败都自动清空。失败后原 home 可能非空，不能直接在同 home 自动重试。可选另一个新空 home；若需复用原路径，应先人工核对，仅清理确认属于此次失败的内容，再重试。不要递归删除来源不明或已有用户内容的 home。

初始化输出为 `HOME/output/starter/{topics/,catalog/starter.toml,catalog/vocabulary.toml,manifest.json}`，注册 workspace `starter`，配置 catalog_path=`catalog/starter.toml`，仅启用 knowledge。
之后 `knowledge fetch` 只读本地六卡并发布知识索引，search/read 使用同一 Runtime；最小 MCP 工具是 `core_echo`、`knowledge_search`、`knowledge_read`，与原生产四插件/完整工具目录不同。
MCP 可用 `dftw --home NEW mcp serve`，保持 stdout 仅协议；Python API 从同一 home 的 config 加载，不能借源树 import 通过。

## 5. 日志、hash 与最终验收

每个 build output 内保留：

| 路径 | 用途 |
|---|---|
| `sdist-a/`、`sdist-b/` | 两份干净源 sdist |
| `wheel-a/`、`wheel-b/`、`wheel-source/` | 从两个 sdist 及直接源码得到的 wheel |
| `manifest.json` | 制品 SHA256、重复构建比较、安装/smoke 结果与环境 |
| `inventory.json` | wheel/sdist 成员与资源 allowlist/排除审计 |
| `commands.jsonl` | 安装、构建及 smoke 的完整命令/返回码与日志定位 |
| `source-inventory.json`、`wheelhouse-manifest.json` | 冻结源码输入及离线依赖制品清单 |
| `smoke-a.json`、`smoke-b.json` | direct-source 与 sdist-derived 两路已安装环境验证 |

### 公开发行复验

- README 和文档属于 sdist 输入。以目标提交冻结源码、构建、审计，并复验字节复现和两路源码外安装。制品身份记录在该次构建的外置 manifest。
- Windows CI 与 POSIX CI（`.github/workflows/windows-ci.yml`、`.github/workflows/posix-ci.yml`）在重复构建、通用 wheel 验证和两路洁净安装核验成功后，分别保存对应平台的直建 `py3-none-any` wheel、第一份 sdist 和 `manifest.json`。取用时核对目标提交、运行编号和尝试次数，再按清单核对两个包的相对路径、大小和 SHA-256。
- 三个 `docs/assets/demo/*.png` 随文档一起进入 sdist。冻结新输入后，在库存审计和重复构建比较中核对这些图像资源。
- 完整源码回归、资源扫描、重复构建、核心/MCP/starter 洁净安装分别需要证据。
- Sumo/OCR、真实计算归档和完整 LLM/UI 仍需显式环境及独立验收；Windows x64、Linux x86_64 与 macOS arm64 已完成本地实机及公开 GitHub Actions CI 验证，其他非三平台 OS 不是交付目标。
- MCP 取消/超时/断连作用终止不承诺已完成输出回滚。
- 公开发行从审定提交筛选获准分发的文件，使用完成库存核验和洁净安装的那组实际制品，并随同 SHA-256 清单交付。公开发行前核对目标提交、Windows/POSIX CI 及安装记录。


## 6. 开发指令与文档分发

2026-11-14 的文档治理采用根 AGENTS + `docs/agents/<scope>/AGENTS.md`，后者由根表显式映射源码路径，详情见 [ADR 0011](adr/0011-agent-native-documentation.md)。docs 已在 sdist include 中；模块指南不会进入 wheel 的 runtime 资源白名单，不要求已安装运行包具备维护文档。

checkout 根的 CLAUDE.md 只是 AGENTS 导入指针，未新增到 sdist 的根文件 allowlist；sdist 维护者直接读 AGENTS/docs 即可。贡献指南/API 放在 docs，避免为了增加根文件而改构建脚本。本次没有放宽白名单、修改打包配置或重新构建制品；文档检查与既有制品证据分开。后续新构建仍须按本页完整审计和源码外安装。
