# CLI

[← README](../README.md) · [简体中文说明](README.zh-CN.md) · [公共 API](API.md) · [MCP 接入](MCP.md) · [当前验证范围](P0_STATUS.md)

> [!NOTE]
> 本机宿主仅支持原生 Windows。CLI 在分派命令、读取配置或创建 home 前检查平台；其他操作系统以 `PLATFORM_UNSUPPORTED` 退出 2。`mcp serve` 入口失败时 stdout 保持为空，即使显式传入顶层 `--json` 也只写 stderr；普通 `--json` 命令的平台拒绝仍输出 JSON 错误对象。省略 `--home` 时依次使用 `DFTW_HOME`、`%APPDATA%\dft-workbench`、`Path.home()/AppData/Roaming/dft-workbench`。远端 Slurm 仍通过 Windows OpenSSH 使用 POSIX/Bash 脚本，不受本机平台限制影响。[ADR 0014](adr/0014-windows-host-only.md)

## 核心与工作区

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
dftw mcp serve
```

`workspace add` 是由本机受信用户执行的管理操作；Agent 不应获得任意路径注册能力。科学插件调用经 `Runtime.call` 共享实现，不在 CLI 中重复 VASP 解析逻辑。工作区工具使用 `workspace_id` 和相对路径。

独立用户工作区使用三分区布局：`inbox` 放在 `security.output_root` 之外，`runs` 和 `deliverables` 位于输出根目录内。省略 `--inbox-root` 时，inbox 使用仓库中被 Git 忽略的 `user-workspace/<id>/inbox`；指定时可选择其他本机目录，但仍须与输出根物理分离。命令形式为 `dftw workspace init --id ID [--name NAME] [--inbox-root PATH]`：

```powershell
dftw workspace init --id catalyst --name "Catalyst project" --inbox-root "D:\DFT\inbox"
dftw workspace paths catalyst
dftw workspace collect catalyst --task static-review --run-id RUN_ID
dftw workspace collect catalyst --task plots --sumo-manifest "sumo/RUN_ID/manifest.json"
```

`workspace collect` 只复制经核验的已发布结果，写入 no-replace 的 `collection_manifest.json`；`--run-id` 与 `--sumo-manifest` 必须且只能指定一个来源。路径和清单 schema 见 [DATA_SCHEMA](DATA_SCHEMA.md)，安全边界见 [SECURITY](SECURITY.md)。

冷启动诊断和 Sumo 配置引导是受信本机命令，不进入模型工具列表：

```powershell
dftw setup check
dftw setup check --component compute --profile SITE_ID
dftw setup check --component sumo
dftw setup sumo --python-executable "D:\sumo-env\Scripts\python.exe" --output-root "D:\DFT\output" --timeout-seconds 30
```

`setup check` 可在不存在或空 home 上先于 `starter init` 运行且零写入；退出码 `0` 表示就绪或允许跳过可选项，`1` 表示发现可修复问题，`2` 表示参数、平台或主配置错误。Sumo 检查使用隔离的临时配置；compute 检查在本地离线验证 SSH key，不连接站点。`setup sumo` 必须提供 `--python-executable PATH`，并可选传入 `--output-root PATH`、`--timeout-seconds INT` 或 `--no-probe`。

## VASP 读取与比较

```powershell
dftw --json call vasp.scan_workspace --params '{"workspace_id":"catalyst-project"}'
dftw --json call vasp.compare_calculations --params '{"workspace_id":"catalyst-project","calculation_paths":["calc-001","calc-002"],"purpose":"encut_convergence"}'
dftw --json call vasp.read_doscar --params '{"workspace_id":"catalyst-project","calculation_path":"calc-001","view":"total","limit":64}'
dftw --json call vasp.read_eigenval --params '{"workspace_id":"catalyst-project","calculation_path":"calc-001","view":"states","limit":64}'
dftw --json call vasp.check_stage_handoff --params '{"source_workspace_id":"catalyst-project","source_calculation_path":"relax","target_workspace_id":"catalyst-project","target_calculation_path":"static"}'
```

`vasp.check_stage_handoff` 比较松弛阶段 `CONTCAR` 与静态阶段 `POSCAR` 的受限交接证据，并报告收敛和参数差异；字节相同不证明几何等价。

`vasp.compare_calculations` 默认使用 `settings_audit`，也可请求 `encut_convergence`、`kmesh_convergence`、`lattice_scan` 或 `energy_ranking`。能量定义和扫描协议以 Schema 声明值为准。命令记录证据和限制，不执行能量排序；公开 R1 的 `energy_ranking` 在缺少 execution-bound potential identity 时保持 `unknown`。完整输出和容差见 [API](API.md) 与 [DATA_SCHEMA](DATA_SCHEMA.md)。

比较适用性要求行首 OUTCAR 运行头中的完整版本号，同时核对解析到的 XML 版本。支持精确的 `6.4.0`、`6.4.1`、`6.4.2`、`6.4.3` 和 `6.5.0`。存在无法识别的 header 时，适用性保持 `unknown`。同一目录内的版本冲突产生 `version.source_conflict`，两目录版本不同产生 `version.mismatch`。收敛扫描随即停在单点回读，跨点能量差与拟合保持空值。比较 active-U 数组还要求证明结构元素顺序与 TITEL 元数据行的对应关系，并逐个独立检查子数组。ENCUT 扫描点使用 XML 优先的比较值。能量来源只有在定义相同且末步可证明对齐时才比较。字段解释见 [API](API.md) 与 [DATA_SCHEMA](DATA_SCHEMA.md)。

## 跨目录收敛分析

对同一工作区内已有的计算目录启用 `convergence`，并指定能量阈值，单位为 meV/atom。

```powershell
dftw plugins enable convergence
dftw --json call convergence.analyze --params '{"workspace_id":"catalyst-project","calculation_paths":["cutoff-400","cutoff-450","cutoff-500","cutoff-550"],"scan_type":"encut","energy_tolerance_mev_per_atom":1}'
```

`scan_type` 还可选 `kmesh`（无偏移规则 Γ 网格）和 `lattice`（固定分数坐标的均匀晶胞缩放）。使用 `energy_quantity` 选择一种明确的能量定义。判定限于传入样本及其可比性证据，输出保留缺失值和不满足判定的原因。示例阈值由调用者按研究目标指定。见 [数据契约](DATA_SCHEMA.md#54-跨目录收敛分析)。

`lattice` 可附加 `fit_lattice: true` 请求五点局部二次拟合。拟合使用同一请求能量阈值限制最大残差，并要求唯一采样最低点两侧各有两个样本及有效的局部曲率与顶点。结果限于提交的局部能量曲线。其他扫描类型启用此参数时返回 `ARGUMENT_INVALID`。

## 电子结构分析与导出

VASP 的 `read_electronic_context`、`read_doscar`、`read_eigenval` 和 `read_procar` 提供有界原始数据页。启用可选 `electronic_structure` 后，可通过共享 Runtime 调用 DOS/PDOS、bands、带隙和 d 带中心分析。

```powershell
dftw plugins enable electronic_structure
dftw --json call electronic_structure.dos --params '{"workspace_id":"catalyst-project","calculation_path":"calc-001","energy_reference":"calculation_fermi","limit":64}'
dftw --json call electronic_structure.d_band_center --params '{"workspace_id":"catalyst-project","calculation_path":"calc-001","e_min":-6,"e_max":0,"energy_reference":"calculation_fermi"}'
dftw --json call data_export.export --params '{"workspace_id":"catalyst-project","calculation_path":"calc-001","series_name":"ionic_energy","format":"csv"}'
dftw --json call data_export.export_electronic --params '{"workspace_id":"catalyst-project","calculation_path":"calc-001","dataset":"pdos","elements":["Ga"],"orbitals":["d"],"format":"csv"}'
```

分析续页使用返回的 `dataset_id` 作为 `expected_id`。`data_export.export_electronic` 负责 CSV/JSON 和独立回读；它通过公共命令按需调用 `electronic_structure`，但后者不是 `data_export` 的硬依赖。若分析插件未启用或未能加载，导出会在 staging 前返回 `PLUGIN_DEPENDENCY_MISSING`。布局、参考能量、分页和响应预算见 [ADR 0015](adr/0015-electronic-structure-phase3.md)。

> [!IMPORTANT]
> 导出不会默认覆盖已有数据文件或 manifest。重试前检查残留产物；取消或失败不承诺已完成写入回滚。

`data_export.export` 保留既有 CSV/JSON 名称、格式和 JSON 数据正文 schema `1.0`。新 manifest 使用 schema `2.0`；validate 将缺少版本或精确为 `1.0` 的旧 manifest 作为 legacy V1 读取，拒绝未知版本。完成 staged read-back 后，通过同卷 no-replace 操作先发布数据文件、最后发布 manifest。该过程是可恢复的两文件序列，不是原子文件对：中断可能留下只有数据文件的状态和 recovery record。选择新输出路径重试前，先对现有 manifest 调用 `data_export.validate`；命令不会自动删除最终文件，也不会续跑中断的发布。路径预检可能先创建配置的 output root 和父目录。

## 新空 home 的本地 starter

> [!NOTE]
> `NEW` 必须为空或不存在；不要先对它运行 `doctor` 等会创建文件的命令。若当前 PowerShell 终端设置了 `DFTW_CONFIG`，初始化前先运行 `Remove-Item Env:DFTW_CONFIG`。不要用清理已有 home 的方式满足初始化条件。

```powershell
dftw --home NEW starter init
dftw --home NEW knowledge fetch
dftw --home NEW knowledge search "ENCUT" --limit 3
# 将 search 返回的 chunk_id 代入下条命令
dftw --home NEW knowledge read --collection starter --chunk ck_...
```

`starter init` 是受信本地管理入口，不进入模型工具列表；它拒绝 `--config`、`DFTW_CONFIG` 和非空 home。该命令导出六张自有卡片到 `output/starter/topics`，并创建 `catalog/starter.toml`、`catalog/vocabulary.toml` 和 manifest，注册 `starter` workspace，仅启用 knowledge。starter 的 fetch 只读本地卡片，不接受 URL；目标版本保持 `unknown`。构建、安装和验收边界见 [DELIVERY](DELIVERY.md)。

## 科研资料库（knowledge）

```powershell
# 状态、来源清单、入库与重建
dftw --json knowledge status
dftw --json knowledge sources
dftw --json knowledge fetch --topic convergence
dftw --json knowledge fetch --document vasp-wiki-encut
dftw --json knowledge rebuild [--incremental]
dftw --json knowledge verify
dftw knowledge unlock --reason "stale after crash" --older-than 3600
dftw knowledge tombstone --document vasp-wiki-encut --reason "superseded"
dftw knowledge tombstone --document vasp-wiki-encut --reason "restore" --restore

