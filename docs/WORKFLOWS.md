# 确定性科研工序与研究任务看板

[← README](../README.md) · [CLI 参考](CLI.md) · [架构说明](ARCHITECTURE.md) · [ADR 0028](adr/0028-engineered-workflows-and-policy-seam.md) · [安全边界](SECURITY.md)

`dftw workflow` 提供**受信本机、版本化、断点可续、每步哈希串联**的复合科研工序，并在 [ADR 0016](adr/0016-user-workspace.md) 三分区工作区的 `runs/<task>/` 下维护研究任务看板（`workflow_state.json` + 哈希链 `events.jsonl` + 不可变 `recipe/`）。它不新增 MCP 插件或模型写工具，所有科学操作均经 `Runtime.call` 执行。

## 1. 首批工序配方（v1.0 / v1.1）

| 配方 | 固定步骤 | 依赖插件 | 默认判断工位（`pending_review`） |
|---|---|---|---|
| `relax_to_static` | `vasp.check_convergence`（松弛）→ `vasp.check_stage_handoff` → `vasp.check_convergence`（静态）→ 可选 `structure_analysis.relaxation` | `vasp`（可选 `structure_analysis`） | 任一收敛轴异常（静态离子 `not_applicable` 视为正常）或 `handoff` 结论非 `match` 时挂起 `diagnosis` |
| `electronic_bundle` | `vasp.read_electronic_context` → 可选 `band_gap` / `d_band_center` → `data_export.export_electronic`（写入 `deliverables/<task>/`）→ 可选 `sumo.dosplot` / `sumo.bandplot` | `vasp`、`electronic_structure`、`data_export`（可选 `sumo`） | 包含 Sumo 图时**始终**挂起 `visual_review`；存在警告或非 `ok` 状态时挂起 `diagnosis` |
| `derived_inputs`（`v1.1`，兼容 `v1.0`） | `vasp.read_structure`（分页只读获取来源结构；若指定 `source_run_id` 则先纯本地核验归档、按白名单临时暂存并执行 `vasp.check_convergence` 门禁）→ `workflow.derived_inputs`（在 `recipe/derived_inputs/` 下生成并自检 `static`/`relax`/`cell_relax`/`dos`/`freq` 的 `POSCAR`/`INCAR`/`KPOINTS`/可选 `run.sh` 预览与 `input_manifest.json`、`bundle_manifest.json`） | `vasp`（可选读取 `compute.toml` 作离线预览；串联模式复用本地 `compute_admin` 核验） | 生成前**强制** `pending_approval`；生成后**始终**挂起 `input_review`，有科学提示告警或上游未收敛显式放行时另挂起 `diagnosis` |

## 2. 目录布局

```text
<security.output_root>/user-workspace/<workspace_id>/
  runs/<task>/
    workflow_state.json        # 状态机、审批绑定、审阅记录与链尾哈希
    events.jsonl               # append-only 哈希链事件流
    recipe/
      spec.json                # 冻结规范（no-replace）
      steps/01-<step>.json     # 每步完整 ResultEnvelope（no-replace）
      summary.json             # 汇总与源文件哈希（no-replace）
      manifest.json            # 全部 recipe 文件大小与 SHA-256（no-replace）
      derived_inputs/          # 仅 derived_inputs 配方：各算例输入与清单（严禁 POTCAR）
        <case_id>/
          POSCAR               # VASP 5 格式，缩放晶格并保留分数坐标与 Selective dynamics
          INCAR                # 强类型标签，每项参数在 manifest 记录 source 与 rationale
          KPOINTS              # 5 行规则网格
          run.sh               # 可选：离线 Slurm 预览脚本（不发 SSH、不写账本）
          input_manifest.json  # derived-input-1.0（potcar_file_present=false）
        bundle_manifest.json   # derived-input-bundle-1.0
  deliverables/<task>/         # electronic_bundle 导出的数据与 V2 manifest
```

`DFTW_HOME/logs/workbench.jsonl` 保持纯脱敏安全审计日志不变，不写入审批理由、审阅备注或路径。

## 3. 典型命令流程

### 松弛到静态审计（带事前审批闸）

```powershell
dftw workspace init --id catalyst --name "Catalyst" --inbox-root "D:\DFT\inboxes"

dftw --json workflow prepare catalyst --task co-relax-static --recipe relax_to_static `
  --relax-path relax --static-path static --require-approval

# 审阅 recipe/spec.json 摘要后，在本机审批（非交互脚本须显式传 --spec-sha256）
dftw --json workflow approve catalyst --task co-relax-static --spec-sha256 <SPEC_SHA256> --reason "Verified relax/static pair"

dftw --json workflow run catalyst --task co-relax-static
dftw --json workflow verify catalyst --task co-relax-static

