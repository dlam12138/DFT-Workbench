# 可复现构建、独立安装与本地 starter

[← README](../README.md) · [简体中文说明](README.zh-CN.md) · [开发与验证](CONTRIBUTING.md) · [安全边界](SECURITY.md) · [当前验证范围](P0_STATUS.md)

| 项 | 内容 |
|---|---|
| 本机交付目标 | Windows x64 / CPython 3.13.3；MCP 验证固定为 `mcp==2.3.0` |
| 交付流程 | 固定 wheelhouse 与两份干净源码快照 → 两份 sdist / 三份 wheel → hash 与库存审计 → 两路源码外安装 smoke |
| 当前状态 | 产品实现与验收边界以 [P0_STATUS](P0_STATUS.md) 为准；历史制品身份只适用于其冻结输入 |

本页定义可复现构建与洁净交付流程。第 5 节说明如何核验制品身份。验收范围见 [P0_STATUS](P0_STATUS.md)。
核心/MCP/starter 的干净安装与外部 Sumo/OCR、私有 GaAs 的配置验收分开，不能称“新机全部复现”。

> [!NOTE]
> 本机宿主、源码运行与构建只支持原生 Windows；远端 Slurm 仍由 Windows OpenSSH 连接 POSIX/Bash 站点，见[作业工作流](COMPUTE_JOBS.md)。

## 流程概览

```mermaid
flowchart LR
    input["Locked Wheelhouse + Clean Source Snapshot (x2)"] --> artifacts["sdist-a / sdist-b & wheel-a / wheel-b / wheel-source"]
    artifacts --> audit["SHA-256 Reproducibility & Inventory Audit"]
    audit --> smoke["Source-External Clean Venv Smoke (CLI / Python / MCP / Starter)"]
```

## 1. 支持与固定输入

当前交付验证目标是 Windows x64、CPython 3.13.3；MCP 依赖固定 `mcp==2.3.0`，其他 SDK 不在已验范围。
本机宿主只支持原生 Windows：标准 release wheel 通过固定 Hatchling 的单个 build hook 使用构建解释器的
`sysconfig.get_platform()` 生成 `py3-none-win_amd64` 等平台标签，`pyproject.toml` 声明
`Operating System :: Microsoft :: Windows`；非 Windows 构建和源码运行入口都在开始时拒绝。
editable 安装保留给 Windows 开发，Hatchling 会将其标签重置为 `py3-none-any`，因此该形式不承诺平台
标签，也不用于最终发布。[ADR 0014](adr/0014-windows-host-only.md)
构建依赖在根目录 `requirements-build.lock`，核心/MCP smoke 依赖在 `requirements-smoke.lock`，使用完整版本与 SHA256。
构建采用固定 `hatchling==1.27.0`、`build==1.3.0`、`pip==26.0.1`，`SOURCE_DATE_EPOCH=1794528000`（2026-11-13T00:00:00Z）。
固定版本/epoch 的目的是允许逐字节复验，不意味着依赖永不升级；更改锁或实现后需重新验收。

## 2. 从 checkout 构建

在受信本地终端、仓库根目录运行。先准备 lock 中每个带 hash 的 wheel，下载步骤会访问 PyPI；starter 本身不会下载。

> [!TIP]
> 下方目录名仅作示例，实际构建应为目标提交 SHA 选用新的空输出目录。

```powershell
# 为本次构建选择新的空示例目录；不要把历史 stage3 目录作为输出。
py -3.13 -m pip download --require-hashes --only-binary=:all: --dest output/delivery-check/wheelhouse -r requirements-build.lock -r requirements-smoke.lock
py -3.13 -I scripts/build_delivery.py --wheelhouse output/delivery-check/wheelhouse --output output/delivery-check/release
```

构建脚本只读源码及 wheelhouse；输出必须是新/空目录，不复用非空结果。已有历史 wheelhouse 可继续作为离线 `--wheelhouse` 输入，但它不是构建输出；不要把新 wheel 写入旧 release 目录。它用系统临时目录的独立 build/smoke venv，锁定依赖且不借用项目 venv/system-site-packages，显式固定 epoch。脚本在创建输出前额外断言 CPython 3.13、`sys.platform == "win32"` 和 `sysconfig.get_platform() == "win-amd64"`；锁定离线依赖只覆盖 Windows x64。
脚本对两份干净源码分别生成 sdist，再分别从 sdist 构建 wheel，另从干净源码直接构建 wheel。必须核对对应制品的 SHA256 一致，保留所有命令日志；不以“同一目录连续 build”代替双干净源验证。

## 3. 资源 allowlist 与排除资产

wheel/sdist 显式纳入项目 Python/插件运行文件和声明资源。当前 wheel 的非 Python runtime 资源为 `core/tools.toml` 与六个内置插件各自的 `plugin.toml`、`tools.toml`、`agent.md`，共 19 项，逐项 force-include。`electronic_structure` 加入这些运行资源但不加入强依赖。`compute_jobs` 的服务器配置模板由命令在本机生成，SSH 身份和作业账本在本机保管。另有 8 项 starter 资源；inventory 拒绝未知 runtime 资源。starter 只映射仓库 `knowledge/topics/*.md` 的六张自有卡、`knowledge/catalog/vocabulary.toml` 及 `knowledge/catalog/starter.toml`（共八项），wheel 中位于 `dft_workbench/_starter_resources`。sdist 包含同一组原始输入，源码运行使用同一 allowlist fallback，避免维护另一套卡片正文。
starter catalog 是同一 allowlist 中的维护输入，初始化原样导出，只声明这六张本地 knowledge_card，无远程抓取项，版本 unknown。