# 只读检索与引用
dftw --json knowledge search "ENCUT 收敛" --target-version 6.5 --limit 5
dftw --json knowledge read --collection vasp-preparation --chunk ck_...
dftw --json knowledge bench --queries "DFT-Workbench/knowledge/evaluation/queries.toml" --synthetic "10000,100000"
# 等价通用入口
dftw --json call knowledge.search --params '{"query":"ENCUT","limit":3}'
```

`knowledge fetch` 只处理配置 catalog 中已登记的来源，不接受任意 URL；完整 catalog 为 `knowledge/catalog/sources.toml`，starter catalog 为 `catalog/starter.toml`。抓取、本地文件入库、重建、撤回、校验和评测均为本地维护操作，不注册为模型工具。没有单独的 `knowledge.import` 命令。OCR 由本地配置项 `[plugins.knowledge]` 控制，包括 `ocr_enabled`、`ocr_python_executable`、`ocr_site_packages`、`ocr_model_manifest`、`ocr_dpi` 和 `ocr_max_pages`；设置步骤见 [OCR_BACKEND](../knowledge/OCR_BACKEND.md)。

`knowledge bench` 报告采用 metric v2.0。`mrr_at_k_answerable` 与 `hit_at_k_answerable` 仅以 answerable 案例为分母；`expect` 表示可替代的支持文档集合，不是标准 Recall 标注。`mrr_answerable` 是带 cutoff 说明的兼容别名；`hit_at_5_answerable` 和 deprecated Recall alias 仅在 `limit=5` 时填写，其他 cutoff 为 `null`。没有 no-answer 样本时 `no_answer_accuracy` 为 `null`。

报告以新 UUID 保存 A/N/U 分母、执行错误、查询/索引/代码身份，以及有效撤回 ID 集合的 hash 和计数；不保存撤回原因或 ID 正文。bench 在搜索前和完整报告写入前核验身份；身份改变时以 `KNOWLEDGE_INDEX_BUSY` 返回 failed 报告，报告保存失败时返回 `KNOWLEDGE_SCHEMA_INVALID`。旧 metric v1 报告不覆盖，也不与 v2 直接比较。`hit_rate` 和 `forbidden_hits`（撤回文档泄漏）仍单独报告。

维护锁不会按时间自动失效。只有确认没有维护进程时，才使用带原因和最小年龄的 `unlock` 恢复；年轻锁仍返回 `KNOWLEDGE_INDEX_BUSY`：

```powershell
dftw --home $dftwHome knowledge unlock --reason "stale after crash" --older-than 3600
```

## Slurm 计算作业

`compute` 子命令使用与 `dftw call` 相同的 Workbench home。桌面环境使用 `dftw compute settings` 填写 SSH、Slurm 和输入配置；手动维护时，使用 `dftw compute init` 创建配置模板。

| 入口 | 行为 |
|---|---|
| `dftw compute settings` | 打开本机服务器设置窗口，保存站点并运行只读预检 |
| `dftw compute init` | 在本机独占创建服务器配置模板 |
| `dftw compute check PROFILE INPUT_SET` | 经 SSH 检查站点、分区、队列、记账和输入集合 |
| `dftw call compute_jobs.prepare --params JSON` | 使用已启用的 `compute_jobs` 插件离线生成脚本和计划；`result_set=basic` 为 7 个基础文件，`dos` 增加 `DOSCAR`，`band` 增加 `EIGENVAL` 和 `PROCAR`（schema 3.0） |
| `dftw compute approve RUN_ID` | 在本机终端审阅并批准具体作业 |
| `dftw compute submit RUN_ID` | 使用已批准的计划提交 Slurm 作业 |
| `dftw compute sync RUN_ID` | 查询已知作业及回执，更新本地状态。匹配排队记录时显示原因、已等待时间和 Slurm 估时 |
| `dftw compute watch RUN_ID [RUN_ID ...] [--interval-seconds 300] [--timeout-minutes 1440] [--fetch]` | 在前台跟踪当前 home 内的 1–20 个已提交作业，分别提醒并按需取回 |
| `dftw compute fetch RUN_ID` | 取回已确认进入终态的作业结果并核验完整性 |
| `dftw compute analyze-scan RUN_ID [RUN_ID ...] --scan-type TYPE --energy-tolerance-mev-per-atom VALUE [--watch] [--report NAME]` | 分析 ENCUT、k 网格或晶格扫描。`--watch` 先跟踪和取回，`--report` 保存分析报告 |
| `dftw compute list-scan-reports [--after NAME]` | 只读列出当前输出根下保存的扫描报告 |
| `dftw compute verify-scan-report NAME [--verify-inputs]` | 离线校验已保存的扫描报告，可同时核对本机作业归档 |

`compute check` 的退出码：`0` 表示所有检查通过，`1` 表示已收到检查结果且至少一项失败，`2` 表示参数、配置、连接或响应错误。使用 `dftw --json compute check PROFILE INPUT_SET` 时，JSON 包含 `ok`、两个别名和逐项 `checks`，也可能返回标准 CLI 错误对象。详细流程见 [Slurm 作业工作流](COMPUTE_JOBS.md)。

`dftw --json compute sync RUN_ID` 在匹配到 `PENDING` 队列记录时附带 `queue`。用于回读已保存状态的 `compute_jobs.status` 仅返回账本字段。[队列字段](DATA_SCHEMA.md#vasp-作业与-slurm-观测) · [长时间排队处置](COMPUTE_JOBS.md#长时间排队)

`watch` 的轮询间隔至少为 60 秒，跟踪窗口为 1 至 10080 分钟。同一命令中的作业号必须互不相同。单作业返回一个跟踪摘要，多作业返回按参数排序的 `runs`。每个作业的查询和取回各自处理错误与重试。`outcome` 区分确认终态、窗口到期和跟踪错误。全部作业已确认终态或等到窗口到期时返回 0。有跟踪或取回错误时返回 2，Ctrl+C 返回 130。`--json` 在结束时向 stdout 写一个对象，排队提醒和重试提示实时写 stderr。[跟踪结果字段](DATA_SCHEMA.md#vasp-作业与-slurm-观测)

`analyze-scan` 接受当前 home 下 2–20 个互不相同的 Workbench 作业号。可选 `--energy-quantity` 和 `--fit-lattice`。分析返回 `convergence.analyze` 的结果，扫描点按传入顺序保留作业号。归档核验失败时退出 2 并指出对应作业。[按作业号分析](COMPUTE_JOBS.md#按作业号分析收敛扫描)

`analyze-scan --watch` 沿用 `watch` 的查询间隔和窗口。JSON 包含逐作业跟踪结果和收敛分析结果。窗口到期、作业失败或归档核验失败时，分析为空、退出码为 2。[跟踪分析结果](DATA_SCHEMA.md#vasp-作业与-slurm-观测)

`--report NAME` 可与离线分析或 `--watch` 同用。成功时将 CSV、JSON 和校验清单保存到输出根下的 `compute_jobs/scan_reports/NAME/`。文本模式将相对路径提示写入 stderr，`--json` 沿用原输出结构。保存失败时退出 2。[保存扫描报告](COMPUTE_JOBS.md#保存扫描报告)

`list-scan-reports` 按报告名排序。用顶层 `--json` 获取报告摘要、逐项问题和下一页游标。列表成功退出 0，配置、游标或集合读取失败时退出 2。[查找扫描报告](COMPUTE_JOBS.md#查找扫描报告)

`verify-scan-report` 复用保存时的报告名。加 `--verify-inputs` 会同时核对报告记录的本机作业和归档文件。使用顶层 `--json` 输出校验摘要。失败时退出 2，归档阶段还会指出失败作业的 `run_id`。[校验扫描报告](COMPUTE_JOBS.md#校验扫描报告)

## 全局选项与退出码

| 选项 | 说明 |
|---|---|
| `--home` | 覆盖 `DFTW_HOME` 和 `%APPDATA%` 下的用户目录选择 |
| `--config` | 指定 `config.toml` |
| `--json` | 输出机器可读 JSON；共享 dumper 会将非 ASCII 字符写成 `\u` 转义 |

共享 JSON dumper 的输出可按 UTF-8 解码。非 ASCII 字符会以 `\u` 转义写出，JSON 解码后字符串值不变。部分非 `--json` 命令的数据部分（例如 `dftw call` 的 `data`）也使用这一 dumper，因此对应文本的字节表示会变化；纯文本行仍由控制台编码处理。

| 退出码 | 含义 |
|---|---|
| `0` | 成功 |
| `1` | `doctor`、`compute check` 或 `setup check` 检查发现可修复问题 |
| `2` | 业务/参数错误，或 `setup check` 的参数、平台、主配置错误 |
| `130` | 用户中断 |

CLI 不实现 VASP 解析。科学插件命令经 `Runtime.call` 与 Python API/MCP 共用实现；workspace、config、starter 等受信本地管理流程不暴露为模型工具。
