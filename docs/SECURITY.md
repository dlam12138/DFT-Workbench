# 安全模型

## 1. 信任边界

- 本机 CLI 是受信入口，可以注册 Workspace 和修改配置。
- MCP Client、模型和远程 Agent 是不可信输入来源。
- 原始 VASP 目录默认只读。
- 插件只能看到 `PluginContext` 暴露的 Workspace 服务，不接收任意绝对路径。
- 本机宿主支持原生 Windows、Linux 与 macOS（`win32` / `linux` / `darwin`）。入口在读取配置、创建 home 或启动 worker 前统一拒绝其他操作系统（`PLATFORM_UNSUPPORTED`）；Windows 与 POSIX 各自使用对应系统原语维持下文隔离边界，远端 POSIX/Bash Slurm 脚本与 OpenSSH 协议在三平台保持一致。[ADR 0026](adr/0026-cross-platform-local-host.md)（取代 [ADR 0014](adr/0014-windows-host-only.md)）

## 2. Workspace

```toml
schema_version = "1.0"

[workspaces.catalyst]
name = "catalyst"
path = "D:\\DFT\\catalyst"
created_at = "2026-11-08T10:00:00+00:00"
```

用户通过：

```powershell
dftw workspace add --name catalyst --path "D:\DFT\catalyst"
dftw workspace list
```

注册。Agent 只使用 `workspace_id` + 相对路径。每次读取都重新校验真实路径。

### 三分区用户工作区

`dftw workspace init` 将 `inbox` 注册为只读来源；它必须与 `security.output_root` 物理分离。`runs` 与 `deliverables` 固定建在输出根下。归档 Slurm 作业时，`workspace collect --run-id` 先在本地核验已发布计划、终态账本、结果清单及文件哈希，不发起 SSH；Sumo 收集只接受输出根内且通过 `sumo.validate` 的 manifest。文件和 `collection_manifest.json` 均使用 no-replace 发布，目标已存在时只复用字节/清单完全匹配的内容，不覆盖其他文件。[ADR 0016](adr/0016-user-workspace.md)

## 3. 路径检查顺序

1. 规范化相对读取路径后检查组件。拒绝空值、绝对路径、盘符、UNC、NUL、末尾分隔符、点路径段和设备名。允许以根目录为目标的参数可传 `.`。
2. 将 Workspace 根和候选路径解析为真实路径。
3. 默认拒绝从有效根到候选文件的路径链中的 symlink/junction。
4. 用 `commonpath` 检查真实路径在根内，避免 sibling-prefix 绕过。
5. 检查存在性、文件/目录类型、单文件大小；VASP `inspect`/`extract_series`
   对每个 P0 文件单独调用该守卫，而不是只校验计算目录。
6. 输出路径额外检查 `output_root` 和默认不覆盖。

P0 解析 vasprun.xml 的参数向量时，禁用 pymatgen 按同目录文件名搜索 INCAR 的恢复路径。无法解析的向量不能从输入文件补成 XML 报告值。INCAR 请求仍由受守卫的独立入口提供。
对 pymatgen 的未收敛提示，传入的路径对象仅在文件操作时提供已检查的路径，格式化时使用固定名称
`vasprun.xml`。保留警告类别及电子、离子收敛证据，不修改进程全局警告过滤器。

`vasp.extract_series` 对 `scf_energy`/`ionic_energy` 的 OSZICAR 元数据检查或读取遇到权限拒绝时，
返回固定消息 `FILE_UNREADABLE` 和 Runtime `event_id`，不返回 OS 异常文本、路径或 traceback。
若 OSZICAR 缺失、在打开时已消失或可读但没有记录，SCF 仍为 unknown/null，ionic energy 仍按 OUTCAR、再到 `vasprun.xml` 回退。
`inspect_calculation` 继续保留逐来源结果，可使用其他可读文件中的独立数据。

Windows 大小写、短路径/长路径与 UNC 在 `core/security.py` 中统一处理；macOS 上仅在严格祖先组件放行操作系统根级符号链接 `/tmp`、`/var`、`/etc` → `/private/*`（[ADR 0026](adr/0026-cross-platform-local-host.md)）。
Core 的相对读取路径允许正斜杠和反斜杠，会合并重复的内部分隔符，且继续拒绝末尾分隔符和点路径段。导出写入单独检查各路径段，拒绝重复分隔符。`data_export.validate` 使用守卫解析后的相对路径核对 V2 manifest 中声明的相邻文件。

## 4. 文件与目录上限

配置项：

```toml
[security]
follow_symlinks = false
max_file_size_mb = 512
max_workspace_depth = 5
max_scan_results = 500
```