以下资产不属于可安装包资源：

- 未授权培训材料、原始 VASP 计算、POTCAR/WAVECAR/CHG/CHGCAR。
- 官方网页/论坛/PDF 原始快照、规范化生产语料、SQLite 索引、jobs/reports、运行 output。
- 完整来源 catalog、GaAs 私有/案例运行证据、OCR 模型/wheel/site、Sumo/Origin 外部环境。
- 本地虚拟环境、验证输出、机器配置、凭证、用户 profile、已安装技能副本。

sdist 包含[两份绘图 Skill](../skills/README.md)和 [LICENSE](../LICENSE) 文件。构建审计逐项检查归档成员。外部软件、教程、培训资料和生产语料由使用者按各自授权管理。构建的具体成员与路径由 inventory 审计，不能仅凭排除规则文字声称包已洁净。

## 4. 源码之外安装

### 自动源码外验证

- 构建脚本以 `scripts/smoke_delivery.py` 在源码之外的 cwd 运行，独立 venv 非 editable 安装，不使用 `--system-site-packages`、用户 site 或源树 PYTHONPATH。Smoke 核对六个插件的已安装资源，并在另一个临时隔离 home 中启用 `vasp` + `electronic_structure`，对合成 DOSCAR 完成分析调用。
- 两条洁净路径分别安装 direct-source wheel 和从独立 sdist-b 重建的 wheel，验证已安装 console CLI、Python API、MCP initialize/list/call/退出和本地 starter。
- starter 仍只启用 knowledge 并提供三个工具。
- `91cfd6f` 的冻结制品在两路均通过；该历史包不含 Phase 3 PR 2 资源，当前实现必须以本次目标 SHA 重建后重新核验。可选科学后端需单独验证。

### 手工复核

手工复核时在 checkout 外运行安装。将示例中的 checkout 和输出路径替换为目标提交对应的路径，以该次构建的外置 manifest 核对 wheel 身份。下面用 `release/wheel-source` 的 direct-source wheel。另一条路径以新的独立 venv/home 安装 `release/wheel-b` 的 sdist-derived wheel。

```powershell
# 在 checkout 根执行。路径沿用第 2 节的构建输出。
$dftwBuildRoot = (Resolve-Path output/delivery-check).Path
$dftwSmokeLock = (Resolve-Path requirements-smoke.lock).Path
$dftwInstallRoot = Join-Path $env:TEMP ("dftw-install-" + [guid]::NewGuid().ToString('N'))
$dftwStarterHome = Join-Path $dftwInstallRoot starter-home
$dftwWheel = Get-ChildItem -LiteralPath "$dftwBuildRoot/release/wheel-source" -Filter '*.whl'
py -3.13 -m venv $dftwInstallRoot
& "$dftwInstallRoot/Scripts/python.exe" -I -m pip install --no-index --find-links "$dftwBuildRoot/wheelhouse" --require-hashes -r $dftwSmokeLock
& "$dftwInstallRoot/Scripts/python.exe" -I -m pip install --no-index --no-deps $dftwWheel.FullName
Set-Location $dftwInstallRoot
& .\Scripts\dftw.exe --home $dftwStarterHome starter init
& .\Scripts\dftw.exe --home $dftwStarterHome knowledge fetch
& .\Scripts\dftw.exe --home $dftwStarterHome knowledge search "ENCUT" --limit 3
& .\Scripts\dftw.exe --home $dftwStarterHome doctor
```

`$dftwStarterHome` 必须为空或不存在。`starter init` 拒绝 `--config`、环境 `DFTW_CONFIG` 和非空 home。
先初始化，再执行 doctor。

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

### 历史冻结证据

历史构建和安装结果绑定各自冻结的源码、依赖与制品身份，仅适用于对应输入。
当前实现和已接受的验证范围以 [P0_STATUS](P0_STATUS.md) 为准。

### 本轮变更的复验要求

- README 和文档属于 sdist 输入。本次文档变更提交后，按新提交 SHA 重新冻结、构建、审计，并复验字节复现和两路源码外安装。新制品的身份以该次构建的外置 manifest 为准。`91cfd6f` 的 wheel 身份和验收记录仅适用于该冻结候选。
- 完整源码回归、资源扫描、重复构建、核心/MCP/starter 洁净安装分别需要证据。
- Sumo/OCR、真实私有 GaAs 和完整 LLM/UI 仍需显式环境及独立验收；其他本机平台不是交付目标。
- MCP 取消/超时/断连作用终止不承诺已完成输出回滚。
- 本阶段不自动迁移生产资料、不修改全局配置、不同步 installed skills，也不执行 commit/push/publish。


## 6. 开发指令与文档分发

2026-11-14 的文档治理采用根 AGENTS + `docs/agents/<scope>/AGENTS.md`，后者由根表显式映射源码路径，详情见 [ADR 0011](adr/0011-agent-native-documentation.md)。docs 已在 sdist include 中；模块指南不会进入 wheel 的 runtime 资源白名单，不要求已安装运行包具备维护文档。

checkout 根的 CLAUDE.md 只是 AGENTS 导入指针，未新增到 sdist 的根文件 allowlist；sdist 维护者直接读 AGENTS/docs 即可。贡献指南/API 放在 docs，避免为了增加根文件而改构建脚本。本次没有放宽白名单、修改打包配置或重新构建制品；文档检查与既有制品证据分开。后续新构建仍须按本页完整审计和源码外安装。
