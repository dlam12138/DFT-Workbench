# 科研资料库：实现、运行与证据

[← README](../README.md) · [简体中文说明](README.zh-CN.md) · [OCR 后端](../knowledge/OCR_BACKEND.md) · [交付与入门](DELIVERY.md) · [当前验证范围](P0_STATUS.md)

| 项 | 内容 |
|---|---|
| 状态 | 已实现；当前验证边界唯一见 [P0_STATUS](P0_STATUS.md)，旧质量/容量数字见历史快照 |
| 契约更新 | 2026-11-25 |
| 当前契约 | 本文与 [ADR 0009](adr/0009-knowledge-corpus.md) |
| 插件 | 可选内置 `knowledge`（`plugin.toml`、`tools.toml`、`agent.md`） |
| 模型工具 | `knowledge.search`、`knowledge.read`（只读） |
| 本地维护 | `dftw knowledge fetch / rebuild / tombstone / verify / bench / status / sources` |

## 数据流概览

```mermaid
flowchart LR
    catalog["Trusted Catalog"] --> ingest["fetch / native PDF / optional OCR or MinerU"]
    ingest --> revision["Immutable Revision: manifest / text / chunks"]
    revision --> index["SQLite FTS5 Generation / active.json"]
    index --> query["knowledge.search / knowledge.read"]
    catalog --> guard["Real-time catalog + tombstone deny"]
    tombstones["state/tombstones.json"] --> guard
    query --> guard --> result["Currently allowed results and citations"]
```

## 1. 它解决什么问题

用**可引用、可定位、可区分适用范围**的本地资料回答“这个参数是什么”“这一步怎么做”
“这个报错以前是否出现过”，并把官方说明、本地约定和验证案例分开呈现。资料库不做推理，
也不把检索成功当成科学结论成立。