- `max_workspace_depth` 限制从选定目录起算的扫描深度。请求的 `max_depth` 只能收窄范围。递归时不进入符号链接或目录联接，子目录重新经过 WorkspaceRegistry。
- 默认扫描不打开计算文件。显式[归档指纹](adr/0024-archive-fingerprints.md)仅为含非空运行输出的目录读取实际存在的七种规范 P0 文件，逐文件检查注册路径与大小。拒绝硬链接、重解析点和非普通候选项，不打开 POTCAR、波函数、电荷或其他文件。文件名与长度也进入组摘要，摘要可关联内容相同的目录。
- 每次指纹调用按返回路径顺序最多读 512 MiB，分块至多 1 MiB。预算不足时整组跳过，读取后复查失败仍计入用量。比较文件设备、文件号、长度、修改时间和文件集合，并核对句柄身份。这些检查不能提供跨文件原子快照，也无法保证发现恶意替换后还原。宜扫描写入已经停止的归档。
- `max_scan_results` 防止一次扫描返回过多目录。
- `max_file_size_mb` 在读取前检查；旧 P0 读取器的实际流式边界按其各自契约记录。Phase 3 PR 1 DOSCAR/EIGENVAL/PROCAR 使用二进制 `readline(16384+1)`、单行 16 KiB、每文件 2,000,000 行、最多 2,000,000 个规范记录/视图和每顶层调用 32,000,000 个数值；唯一输入总计最多 512 MiB。ions/NEDOS/k/bands 在分配前分别限制为 4096/200,000/50,000/8192，临时稀疏索引不超过 32 MiB。
- 原生电子读取器仅以固定 basename 逐个调用 WorkspaceRegistry 守卫。上下文 summary 窄读 POSCAR、INCAR、KPOINTS、OUTCAR 与必要的 vasprun.xml 元数据，DOSCAR/EIGENVAL/PROCAR reader 还会读取允许的 INCAR 请求及存在的 OUTCAR/vasprun.xml 执行参数。这三个原生文件的数值视图要求 OUTCAR 或 XML 实际报告 ISPIN。只有 INCAR 请求或 EIGENVAL 文件头时，summary 可返回独立的请求、执行与文件观察。所有实际读取的证据文件均加入 `source_files` 和 `dataset_id`。该入口不枚举计算目录，不打开、读取、散列或搜索 POTCAR、WAVECAR、CHG、CHGCAR、LOCPOT，也不调用可能检查 POTCAR 的 `VaspService.inspect`。
- 原生电子读取器流式检查完整 `vasprun.xml` 的语法和文件身份，拒绝 DTD、实体声明和外部引用。每个 XML 最多 64 层、200 万个已知电子数组行元素和 100 万个其他元素。选取的证据文本每项最多 4,096 个字符，XML 计入单文件和顶层调用的字节预算。[XML 数组限额](adr/0015-electronic-structure-phase3.md#电子数组限额)
- `spinor_projections` 仅打开工作区守卫解析的 `vasprun.xml`，逐页校验完整四组投影和文件身份。投影数值计入每次调用的数值预算，内存仅保留本页投影记录。续页由完整文件 SHA-256 绑定。[受支持布局](adr/0015-electronic-structure-phase3.md#spinor-轨道投影)
- `electronic_structure` 只消费上述 VASP 公共只读页及其受限上下文；不自行访问文件或网络，不静态 import VASP 私有模块。跨计算参考与分析页继续继承 reader 的 workspace guard、源身份和调用期缓存边界。电子收敛为 `not_converged/unknown` 或 MD 预测本征值会阻断可信带隙/d-band-center 结论；raw pages 保持只读可用。
- 电子分析/导出预算独立限制输出：最多 50,000 行、数据文件 ≤`min(16 MiB, max_file_size_bytes)`、manifest ≤`min(192 KiB, max_file_size_bytes)`；`band_gap` 最终标量响应也 ≤192 KiB。输入续页、输出行、manifest 元数据和磁盘 validate 均在扩展/读取前检查限额。
- `vasp.check_stage_handoff` 仅按固定 basename allowlist 读取 CONTCAR、POSCAR、INCAR、KPOINTS、OUTCAR、OSZICAR 与 vasprun.xml，每个文件继续受 WorkspaceRegistry 的单文件大小限制；不会读取 POTCAR、WAVECAR、CHG、CHGCAR 或其他大文件。字节相同只证明文件内容相同，不证明结构等价。
- Slurm `result_set=band` 的九文件集合为七个基础文件加 EIGENVAL、PROCAR。取回仍受每文件 512 MiB 限制和站点配置的总量上限约束；模型不能扩展文件名集合。

### 只读 PWSCF 文本

`qe` 对已登记工作区中的相对目录和[固定名称](API.md#quantum-espresso)走 `WorkspaceRegistry`。
仅打开所选文件。核对打开前、句柄读取前后、关闭后的常规文件身份、大小和修改时间，
重新核对工作区解析结果并对完整字节计算 SHA256。没有目录搜索、旁读 XML 或输入、赝势访问、
外部进程、网络或输出写入。正文、路径标题和异常文本不进入结果和日志。文件检查不提供对抗恶意
并发写者的原子快照，请使用稳定归档。

文件上限为配置与 64 MiB 的较小值，最多 200 万行，每行含换行最多 16 KiB。
限 4096 个原子、8192 轮、65536 个电子步、131072 条总力位点记录。每轮最多六组已知分解项。
页最多 256 条，响应限制 192 KiB，超限按整行缩页。只按需构造选中页的 SCF 行。

### 只读静态能量审计

`vasp.read_vibrations` 只打开已注册工作区内的固定 OUTCAR。单次读取上限为配置限额与 128 MiB 中较小者，
每行最多 16 KiB，最多 200 万行、1024 个原子、3072 个模式。仅回传有界数值与固定诊断，
无标题、原始文本或逐原子特征向量。每页最多 192 KiB。调用内复用的紧凑模式表检查文件身份，
跨调用按完整 SHA-256 和选择重新验证。缓存和续页均隔离默认质量假设。仅从 OUTCAR 提取受限的质量数值和每种原子计数，不访问 POTCAR，不返回势头原文。热力学插件不读取工作区文件。

`vasp.audit_static_terms` 逐文件使用阶段交接的固定七文件守卫，不探查或散列 POTCAR、
WAVECAR、CHG、CHGCAR、LOCPOT。每次 2–8 个同工作区的不同目录，按配置限单文件，
总输入不超过 256 MiB。静态输入限直接、单链接的普通文件。在解析第一项前记录整组文件与 SHA-256，
逐项复核，全部解析后再检查白名单文件的增删、身份、大小、修改时间和内容摘要。
这些检查能发现读取期间持续存在的差异，不能提供跨文件的原子快照。静态 XML 禁用错误截断恢复。
按元素匹配重复结构的搜索共用 250,000 次工作预算，耗尽后保留缺证据状态。
只发布受限的参数、结构和数值摘要，XML 参数回显仅在内部比较。静态审计与催化结果各限 192 KiB。
`catalysis` 仅调用公开审计，不访问源文件，也不接受外部传入的能量或可比性结论。

### 只读结构分析

`vasp.read_structure` 经目录与逐文件守卫只打开指定的 POSCAR 或 CONTCAR。每文件最多
min(2 MiB, 配置上限)、16,384 行、每行 16 KiB、4,096 个位点。完整文件参与散列。
支持单一非零缩放因子、单行计数、Direct 或 Cartesian、可选的三个大写 T/F 标记。
几何解析排除标题和末尾速度块，不搜索 POTCAR。没有可靠标签时拒绝分析。

XDATCAR 通过相同的固定文件守卫。限制为 min(64 MiB, 配置上限)、每行 16 KiB、200 万行、
4096 位点、16384 帧和 512000 条原子位置。坐标用连续双精度数组存储，按需生成最多 128 位点的块。
调用内检查源身份并复用数组，跨调用重新读完整文件，元数据与全部结果页使用完整 SHA-256 绑定。
不返回标题，不尝试发现配套文件。轨迹几何最多处理 131072 条选中位置，全部帧共用镜像枚举预算。
显式多段重启衔接（[ADR 0034](adr/0034-trajectory-restart-linking-and-exchange-verification.md)）接受 2–16 个互异目录，所有分段共享同一镜像预算与合计位置上限（512,000 原始位置 / 131,072 选中位置），不自动扫描目录且绝不推断时间或扩散。
`check_site_exchange=true` 沿用每步单元素 128 位点与 32,768 对平方和限制（`site_match_limit`），另限制全轨迹总对数评估 ≤ 131,072（`site_exchange_limit`）。

`vasp.read_ionic_frames` 经相同的固定单文件守卫只读取选定目录的 `OUTCAR`（见 [ADR 0027](adr/0027-vasp-mlip-extxyz-export.md)）。
限制为 `min(128 MiB, 配置上限)`、每行 16 KiB、200 万行、4096 位点、16384 帧和 512000 条原子-步记录。
笛卡尔坐标与受力按连续双精度数组存储，`include_sites=true` 时按最多 128 位点分块输出并受 192 KiB 页字节上限约束。
拒绝多运行拼接（`frames_multiple_runs`）；绝不访问或散列 `POTCAR`、`WAVECAR`、`CHGCAR`、`CHG` 或其他伴随文件。

ACF.dat 经固定文件守卫读取，限制为 min(4 MiB, 配置上限)、每行 16 KiB、8192 行和 4096 位点。
只接受指定列和汇总项，拒绝未知尾部、缺列、非有限值及精度丢失。禁止访问相邻密度文件、
POTCAR 和外部 Bader 可执行程序。匹配仅使用同目录 ACF.dat 和显式选定的结构页。
坐标候选最多核对 100 万对，另共用周期镜像搜索预算。

`structure_analysis` 只消费上述公开结构、轨迹和 Bader 页。单个结构最多取 64 页，核对来源、布局、位点连续性和总量。
晶格和分数坐标各分量的绝对值须 ≤ 10⁶，拒绝近奇异晶胞。一次几何搜索至多检查 100 万个候选镜像，
近邻最多 16,384 条。分页响应上限为 192 KiB，续页绑定参数、命令、布局和来源，MCP 完整帧另受传输限制。
可选 `check_site_order` 在创建距离矩阵前检查每种元素至多 128 个位点，所有元素的位点数平方之和
不超过 32,768。逐元素求解，沿用当次最短镜像搜索的剩余预算。超限返回
`CALCULATION_INVALID/site_match_limit` 或 `CALCULATION_INVALID/image_limit`，不返回部分配对。
所有几何工具均不写文件、不连接网络。

## 5. 输出

- 输出根默认 `DFTW_HOME/output`，与源目录分离。
- 本地可信配置加载时将 `security.output_root` 解析为有效根。配置里的目录联接可解析到实际目标，模型传入的导出和验证路径继续受有效根、路径链和文件守卫约束。
- `data_export` 路径预检可创建 output_root 和需要的父目录；预检期间不创建最终数据或 manifest 文件。
- 默认拒绝覆盖；写文件前再次检查真实路径。
- P0 `data_export` 在隔离 staging 中写 CSV/JSON 与严格 V2 manifest，flush/fsync/close
  后回读数值；通过同卷 hard-link no-replace 先发布数据、再发布 manifest。manifest 是
  commit 点，两个文件之间不具备原子性；最终文件失败后不自动删除，恢复线索只在
  recovery JSONL 中，不提供自动 resume/overwrite。
- 三种 `data_export` 导出都只能写在 `security.output_root` 内，发布前检查规范目标及已登记工作区中的祖先链，拒绝落入
  原始计算目录，覆盖只有 OSZICAR、ACF.dat 或任一[固定 PWSCF 输出名](API.md#quantum-espresso)
  的目录及链接/联接别名。检查只用名称，不读取标记内容。位于原始计算目录之外的派生兄弟目录仍可用。
  检查在创建父目录和 staging 前执行。电子导出从可选分析插件取数，分析插件不可用时在 staging 前失败。电子数据使用相同
  no-replace 发布协议和独立严格 V2 校验；validate 只打开 manifest 一次，在该句柄上 fstat
  文件类型和全局大小，并分块读入有界缓冲。超 192 KiB 时，对同一缓冲做有界流式 JSON 扫描，
  拒绝重复键并按顶层 dataset_kind 分类；json.loads 也解析同一缓冲。读取前后校验文件身份和
  大小，增长超限立即拒绝。旧 P0/V1/V2 清单继续受全局限额约束。V1 目标文件的哈希也按全局限额读取，超限目标会令验证失败。
  V2 的相邻数据文件同样先检查限额，在一次有界读取上同时计算哈希和解析表格，解析后复查路径和文件身份。
  P0 发布也在写入每个暂存文件前核对全局大小限制。超限返回 `FILE_TOO_LARGE`，不发布最终文件。
- 科学表导出只允许从固定工具页投影受限标量列。来源必须符合相同计算目录、固定角色和选择。
  同一次调用内复用解析结果时仍解析当前路径、核对文件身份。暂存前和发布前重新核对来源摘要。三个导出入口均按已声明字节数与配置大小取小值，额外最多读一个字节探测增长，并核对句柄身份和最终路径。
  清单禁止重复键以及溢出或下溢到零的非零浮点数。表内摘要能发现文件之间的意外偏差，
  无法防止同时伪造两份自洽的文件。独立回读不重新打开原始工作区。
  [行数、文件和字段范围](DATA_SCHEMA.md#科学数据表)
- 不允许插件写回原始计算目录。

### 冷启动 Setup 检查

`dftw setup check` 可在不存在或空 home 上运行并保持零写入，包括不创建配置或 home 文件。返回结果只包含固定检查 ID、组件、状态、原因码和建议操作码，不含本机路径、密钥内容、配置值或异常文本。compute 预检使用本地 `ssh-keygen -F` 检查 known_hosts 条目，不建立 SSH 连接、不联络站点；Sumo 后端探测在独立临时 home/config 中执行。`dftw setup sumo` 是明确的受信配置写入命令，不属于只读检查。

## 6. POTCAR / 大文件 / 隐私

- POTCAR 只提取 `TITEL`、`ENMAX` 等元数据。
- 不复制 POTCAR 正文，不把内容放入日志、模型上下文或 Git。
- OUTCAR 警告和错误归入固定诊断文案。模型工具和导出清单只收到归类后的文案。
- WAVECAR、CHGCAR、LOCPOT 等大文件默认不读取。
- Phase 3 PR 1 的电子读取器也不读取或散列 WAVECAR、CHG、CHGCAR、LOCPOT；其固定 allowlist 还排除 POTCAR。原生解析失败不会转交 Sumo/Pymatgen 自动发现伴随文件。
- Phase 3 的电子分析仅返回从受限读者得到的派生数值及引用身份；电子 CSV/JSON 不包含任意原始文件正文。禁止把页数据、谱值、路径或异常文本写入审计日志。
- 原始计算目录不上传云端。
- 日志只记录命令、状态、耗时、错误码，不记录参数值或文件正文。

## 7. 审计

`DFTW_HOME/logs/workbench.jsonl` 记录：

```json
{"ts":"2026-11-16T11:00:00.000+00:00","event":"command","phase":"result","command":"vasp.inspect_calculation","plugin":"vasp","status":"error","duration_ms":12,"error_code":"INTERNAL_ERROR","exception_category":"unexpected","event_id":"0123456789abcdef0123456789abcdef"}
```

底层 sink 仅接受固定事件/阶段、运行时命令注册表中的内置命令与插件、稳定状态/错误码、非负耗时、服务生成的随机 `event_id` 和固定异常类别。未知命令写作 `unregistered`；未知字段或非法值整条拒绝。插件初始化失败保留 `PLUGIN_INIT_FAILED` 和 `event_id`，并回滚该插件已注册的命令/工具。`PluginContext.log()` 的自由文本不落盘，只产生 `plugin_diagnostic_omitted`；内置加载事件使用固定事件码。日志不可写时静默放弃，不改变业务结果，也不回退到 stdout/stderr。错误信封的 `details.event_id` 可与日志关联；异常消息、参数、正文、路径、类名和 traceback 不写入审计日志。

历史日志不会由此修复或迁移，可能仍含旧实现留下的 traceback。不能把新事件安全性外推到历史行，参见 §11。

## 8. 知识库边界（2026-11-10）

- 模型可用入口只有 `knowledge.search` / `knowledge.read`，声明为 `read_only=true`，
  参数在 `tools.toml` 中唯一声明：查询串、集合、主题、来源类型、目标版本、分页游标、
  `chunk_id` 与有界 `offset`/`max_chars`。没有 URL、SQL、正则、路径、脚本或代码参数。
- 抓取只发生在本地维护命令中，且只读取本机配置的 catalog 已登记的条目，完整来源目录为 `knowledge/catalog/sources.toml`。目录文件属于仓库内容，模型不能新增条目或集合。
- 所有写入都经过 `security.output_root` 守卫；规范化路径、快照、SQLite、job 与报告
  都位于 `output_root/knowledge`，默认被 Git 忽略。原始 VASP 目录只读，不写回。
- 本地私有教程/案例以 `access=local_private`、`redistribution=local_only` 记录；
  search 结果带“不得再分发”警告。模型拿到受限段落与来源引用（可含登记的本地来源定位），不能据此访问任意路径。
- 不读取或索引 POTCAR 正文、WAVECAR、CHG/CHGCAR；来源目录只登记页面/论坛回复/文档。
- 维护写入是单写者：锁文件在 `output_root/knowledge/state/writer.lock`，只有持有锁的
  线程可重入；同进程其他线程和第二个进程都返回 `KNOWLEDGE_INDEX_BUSY`。锁不会按年龄
  自动失效，长任务不会被抢；仅提供显式 `knowledge unlock --reason --older-than` 恢复。
  构建使用 WAL，发布前 checkpoint 并切换回 rollback journal，已发布的 generation 文件
  不被重命名或覆盖。
- 本地 `knowledge.verify` 只读打开已发布的 SQLite。FTS5 的完整性检查需要执行 INSERT，因而在输出根下 `knowledge/staging/verify-*` 的私有副本运行，结束时清除副本。按索引修订限定原件与规范化文件路径，拒绝链接、目录联接和超出 `security.max_file_size_mb` 的单个受检材料文件。报告不含正文或底层异常。核验不解除当前目录和 tombstone 的禁读状态。
- `knowledge` 插件的 `plugin.toml` 声明 `network=true`，仅用于本地维护抓取；MCP 查询
  路径不联网。禁用插件后两个工具同时从 `tools/list` 消失。
- OCR 是固定 worker：父进程渲染页面后，把图片路径交给配置的本地解释器；worker 只加载
  `ocr_site_packages` 中的本地模型，不读 URL、不执行输入文本、不写文件。模型清单哈希
  记录在 `knowledge/catalog/ocr-model.json` 并计入修订身份；缺少后端/模型/超时均为稳定
  错误或明确警告，不静默跳过扫描页。
- 渲染页面保存在 `output_root/knowledge/reports/ocr-pages/`，属于忽略的本地运行数据；
  私有 PDF 与 OCR 文本不再分发，OCR 结果不会被标为官方或 verified。
- 可选 MinerU PDF 后端（`pdf_backend="mineru"`）只在本机维护命令中运行：父进程把源 PDF
  复制到 `output_root/knowledge/staging/mineru/job-<uuid>/` 并校验大小/SHA256，用可信配置
  的绝对隔离解释器 `-I -B` 启动固定 `mineru_worker.py`。创建或配置进程隔离作业失败时，
  本次调用在启动子进程前结束并报告后端不可用。stdin 只接收一个受限 JSON；子进程只
  写私有 `result.json`（父进程在 `Popen` 前独占创建），stdout/stderr 丢弃，超时回收整个
  作业树并删除作业目录。环境是 allowlist：清除继承的 `MINERU*`、远程 API key、代理和
  Python 启动变量，固定 local/ONNX/CPU/telemetry-off、离线缓存、单处理窗口与线程数；
  worker 在私有 home 写最小 `mineru-config.yaml` 并设 `MINERU_CONFIG`，不读取用户配置。
  模型只从 `mineru_model_dir` 的固定 13 个 payload 读取，存在性/常规文件/大小/SHA256
  必须与可信 `mineru_model_manifest` 一致，额外 payload 拒绝；`.cache`、`.locks` 与
  `<model.base_dir>/.derived/ocr-rec` 可增长但不进入身份，派生 OCR cache 由上游在文件锁下
  校验并原子重建，是缓存而非可信输入。上游异常、路径、stdout/stderr 及图片/HTML 资产
  路径都不进入结果或日志，失败只返回固定错误/原因码。
- MinerU 不新增模型工具、URL、模型下载或远程服务入口；`mineru_model_manifest` 由本机
  固定 probe 生成并人工审核，适配器不写。该分支没有旧 OCR 回退：模型缺失/篡改时保留
  原生文本并明确标为 partial，全扫描 PDF 失败而不产生空文档；失败不替换已发布修订、
  `current`/`active` 或历史引用。
- 当前目录撤回/缺失与持久 tombstone 在每次 search/read 时即时 deny，包含旧 generation 和历史 fallback；不依赖重建成功。撤回先持久化 deny，恢复先在 deny 中发布候选，再解除 deny，任何失败继续禁读。历史引用不替换成其他段落。
- 历史 citation/来源/适用性从 immutable manifest 读取，当前管理属性在 catalog_metadata 单列。target 查询任一侧明确不兼容即排除；unknown 不升级。
- 新空 home 的 starter init 只导出自有六卡/词表/纯本地 catalog，不注册模型维护工具，不覆盖已有配置、不自动联网。包资源和私有资产排除见 [DELIVERY](DELIVERY.md)。

## 9. 已知边界

- Phase 0 不支持第三方插件动态加载。
- 符号链接/junction 测试在无权限的 Windows 主机上可能 skip；Windows 有权限主机及 Linux/macOS 原生测试覆盖真实符号链接拒读与 no-replace 检查。
  非 Windows/Linux/macOS 的不受支持宿主在读取配置或创建 home 前被拒绝（见 `test_config.py`）。
- MCP 已实现 UTF-8 完整帧字节上限、单在途工具限制、服务端硬截止与独立 worker 进程树回收；
  2026-11-13 的 Windows 测试覆盖超限、取消、EOF、服务端死亡和启动竞争，并完成限定路径的
  DSH bridge / Codex app-server 宿主验证。具体证据及取消/重连差异见 [MCP 当前验证边界](MCP.md)；
  不等同完整聊天 UI、任意压力负载或完整 Windows ACL 安全验收，已完成副作用不承诺回滚。

## 10. Sumo 3 operation worker

- 每个主输入和逐项 companion 都通过 WorkspaceRegistry 单独解析、分类、大小检查、身份检查与 SHA256。服务按精确 basename 查找可选 companion；不把原始 calculation 目录交给 Sumo 作 cwd。
- 每个 run 都是新建目录，所有文件复制到 run 内 `.inputs` 快照后才调用固定 `worker.py`；计算文件保持只读。`BSVasprun`、`Vasprun`、`Poscar` 可能执行的 POTCAR 自动发现被隔离快照中缺少 POTCAR 的结构阻断。POTCAR、WAVECAR、CHG/CHGCAR、LOCPOT 一律拒绝。
- 可见参数来自 `tools.toml` 固定 schema。调用模型不能指定任意 Python/CLI/模块、输出目录/prefix、Matplotlib 对象、文件样式、网络资源或外部 JSON object loader。路径型 sidecar 都使用 WorkspaceRegistry；所有上游 cwd 和写入目标属于当前新 run。
- XML gzip、文件数量/大小、解压体积、数值表行数、JSON/YAML 深度与节点数、HDF5 dataset/外部链接、图尺寸/DPI、绘图 artist 数与输出大小均有界。YAML 使用安全解析并拒绝 aliases/anchors/MSON 标签；JSON overlay 只允许固定 Pymatgen MSON class 列表；HDF5 拒绝 external/soft link、external storage 与 virtual dataset。
- Questaal、CASTEP 与 split VASP 的隐式文件通过已知精确名称收集，不运行用户目录脚本。VASP `KPOINTS_OPT` 使用 XML 同目录的精确名称，独立路径的轨道权重来自同一 XML 快照。压缩配套文件与 Questaal 压缩 DOS 都只在快照中解压。kgen 固定 `make_folders=false`，产物只写入输出 run。
- Worker stdout/stderr 不回传；错误结果只包含固定错误码/原因码。请求读取/解析或 `.result.json` 落盘失败时 worker 静默非零退出，父调用通常以固定 `PLOT_BACKEND_FAILED` 失败并写入关联审计事件；worker 不输出异常文本/路径，结果仍以独占创建避免覆盖。若 `.result.json` 被持久目录阻挡，父级清理该路径会失败，Runtime 将返回固定 `INTERNAL_ERROR` 和 `event_id`；清理不会删除该阻挡对象。`sumo.capabilities` 的 probe 加载、调用或序列化故障输出固定安全诊断。Worker 与父级只接受自有固定错误/原因码；未知第三方异常和伪造结果映射为固定失败。manifest 记录 source/output hashes 与后端版本。`verified`、`numeric_readback`、`scientific_status`、`visual_reviewed` 的语义独立；数值文件完整并不表示科学或视觉接受。

当前实现/验证矩阵唯一在 [P0_STATUS](P0_STATUS.md)；阶段 3 构建/干净安装结果不能从阶段 2 宿主验收推断。

Sumo 接手修复补充：gzip 的压缩总量和展开总量分别计费，快照展开按块再次限额。Questaal init 明确 `preprocessor=False`；需要 rdfile 的语法拒绝，PATH 不会启用外部程序。逐 operation validator 重解析必需图片容器、科学坐标/属性、电子源序列和分析/k 点结构；已存的 verified/numeric_readback 布尔值不参与证明。外部光学 gap XML 经过同一 Registry/快照流程，不将原路径交给上游自动发现。

## 11. 2026-11-14 文档审计标注的实现边界

历史审计标注：在 2026-11-16 F04 修复前，`Runtime.call` 与 `PluginManager.load_all` 的意外异常分支调用 `traceback.format_exc`，再交给只截短到 500 字符的 `AuditLogger.plugin_event`。该旧实现偏差不是日志禁令的例外授权，截短也不等于脱敏。

2026-11-16 F04 实施后，新审计事件使用 §7 的结构化允许字段；Runtime 和插件初始化错误只记录稳定错误码、固定异常类别及随机 `event_id`，不记录 traceback、异常文本或输入值。未知 command/tool 与未知参数 key 不在诊断字段中回显。MCP 入站非法 UTF-8、超限、语法无效 JSON、递归过深帧，以及超出解释器整数解析位数上限的长整数字面量，均在解析边界有界拒绝并关闭连接，不回显请求正文；预期拒绝不会让 SDK 的任务组把原始 traceback 打到 stderr。历史日志不清理、不改写。实施测试和原始输出证据保存在 `output/p0-trust-20261116/F04/lody-coder/`；该记录不表示旧日志或未执行的平台已验收。

2026-11-17 F04 复核补修收紧了审计时间戳为服务生成的 UTC 毫秒格式，并为 Sumo probe 和 worker 错误原因码加入固定允许列表。共享 JSON dumper 对非 ASCII 的 `\u` 展示也用于部分默认 CLI 数据输出；解析后值不变，相关字节表示见 [CLI](CLI.md) 与 [API](API.md)。

截至 2026-11-16 的历史实现中，`data_export` 在写前检查后仍使用普通文件写入。F03 增加 `manifest-last-no-replace-v1`，在 `security.output_root` 下分别以同卷 hard link 发布数据和 manifest。发布拒绝已占用的目标及写入路径中的大小写别名、符号链接和目录联接。若竞争者在预检后占用目标，发布保留已有文件并返回失败。缺少 hard-link 能力或遇到 sharing violation 时返回失败并保留现有最终文件。此协议适用于 `data_export`。已验证范围限本地 Windows NTFS 上的合成与隔离数据；双文件提交窗口、断电、网络文件系统、跨卷和完整 TOCTOU/ACL 边界见 [ADR 0012](adr/0012-data-export-publication.md) 与 [P0_STATUS](P0_STATUS.md)。

原生插件是受信包内 Python 代码，Manifest 的 permissions 未构成逐调用强制权限沙箱。现有 owner/Schema/Workspace 测试覆盖特定边界；新增静态 import 示例也只能检查可见 import，不能覆盖动态加载或任意 Python I/O。CI 与完整 ACL 验证状态继续以 P0_STATUS 为准。

## 12. Slurm over SSH 作业

- `compute_jobs` 的模型命令接受登记的站点和输入别名、有界资源字段、固定取回集合选项以及本地 `run_id`。模型可读配置摘要与本地状态，并在 `security.output_root` 生成待审阅脚本。配置、SSH 认证及网络操作通过受信本机入口管理。
- 服务器设置窗口在本机打开。它保存 `compute.toml` 中的站点字段和 SSH 文件路径。保存使用 Windows `msvcrt.LK_NBLCK` 与 POSIX `fcntl.flock(..., LOCK_EX | LOCK_NB)` 保护读改写，并核对 revision 以检测外部修改，不静默覆盖。用户点击预检后才发起 SSH，预检绑定窗口已载入的保存版本。
- `dftw compute check` 根据已登记站点别名使用相同的 SSH 认证和超时限制，执行固定的只读路径、权限和调度查询。提供输入集合别名时，才额外检查对应路径与文件元数据。结果包含别名和逐项状态，远端诊断及查询内容不进入结果。
- 用户用本机交互批准指定计划。批准绑定当前脚本和配置摘要，提交按本地作业号原子认领。SSH 回执缺失时，只查询已有回执并保留根据站点核对的机会。同一 OS 账号下可执行任意命令的进程属于受信本机边界。
- `dftw compute sync` 按保存的回执限定集群和作业号，同时匹配账号和完整作业名。排队摘要限于预置原因码和可解析的 UTC 时间，节点明细在站端过滤。默认 `accounting_mode="sacct"` 下确认终态必须匹配 `sacct` 的主作业记录且拒绝 `scontrol`/`marker` 来源；显式配置 `accounting_mode="scontrol_marker"` 时（[ADR 0031](adr/0031-slurm-site-runtime-adaptation.md)），远端优先查询 `scontrol --local`（或 `--cluster=<cluster>`）并严格匹配 `UserId`/`JobName` 且校验可能存在的 `dftw.exit`（拒绝符号链接、超长、身份不符及与 `COMPLETED 0:0` 矛盾的标记），记录已过 `MinJobAge` 清除后仅采信格式与身份完全匹配的 `DFTW-SLURM-EXIT-1` 标记，无标记时保持 `unknown`。`env_setup_script` 经严格远端路径校验且绝不进入 `public_profile` 或 `slurm_preview` 清单；预检在调用 `env_setup_script` 探测 `mpirun` 前拒绝符号链接。 [队列字段](DATA_SCHEMA.md#vasp-作业与-slurm-观测)
- `dftw compute watch` 在受信本机 CLI 内按间隔复用 `sync`。一批最多包含 20 个显式指定的 Workbench 作业号，CLI 在查询前检查作业号格式和重复项，并依序处理。每个作业的自动取回沿用各自的终态、计划、回执和批准校验。等待 SSH 客户端期间按 Ctrl+C 会触发本机进程清理。[作业跟踪](COMPUTE_JOBS.md#长时间排队)
- `dftw compute analyze-scan` 在受信本机入口先检查归档目录是否在已配置的 `allowed_roots` 内，再核对已发布结果及终态账本。清单的 Slurm 状态和退出码须与账本一致。分析只使用清单内的基础文件，复制前检查逐文件大小和链接。在 `security.output_root/compute_jobs/staging` 下重新校验复制字节的大小及 SHA-256，再交给本次调用的只读工作区。工作区快照在内存中维护，临时输入目录在命令退出前清理。原归档、账本和持久工作区登记保持只读。[归档分析](COMPUTE_JOBS.md#按作业号分析收敛扫描)
- 显式使用 `analyze-scan --watch` 时，在全部作业号、分析参数和目录范围校验后，才调用批量 `watch --fetch` 的本机查询与取回流程。账本观测和归档按原取回规则保存。科学分析阶段重新核验整组归档与成功终态。[跟踪后分析](COMPUTE_JOBS.md#按作业号分析收敛扫描)
- `analyze-scan --report NAME` 在跟踪前核对单层目录名、链接链及目标是否已存在。报告在独占暂存目录写入并回读，发布前复核路径，使用 `rename_directory_no_replace`（Windows 同卷 `os.rename`、Linux `renameat2(RENAME_NOREPLACE)`、macOS `renamex_np(RENAME_EXCL)`）将完整目录原子发布到 `security.output_root/compute_jobs/scan_reports`，绝不替换已存在的空目录或非空目录。清单使用归档相对路径及已核验的文件摘要。[保存扫描报告](COMPUTE_JOBS.md#保存扫描报告)
- `compute list-scan-reports` 在同一固定集合中只读枚举最多 10,000 个直接子项，完成枚举和分页后才打开本页清单。它检查路径链和三个固定成员的类型，每份清单受 64 KiB 和 `security.max_file_size_bytes` 中的较低值约束。输出限于安全报告名、固定摘要字段和错误码。大小与摘要校验由 `verify-scan-report` 执行。[查找扫描报告](COMPUTE_JOBS.md#查找扫描报告)
- `compute verify-scan-report NAME` 按同一报告名规则，就地只读打开报告目录中的三个固定普通文件。检查路径链及读取预算，并以读取的同一批字节核对大小、SHA-256 和内容关系。显式加 `--verify-inputs` 时，报告校验通过后按已验证的 `run_id` 和 `allowed_roots` 检查固定归档路径，复用本机只读计划、批准、账本及结果校验。清单中的归档路径只作数据核对。校验结果对应本次逐项读取。[校验扫描报告](COMPUTE_JOBS.md#校验扫描报告)
- SSH 客户端使用经核验的主机密钥、批处理身份验证和固定命令。服务器已准备的输入与派生运行目录分离，势文件使用站点已有引用。本机只为已通过批准绑定校验的计划取回其固定清单。DOS 计划仅额外允许 `DOSCAR`，结果文件经大小与哈希核验，下载到独占 staging 后以同卷 `os.rename` no-replace 发布到输出根；不保留逐文件或 manifest-last 后备。SSH 原始输出和凭据留在各自的本机/站点边界。[配置与操作](COMPUTE_JOBS.md) · [OpenSSH 配置手册](https://man.openbsd.org/ssh_config.5)

## 13. 确定性科研工序与统一审批闸（Policy Seam）

- `src/dft_workbench/workflows/` 与 `dftw workflow` 属于受信本机入口，**不注册为 MCP 模型工具**，也不新增内置插件；所有科学计算与导出继续经 `Runtime.call` 执行并受既有 `WorkspaceRegistry` 与 `output_root` 守卫约束。
- 看板文件（`workflow_state.json`、`events.jsonl`、`recipe/`）限定在 `user-workspace/<workspace_id>/runs/<task>/`，写入受 `workspace_registry_lock`、`output_root` 边界、链接拒绝、Windows 目录句柄/POSIX `dir_fd` 锚定与 `no-replace` 发布保护；任务名严格限制单段且拦截保留设备名。
- `logs/workbench.jsonl` 保持脱敏固定字段审计日志不变，不写入审批理由、审阅备注或路径；科研任务看板的 `events.jsonl` 单独保存在派生任务目录内并通过 `prev_event_sha256` 哈希链检测篡改。
- `workflows/policy.py` 强制审批与判断工位跃迁仅限 `trusted_local_human` 且强绑定冻结 `spec_sha256` / `manifest_sha256`。`dftw workflow approve` 在非交互 stdin 下必须显式提供 `--spec-sha256`，TTY 下须键入精确任务名；`visual_reviewed` 仅在绑定当前 manifest 的 `visual_review` 批准记录存在时允许为 `true`。
- 未来若增加模型侧观察入口，仅允许只读投影，严禁将审批、执行或审阅跃迁开放给模型工具。[ADR 0028](adr/0028-engineered-workflows-and-policy-seam.md)
- 可选 `workflow_board` 只读观察插件（[ADR 0030](adr/0030-readonly-mcp-workflow-board.md)）默认禁用，仅暴露 `workflow_board.list` 与 `workflow_board.status`（`read_only=true`、`permissions` 全 `false`）。其在读取 `workspace_layouts.toml` 前优先核验当前会话的冻结 `WorkspaceRegistry` 快照，阻止活 MCP 连接观察启动后新登记的工作区；响应采用显式字段白名单，绝不返回 `approval.reason`、`reviews[].note`、`events[].note` 或本机绝对路径，且不提供任何写操作或审批跃迁。
- `derived_inputs` 配方（[ADR 0029](adr/0029-controlled-derived-input-generation.md) 增量 1）仅经 `Runtime.call("vasp.read_structure")` 只读读取来源结构，以 `no-replace` 写入 `runs/<task>/recipe/derived_inputs/`，永不修改原始计算目录；本地永不创建、读取或散列 `POTCAR` 文件或正文，`verify_workflow_task` 拒绝派生目录内任何符号链接/联接与大小写无关的 `POTCAR` 文件。`derived_inputs` 强制 `require_approval=true`（生成前绑定 `spec_sha256`）与生成后 `input_review` 工位（归档前绑定 `manifest_sha256`）。可选 Slurm `run.sh` 预览仅在本地渲染且不发起 SSH 或写账本，清单严禁写入 `host`、`user`、`known_hosts`、`identity_file`、`vasp_executable` 或 `env_setup_script`。
- 站端 `POTCAR` 别名装配与 schema `4.0` 提交（[ADR 0029](adr/0029-controlled-derived-input-generation.md) 增量 2）：`compute.toml` 的 `potcar_libraries` 须为与 `remote_run_root` 物理分离的规范远端路径，`public_profile` 仅投影别名列表而不暴露路径；远端 `_POTCAR_CHECK_REMOTE` 与 `_SUBMIT_DERIVED_REMOTE` 拒绝符号链接目录/文件、限制单个 `POTCAR` 为 `1..33,554,432` 字节，仅扫描前 200 行提取受限 `titel`/`enmax`/`vrhfin` 元数据与 `sha256`（绝不输出正文）。提交前本机复核派生 `INCAR`/`POSCAR`/`KPOINTS` 摘要与本地无 `POTCAR`，远端以单次 `awk`（`ENVIRON` + 精确行数）拆包并逐一校验四份 `sha256sum` 后再在远端拼接 `POTCAR`（`umask 077`、`chmod 600`）并调用 `sbatch`。
