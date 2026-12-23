# ADR 0029 — 受控派生输入生成与多步工作流

- **状态**：Accepted（增量 1 与增量 2 均于 2026-12-23 实施）
- **日期**：2026-12-23
- **关联**：[命令总线](0001-plugin-runtime-and-command-bus.md)、[工具 Schema](0002-plugin-manifest-and-tool-schema.md)、[路径安全](0003-workspace-and-path-security.md)、[结果信封](0004-result-envelope-and-error-codes.md)、[无覆盖发布](0012-data-export-publication.md)、[Slurm 作业](0013-vasp-compute-jobs.md)、[三分区工作区](0016-user-workspace.md)、[跨平台宿主](0026-cross-platform-local-host.md)、[MLIP 离子帧](0027-vasp-mlip-extxyz-export.md)、[确定性科研工序与审批闸](0028-engineered-workflows-and-policy-seam.md)

## 背景

[ADR 0028](0028-engineered-workflows-and-policy-seam.md) 已将高频后处理链路固化为受信本机 `dftw workflow` 确定性工序，并建立 `runs/<task>/` 任务看板与统一审批闸（Policy Seam）；但面向「收敛测试（ENCUT / k-mesh / 晶格缩放）」「静态单点」「结构松弛」「DOS」等任务的 VASP 输入文件仍依赖手工编写或外部脚本。若允许模型直接写盘生成原始计算目录或触碰 `POTCAR`，将破坏只读原件隔离、可追溯性与凭据/势文件保密边界。

本决定在零新增内置插件、零新增 MCP 模型写工具的前提下，定义**受控派生输入生成（Controlled Derived Input Generation）**的两层演进方案。

## 决定

### 1. 信任边界与资源约束

- 全部生成、清单发布与独立回读均位于受信本机包 `src/dft_workbench/workflows/` 与 `dftw workflow` CLI（`derived_inputs` v1.0 配方），**不新增内置插件**、**不新增 MCP 模型写工具**，维持 **11 个内置插件、55 个公开工具（默认加载 23 个）、34 个 wheel 运行时资源**（`src/dft_workbench/` 下不新增 `.toml`/`.md`）。
- 严格遵循 `tests/test_governance_audit.py` 静态隔离约束：`workflows/` 绝不静态 import `dft_workbench.plugins.*`；来源结构仅经 `Runtime.call("vasp.read_structure", ...)` 分页只读获取。
- 原始计算目录（`inbox/` 或已登记只读工作区）保持严格只读，写入仅允许通过 `publish_recipe_artifact`（`no-replace`）落在 `user-workspace/<workspace_id>/runs/<task>/recipe/derived_inputs/` 下。
- 本地永不读取、生成、复制或散列 `POTCAR` 文件或正文；仅在规范与清单中记录元素到站点势变体别名的映射（`potcar_aliases`）及 `potcar_file_present = false`。

### 2. 增量 1（本轮已实施）：离线受控派生输入生成、审批闸与独立语义回读

- **强类型规范**：新增 `RECIPE_DERIVED_INPUTS = "derived_inputs"`（`v1.0`）、`DerivedComputeResources` 与 `DerivedInputsSpec`（`extra="forbid"`），覆盖 `calculation_type`（`static | relax | cell_relax | dos`）、`scan_mode`（`single | encut | kmesh | lattice`）、`potcar_aliases`（元素符号严格匹配来源结构物种集合，禁止路径分隔符与 `..`）、有界 `INCAR`/`KPOINTS` 参数、可选 Slurm 预览资源及强制 `require_approval: Literal[True] = True`。
- **双闸 Policy Seam**：
  - **生成前审批**：`prepare` 必落入 `pending_approval`；未绑定当前 `spec_sha256` 的人工批准直接 `run` 一律以 `WORKFLOW_APPROVAL_REQUIRED` 失败且零写盘。
  - **生成后人工审阅**：生成与自检完成后必挂起 `JudgmentGate.input_review`（若存在科学提示警告如低 `ENCUT`、自旋极化未设 `MAGMOM`、`cell_relax` 搭配 `Selective dynamics` 或粗 k 网格四面体法，另挂起 `JudgmentGate.diagnosis`），进入 `pending_review`；仅绑定当前 `recipe/manifest.json` 摘要的人工 `review` 可推进至 `archived`。
- **确定性 LF 渲染与可追溯清单**：
  - 每算例目录 `recipe/derived_inputs/<case_id>/` 输出 `POSCAR`（VASP 5 格式、`1.0` 缩放因子、按比例缩放晶格、保留分数坐标与 `Selective dynamics` 标志）、`INCAR`（每项标签记录 `source` 与机器可读 `rationale`）、`KPOINTS`（5 行规则网格）、可选 Slurm 预览 `run.sh`（复用 `compute_admin.plans.render_script`，仅预览不发 SSH 不写账本，清单严禁记录 `host`/`user`/`known_hosts`/`identity_file`/`vasp_executable`），以及 `input_manifest.json`（`derived-input-1.0`）。
  - 顶层 `recipe/derived_inputs/bundle_manifest.json`（`derived-input-bundle-1.0`）汇总全部算例与文件 SHA-256，并纳入 `recipe/manifest.json`。
