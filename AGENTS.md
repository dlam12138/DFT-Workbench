# AGENTS.md — DFT Workbench

## 项目、环境与任务启动

本仓库（用户亦称 dftbench）是本地、插件化、Agent 无关的科研数据工作台；包名 `dft-workbench`，入口 `dftw` / `python -m dft_workbench` / `Workbench`。Core、科学插件、CLI/Python/MCP 和研究 Skills 各司其职。本机宿主支持原生 Windows、Linux 与 macOS（CPython 3.13）：三个入口在读写配置或创建 home 前统一拒绝其他操作系统；远端 Slurm 通过本机 OpenSSH 客户端连接 POSIX/Bash 站点。若工作树位于上层工作区，显式阅读其 `AGENTS.md`；不假设宿主会越过 Git 根加载它。原始计算只读；派生结果受 `security.output_root` 约束。

技术栈以 [pyproject.toml](pyproject.toml) 为准：Python `>=3.13,<3.14`、Pydantic 2、tomli-w；pymatgen、固定 MCP SDK、Sumo 为可选依赖；pytest/Ruff 用于开发，Hatchling 用于构建。声明依赖不表示后端已经安装或已验收。

1. 修改前看工作树状态，识别受影响路径并保留已有改动。确认目标远端和分支，用 `git fetch` 更新远端跟踪引用，检查本地与远端的提交差异及受影响文件的远端改动。当前实现以实际工作树为准。
2. 读取本文件、实际存在的路径祖先指令，以及下表指定的模块指令。`docs/agents/` 的指南由本表明确指定适用源码范围，**必须主动打开，不依赖宿主自动发现**；跨模块修改读取所有相关行。
3. 按任务矩阵阅读普通文档的相关章节和相关测试，不能只凭文件名或搜索摘要判断已理解。
4. 发现文档、实现、ADR 冲突时调查原因及未完成迁移并报告证据。源码说明当前实现，P0_STATUS/冻结证据说明已接受范围；旧计划不能覆盖它们。
5. 简单文字修正可轻量执行；接口、跨模块、安全、存储和构建任务严格执行对应阅读及验证。修改后复核相关文档。

## 模块入口与局部指令

路径相对本仓库根；仅为独立知识、约束或风险设置模块指南，没有额外 L3。

| 受影响路径 / 入口 | 职责 | 必须读取 |
|---|---|---|
| `src/dft_workbench/core/` | Runtime、配置、命令所有权、Schema、路径守卫、模型、溯源/审计 | [Core AGENTS](docs/agents/core/AGENTS.md) |
| `src/dft_workbench/interfaces/` | CLI、Python API、MCP stdio/进程/传输限额 | [Interfaces AGENTS](docs/agents/interfaces/AGENTS.md) |
| `src/dft_workbench/workflows/` | 受信本机确定性科研工序、研究任务看板与审批闸 Policy Seam | [WORKFLOWS](docs/WORKFLOWS.md)、[ADR 0028](docs/adr/0028-engineered-workflows-and-policy-seam.md)、[ADR 0029](docs/adr/0029-controlled-derived-input-generation.md) 与 [ADR 0035](docs/adr/0035-derived-inputs-catalysis-freq-and-chaining.md) |
| `src/dft_workbench/plugins/workflow_board/` | 默认禁用的只读 MCP 研究任务看板与暂停门禁投影 | [使用说明](src/dft_workbench/plugins/workflow_board/agent.md) 与 [ADR 0030](docs/adr/0030-readonly-mcp-workflow-board.md) |
| `src/dft_workbench/plugins/qe/` | 独立的 Quantum ESPRESSO PWSCF 文本读取、收敛与力 | [使用说明](src/dft_workbench/plugins/qe/agent.md) 与 [ADR 0022](docs/adr/0022-qe-pwscf.md) |
| `src/dft_workbench/plugins/vasp/` | P0 文件、收敛证据、序列与可比性 | [VASP AGENTS](docs/agents/vasp/AGENTS.md) |
| `src/dft_workbench/plugins/structure_analysis/` | 周期几何、松弛约束、XDATCAR 轨迹与 ACF 位点核查 | [结构使用说明](src/dft_workbench/plugins/structure_analysis/agent.md) 与 [ADR 0017](docs/adr/0017-structure-analysis.md)、[ADR 0020](docs/adr/0020-xdatcar.md)、[ADR 0021](docs/adr/0021-bader-tables.md) |
| `src/dft_workbench/plugins/thermodynamics/` | OUTCAR 模式的谐振与理想气体热力学校正（含低频熵底） | [热力学说明](src/dft_workbench/plugins/thermodynamics/agent.md) 与 [ADR 0019](docs/adr/0019-vibration-thermochemistry.md)、[ADR 0032](docs/adr/0032-catalysis-ts-spin-free-energy.md) |
| `src/dft_workbench/plugins/catalysis/` | 吸附能、表面反应配平、CI-NEB/鞍点联动与反应自由能 | [催化使用说明](src/dft_workbench/plugins/catalysis/agent.md) 与 [ADR 0018](docs/adr/0018-static-chemistry.md)、[ADR 0032](docs/adr/0032-catalysis-ts-spin-free-energy.md) |
| `src/dft_workbench/plugins/electronic_structure/` | VASP 公共页上的 DOS/PDOS、能带/带隙和 d 带中心分析 | [Electronic structure AGENTS](docs/agents/electronic_structure/AGENTS.md) |
| `src/dft_workbench/plugins/data_export/` | 消费 VASP、分析和 QE 公共页，CSV/JSON、manifest、回读 | [Export AGENTS](docs/agents/data_export/AGENTS.md) |
| `src/dft_workbench/plugins/sumo/` | 固定 worker、六操作/旧五图、产物验证 | [Sumo AGENTS](docs/agents/sumo/AGENTS.md) |
| `src/dft_workbench/plugins/knowledge/` | 不可变修订、FTS5、引用、撤回、PDF/OCR | [Knowledge code AGENTS](docs/agents/knowledge/AGENTS.md) |
| `knowledge/` | 来源目录、六卡、评测与 OCR 资产清单 | [Corpus AGENTS](docs/agents/corpus/AGENTS.md) |
| `scripts/`、`src/dft_workbench/starter.py`、构建配置/锁 | 交付、starter、可选环境、宿主验证和技能安装 | [Delivery AGENTS](docs/agents/delivery/AGENTS.md) |

