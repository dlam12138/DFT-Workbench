# CLI

入口：`dftw`

本机宿主只支持原生 Windows。CLI 在分派命令、读取配置或创建 home 之前检查平台；
其他平台以 `PLATFORM_UNSUPPORTED` 退出 2。`mcp serve` 入口失败时 stdout 保持为空，
即使显式传入顶层 `--json` 也只写 stderr；普通 `--json` 命令的平台拒绝仍输出 JSON 错误对象。
省略 `--home` 时依次使用 `DFTW_HOME`、`%APPDATA%\dft-workbench`、
`Path.home()/AppData/Roaming/dft-workbench`。远端 Slurm 仍通过 Windows OpenSSH 使用
POSIX/Bash 脚本，不受本机平台限制影响。[ADR 0014](adr/0014-windows-host-only.md)

```powershell
dftw doctor
dftw plugins list
dftw plugins enable vasp
dftw plugins disable vasp

dftw workspace add --name catalyst-project --path "D:\DFT\project"
dftw workspace list
dftw workspace remove catalyst-project

dftw tools list
dftw --json call core.echo --params '{"message":"hello"}'
dftw --json call vasp.scan_workspace --params '{"workspace_id":"catalyst-project"}'
dftw --json call vasp.compare_calculations --params '{"workspace_id":"catalyst-project","calculation_paths":["calc-001","calc-002"],"purpose":"encut_convergence"}'
dftw --json call vasp.read_doscar --params '{"workspace_id":"catalyst-project","calculation_path":"calc-001","view":"total","limit":64}'
dftw --json call vasp.read_eigenval --params '{"workspace_id":"catalyst-project","calculation_path":"calc-001","view":"states","limit":64}'
dftw plugins enable electronic_structure
dftw --json call electronic_structure.dos --params '{"workspace_id":"catalyst-project","calculation_path":"calc-001","energy_reference":"calculation_fermi","limit":64}'
dftw --json call electronic_structure.d_band_center --params '{"workspace_id":"catalyst-project","calculation_path":"calc-001","e_min":-6,"e_max":0,"energy_reference":"calculation_fermi"}'
dftw --json call data_export.export --params '{"workspace_id":"catalyst-project","calculation_path":"calc-001","series_name":"ionic_energy","format":"csv"}'
dftw --json call data_export.export_electronic --params '{"workspace_id":"catalyst-project","calculation_path":"calc-001","dataset":"pdos","elements":["Ga"],"orbitals":["d"],"format":"csv"}'
dftw mcp serve
```

`data_export.export` retains the existing CSV/JSON names and never replaces an existing
data or manifest target. New schema `2.0` manifests are published last with a same-volume
no-replace operation after staged readback. This is a recoverable two-file sequence, not an
atomic pair: interruption may leave a data-only file and a recovery record. Use
`data_export.validate` on an existing manifest before choosing a new output path for a retry;
the command does not automatically remove final files or resume an interrupted publication.
Path preflight may create the configured output root and necessary parent directories before
the final files are published.

`vasp.compare_calculations` 默认只做 `settings_audit`；也可请求 `encut_convergence`、
`lattice_scan` 或 `energy_ranking`。能量定义和扫描协议取 Schema 声明值。它记录证据和
限制，不执行能量排序；公开 R1 的 `energy_ranking` 在缺少 execution-bound potential
identity 时保持 unknown。完整输出与容差规则见 [API](API.md) 和 [DATA_SCHEMA](DATA_SCHEMA.md)。

VASP 的 `read_electronic_context`, `read_doscar`, `read_eigenval` 和 `read_procar` 提供有界原始页；启用可选 `electronic_structure` 后，可调用共享 Runtime 的 DOS/PDOS、bands、带隙和 d 带中心分析。分析续页使用返回的 `dataset_id` 作为 `expected_id`。`data_export.export_electronic` 负责 CSV/JSON 与独立回读；需先启用 `electronic_structure`，但它不是 `data_export` 的硬依赖。布局、参考、页和预算见 [ADR 0015](adr/0015-electronic-structure-phase3.md)。

Comparison eligibility is version-bound: only a complete bounded numeric token from a line-start OUTCAR run header equal to `6.5.0` can activate the reviewed conditional branches; OUTCAR body references are ignored, and malformed headers or a valid-plus-unrecognized header set remain unknown. Active-U array comparison also requires a proven ordered structure-to-TITEL element mapping, and each child array is checked independently. ENCUT points use the XML-first comparison value; energy-source alignment compares only the same definition at demonstrably matching final steps. See [API](API.md) and [DATA_SCHEMA](DATA_SCHEMA.md) for the evidence fields.

## 新空 home 的本地 starter

```powershell
# NEW 必须为空或不存在；不要先用此 home 运行 doctor 等创建文件的命令
# 如设置过 DFTW_CONFIG，先在本终端 Remove-Item Env:DFTW_CONFIG
dftw --home NEW starter init
dftw --home NEW knowledge fetch
dftw --home NEW knowledge search "ENCUT" --limit 3
# 用 search 返回的 chunk_id（替换下列占位值）
dftw --home NEW knowledge read --collection starter --chunk ck_...
```

`starter init` 是本地管理入口，不进入模型工具列表；拒绝 `--config`、`DFTW_CONFIG` 及非空 home。
它导出 `output/starter/topics` 六卡、`catalog/starter.toml`、`catalog/vocabulary.toml` 和 manifest，注册 `starter` workspace，仅启用 knowledge。
其 fetch 只读本地卡，无 URL 抓取；版本 unknown。构建/安装方法与验收边界见 [DELIVERY](DELIVERY.md)。

## 科研资料库（knowledge）