运行时有六类主题，覆盖结构优化、静态 SCF、数值收敛、DOS、能带和排错。公开源码另提供 [版本参考](https://github.com/dlam12138/DFT-Workbench/tree/v0.3.0/knowledge/versions) 和 [方法专题](https://github.com/dlam12138/DFT-Workbench/tree/v0.3.0/knowledge/topics/supplemental) 供查阅。配置本机来源目录时，按已有主题登记卡片，未声明的版本范围保留为 `unknown`。

## 2. 仓库内容与运行数据分离

公开源码包含以下资料。

```text
knowledge/
  catalog/starter.toml      六张入门卡的纯本机来源目录
  catalog/vocabulary.toml   参数名、中英文术语、问答扩展词
  topics/*.md               六张人工编写知识卡（来源、前置条件、参数、失败分支、验收）
  topics/supplemental/*.md  自旋、泛函、色散、表面、声子与分子动力学补充卡
  versions/*.md             带官方版本证据的 VASP 版本参考卡
  workflow_cards/           独立源码示例，含 12 张工作流卡、目录、词表、66 题和离线复验入口
```

### 方法与版本证据

通用 Wiki 参数和方法页用于核对设置与流程。只有页面明确给出的版本边界才能登记为 `declared`。版本参考使用发布公告、Changelog 与 Known issues 锚点追溯引入、首见和修复版本。卡片提供原创摘要与来源链接。

运行数据（在 `security.output_root/knowledge`，默认被 Git 忽略）：

```text
raw/<document_id>/<content_sha256 前 16 位>/content.<ext>   原始快照，旧布局按 revision_id 保存
normalized/<document_id>/<revision_id>/
  manifest.json                                        哈希、解析/分段/分词版本、适用性、警告
  document.txt                                         规范化正文与字符定位基准
  chunks.jsonl                                         段落、标题、章节路径、页码、char offset
generations/<generation_id>/{knowledge.sqlite,build.json}
staging/                                               构建中，发布前校验并删除
active.json                                            当前代次指针（独立 schema 1.0）
jobs/、reports/、state/tombstones.json、state/current.json、state/writer.lock
```

## 3. 配置

```toml
[core]
enabled_plugins = ["vasp", "data_export", "sumo", "knowledge"]

[plugins.knowledge]
workspace_id = "example"                                   # 已注册的 knowledge/ 目录
catalog_path = "catalog/starter.toml"
vocabulary_path = "catalog/vocabulary.toml"
fetch_timeout_seconds = 30
fetch_max_bytes = 8388608
fetch_delay_ms = 300
pdf_python_executable = "C:/path/to/python.exe"
pdf_timeout_seconds = 120
pdf_max_pages = 400
pdf_backend = "native"                                  # "native" (default) | "mineru"
ocr_enabled = true
ocr_python_executable = "C:/path/to/python.exe"
ocr_site_packages = "C:/path/to/ocr-site"
ocr_engine = "rapidocr"
ocr_model_manifest = "catalog/ocr-model.json"
ocr_dpi = 200
ocr_min_native_chars = 40
ocr_max_pages = 12
ocr_timeout_seconds = 180
ocr_max_chars_per_page = 8000
```

`catalog_path`、`vocabulary_path` 及卡片的 `local_path` 都相对于 Workspace 根，经 `WorkspaceRegistry` 解析。此例的 Workspace 指向 checkout 的 `knowledge/`。启用自有集合时，请设置本机准备的来源目录。
`pdf_python_executable` 为空时不解析 PDF，返回 `KNOWLEDGE_PDF_UNAVAILABLE`，不会静默跳过。

可选的本机 MinerU PDF 分支（默认关闭；仅 PDF，其他格式完全走原策略）：

```toml
[plugins.knowledge]
pdf_backend = "mineru"
pdf_python_executable = "<mineru-venv>/Scripts/python.exe"  # 实际 MinerU 4.2.3 解释器
mineru_site_packages = ""                                    # 可选：隔离 site 目录
mineru_model_dir = "<absolute MinerU model.base_dir>"        # 含 MinerU-4_models_onnx
mineru_model_manifest = "catalog/mineru-model.json"
mineru_timeout_seconds = 600
# ocr_enabled / ocr_min_native_chars / ocr_max_pages /
# ocr_max_chars_per_page / ocr_max_render_pixels 与 pdf_max_pages 复用为 MinerU 边界
# MinerU OCR 固定 200 DPI。ocr_dpi 仅用于旧原生 PDF 路径中的 RapidOCR。
```

MinerU 模式下 `pdf_timeout_seconds` 只属于旧原生 PDF 路径，不参与 MinerU；
`pdf_python_executable`、`mineru_site_packages`、`mineru_model_dir` 必须是绝对本机路径。
模型清单由本机固定 probe 生成后人工审核，不由适配器写回；生成方法见 §7.2。

## 4. 维护流程

```powershell
dftw --json knowledge status                 # 目录、已入库、代次、PDF 后端、最近 job
dftw --json knowledge sources                # 每篇文档的入库状态、revision、chunks
dftw --json knowledge fetch                  # 抓取目录中所有 fetch 条目并增量重建
dftw --json knowledge fetch --topic convergence
dftw --json knowledge fetch --document vasp-wiki-encut --force
dftw --json knowledge rebuild --incremental  # 复用未变化修订
dftw --json knowledge tombstone --document X --reason "withdrawn"
dftw --json knowledge tombstone --document X --reason "restore" --restore
dftw --json knowledge verify                 # 活动代次、原件、修订和全部片段
dftw --json knowledge bench --queries "path/to/queries.toml" --synthetic "10000,100000"
```

抓取只读取目录中已登记的 URL/本地路径；不存在“给一个 URL 就下载”的参数。

### 检查存档完整性

`knowledge verify` 通过只读连接备份活动数据库，在 `knowledge/staging` 的临时副本上做 SQLite 和 FTS5 校验，需预留数据库副本的空间。随后逐个核对索引引用的原件和规范化修订。命令不抓取、不重建、不恢复已撤回资料。运行完查看 [完整性报告](DATA_SCHEMA.md#知识库完整性报告)。

- 若本地只复制了检索索引和清单，可查询的段落仍可能缺少对应快照或正文。此时 CLI 返回 1，`data.ok` 为 false。缺少修订文件时，成功检查的片段数会低于索引总数。
- 先按修订编号查看受影响的归档，核对独立保存的来源哈希和备份，确认输入来自同一代次。不要静默替换引用。检查期间索引发生切换会返回 `KNOWLEDGE_INDEX_BUSY`，待发布完成后复查。
- 结果只涉及选定索引和对应文件的一致性。不会审计未被索引的孤立目录、重新校对页面、判定科学结论或验证外部签名。历史检索权限仍按实时目录和撤回状态执行。

## 5. 模型工具

### 5.1 `knowledge.search`

| 参数 | 边界 |
|---|---|
| `query` | 1–512 字符，规范化后最多 64 个词项 |
| `collection_id` | 目录中声明的集合（`vasp-preparation`、`example`） |
| `target_version` | 例如 `6.5`、`6.5.0`，受限字符集 |
| `topic` | `relaxation/scf/convergence/dos/bands/troubleshooting` |
| `source_type` | 当前目录声明的官方手册/教程/论坛、软件文档、方法论文、本地培训/脚本、验证案例、知识卡 |
| `limit` | 1–20，默认 5 |
| `cursor` | 不透明分页值，绑定索引代次、查询和当前目录访问状态 |

返回 `query_id`、`generation_id`、`index_revision`、规范化查询、词项、`match_mode`、
`hits[]`（含 `chunk_id`、`document_id`、`revision_id`、`snippet`、`location`
（char offset/页码/URL/本地路径）、`applies_to`、`effective_version_status`、`score`、警告）、`next_cursor`、
`candidate_count`、`truncated`。摘要单条约 420 字符，整包上限 32 KiB。

### 5.2 `knowledge.read`

输入 `collection_id`、`chunk_id`、可选 `offset`/`max_chars`；默认 6000 字符，单次最多
16000。返回正文切片、`truncated`/`next_offset`、完整引用（`revision_id`、
`content_sha256`、抓取/核对日期、解析器、URL/本地路径）、`applies_to`、`stale`。
被撤回修订返回 `KNOWLEDGE_REVISION_UNAVAILABLE`（`status=tombstoned`），不替换为其他段落。

### 5.3 分页与索引切换

游标版本为 `4`，绑定 `generation_id`、搜索参数、英文问题中需保留的缩写或限定词、实时目录摘要和当前撤回集合。索引、目录或撤回状态变化后，旧游标返回 `KNOWLEDGE_QUERY_INVALID`，需从首页重新查询。

## 6. 修订、当前选择、撤回与引用语义

> [!IMPORTANT]
> 已发布的 manifest、规范化正文与 chunks 不可改写；每次 `knowledge.search` / `knowledge.read` 都按当前 catalog 与持久 tombstone 实时拒绝访问，包括历史修订和 fallback。

- **修订身份。** `revision_id = hash(document_id + 原始内容哈希 + 完整 pipeline policy + 最终规范化正文哈希)`。策略含解析/分段/分词版本、PDF/OCR 限额和核验后的实际 engine/runtime/config/model 身份。相同字节但策略或正文不同产生新修订；`--force` 不覆盖已发布 manifest/text/chunks，同 id 必须核对正文一致。
- **段落引用。** `chunk_id` 由修订、序号和段落正文决定。旧引用在更新后仍指向原文并可标 `stale=true`，但必须通过当前访问守卫；不存在或撤回时明确失败，不替换相近段落。
- **最近成功观测。** `state/current.json` 保存每篇文档最近一次**成功观测**的 revision_id/observed_at；immutable manifest 的 fetched_at 是首次抓取时间，重复观测不能改它。A→B→A 选择最后成功观测的 A，不按首次 fetched_at 猜测。
- **Legacy 基线。** legacy 库无 current.json 时，rebuild 保留原 fetched_at 选择；首次新 ingest 先从已发布活动索引冻结安全基线。
- **失败与损坏状态。** 失败留下的规范化 orphan 不进入当前选择/历史 fallback，损坏的 current.json 失败关闭，不回退扫描目录。
- **实时访问拒绝。** 当前 catalog 的 withdrawn/缺失条目和 `state/tombstones.json` 在每次 search/read 都构成实时 deny，涵盖旧 generation 和历史规范化 fallback。
- **撤回顺序。** 撤回先持久化 deny，再重建；重建失败仍禁读。
- **恢复顺序。** 恢复必须先将 catalog 设为 active，在 deny 仍存在时构建并发布候选，成功后才解除 tombstone；发布或解除失败继续禁读。
- **历史 citation。** URL/本地来源、首次 fetched_at、reviewed_at、适用版本与 provenance 来自**该修订 immutable manifest**。
- **当前目录元数据。** 当前目录 source_id/source_type/reviewed_at/适用性单列 `catalog_metadata`，不能把新目录说明或新版本声明写进旧 citation。返回顶层 title 是当前目录的显示标题，不能据它改写历史引用的来源身份。
- **版本过滤。** `target_version` 查询同时核对当前 catalog 和 immutable revision：任一明确不兼容就排除；任一 unknown 都不能被另一侧提升为 verified。`applies_to` 保留历史修订的适用性。指定目标版本时，`effective_version_status` 取两侧证据中较弱的级别，返回页含 `unknown` 时带 `partial` 和警告。
- **适用性状态。** `verified` 仅表示明确范围内的本机观测，`declared` 是来源声明，`unknown` 是未声明；三者不互换。OCR 警告独立于来源适用性。

## 7. 中文与解析策略

- **中文分词。** 分词策略 `cjk-seg-v1`：先按术语表做最长匹配，再对剩余汉字取二元组；建索引和查询共用
  同一函数与版本号。
- **匹配与扩展。** 主查询对 ASCII 词取交集，对 CJK 词取并集。无 ASCII 词或参数的中文长问句达到 6 个不同的多字词时，候选须命中至少两个多字词或一个受控多字术语，受控命中优先。短查询仍可用一个词匹配。跨语言扩展在 FTS 取候选前按别名分组，每个别名内部的有效词都要匹配，词序不限。扩展预算为 64 个词，放不下的别名整体跳过。
- **英文问句。** 既有匹配与扩展均无候选时，对含英语停用词、无数字、无已识别参数、4–12 个不同有效词的纯 ASCII 问句再检索一次。每个候选须在同一片段命中至少三个词且超过半数。保留全大写缩写、复合标识及 no、not、never、without。点分命令的前缀可以由同一修订候选中的其他片段支持。命中会提示 `term_coverage` 并附警告。阅读引用后再判断遗漏的词是否改变含义。关键词列表不使用这条回退路径，原有参数和技术词的 `relaxed_or` 独立保留。
- **参数匹配。** 参数精确匹配独立加权重（`chunk_parameters`），例如 `ENCUT` 查询优先返回 ENCUT 页面。
- **格式与 PDF 后端。** HTML（MediaWiki/教程/论坛）、Markdown、纯文本、DOCX、文本 PDF。`pdf_backend="native"`
  时 PDF 通过隔离 worker 调用本机配置的解释器（当前为 PyMuPDF），原生文本优先，缺失页
  再走可选的离线 RapidOCR；`pdf_backend="mineru"` 时 PDF 改走下面 §7.2 的固定
  MinerU 4.2.3 worker，仍保留旧默认与已发布修订。

### 7.1 OCR（可选、离线）

> [!WARNING]
> OCR 可能误识别公式、下标、符号和数字；必须对照页面图核验。OCR 段落不能作为公式或参数值依据，混合 PDF 的原生文字也不能使 OCR 部分变可靠。

- **引擎与模型身份。** 引擎 `rapidocr-onnxruntime 1.3.25` + `onnxruntime 1.31.1`（CPU），模型随 wheel 提供
  （PP-OCRv4 det/rec + mobile cls）；模型与 wheel 的 SHA256 记录在
  `knowledge/catalog/ocr-model.json`，并计入修订身份。安装与配置见
  [OCR_BACKEND](../knowledge/OCR_BACKEND.md)。
- **逐页选择与边界。** 原生文本 ≥ `ocr_min_native_chars` 的页不 OCR；其余页按 `ocr_dpi` 渲染，最多
  `ocr_max_pages` 页，逐页记录 `native|ocr|native+ocr|none`、引擎/版本、置信度、页面图路径。
- **模型准入。** 模型准入不是“改 manifest 文字”：服务在入库前用固定 probe 读取实际 engine/runtime/config/
  model 哈希并与 manifest 比对，worker 再复核一次；不符返回
  `KNOWLEDGE_OCR_MODEL_MISMATCH`，缺失返回 `KNOWLEDGE_OCR_UNAVAILABLE`，都不静默 OCR。
- **策略指纹。** 页码、DPI、渲染像素、逐页字符数都有硬上下界；`pdf_max_pages`、`ocr_max_chars_per_page`、
  `ocr_max_render_pixels` 等影响正文的选项全部进入修订策略指纹。
- **混合与扫描 PDF。** 混合 PDF 保留原生层；OCR 失败或缺后端时，原生页仍入库，扫描页明确报告；全扫描 PDF
  在 OCR 不可用时失败，不产生空文档。
- **OCR 内容警告。** 每个 OCR 段落都带 `extraction` 元数据，search/read 会附加“公式、下标、符号和数字
  可能误识别，请对照页面图”的警告。`native+ocr` 页的原生层逐字保留，但 OCR 部分仍
  不可靠；混合页不能整体当作可靠文本。实现只丢弃孤立的符号/噪声行；同一页里的**错误
  公式片段仍会留在正文中**，不能把 OCR 段落当作公式或参数值的依据。OCR 文本不会被标成
  官方或 verified。
- **不可变修订。** 已发布的规范化修订不可改写：`revision_id` 由原始内容、完整策略和**最终正文哈希**共同
  决定；`--force` 只重读来源，遇到同 id 会校验正文哈希并返回 unchanged，绝不覆盖。

### 7.2 MinerU 4.2.3（可选，仅 PDF）

#### 启用条件与上游依赖

- 只有受信任本机配置显式设置 `pdf_backend="mineru"` 且输入是 PDF 时才启用。默认
  `"native"`、所有非 PDF 格式和旧已发布修订的 parser/policy/revision 输出保持不变；
  MinerU 模型配置不会改变它们的身份。
- 上游使用固定的 `mineru` 4.2.3 公共 SDK `mineru.parser.parse` 与 `docvortex` 0.6.26。
  实测安装还包含 `pypdfium2` 5.15.2 和
  `onnxruntime-directml` 1.24.4（import 名仍为 `onnxruntime`），不需要 PyMuPDF；
  身份记录实际 Python 与已安装 distribution 版本。
- 两阶段：所有允许页先用 `tier="flash", ocr_mode="txt", image_analysis=False` 取原生
  文本；仅原生文本低于 `ocr_min_native_chars` 的页再用同一上游 `basic`+ONNX CPU
  `ocr_mode="ocr"`，页码为上游原始 `page_idx+1`。不改写/重映射页码；分块器使用
  `page-bound-1.0.0`，不同物理页不合并（含末尾短块合并），`location.page` 指向实际
  来源页。
- DocVortex 以 200 DPI 渲染 OCR 页，并将长边限制到 3500 像素。准入按 200 DPI 且
  不缩减长边来保守估算，超过 `ocr_max_render_pixels` 的页跳过 OCR，即使缩减后可能符合限额。
  状态、修订清单和策略指纹均使用固定的 200 DPI。
- 隔离：父进程把源 PDF 复制到私有 job 目录、校验大小/SHA256，用配置的隔离解释器
  `-I -B` 启动固定 `mineru_worker.py`，stdin 只传一个受限 JSON，结果只写私有
  `result.json`（父进程在 `Popen` 前创建），stdout/stderr 丢弃；环境为 allowlist，
  清除继承的 `MINERU*`、代理与启动变量，固定 local/ONNX/CPU/telemetry-off、离线缓存
  和线程数。上游不读 `MINERU_MODEL_BASE_DIR`，worker 在私有 home 写最小
  `mineru-config.yaml`（`model.base_dir`）并设 `MINERU_CONFIG`；若已设置则必须是真实
  存在的文件。
- 模型就绪：`<mineru_model_dir>/MinerU-4_models_onnx/.mineru_files.json`（version 1）
  声明的固定 13 个权重/配置必须存在、为普通非 reparse 文件、大小与 SHA256 与清单一致；
  额外 payload 文件拒绝。`.cache`、`._____temp`、`.mineru_complete`、`.mineru_files.json`、
  `.msc`、`.mdl`、`.mv`、`.locks` 以及 `<model.base_dir>/.derived/ocr-rec` 可正常生成/增长，
  不进入身份；派生 OCR cache 由上游在文件锁下校验 `source_sha256`/`model_sha256`/
  `num_classes` 并原子重建，是 cache 而非可信输入，信任边界仍是不可变的源模型。
- 身份与失败：MinerU PDF 的 policy 指纹包含引擎/Python/依赖/固定配置、影响正文的参数、
  实际模型哈希与就绪状态；`verified` 可 OCR，`model_missing`/`model_mismatch` 只保留
  原生文本并明确告警。OCR 前再次核验模型，若缺失或不匹配，仍保留混合 PDF 的原生页；
  全扫描 PDF 分别返回 `KNOWLEDGE_OCR_UNAVAILABLE` 或 `KNOWLEDGE_OCR_MODEL_MISMATCH`。
  引擎/依赖不匹配、probe 不可用或无法创建进程隔离作业时返回 `KNOWLEDGE_PDF_UNAVAILABLE`。
  失败不发布修订，
  不替换已发布 `current`/`active`，历史引用仍可读；不会回退旧 OCR。
- 图片、表格、公式、代码、页眉页脚等复杂块只计数并告警，不当作可信正文；`text`/
  `ref_text`/标题块中只接受自然语言 span，公式/代码 inline span 明确丢弃。OCR 文本
  始终带公式/下标/符号/数字可能误读的警告，不能作为公式或参数值依据。
- 生成模型清单：用隔离解释器按 `mineru_model_dir` 与 `ocr_enabled=true` 跑固定 worker
  probe，审核返回的 Python/依赖版本与排序后的 13 个文件 SHA256/字节数，把该对象保存为
  Workspace 相对的 `mineru_model_manifest`。适配器不写清单；配置后可先用
  `knowledge status` 比较 live identity 与清单。真实 4.2.3 环境已由主协调完成验收，
  详见任务证据目录的 `real-mineru/source-pages/result.json`。

## 8. 当前验证与历史实验

### 当前状态与历史范围

- 当前实现/验证矩阵见 [P0_STATUS](P0_STATUS.md)。
- 历史语料规模、标注和检索指标只适用于各自的测试集与索引，不代表当前库统计。

### metric 2.0 评分定义

- 当前评测报告采用 `metric_version=2.0`。
- `mrr_at_k_answerable` 与 `hit_at_k_answerable` 只以 A 组（expect 非空且 no_answer=false）为分母；`mrr_answerable` 是回显 cutoff 的兼容别名。
- N 组（no_answer=true 且 expect 为空）的 `no_answer_accuracy` 单列，服务错误算作失败；U 组（两类标签均空）只计数、不评分。
- Hit 按前 k 个实际 chunk 位置匹配任一替代 `document_id`，不去重 chunk。
- 仅当 `cutoff_k=5` 时填写 `hit_at_5_answerable` 和 deprecated Recall alias；否则为 null。
- 旧报告是 metric v1，保留原字节，不与 v2 直接比较。
- `hit_rate` 与 withdrawn `forbidden_hits` 另行报告。
- 合成模板容量档只代表性能，不代表科学覆盖或检索质量。

### bench 的运行身份与核验

- bench 报告的 `identity.run_state` 绑定活动 generation/index revision 与有效撤回集合。
- tombstone 缺失和合法空文件分别标记；身份保存持久 deny 数、合并当前 catalog withdrawn 后的有效 deny 数及规范化文档 ID 集合 SHA256，不包含撤回原因或 ID 正文。
- `changed` 表示检查时已观察到撤回文件变化，hash/计数为 null 并以 `KNOWLEDGE_INDEX_BUSY` 失败。
- `invalid_or_unreadable` 表示状态无法读取或解析，hash/计数为 null 并以 `KNOWLEDGE_SCHEMA_INVALID` 失败。
- catalog、active 指针和 tombstone 分时读取，不构成跨文件原子快照；bench 在开始、每次质量/延迟搜索（含预期错误）后及完整报告写入前核验身份，但最后检查与报告写入之间仍有窗口。
- 身份变化会保留 failed 报告。稳定身份下的预期搜索错误仍保留在原组分母。
- bench/verify 报告保存的目录、序列化、路径守卫与写入错误统一为 `KNOWLEDGE_SCHEMA_INVALID`。

### 身份检查失败观测

- 因身份检查失败的 bench 报告另含本次调用私有的 `failure_observation`（阶段、观测状态、固定比较/错误码/原因及当时的安全 `run_state`）；初始 `identity` 保持原样。
- 中途采集为 `changed` 或 `invalid_or_unreadable` 时撤回 hash/计数为 null。
- 采集到稳定但不同的身份时状态仍记 `verified`、比较标为 `differs_from_initial_identity`，并记录实际观测到的安全 hash/计数。
- 若无法取得新观测，使用 `unavailable` 与 null 字段和固定原因，不以初始身份冒充。
- 普通 evaluator 错误不会携带先前 run 的观测；异常文本、路径、撤回原因和正文不会进入该字段。

### Search 响应身份变化

- 质量或延迟阶段的 search 响应若返回不同的 generation/index revision，也会以 `KNOWLEDGE_INDEX_BUSY` 失败并在 `failure_observation.source="search_response"` 记录响应来源阶段、固定比较与错误码，以及安全的 `search_response_identity`。
- 记录的是该阶段聚合身份集合中排序后的第一个不一致组合（`selection="first_sorted_mismatch"`）；不归因到具体查询或时刻。
- 此来源不会伪装成完整运行时状态，`run_state` 为 null，`runtime_state_observation` 为 `not_observed`。
- 质量阶段发现差异时保留 `partial_quality` 并停止，不继续延迟测量；延迟阶段差异则保留已完成的质量与延迟 partial。
- 无效或不安全的响应身份字段以 null 和固定原因表示，不序列化原值。

### 只用仓库源码复验检索

从仓库根运行 `python -B knowledge/workflow_cards/evaluate.py`。先核对固定的 15 份输入，复制到 `output/workflow-cards/<随机编号>/inputs`，仅将这份副本登记到独立工作区。程序使用内存配置，经 Workbench 执行本地 fetch、verify、逐段 read、bench 和逐题 search。可加 `--query "NELM" --target-version 6.5.0` 试查引用。现场目录与实际运行的题目、修订和索引身份一起保留。它不切换当前用户的资料库。

[示例指南](../knowledge/workflow_cards/README.md)提供卡片索引和报告回读方法。题集含可回答、无答案与未标注三组，按语言报告 Hit@5 和 MRR@5。所有卡片的版本适用性保留为 unknown。与早期 121 题的语料和标签不同，分数不能合并。容量测试用可选的 `--synthetic` 独立运行。当前结果见 [P0_STATUS](P0_STATUS.md#工作流卡离线复验)。

## 9. 不联网的入门资料

> [!WARNING]
> 运行 `starter init` 时选用空或不存在的 home；不要先在该 home 运行 `doctor`。该命令拒绝 `--config` 和 `DFTW_CONFIG`。完整入门与恢复边界见 [DELIVERY](DELIVERY.md)。

新空 home 可用 `dftw --home NEW starter init` 导出六张自有知识卡、词表和纯本地 catalog，注册 `starter` workspace；随后 `knowledge fetch` 只读这些卡片，不抓取网上资料。详见 [DELIVERY](DELIVERY.md)。
starter 不携带生产索引、私有培训/案例、OCR 模型或第三方页面，版本适用性保持 unknown，不能替代真实 GaAs 或外部软件环境验收。

版本参考与专题卡可在公开 Git checkout 中查阅。wheel 和 sdist 随附原有六张 starter 卡。各版本的 Workbench 读取能力见 [验证矩阵](P0_STATUS.md#v030-收口验收)。