插件现有小写 `agent.md` 是打包的能力/使用说明，不等同自动加载的开发指令。局部指南显式链接它们。布局见 [ADR 0011](docs/adr/0011-agent-native-documentation.md)：不向有资源白名单的 `src/` 增加 Markdown，从而保持文档任务不改构建代码。

## 按任务阅读与文档索引

所有任务先执行上述启动步骤；下列资料是额外必读项。

| 任务 | 必须查阅 |
|---|---|
| 普通 Bug / 定向测试 | 模块指南、相关测试、[贡献与验证流程](docs/CONTRIBUTING.md) |
| 新功能 / 跨模块变更 | [ARCHITECTURE](docs/ARCHITECTURE.md)、[ADR 索引](docs/adr/README.md)、[当前范围](docs/P0_STATUS.md)；规划另查 [PROJECT_SPEC](PROJECT_SPEC.md) 的历史边界声明 |
| 公共命令、参数、错误、模型或三入口 | [API](docs/API.md)、[PLUGINS](docs/PLUGINS.md)、[DATA_SCHEMA](docs/DATA_SCHEMA.md)、[CLI](docs/CLI.md)、[MCP](docs/MCP.md)、ADR 0001–0005 |
| 路径、安全、进程或日志 | [SECURITY](docs/SECURITY.md)、MCP、ADR 0003/0005；检查所有读取者/写入者 |
| 结构几何、振动热力学或静态催化计算 | DATA_SCHEMA、VALIDATION 和对应分析测试，改动上游证据时另读 VASP 指南并复测旧比较用途 |
| VASP 解析、收敛、比较或导出 | DATA_SCHEMA、[VALIDATION](docs/VALIDATION.md)、ADR 0007；真实数据范围查 P0_STATUS |
| Sumo / 科学图 / 数据回读 | [SUMO_WORKFLOW](docs/SUMO_WORKFLOW.md)、[SUMO_AGENT_GUIDE](docs/SUMO_AGENT_GUIDE.md)、ADR 0008/0010；绘图时另读适用的现有 Sumo/Origin Skill |
| knowledge 数据库、修订、索引或引用 | [KNOWLEDGE](docs/KNOWLEDGE.md)、DATA_SCHEMA、SECURITY、ADR 0009；没有通用生产数据库迁移入口 |
| 来源、知识卡、OCR 或检索评测 | KNOWLEDGE、[OCR_BACKEND](knowledge/OCR_BACKEND.md)、相关来源与评测；历史设计不作本轮维护授权 |
| 打包、starter、安装或宿主接入 | [DELIVERY](docs/DELIVERY.md)、CONTRIBUTING、MCP、[Agent 兼容性](docs/AGENT_COMPATIBILITY.md) |
| Skills 修改/安装 | [skills/README](skills/README.md)、目标 SKILL 及引用、ADR 0006；方法论与已实现能力分别核查 |
| 文档/指令治理 | CONTRIBUTING、Agent 兼容性、ADR 0011、[承重审查规范](docs/LOAD_BEARING_AUDIT.md) |
| 发布 | [CHANGELOG](CHANGELOG.md)、pyproject、DELIVERY、P0_STATUS；SemVer 与制品身份分别记录 |