```powershell
# 状态、来源清单、入库/重建
dftw --json knowledge status
dftw --json knowledge sources
dftw --json knowledge fetch --topic convergence           # 按目录抓取并增量重建
dftw --json knowledge fetch --document starter-convergence    # starter 指定单篇
dftw --json knowledge rebuild [--incremental]
dftw --json knowledge verify
dftw knowledge unlock --reason "stale after crash" --older-than 3600
dftw knowledge tombstone --document DOCUMENT_ID --reason "superseded"
dftw knowledge tombstone --document DOCUMENT_ID --reason "restore" --restore

# 只读检索（与 MCP / Python 共用同一命令）
dftw --json knowledge search "ENCUT 收敛" --target-version 6.5 --limit 5
dftw --json knowledge read --collection starter --chunk ck_...
# 使用本地 workspace 中实际准备的评测题集。
dftw --json knowledge bench --queries "evaluation/queries.toml" --synthetic "10000,100000"
# 等价通用入口
dftw --json call knowledge.search --params '{"query":"ENCUT","limit":3}'
```

`knowledge fetch` 只处理配置的 catalog 中已登记条目。starter 使用 `catalog/starter.toml`。
抓取、导入、重建、撤回、校验和压测都是本地维护命令。URL 由本地维护者在 catalog 中登记。

OCR 由 `[plugins.knowledge]` 的 `ocr_enabled`、`ocr_python_executable`、
`ocr_site_packages`、`ocr_model_manifest`、`ocr_dpi`、`ocr_max_pages` 等本地配置控制，
安装/校验步骤见 `knowledge/OCR_BACKEND.md`。`knowledge bench` 报告采用 metric v2.0：
`mrr_at_k_answerable` 与 `hit_at_k_answerable` 只以 answerable 案例为分母，`expect`
是可替代支持文档集合，不是标准 Recall 标注。`mrr_answerable` 是注明 cutoff 的兼容别名；
`hit_at_5_answerable` 和 deprecated Recall alias 仅在 `limit=5` 时填写，其他 cutoff 为
null。无 no-answer 样本时 `no_answer_accuracy` 为 null。A/N/U 分母、执行错误和查询/索引/代码
身份及有效撤回 ID 集合的 hash/计数保存在新 UUID 报告中，不保存撤回原因或 ID 正文；bench
在搜索和完整报告写入前核验身份，变化时以 `KNOWLEDGE_INDEX_BUSY` 返回 failed 报告。报告保存
失败返回 `KNOWLEDGE_SCHEMA_INVALID`。旧 metric v1 报告不覆盖，也不与 v2 直接比较。`hit_rate` 与
`forbidden_hits`（撤回文档泄漏）仍单列。

维护锁不再按时间自动失效。若确认没有维护进程，显式恢复：

```powershell
dftw knowledge unlock --reason "stale after crash" --older-than 3600
```

`unlock` 要求原因和最小年龄；年轻锁仍返回 `KNOWLEDGE_INDEX_BUSY`。

## Slurm 计算作业

`compute` 子命令使用与 `dftw call` 相同的 Workbench home。在桌面上用 `dftw compute settings` 填写 SSH、Slurm 和输入配置。手动维护时用 `dftw compute init` 生成配置模板。

| 入口 | 行为 |
|---|---|
| `dftw compute settings` | 打开本机服务器设置窗口，保存站点和运行只读预检 |
| `dftw compute init` | 在本机独占创建服务器配置模板 |
| `dftw compute check PROFILE INPUT_SET` | 通过 SSH 检查站点、分区、队列、记账及输入集合 |
| `dftw call compute_jobs.prepare --params JSON` | 使用启用的 `compute_jobs` 插件离线生成脚本及计划。`result_set=dos` 计划额外取回 `DOSCAR` |
| `dftw compute approve RUN_ID` | 在本机终端审阅并批准具体作业 |
| `dftw compute submit RUN_ID` | 使用已批准的计划提交 Slurm 作业 |
| `dftw compute sync RUN_ID` | 查询已知作业及回执，更新本地状态 |
| `dftw compute fetch RUN_ID` | 取回已确认终态的作业结果并核对完整性 |

`compute check` 使用退出码 `0` 表示全部检查通过，`1` 表示收到检查结果且至少一项失败，`2` 表示参数、配置、连接或响应错误。`--json` 放在 `compute` 前，返回 `ok`、两个别名和逐项 `checks`，也可返回标准 CLI 错误对象。[Slurm 作业工作流](COMPUTE_JOBS.md)

## 全局选项

| 选项 | 说明 |
|---|---|
| `--home` | 覆盖 `DFTW_HOME`/%APPDATA% 用户目录选择 |
| `--config` | 指定 `config.toml` |
| `--json` | 输出机器可读 JSON；共享 dumper 将非 ASCII 字符写成 `\u` 转义 |

共享 JSON dumper 的输出可按 UTF-8 解码，非 ASCII 字符以 `\u` 转义写出，JSON 解码后字符串值不变。此展示也用于部分非 `--json` 命令的数据输出（例如 `dftw call` 的 `data`），因此对应文本字节表示会变化。纯文本行仍由控制台编码处理。

## 退出码

| 码 | 含义 |
|---|---|
| `0` | 成功 |
| `1` | `doctor` 或 `compute check` 的检查未通过 |
| `2` | 业务/参数错误 |
| `130` | 用户中断 |

## 说明

CLI 不实现 VASP 解析。科学插件命令通过 `Runtime.call` 与 Python API/MCP 共用实现；workspace/config/starter 等受信本地管理流程不暴露为模型工具。

`workspace add` 需要本机受信用户执行；Agent 不应被给予任意路径注册能力。
