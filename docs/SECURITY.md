# 安全模型

## 1. 信任边界

- 本机 CLI 是受信入口，可以注册 Workspace 和修改配置。
- MCP Client、模型和远程 Agent 是不可信输入来源。
- 原始 VASP 目录默认只读。
- 插件只能看到 `PluginContext` 暴露的 Workspace 服务，不接收任意绝对路径。
- 本机宿主仅支持原生 Windows。入口在读取配置、创建 home 或启动 worker 前统一拒绝其他
  平台（`PLATFORM_UNSUPPORTED`），因此下列本机隔离依赖 Windows 语义；远端 POSIX/Bash
  Slurm 脚本和 OpenSSH 协议不受此限制。[ADR 0014](adr/0014-windows-host-only.md)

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

`vasp.extract_series` 对 `scf_energy`/`ionic_energy` 的 OSZICAR 元数据检查或读取遇到权限拒绝时，
返回固定消息 `FILE_UNREADABLE` 和 Runtime `event_id`，不返回 OS 异常文本、路径或 traceback。
若 OSZICAR 缺失、在打开时已消失或可读但没有记录，SCF 仍为 unknown/null，ionic energy 仍按 OUTCAR、再到 `vasprun.xml` 回退。
`inspect_calculation` 继续保留逐来源结果，可使用其他可读文件中的独立数据。

Windows 大小写、短路径/长路径和 UNC 在 `core/security.py` 中统一处理。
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

