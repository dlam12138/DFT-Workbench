# ADR 0035 — 受控派生输入 v1.1：催化标签、有限差分振动（`freq`）与上游已取回作业串联

- **状态**：Accepted
- **日期**：2026-12-30
- **关联**：扩展 [ADR 0029](0029-controlled-derived-input-generation.md)（受控派生输入生成与双闸审批）与 [ADR 0032](0032-catalysis-ts-spin-free-energy.md)（催化静态 v2 与热力学振动）；关联 [ADR 0013](0013-vasp-compute-jobs.md)、[ADR 0028](0028-engineered-workflows-and-policy-seam.md)、[ADR 0030](0030-readonly-mcp-workflow-board.md)；无被替代决定。

## 背景

[ADR 0029](0029-controlled-derived-input-generation.md) 落地的 `derived_inputs` v1.0 仅覆盖 `static`/`relax`/`cell_relax`/`dos` 以及基础标签（`IVDW` 仅 `{11,12,202}`，缺少偶极修正 `LDIPOL`/`IDIPOL`/`DIPOL`、共线初始磁矩 `MAGMOM`/`NUPDOWN` 与有限差分振动 `freq`），且来源结构只能从已登记工作区目录读取，无法直接以已取回并核验的上一阶段 Slurm 作业（例如松弛完成后的 `CONTCAR`）作为受控来源。

在完成 [ADR 0032](0032-catalysis-ts-spin-free-energy.md) 的催化审计与自由能核算之后，用户从“松弛 → 催化静态/振动 → `catalysis.free_energy`”的端到端研究流仍需手工补写催化/振动标签并手动搬运 `CONTCAR`。本决定在不新增内置插件、不新增公开工具、不增加 wheel 运行资源与不破坏既有 `1.0` 冻结合约的前提下，将 `derived_inputs` 扩展至 `v1.1`。

## 决定

1. **维持架构与工具面零膨胀**：
   - 全部逻辑位于受信本机 `src/dft_workbench/workflows/`（`models.py`、`derived_inputs.py`、`recipes.py`）及 `src/dft_workbench/interfaces/cli_workflow.py`。
   - 保持 **12 个内置插件、59 个公开工具（默认 24 个、starter 3 个）、37 项 wheel 非 `.py` 运行资源**；`workflows/` 保持零 `dft_workbench.plugins.*` 静态依赖；本地永不生成、读取或散列 `POTCAR` 正文。

2. **向后兼容版本化（`recipe_version`: `"1.0" | "1.1"`，新任务默认 `"1.1"`）**：
   - `RECIPE_VERSIONS["derived_inputs"]` 升至 `"1.1"`；既有磁盘 `recipe_version="1.0"` 规范仍可合法加载与执行，但显式拒绝任何 v1.1 新增字段，确保旧冻结合约语义不变。
   - `prepare_workflow` 将 `spec.recipe_version` 写入任务板状态（而非全局映射），使 `workflow_board.status` 如实投影 `"1.0"` 或 `"1.1"`。

3. **催化标签扩展（与 ADR 0032 `catalysis-static-pbe-v2` 对齐）**：
   - `ivdw` 扩展为 `{10, 11, 12, 202}`（补齐 DFT-D2 `10`）。
   - 新增偶极修正：`ldipol`（严格布尔）、`idipol`（`1..4`）与 `dipol`（3 元 `[0,1]` 分数坐标）；`ldipol=True` 强制提供 `idipol`，非 `True` 禁止 `idipol`/`dipol`；当 `idipol=4` 且任意 k 网格轴 `>1` 时触发 `dipole_isolated_non_gamma_advisory`。
   - 新增共线自旋标签：`magmom`（`1..4096` 个 `[-20, 20]` 有限浮点，仅 `ispin=2` 合法，生成时强制核对长度等于结构 `atom_count` 并以确定性 VASP RLE `N*val` 格式渲染，独立校验端重新展开并核对逐元素一致）与 `nupdown`（`-1.0` 或 `[0,100]` 整数，仅 `ispin=2` 合法）。显式提供 `magmom` 时抑制 `spin_polarized_no_magmom_advisory`。