历史设计和实施记录仅用于追溯，不产生新任务授权或覆盖当前契约。产品当前进度只维护在 P0_STATUS。

## Read first

- `PROJECT_SPEC.md` separates current implementation increments from the historical product design.
- `docs/P0_STATUS.md` is the single authoritative current implementation-versus-validation matrix.
- `docs/ARCHITECTURE.md`, `docs/PLUGINS.md`, `docs/SECURITY.md`, `docs/DATA_SCHEMA.md`, `docs/KNOWLEDGE.md` and `docs/MCP.md` define behavior.
- `docs/DELIVERY.md` defines reproducible build/install and starter scope.

## Current target and status

The reviewed VASP versions are `6.4.0`, `6.4.1`, `6.4.2`, `6.4.3` and `6.5.0`. Assess real-data coverage per version and workflow in [P0_STATUS](docs/P0_STATUS.md). Comparisons require evidence for each exact version and block mixed versions. Development, installation and local execution target Windows, Linux and macOS (CPython 3.13; verified locally on Windows x64, WSL2 Ubuntu-24.04 Linux x86_64 and macOS arm64 under [ADR 0026](docs/adr/0026-cross-platform-local-host.md), with hosted `.github/workflows/posix-ci.yml` `macos-15` runner pending). Unsupported local hosts exit with `PLATFORM_UNSUPPORTED` before configuration, home creation or worker startup; release wheels are universal pure-Python (`py3-none-any`) built on supported platforms via `scripts/hatch_build.py`.

Use [scientific table export](docs/adr/0023-scientific-table-export.md) for selected structure, relaxation, XDATCAR,
trajectory, Bader, vibration or PWSCF records. Preserve scientific warnings even when file verification succeeds.
Enable optional providers only for the selected analysis or engine.

Core, P0 readers/export, VASP's bounded native DOSCAR/EIGENVAL/PROCAR readers and electronic-context command, the Phase 3 `electronic_structure` analysis plugin and `data_export.export_electronic`, optional XML Sumo plotting, knowledge retrieval with native PDF and optional local OCR, including MinerU PDF ingestion, and bounded MCP workers are implemented. Native VASP commands expose source data; the separate analysis plugin derives DOS/PDOS, bands, sampled-path band edges and d-band centers through those public calls. The optional `structure_analysis` and `catalysis` plugins consume public structure pages and the separate neutral static-term audit. Conditional reaction energies cannot license general energy rankings or establish a transition state. Platform/SDK limits, current test results and stage 3 delivery acceptance belong only in `docs/P0_STATUS.md`.