- `max_workspace_depth` 限制扫描深度。
- `max_scan_results` 防止一次扫描返回过多目录。
- `max_file_size_mb` 在读取前检查；旧 P0 读取器的实际流式边界按其各自契约记录。Phase 3 PR 1 DOSCAR/EIGENVAL/PROCAR 使用二进制 `readline(16384+1)`、单行 16 KiB、每文件 2,000,000 行、最多 2,000,000 个规范记录/视图和每顶层调用 32,000,000 个数值；唯一输入总计最多 512 MiB。ions/NEDOS/k/bands 在分配前分别限制为 4096/200,000/50,000/8192，临时稀疏索引不超过 32 MiB。
- 原生电子读取器仅以固定 basename 逐个调用 WorkspaceRegistry 守卫；上下文窄读 POSCAR、INCAR、KPOINTS、OUTCAR 与必要的 vasprun.xml 元数据，DOSCAR/EIGENVAL/PROCAR reader 还会读取允许的 INCAR 请求及存在的 OUTCAR/vasprun.xml 执行参数。数值视图要求 OUTCAR 或 XML 实际报告 ISPIN；不能用当前 INCAR 请求或 EIGENVAL 文件头替代，缺失时仅允许 summary 返回独立的请求/执行/文件观察。所有实际读取的证据文件均加入 `source_files` 和 `dataset_id`。该入口不枚举计算目录，不打开、读取、散列或搜索 POTCAR、WAVECAR、CHG、CHGCAR、LOCPOT，也不调用可能检查 POTCAR 的 `VaspService.inspect`。
- 原生电子读取器流式检查完整 `vasprun.xml` 的语法和文件身份，拒绝 DTD、实体声明和外部引用。每个 XML 最多 64 层、200 万个已知电子数组行元素和 100 万个其他元素。选取的证据文本每项最多 4,096 个字符，XML 计入单文件和顶层调用的字节预算。[XML 数组限额](adr/0015-electronic-structure-phase3.md#电子数组限额)
- `electronic_structure` 只消费上述 VASP 公共只读页及其受限上下文；不自行访问文件或网络，不静态 import VASP 私有模块。跨计算参考与分析页继续继承 reader 的 workspace guard、源身份和调用期缓存边界。电子收敛为 `not_converged/unknown` 或 MD 预测本征值会阻断可信带隙/d-band-center 结论；raw pages 保持只读可用。
- 电子分析/导出预算独立限制输出：最多 50,000 行、数据文件 ≤`min(16 MiB, max_file_size_bytes)`、manifest ≤`min(192 KiB, max_file_size_bytes)`；`band_gap` 最终标量响应也 ≤192 KiB。输入续页、输出行、manifest 元数据和磁盘 validate 均在扩展/读取前检查限额。
- `vasp.check_stage_handoff` 仅按固定 basename allowlist 读取 CONTCAR、POSCAR、INCAR、KPOINTS、OUTCAR、OSZICAR 与 vasprun.xml，每个文件继续受 WorkspaceRegistry 的单文件大小限制；不会读取 POTCAR、WAVECAR、CHG、CHGCAR 或其他大文件。字节相同只证明文件内容相同，不证明结构等价。
- Slurm `result_set=band` 的九文件集合为七个基础文件加 EIGENVAL、PROCAR。取回仍受每文件 512 MiB 限制和站点配置的总量上限约束；模型不能扩展文件名集合。

## 5. 输出

- 输出根默认 `DFTW_HOME/output`，与源目录分离。
- 本地可信配置加载时将 `security.output_root` 解析为有效根。配置里的目录联接可解析到实际目标，模型传入的导出和验证路径继续受有效根、路径链和文件守卫约束。
- `data_export` 路径预检可创建 output_root 和需要的父目录；预检期间不创建最终数据或 manifest 文件。
- 默认拒绝覆盖；写文件前再次检查真实路径。
- P0 `data_export` 在隔离 staging 中写 CSV/JSON 与严格 V2 manifest，flush/fsync/close
  后回读数值；通过同卷 hard-link no-replace 先发布数据、再发布 manifest。manifest 是
  commit 点，两个文件之间不具备原子性；最终文件失败后不自动删除，恢复线索只在
  recovery JSONL 中，不提供自动 resume/overwrite。
- 两种 `data_export` 导出都只能写在 `security.output_root` 内，发布前检查规范目标及已登记工作区中的祖先链，拒绝落入
  原始 VASP 计算目录（包括仅有 OSZICAR 等不完整目录及链接/联接别名）；位于原始计算目录之外的派生兄弟目录仍可用。
  检查在创建父目录和 staging 前执行。电子导出从可选分析插件取数，分析插件不可用时在 staging 前失败。电子数据使用相同
  no-replace 发布协议和独立严格 V2 校验；validate 只打开 manifest 一次，在该句柄上 fstat
  文件类型和全局大小，并分块读入有界缓冲。超 192 KiB 时，对同一缓冲做有界流式 JSON 扫描，
  拒绝重复键并按顶层 dataset_kind 分类；json.loads 也解析同一缓冲。读取前后校验文件身份和
  大小，增长超限立即拒绝。旧 P0/V1/V2 清单继续受全局限额约束。V1 目标文件的哈希也按全局限额读取，超限目标会令验证失败。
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
- 抓取只发生在本地维护命令中，且只读取 `knowledge/catalog/sources.toml` 已登记的
  条目。目录文件属于仓库内容，模型不能新增条目或集合。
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
- 符号链接/junction 测试在无权限的 Windows 主机上可能 skip；有权限的 Windows 主机应覆盖。
  非 Windows 本机不是支持目标，其入口拒绝由定向测试覆盖，不构成 POSIX 实测。
- MCP 已实现 UTF-8 完整帧字节上限、单在途工具限制、服务端硬截止与独立 worker 进程树回收；
  2026-11-13 的 Windows 测试覆盖超限、取消、EOF、服务端死亡和启动竞争，并完成限定路径的
  DSH bridge / Codex app-server 宿主验证。具体证据及取消/重连差异见 [MCP 当前验证边界](MCP.md)；
  不等同完整聊天 UI、任意压力负载或完整 Windows ACL 安全验收，已完成副作用不承诺回滚。

## 10. Sumo 3 operation worker

- 每个主输入和逐项 companion 都通过 WorkspaceRegistry 单独解析、分类、大小检查、身份检查与 SHA256。服务按精确 basename 查找可选 companion；不把原始 calculation 目录交给 Sumo 作 cwd。
- 每个 run 都是新建目录，所有文件复制到 run 内 `.inputs` 快照后才调用固定 `worker.py`；计算文件保持只读。`BSVasprun`、`Vasprun`、`Poscar` 可能执行的 POTCAR 自动发现被隔离快照中缺少 POTCAR 的结构阻断。POTCAR、WAVECAR、CHG/CHGCAR、LOCPOT 一律拒绝。
- 可见参数来自 `tools.toml` 固定 schema。调用模型不能指定任意 Python/CLI/模块、输出目录/prefix、Matplotlib 对象、文件样式、网络资源或外部 JSON object loader。路径型 sidecar 都使用 WorkspaceRegistry；所有上游 cwd 和写入目标属于当前新 run。
- XML gzip、文件数量/大小、解压体积、数值表行数、JSON/YAML 深度与节点数、HDF5 dataset/外部链接、图尺寸/DPI、绘图 artist 数与输出大小均有界。YAML 使用安全解析并拒绝 aliases/anchors/MSON 标签；JSON overlay 只允许固定 Pymatgen MSON class 列表；HDF5 拒绝 external/soft link、external storage 与 virtual dataset。
- Questaal、CASTEP 与 split VASP 的隐式文件通过已知精确名称收集，不运行用户目录脚本。Questaal 压缩 DOS 只在快照中解压。kgen 固定 `make_folders=false`，产物只写入输出 run。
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
- 服务器设置窗口在本机打开。它保存 `compute.toml` 中的站点字段和 SSH 文件路径。保存使用 Windows `msvcrt.LK_NBLCK` 字节锁保护读改写，并核对 revision 以检测外部修改；没有 POSIX `fcntl` 后备。用户点击预检后才发起 SSH，预检绑定窗口已载入的保存版本。
- `dftw compute check` 根据已登记别名使用相同的 SSH 认证和超时限制，执行固定的只读路径、权限和调度查询。仅返回逐项状态，输入文件检查限于元数据，远端诊断及查询内容不进入结果。
- 用户用本机交互批准指定计划。批准绑定当前脚本和配置摘要，提交按本地作业号原子认领。SSH 回执缺失时，只查询已有回执并保留根据站点核对的机会。同一 OS 账号下可执行任意命令的进程属于受信本机边界。
- `dftw compute sync` 按保存的回执限定集群和作业号，同时匹配账号和完整作业名。排队摘要限于预置原因码和可解析的 UTC 时间，节点明细在站端过滤。确认终态需匹配 `sacct` 的主作业记录。[队列字段](DATA_SCHEMA.md#vasp-作业与-slurm-观测)
- `dftw compute watch` 在受信本机 CLI 内按间隔复用 `sync`。一批最多包含 20 个显式指定的 Workbench 作业号，CLI 在查询前检查作业号格式和重复项，并依序处理。每个作业的自动取回沿用各自的终态、计划、回执和批准校验。等待 SSH 客户端期间按 Ctrl+C 会触发本机进程清理。[作业跟踪](COMPUTE_JOBS.md#长时间排队)
- `dftw compute analyze-scan` 在受信本机入口先检查归档目录是否在已配置的 `allowed_roots` 内，再核对已发布结果及终态账本。清单的 Slurm 状态和退出码须与账本一致。分析只使用清单内的基础文件，复制前检查逐文件大小和链接。在 `security.output_root/compute_jobs/staging` 下重新校验复制字节的大小及 SHA-256，再交给本次调用的只读工作区。工作区快照在内存中维护，临时输入目录在命令退出前清理。原归档、账本和持久工作区登记保持只读。[归档分析](COMPUTE_JOBS.md#按作业号分析收敛扫描)
- 显式使用 `analyze-scan --watch` 时，在全部作业号、分析参数和目录范围校验后，才调用批量 `watch --fetch` 的本机查询与取回流程。账本观测和归档按原取回规则保存。科学分析阶段重新核验整组归档与成功终态。[跟踪后分析](COMPUTE_JOBS.md#按作业号分析收敛扫描)
- `analyze-scan --report NAME` 在跟踪前核对单层目录名、链接链及目标是否已存在。报告在独占暂存目录写入并回读，发布前复核路径，以 Windows 同卷无覆盖重命名将完整目录发布到 `security.output_root/compute_jobs/scan_reports`。清单使用归档相对路径及已核验的文件摘要。[保存扫描报告](COMPUTE_JOBS.md#保存扫描报告)
- `compute list-scan-reports` 在同一固定集合中只读枚举最多 10,000 个直接子项，完成枚举和分页后才打开本页清单。它检查路径链和三个固定成员的类型，每份清单受 64 KiB 和 `security.max_file_size_bytes` 中的较低值约束。输出限于安全报告名、固定摘要字段和错误码。大小与摘要校验由 `verify-scan-report` 执行。[查找扫描报告](COMPUTE_JOBS.md#查找扫描报告)
- `compute verify-scan-report NAME` 按同一报告名规则，就地只读打开报告目录中的三个固定普通文件。检查路径链及读取预算，并以读取的同一批字节核对大小、SHA-256 和内容关系。显式加 `--verify-inputs` 时，报告校验通过后按已验证的 `run_id` 和 `allowed_roots` 检查固定归档路径，复用本机只读计划、批准、账本及结果校验。清单中的归档路径只作数据核对。校验结果对应本次逐项读取。[校验扫描报告](COMPUTE_JOBS.md#校验扫描报告)
- SSH 客户端使用经核验的主机密钥、批处理身份验证和固定命令。服务器已准备的输入与派生运行目录分离，势文件使用站点已有引用。本机只为已通过批准绑定校验的计划取回其固定清单。DOS 计划仅额外允许 `DOSCAR`，结果文件经大小与哈希核验，下载到独占 staging 后以同卷 `os.rename` no-replace 发布到输出根；不保留逐文件或 manifest-last 后备。SSH 原始输出和凭据留在各自的本机/站点边界。[配置与操作](COMPUTE_JOBS.md) · [OpenSSH 配置手册](https://man.openbsd.org/ssh_config.5)
