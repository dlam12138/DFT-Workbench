# ADR 0016 — 面向用户的三分区隔离工作区

- **状态** Accepted（v0.2 实施）
- **日期** 2026-11-27
- **关联** [工作区安全](0003-workspace-and-path-security.md)、[数据导出发布](0012-data-export-publication.md)、[Slurm 作业](0013-vasp-compute-jobs.md)、[Windows 本机宿主](0014-windows-host-only.md)、[Phase 3 电子结构](0015-electronic-structure-phase3.md)

## 背景

用户在使用 DFT Workbench 时，既需要把待分析的原始计算目录或结构文件放入一个清晰可见的位置，又希望在一个易定位的目录中集中查看任务归档和最终图表/数据成品，而不是深入内部运行态或临时 staging 目录翻找文件。

同时，现有安全与工具契约包含两条必须同时满足的硬边界：

1. 原始计算目录必须对所有工具和插件保持严格只读，且不能被任何导出、归档或绘图写入路径覆盖或污染。
2. `sumo` 的 typed 操作在准入校验时显式拒绝位于 `security.output_root` 内的输入路径，并拒绝输出根嵌入输入计算目录；`data_export.export_electronic` 也拒绝向已登记工作区内的原始 VASP 计算目录写入。

如果把 `inbox/`、`runs/`、`deliverables/` 简单平铺在 `security.output_root` 下，将直接破坏 `sumo` 输入隔离并增加写入者误入只读原件目录的风险；也不得使用目录 junction/符号链接绕过路径守卫。

## 决定

### 1. 统一用户入口、原件与派生物理分根

新增受信本机管理命令（不暴露为模型工具）：

- `dftw workspace init --id <ID> [--name <NAME>] [--inbox-root <DIR>]`
- `dftw workspace paths <ID>`
- `dftw workspace collect <ID> ...`

三分区采用**逻辑统一、物理分根**的映射：

| 分区 | 物理位置（源码检出默认） | 物理位置（安装版/显式路径） | 读写边界 |
|---|---|---|---|
| `inbox` | Git 忽略的 `<repo_root>/user-workspace/<ID>/inbox/` | 用户指定的独立目录 `<inbox_root>/<ID>/inbox/`（必须位于 `security.output_root` 之外） | 仅由用户拖入只读原件，登记为 `WorkspaceRegistry` 中的 `<ID>`；所有工具与插件严格只读 |
| `runs` | `<security.output_root>/user-workspace/<ID>/runs/` | `<security.output_root>/user-workspace/<ID>/runs/` | 派生归档目录，存放按任务名与 `run_id` 归档的已核验 Slurm 计划与取回结果副本 |
| `deliverables` | `<security.output_root>/user-workspace/<ID>/deliverables/` | `<security.output_root>/user-workspace/<ID>/deliverables/` | 面向用户查看的最终成品目录（CSV/JSON/manifest、经 `sumo.validate` 核验的图表副本及汇总报告） |

初始化约束：

- 遵循 Windows-only 宿主门禁（ADR 0014）；拒绝任何位于 `security.output_root` 之内或包含 `security.output_root` 的 `inbox` 路径，避免与 `sumo` 隔离检查冲突。
- 拒绝符号链接/目录联接路径链；在源码检出默认模式下，确认 `security.output_root` 与 `inbox` 物理分离且 `user-workspace/` 被 `.gitignore` 忽略。
- `workspace init` 仅把 `inbox` 登记为原件工作区 `<ID>`，并将三分区映射持久化在 Workbench home 下的受控元数据文件（如 `workspace_layouts.toml`），重开进程后可通过 `dftw workspace paths <ID>` 完整读回。
- 重复对同一 `<ID>` 且相同物理映射执行 `init` 幂等返回；同 `<ID>` 异路径或同路径异 `<ID>` 拒绝并返回稳定错误码。
- 不修改 `starter init` 的 8 项资源白名单与仅启用 `knowledge` 的行为。

### 2. 归档、交付与原始 manifest 的关系

- **CSV / JSON 数据导出**：用户或 Agent 直接通过现有 `data_export.export` / `data_export.export_electronic` 的 `output_path` 写入 `user-workspace/<ID>/deliverables/...`，天然遵守 ADR 0012 的 `manifest-last-no-replace-v1` 发布协议。
- **Slurm 任务归档（`runs/<task>/<run_id>/`）**：通过本机 `dftw workspace collect` 将已核验的本地 Slurm 计划（`plan.json`、`run.sh`）与取回结果目录归档到 `runs/<task>/<run_id>/`。归档前必须调用 `ComputeService.verify_published_result(run_id)` 执行**纯本地校验**（不触发 SSH、不改写账本），校验通过后再按单文件只增不覆盖（no-replace）复制并写入归档清单 `collection_manifest.json`（记录源相对路径、文件大小与 SHA-256）。
- **Sumo 图表成品收集（`deliverables/<task>/`）**：只接受经 `sumo.validate` 核验通过的 manifest，按清单逐文件 no-replace 复制图片及关联数据到 `deliverables`，在 `collection_manifest.json` 中记录原 manifest 相对路径与 SHA-256；保留原 manifest 路径语义，不改写原产物目录，避免用户整理或修改 `deliverables` 副本时破坏原始证据链。

### 3. 失败恢复与重试语义

- 所有 `collect` 复制操作均为 no-replace：若目标中已存在内容不同或来源不明的同名文件，立即返回 `OUTPUT_EXISTS`，绝不静默覆盖。
- 若归档在半途中止，重试时逐文件比对目标 SHA-256：仅当已存在文件与经核验的源字节完全一致时可继续补齐其余文件并最终提交 `collection_manifest.json`；任何哈希不一致或链接路径立即失败关闭。
- 原始 `inbox/`、原始 `compute_jobs/results/<run_id>/` 与原始 `sumo` 运行目录在任何收集或失败路径中均保持只读、不被删除或改写。

## 备选方案与影响

- **备选方案 A：在磁盘同一父目录下平铺 `inbox/`、`runs/`、`deliverables/`，并把该父目录设为 `output_root`。** 被否决：会触发 `sumo` 对 `output_root` 内输入的拒绝检查，且显著扩大 `output_root` 写入者误触只读原件的攻击面。
- **备选方案 B：用目录 junction 在一个文件夹里聚合三处。** 被否决：与 `core/security.py` 默认拒绝符号链接与目录联接的契约冲突。
- **影响**：用户通过 `dftw workspace init` / `dftw workspace paths` 即可一次性获得并打开三分区，同时零妥协保留 `WorkspaceRegistry`、`sumo` 隔离和 ADR 0012 的安全不变量。

## 验收边界

- 覆盖首次初始化、跨进程重开读回、同映射幂等重试、同 ID 异路径冲突、非空 `inbox` 保留只读、路径越界与 junction 拒绝、归档中断重试与 `OUTPUT_EXISTS` 冲突、以及 P0 导出/电子导出/Sumo 联图端到端流程。
- `user-workspace/` 加入仓库 `.gitignore`，不进入 wheel 或 sdist 制品。