- **独立语义校验**：`verify_workflow_task` 遍历派生目录，拒绝任何 symlink/junction 与任何大小写无关的 `POTCAR` 文件，并在校验哈希后独立解析 `POSCAR`、`INCAR`、`KPOINTS` 与可选 `run.sh` 核对清单一致性（防止重哈希后内容篡改或未审阅伪造 `archived`）。

### 3. 增量 2（本轮已实施）：站端 `POTCAR` 别名装配与 Slurm 批量闭环

在保持 `POTCAR` 正文永不离开站点的前提下打通派生输入到 Slurm 批量执行的闭环（零新增内置插件与零新增 MCP 工具）：

1. **站点势库别名映射**：在受信本机 `compute.toml` 的 `[profiles.<id>.potcar_libraries]` 增加最多 32 个势库根目录映射（经 `validate_potcar_library` 校验并独立计算 `derived_config_digest`，不破坏既有 schema `1.0`–`3.0` 的 `config_digest`）；模型可见 `public_profile` 仅投影势库别名列表，绝不回传远端路径。
2. **远端只读 `potcar_check`**：新增固定脚本 `_POTCAR_CHECK_REMOTE`（`DFTW-SLURM-POTCAR-CHECK-1`）与受信 CLI `dftw compute check-potcar`，核验势库目录物理独立（与 `remote_run_root` 不重叠）、逐别名非 symlink 目录及可读常规 `POTCAR`（`1..33,554,432` 字节），仅经受限头扫描 `awk`（前 200 行且截断）回传 `sha256`、`enmax`、`titel`、`vrhfin` 元数据，绝不回传任何正文行。
3. **远端提交装配 `POTCAR`**：新增固定脚本 `_SUBMIT_DERIVED_REMOTE`（`DFTW-SLURM-SUBMIT-DERIVED-1`），先在站端预校验全部势别名，再独占创建 `$rundir`、用单次 `awk`（`ENVIRON["DFTW_F1..F4"]` + 精确行数）拆分 `INCAR`/`POSCAR`/`KPOINTS`/`job.sh` 并逐一校验四份 `sha256sum` 后，按 `ordered_potcar_sequence` 顺序拼接 `POTCAR`（`umask 077`、`chmod 600`），清理 `SBATCH_*` 环境变量后提交 `sbatch` 并写入兼容既有 `_RECOVER_REMOTE`/`_STATUS_REMOTE`/`_FETCH_REMOTE` 的 4 行 `submit.receipt`；仅回传 `potcar_sha256` 与逐段元数据。
4. **`ComputePlan` / `ResultManifest` schema `4.0` 批量闭环**：新增 `DerivedPlanBinding`、`prepare_derived_plan` 与 `dftw compute prepare-derived`（仅允许消费已归档并通过 `verify_workflow_task` 校验的 `derived_inputs` 任务）；`submit` 前再次复核 `INCAR`/`POSCAR`/`KPOINTS` 摘要与本地无 `POTCAR`，取回结果清单保留 `result_set` 与 `potcar_metadata`，无缝衔接 `compute_jobs.status`、`analyze-scan --report`、`verify-scan-report --verify-inputs` 与 `workflow link-run`。

## 备选与理由

- **新增 MCP 工具让模型直接生成 `INCAR`/`POSCAR`/`KPOINTS` 文件**：被否决。会扩大模型写盘面、增加工具数量，且绕开 `dftw workflow` 的 `pending_approval` + `input_review` 双闸与哈希链看板。
- **在本地拼接或缓存 `POTCAR` 供审阅**：被否决。违反 `SECURITY.md` §6 对势文件正文及授权边界的约束，且无法证明与站端实际使用势版本一致。
- **允许 `require_approval=false` 跳过生成前审批**：被否决。派生输入直接影响下游计算资源消耗与物理参数假设，强制 `spec_sha256` 事前审批与 `manifest_sha256` 事后审阅更符合科研可复现性。

## 后果与边界

- **收益**：在零新增插件与 MCP 写工具的前提下完成离线、确定性、参数可解释、防篡改且经双闸审阅的 VASP 输入与扫描参数族生成，并打通站端 `POTCAR` 元数据核验、提交装配与 schema `4.0` Slurm 批量闭环。
- **边界**：`potcar_check` 与 `submit_derived` 当前已通过 macOS 本地 POSIX shell 合成测试与端到端模拟闭环验证，但尚未在真实远程 Slurm 集群与真实 PAW `POTCAR` 库上联调验收；生成参数仍不构成特定材料体系的物理收敛保证。
