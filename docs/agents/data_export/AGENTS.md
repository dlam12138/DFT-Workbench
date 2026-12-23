# Data export 开发指令

由[根指令](../../../AGENTS.md)指定用于 `src/dft_workbench/plugins/data_export/`。先读[插件能力说明](../../../src/dft_workbench/plugins/data_export/agent.md)、[ADR 0007](../../adr/0007-dataset-export-and-manifest.md)、[API](../../API.md)、[DATA_SCHEMA](../../DATA_SCHEMA.md) 的列/manifest/验证语义。

## 职责、接口与关联

`plugin.toml` 显式依赖 `vasp`。`plugin.py` 注册四个导出命令与 validate；`services.py` 对 P0 序列通过 `PluginContext.call("vasp.extract_series", ...)` 取值，对 `export_extxyz` 通过 `PluginContext.call("vasp.read_ionic_frames", ...)` 取值。`export_electronic` 只在该命令按需调用 `electronic_structure.*`，不得把分析插件加为 data_export 的硬依赖，也不能新增另一个 VASP parser 或分析算法。

`dataset_format.py` 按列定义写入和回读数据，`manifest.py` 处理版本识别与已发布对的独立回读，`output_paths.py` 守卫目标，`publication.py` 管理暂存、发布和恢复记录。`extxyz.py` 负责 `mlip.vasp_extxyz` 门禁过滤、`in kB` → `eV/A^3` 应力换算（`-0.1 / 160.2176634`）、LF UTF-8 序列化与独立语义回读；`publication.py` 的 `publish_extxyz` 复用 ADR 0012 manifest-last no-replace 流程。

`data_export.export` 支持 `ionic_energy`、`scf_energy`、`force_summary`；`data_export.export_electronic` 支持 dos、pdos、bands 和 d-band-center summary。`data_export.export_table` 的十种固定表及按需插件见 [ADR 0023](../../adr/0023-scientific-table-export.md)。三条入口均为 csv/json。调用者的 output_path 与 manifest_path 都相对 output_root；不增加自由绝对路径或模型覆盖开关。

## 独有约束与风险

- 同时预检数据文件和 `<data>.manifest.json`，避免覆盖任一文件；缺数据/无效力时先失败，不写成功产物。写前路径守卫可能创建 output_root 与所需父目录，文档须说明这个既有副作用；不会由此创建最终数据/manifest 文件。
- 列的名称、单位、物理定义、source_type 与实际 rows 同步维护。力范数列是 computed，SCF 迭代和离子步不能混为一列。
- 导出成功前逐行逐列数值回读；发布实现的 rel/abs 容差为 `1e-12`。比较不得用宽松 `zip`、bool/int 互换、隐式转型或把非法值替换成 null/0。
- `validate` 检查 manifest 结构与文件大小/hash，不重新计算科学内容。manifest 的 partial/warnings 与 verified 独立；不能抹去上游警告。
- 三种导出在暂存前复用计算目录只读守卫。V1 回读先检查每个目标的大小，用有界读取计算摘要，超限记录 `file_too_large`。
- 科学表由 `table_pages.py` 校验并串接公共页，`table_columns.py` 固定列和标量类型，`table_contract.py` 绑定证据，`table_validation.py` 核对跨列关系。沿用下述电子数据限额，位点块展开前先算总行数。避免通过缓存共享可变页或跨调用复用。
- 电子 V2 kind 使用 `electronic.py` 的固定列与严格 analysis 元数据。维持来源角色白名单、selection/group/segment 与期望行键覆盖；只验证能够由已发布数据独立重建的语义关系，不声称重算原始科学结果。
- 电子数据最多 50,000 行；单个数据文件 ≤min(16 MiB, `security.max_file_size_bytes`)，manifest ≤min(192 KiB, 同一文件上限)。在接收和扩展页、缓冲、序列化数据前累计预算；独立 validate 对相邻文件先 stat/限额再读取与散列。
- `data_export.export_electronic` 必须拒绝 dataset 不相关的选择字段。分析插件不可用时，在创建 staging 前返回 `PLUGIN_DEPENDENCY_MISSING`，已有 P0 导出不受影响。
- `publication.py` 对数据和 manifest 分别以同卷 hard-link 实现 no-replace；manifest-last 是 commit 点，两文件间不是原子事务。sharing violation、跨卷或不支持的 hard-link 必须失败关闭，不回退普通写入/replace。此能力只属于 data_export，不得推广到 starter。
- 失败后最终文件永不自动回滚；recovery JSONL 仅提供阶段线索，硬终止时可能落后于真实目录状态。自动清理仅限对象身份和内容仍与本操作一致的 staging 项；不能递归删除或依据路径前缀/hash 单独认领对象。

## 必须验证与同步

```powershell
.\.venv\Scripts\python.exe -m pytest -q tests/test_data_export.py tests/test_plugin_lifecycle.py
.\.venv\Scripts\python.exe -m pytest -q tests/test_data_export_publication.py
.\.venv\Scripts\python.exe -m pytest -q tests/test_electronic_export.py tests/test_table_export.py
```

核对成功、无效数据、路径逃逸、重复输出、损坏 manifest、电子 V2 删行/改列/重算 hash 的语义篡改。VASP 序列/API 变更检查相应上游和接口测试；真实导出回归按私有 GaAs opt-in 条件另验。同步 DATA_SCHEMA、API、CLI/MCP、ADR 0015、0023 和 agent.md；新格式须具备列/单位/回读策略，不能只增加文件后缀。
