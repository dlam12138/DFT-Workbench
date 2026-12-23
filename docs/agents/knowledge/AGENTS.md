# Knowledge code 开发指令

由[根指令](../../../AGENTS.md)指定用于 `src/dft_workbench/plugins/knowledge/`。必读[插件能力说明](../../../src/dft_workbench/plugins/knowledge/agent.md)、[KNOWLEDGE](../../KNOWLEDGE.md)、[DATA_SCHEMA](../../DATA_SCHEMA.md)、[SECURITY](../../SECURITY.md)、[ADR 0009](../../adr/0009-knowledge-corpus.md)。修改来源/评测另读 [Corpus 指令](../corpus/AGENTS.md)。

## 入口与数据流

`plugin.py`/`tools.toml` 区分模型 search/read 与本地管理命令；`services.py` 编排，`catalog.py` 验证来源/词表，`build.py` 入库和索引构建，`store.py` 管理状态/锁/代次，`search.py` 负责实时守卫/检索/引用。`parsers.py`、`chunking.py`、`text.py` 处理正文/分段/双语策略；`pdf_worker.py`/`ocr_worker.py` 是旧原生 PDF/OCR 固定子进程；`mineru.py`/`mineru_worker.py` 是可选 `pdf_backend="mineru"` 的父适配器与固定 4.2.3 worker，共享 `core/process.py` 的 `create_process_containment()`（Windows 为 `WindowsJob`，Linux/macOS 为 `PosixProcessGroup` + `_posix_guardian.py`）；`bench.py` 度量检索。

SQLite/FTS5 是可重建索引，不是唯一内容副本。API、源目录 schema、规范化文件、active 指针与 DB 各有版本，不能用单个 schema_version 代替全部。维护命令虽经 Runtime 注册，但没有模型 tool 声明；Python 本地管理也不等于 MCP 授权。

`verification.py` 从只读连接备份已发布代次，再在临时副本运行可写的 FTS5 完整性检查。与旧布局及 MinerU 共存时，核对修订规则和分段策略，避免把当前目录覆盖值误当原始引用。

`benchmark.py` 编排本地评测并复用 `bench.py` 的指标，`benchmark_state.py` 检查评测状态与报告边界。

## 独有开发要求与历史风险

- 改 parser/chunker/tokenizer/PDF/OCR 限额或模型身份，核对完整 pipeline fingerprint 和最终正文身份；同 bytes/options 的失败后成功也须保留旧修订。force 不允许覆盖已发布规范化文件。
- 当前选择的 A→B→A、首次 fetched_at、observed_at、legacy 活动索引基线和失败 orphan 分别处理；不能按目录扫描或最新首次抓取时间“修复” current state。
- 撤回先持久 deny 后重建，恢复在 deny 中发布候选后解除；发布、状态写入或解除失败均保持禁读。实时 catalog+tombstone 覆盖旧 generation 和历史 fallback，不能只过滤当前 FTS 命中。
- 历史 citation/来源/适用性来自 immutable manifest，catalog_metadata 单列当前管理信息；双侧版本过滤任一明确冲突即排除。不要让 UI 标题更新漂移引用身份。
- 当前来源分类直接参与检索候选过滤。分页游标绑定索引代次、查询、当前目录字节摘要和撤回集合。版本指定后以当前目录与引用修订中较弱的适用性作为搜索状态。
- writer_lock 仅同一持锁线程可重入；第二线程/进程应 busy，不能因年龄自动抢锁。unlock 要有原因/年龄及确认无活跃维护，不自动执行。
- active.json 只在代次完成完整性/FTS/计数验证后原子切换；发布前 checkpoint/rollback journal。失败不能改旧 active，不能改打开的已发布 DB。
- OCR 准入核验实际 engine/runtime/config/model hash，两层校验和硬页/像素/字符/时间边界必须一致；原生页保留与混合页 OCR 可信度不同。模型查询不启动抓取/OCR。
- MinerU 分支只影响显式选择的 PDF：引擎/Python/依赖/固定配置/实际模型与参数进入其 policy，分块必须 `page-bound-1.0.0`（跨物理页不合并，含末尾短块），`location.page` 用原始 `page_idx+1`。非 PDF、旧默认和已发布修订必须保持原 revision/manifest；非 PDF 的 legacy OCR 身份要懒取共用，不能因配置切换变成 disabled，也不能为此启动 MinerU probe。worker 在私有 home 写 `mineru-config.yaml` 并设 `MINERU_CONFIG`（上游不读 `MINERU_MODEL_BASE_DIR`），模型清单只由本机固定 probe 生成、人工审核，适配器不写；`.cache`/`.locks`/`.derived/ocr-rec` 可增长但派生缓存不是可信输入。禁止降级到旧 OCR。

## 验证与同步

```powershell
.\.venv\Scripts\python.exe -m pytest -q tests/test_knowledge.py tests/test_knowledge_lifecycle.py tests/test_knowledge_mineru.py
.\.venv\Scripts\python.exe -m pytest -q tests/test_knowledge_mineru.py -k mineru
```

测试覆盖读写并发、不可变引用、撤回/恢复各失败点、current state、双语/版本/分页及 PDF/OCR；可选环境导致的 skip 单列。MinerU 用受限 fake site（`mineru.parser.parse`、`pypdfium2`、精确 dist-info）覆盖两页原生/OCR、页码、跨页短文本、限额、错误不外泄、模型篡改/缺失、身份不匹配、状态、禁止旧 OCR 回退和非 PDF 身份不变；真实 4.2.3 验收由主协调在隔离解释器完成，不在测试中下载/联网。模型暴露变化加 interfaces/MCP 测试，starter 资源变化加 starter/delivery 测试。生产资料不为测试而重建、迁移或重抓；使用临时 catalog/home。同步 KNOWLEDGE、DATA_SCHEMA、API/SECURITY、OCR_BACKEND 和相关 ADR；大设计/任务文件继续保留历史时态。