# 若任务停在 pending_review，人工核对诊断后清除工位
dftw --json workflow review catalyst --task co-relax-static --gate diagnosis --decision approved_with_caveats --note "Byte match confirmed; geometry reviewed separately"
```

### 电子结构后处理打包与断线续跑

```powershell
dftw plugins enable electronic_structure
dftw --json workflow run catalyst --task gaas-dos --recipe electronic_bundle `
  --calculation-path dos --export-dataset dos --export-format csv

# 若某步失败导致 state=failed，排查后用 --resume 复用已完成且哈希匹配的产物
dftw --json workflow run catalyst --task gaas-dos --resume

# 独立校验事件哈希链、recipe 文件及外部导出/Sumo manifest
dftw --json workflow verify catalyst --task gaas-dos --verify-exports
```

### 离线关联 Slurm 作业与看板查询

```powershell
dftw --json workflow link-run catalyst --task co-relax-static --run-id <RUN_ID>
dftw --json workflow list catalyst
dftw --json workflow status catalyst --task co-relax-static
```

`link-run` 调用纯本地 `ComputeService.verify_published_result(run_id)`，不发起 SSH。

### 受控派生输入生成（ADR 0029 & ADR 0035）

```powershell
dftw --json workflow prepare catalyst --task gaas-encut --recipe derived_inputs `
  --source-path gaas --calc-type static --scan-mode encut --encut-values 400,500,600 `
  --kmesh 4x4x4 --potcar-alias Ga=Ga_d --potcar-alias As=As

# 从已取回且科学收敛的上游松弛 run 派生有限差分振动 freq 与催化标签（默认读取 CONTCAR，不拷贝入 inbox/）
dftw --json workflow prepare catalyst --task slab-freq --recipe derived_inputs `
  --source-run-id <RELAX_RUN_ID> --calc-type freq --ediff 1e-7 --kmesh 3x3x1 `
  --ivdw 12 --ispin 2 --magmom 2*2.0,2*0.0 --nupdown 2 --ldipol --idipol 3 --dipol 0.5,0.5,0.5 `
  --potcar-alias Fe=Fe --potcar-alias O=O

# 必须先经绑定 spec_sha256 的人工审批，未审批执行会以 WORKFLOW_APPROVAL_REQUIRED 失败且零写盘
dftw --json workflow approve catalyst --task gaas-encut --spec-sha256 <SPEC_SHA256> --reason "Verified scan parameters"
dftw --json workflow run catalyst --task gaas-encut
dftw --json workflow verify catalyst --task gaas-encut

# 生成后必停在 pending_review（input_review；有科学提示告警时含 diagnosis）
dftw --json workflow review catalyst --task gaas-encut --gate input_review --decision approved --note "Reviewed POSCAR/INCAR/KPOINTS and aliases"
```

本地生成绝不创建或读取 `POTCAR` 文件或正文；可选 `--compute-profile` + 五项资源参数仅生成 `run.sh` 离线预览，不记录 SSH 主机、用户、密钥路径或 `vasp_executable`。[ADR 0029](adr/0029-controlled-derived-input-generation.md) · [ADR 0035](adr/0035-derived-inputs-catalysis-freq-and-chaining.md)

## 4. 状态机（Policy Seam）

- 初始态：`draft`（默认）或 `pending_approval`（指定 `--require-approval`）。
- 审批与审阅跃迁（`pending_approval -> approved/rejected`、`pending_review -> pending_review/archived/rejected`）仅允许 `trusted_local_human` 执行，并强绑定 `spec_sha256` 或 `manifest_sha256`。
- `archived` 与 `rejected` 为只读终态，拒绝再次执行或关联作业。
- `visual_reviewed` 仅在绑定当前 `manifest_sha256` 的 `visual_review` 批准记录存在时置为 `true`；`verify` 会拦截任何无对应审阅记录的伪造标记。

## 5. 错误码与退出码

- `WORKFLOW_NOT_FOUND`、`WORKFLOW_STATE_INVALID`、`WORKFLOW_APPROVAL_REQUIRED`：请求或状态前提错误（退出码 `2`）。
- `WORKFLOW_VERIFICATION_FAILED`：哈希链、manifest、审批绑定或导出校验失败（退出码 `2`）。
- `dftw workflow run` 中某个科学命令返回 `invalid` 或 `error` 时，看板保存 `state=failed` 并保留已完成步骤产物，命令退出码为 `1`（便于检查并 `--resume`）。

## 6. 可选只读 MCP 任务板观察（ADR 0030）

`workflow_board` 插件默认禁用；显式启用后，Agent 可通过 `workflow_board_list` 和 `workflow_board_status` 只读查看任务进度、暂停门禁（`pause_reasons`）、制品哈希以及可选经哈希链校验的事件尾部：

```bash
dftw plugins enable workflow_board
dftw --json call workflow_board.list --params '{"workspace_id":"catalyst"}'
dftw --json call workflow_board.status --params '{"workspace_id":"catalyst","task_name":"co-relax-static","include_events":true}'
```

该插件不暴露审批理由、审阅备注、事件备注或本机绝对路径，强制遵守当前 MCP 会话启动时的冻结工作区快照，也不提供准备、审批、执行、审阅、拒绝或关联作业等任何写操作。[ADR 0030](adr/0030-readonly-mcp-workflow-board.md)