4. **有限差分振动模板（`calculation_type="freq"`）**：
   - 仅允许 `scan_mode="single"`，禁止 `isif`/`ediffg`/`ibrion!=5`/`nsw!=1`；非 `freq` 类型禁止 `nfree`/`potim`/`ibrion=5`。
   - 输出固定 `IBRION=5`、`NSW=1`、`NFREE`（默认 `2`，可选 `2|4`）、`POTIM`（默认 `0.015` Å，范围 `[0.001, 0.1]`）与 `ISYM=0`。
   - 若来源结构启用 `Selective dynamics` 且全部原子均为 `F F F`，生成前直接以 `ARGUMENT_INVALID` 拒绝且零写盘。
   - 新增科学提示告警（触发 `JudgmentGate.diagnosis`）：`freq_loose_ediff_advisory`（`EDIFF > 1e-7`）、`freq_lreal_auto_advisory`（`LREAL=Auto`）与 `freq_unfrozen_slab_advisory`（未冻结原子数 `>12`）。

5. **上游已取回作业受控串联（`source_run_id`）**：
   - 新增 `source_run_id`（32 位小写十六进制，与 `source_workspace_id`/`source_calculation_path` 互斥）与 `require_source_converged`（默认 `True`；仅允许在指定 `source_run_id` 时显式置 `False`）；CLI 中指定 `--source-run-id` 时 `--source-structure` 默认取 `CONTCAR`（否则 `POSCAR`）。
   - 仅调用纯本地 `ComputeService.verify_scan_input(run_id)` 核验归档（零 SSH、零拷贝至 `inbox/`），在 `staging_root` 临时目录中按白名单（`POSCAR`/`CONTCAR`/`OUTCAR`/`OSZICAR`/`vasprun.xml`/`INCAR`/`KPOINTS`，严禁 `POTCAR`）经 `_copy_verified` 校验大小与 SHA-256 后，以临时作用域 `Runtime` 调用 `vasp.check_convergence` 与 `vasp.read_structure`。
   - 默认要求上游科学收敛（`electronic=="converged"`、`ionic in {"converged","not_applicable"}`、`completed=="converged"` 且无 `evidence_conflicts`），未收敛时以 `WORKFLOW_VERIFICATION_FAILED` 阻断；显式 `require_source_converged=False` 时放行但必附 `upstream_run_not_converged_advisory` 并挂起 `diagnosis`。
   - 仅在 `input_manifest.json` 与 `bundle_manifest.json` 中写入脱敏 `source_compute_run`（仅 `run_id`/`profile_id`/`schema_version`/`plan_sha256`/`manifest_sha256`/`source_file_name`/`source_file_sha256`/`convergence`/`converged`/`require_source_converged`），校验端显式拒绝 `host`/`user`/`known_hosts`/`identity_file`/`result_dir`/`plan_dir`/`manifest_path`/`remote_run_root` 等字段，并保留生成前 TOCTOU 复核。

## 备选与理由

- **新建独立 MCP 写工具或 `freq_from_relax` 新配方**：被否决。扩展既有 `derived_inputs` 可完整复用双闸 Policy Seam、语义防篡改校验、`prepare-derived` schema `4.0` 与 `workflow_board` 投影，保持工具面零膨胀。
- **直接将上一阶段 `CONTCAR` 复制进 `inbox/`**：被否决。违反 `inbox/` 只读用户分区边界，也易丢失与上游 `plan_sha256`/`manifest_sha256` 及收敛证据的绑定。
- **允许 `freq` 自动修改 `EDIFF` 或自动放行未收敛松弛**：被否决。遵循“建议告警而非静默篡改用户输入”的审阅原则，保留 `diagnosis` 人工确认工位。

## 安全与验证边界

- 全部新能力通过 `tests/test_derived_inputs_adr0035.py`（合成单测、RLE 篡改检测、双闸、`workflow_board` 投影、本地 POSIX shell `relax → freq` 多阶段离线闭环与 CLI subprocess）验证，并受 `tests/test_governance_audit.py` 自动检查零跨层静态 import。
- 真实远程 Slurm 集群上的 `freq` 提交/振动回读与跨阶段串联仍待独立集群环境验证（见 [P0_STATUS](../P0_STATUS.md)）。