For Quantum ESPRESSO PWSCF output use the optional standalone `qe` engine. Read only the selected output. Keep per-cycle evidence, final SCF energy and BFGS enthalpy distinct. Never assume a pressure target, infer fixed coordinates, or apply VASP comparison gates. See [API](docs/API.md#quantum-espresso).

Prefer Sumo for existing bands, DOS/PDOS, phonons, optical response, band statistics and k-point generation; Origin is optional for editable OPJU. Call `sumo.capabilities` when backend or input-code support is uncertain, then select one fixed tool: `sumo.bandplot`, `sumo.dosplot`, `sumo.phonon_bandplot`, `sumo.optplot`, `sumo.bandstats` or `sumo.kgen`. Use its declared typed parameters, never arbitrary CLI flags or kwargs. See `docs/SUMO_AGENT_GUIDE.md` for actual energy references, structured selector/gap/axis mappings, fixed upstream exclusions and operation-specific artifact readback. The original `sumo.plot` and `sumo.validate` remain compatible; spin/SOC/noncollinear/hybrid legacy requests route through the typed APIs and carry warnings. Accepted real-data plot coverage is recorded in P0_STATUS. Native `vasp.read_*` commands expose bounded DOSCAR, EIGENVAL, PROCAR and context records; they do not replace Sumo plotting or perform Phase 3 analysis/export. Adapter fixture runs for other codes/features are not scientific acceptance. For existing Bader summaries use `vasp.read_bader` and check `structure_analysis.bader_sites` when the structure, density type and length unit are independently known. Do not claim raw CHGCAR readers or infer net charges from partition integrals.

Knowledge revisions include document id, raw hash, full pipeline policy and final normalized text hash. Published manifest/text/chunks are immutable; recent successful observations live separately in `state/current.json`. Current catalog and persisted tombstones deny even historical fallback reads. Historical citation/applicability comes from immutable manifests; current management metadata stays in `catalog_metadata`. Unknown applicability stays unknown; OCR prose cannot establish formulas or parameter values.

## 面向用户的设计

- 从用户要完成的任务设计入口和流程。常用操作和设置使用用户熟悉的名称，并能从主界面、菜单或命令帮助找到。减少首次使用时手改配置文件、手填路径和记忆命令的步骤。
- 桌面使用场景中的多字段配置优先提供表单。标明必填项，提供合理的默认值和必要的示例。本机文件路径可通过文件选择器填写。输入出错时指出字段和修正办法，保存或检查后给出明确反馈。
- 界面复用现有校验和业务入口，兼顾脚本和无桌面用法。交付前通过实际入口走通首次使用和常见错误恢复，并验证持久设置在重新打开后可以读回。

### 可选后端诊断与安装引导

- 先只读诊断，不盲目重装：在建议或执行任何安装前，先运行零写入的 `dftw setup check`（支持 `--component sumo` / `--component compute`），或在临时诊断 home 上运行 `dftw doctor`，查明缺失项与当前配置。
- 按三层区分安装方式，**不要求用户把可选后端放进仓库目录**：
  1. **Python extras**（`vasp`/`pymatgen`、`mcp`、`dev`）：通过 `pip` 直接安装到当前 Python 3.13 主虚拟环境。
  2. **独立本地后端**（`Sumo`、`RapidOCR`、`MinerU` 及本地 ONNX 模型）：可安装在磁盘任意独立目录或虚拟环境（`.venv-sumo`、`.ocr-site` 仅是受 `.gitignore` 忽略的开发惯例，不是强制路径），再由本机受信任入口 `dftw setup sumo --python-executable ...` 或用户 `config.toml` 的 `[plugins.knowledge]` 绑定路径；运行时绝不自动联网装包或下模型。
  3. **外部/站点软件**（`VASP`、`Slurm`、`Origin`）：由用户或机群独立安装与授权；Slurm 站点通过 `dftw compute settings` / `dftw compute init` 配置，并用 `dftw setup check --component compute`（离线）与 `dftw compute check`（SSH 只读预检）核验。
- 严禁把大型虚拟环境、OCR/MinerU 模型、私钥或原始 VASP 计算文件放进 Git 跟踪目录。
- 任何装包、下载模型、改写持久配置（`config.toml` / `compute.toml`）或连接远端 Slurm 集群的操作，必须先向用户说明落盘位置并获明确确认。
- 已声明或已安装不等同于可用或科学已验收；启用后核查 `sumo.capabilities`、`dftw setup check` 及 [P0_STATUS](docs/P0_STATUS.md)。详见 [SUMO_WORKFLOW](docs/SUMO_WORKFLOW.md)、[OCR_BACKEND](knowledge/OCR_BACKEND.md) 与 [COMPUTE_JOBS](docs/COMPUTE_JOBS.md)。

## Engineering rules

1. One business implementation: public scientific calls use `Runtime.call`; never duplicate parser logic in CLI/MCP. Trusted workspace/config/starter administration is local, not a model tool.
2. Plugins may not import another plugin's internals; use `PluginContext.call`.
3. All model-supplied source file access goes through `WorkspaceRegistry`; no arbitrary absolute paths from models. Trusted configuration and derived stores use the separate guards documented in SECURITY.
4. Raw VASP directories are read-only.
5. Never put POTCAR body text, arbitrary raw source-file contents, tokens, or raw tracebacks in model-visible results or logs. Existing `knowledge.search`/`knowledge.read` may return bounded normalized passages with citations under SECURITY §8; passage text must not enter logs. This clarifies the earlier generic “file contents” wording against the implemented retrieval contract; it grants no arbitrary file-read or dump capability.
6. Missing values stay `null` or absent; do not coerce to zero.
7. `converged`, `not_converged`, `not_applicable`, `unknown` are distinct.
8. A finished job is not proof of scientific convergence.
9. Do not rank total energies without composition/settings comparability.
10. New tool parameters are declared once in `tools.toml`; no parallel CLI schema.
11. New error codes are stable public contract; document them.
12. Export writes only under `security.output_root`, never overwrites by default, and emits a manifest.

Rule 5 remains the logging constraint. New audit events use a validated fixed-field schema and never record exception text or tracebacks; failures carry a random `event_id` for correlation, and an unavailable sink has no stdout/stderr fallback. Historical pre-F04 audit lines may still contain tracebacks and are not migrated; see [SECURITY](docs/SECURITY.md). Cross-plugin `PluginContext.call` uses `Runtime.call_native` to share registry/argument validation; it does not create a second parser implementation.

## Workflow

以下本机命令同时支持原生 Windows PowerShell 与 Linux/macOS shell（CPython 3.13）；非受支持操作系统会在入口和构建阶段以 `PLATFORM_UNSUPPORTED` 提前失败。

```powershell
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\ruff.exe check --no-cache src tests
# 一次性诊断 home，避免写入生产配置；不要使用待 init 的 starter home。
$dftwReviewRoot = Join-Path (Get-Location) ("output/review-" + [guid]::NewGuid().ToString('N'))
.\.venv\Scripts\dftw.exe --home $dftwReviewRoot --config (Join-Path $dftwReviewRoot 'config.toml') doctor
```

Linux / macOS 等价示例：

```bash
.venv/bin/python -m pytest -q
.venv/bin/ruff check --no-cache src tests
review_root="$PWD/output/review-$(python3 -c 'import uuid; print(uuid.uuid4().hex)')"
.venv/bin/dftw --home "$review_root" --config "$review_root/config.toml" doctor
```

For manual MCP verification use `dftw mcp serve` with a temp `DFTW_HOME`; never write diagnostics to stdout. For `starter init`, use a separate empty/nonexistent home before any command (including doctor) creates files there.

文档修改至少执行 CONTRIBUTING 中的只读链接/架构检查，并核对命令与签名；分发输入变化运行 `tests/test_delivery.py`。业务修改按该文档和模块指南选择测试；集成、安全、存储变化扩大相关验证。构建按 DELIVERY 的固定依赖和隔离流程执行。不能把 mock/fixture 通过写成真实宿主、科学或视觉验收；取消/超时不承诺输出回滚，重试先查产物。

改动完成并通过相应验证后，按本轮授权范围提交并及时推送到目标远端分支。提交前核对暂存差异，确保只纳入本轮改动。推送后核对远端已包含该提交。

交付列出实际阅读的关键文档、所有变更文件及职责、实际命令/结果/skip、已知偏差和未验证范围。长任务将已完成项、剩余问题、证据路径和下一步留在相关任务报告，不以会话记忆作为唯一资料。多 Agent 协作明确各自路径和产物，交接同一信息；是否启用并行代理遵守本轮授权。

## Scope discipline

Do not add HPC submission, INCAR/POSCAR/KPOINTS/POTCAR modification, remote MCP, or third-party dynamic plugin loading without an explicit ADR and user approval.

## 持续维护

- 发现规则错误及时报告并查证；重复误解只有经过验证且有长期价值才固化，临时 Bug 留在任务记录。
- 新规则放最合适层级，模块指南只写独有约束，不重复父规则；新增 AGENTS 说明独立边界。不经说明不得删除、弱化已有重要规则。
- 架构变化同步 ARCHITECTURE 与相关 ADR；接口/错误/数据变化同步 API、工具说明与 DATA_SCHEMA；使用方式变化检查 README/CLI；发布维护 CHANGELOG。状态只回填 P0_STATUS，冻结历史保留。
- 每次文档变更做 Review：核对源码、测试、命令、引用、父子冲突及历史时态；所有文档改动列入最终报告。
- 自动加载依平台而异；按 AGENT_COMPATIBILITY 确认读取来源，不能因为文件名是 AGENTS/SKILL 就假设已加载。DSH profile 修改不用于强制终止活跃对话刷新。
