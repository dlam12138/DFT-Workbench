# ADR 0007 — Dataset Export Contract

- 状态：接受
- 日期：2026-11-08
- 关联：PROJECT_SPEC §6.5、§12.2；ADR 0003、ADR 0004

## 背景

P0 已有 VASP 序列提取，但数据无法交给 Origin、Python 或其他工具。导出必须可追溯、
不能覆盖原文件，也不能把“写入成功”误报为“数值可回读”。

## 决策

1. 导出由内置插件 `data_export` 提供，依赖 `vasp`，通过 `PluginContext.call`
   调用 `vasp.extract_series`，不复制 VASP 解析逻辑。
2. 对外命令：
   - `data_export.export`：CSV/JSON 导出。
   - `data_export.validate`：manifest 与输出文件重新哈希。
   插件命令必须位于插件自身命名空间；因此使用 `data_export.*`，不使用跨命名空间的
   `dataset.*` 别名。
3. 输出只允许写入 `security.output_root` 下的相对路径；默认不覆盖，路径经过
   `safe_relative_path` 与 `resolve_output_path`。
4. 每个数据文件旁生成 `<data-file>.manifest.json`，包含：
   schema/workbench 版本、插件与 parser 版本、数据集类型、列定义（名称、单位、
   物理意义、source_type）、源文件 size/SHA256、假设、警告、输出文件 size/SHA256。
5. 写入后立即回读：
   - CSV：逐行逐列解析并与内存行比较；
   - JSON：读取 `rows` 并与内存行比较；
   - 失败返回 `EXPORT_VERIFICATION_FAILED`，不返回 `ok`。
6. P0 仅支持 `ionic_energy`、`scf_energy`、`force_summary` 三种数据集；Parquet、
   DOSCAR/PROCAR/EIGENVAL 导出不属于 P0。

## 后果

- 导出结果具有可追溯的 manifest，且能独立校验。
- 真实数据导出仍需 P1 回归；当前测试只证明合成 fixture 的格式与数值回读。
- 未来新增格式或数据集时，需扩展 `tools.toml`、列定义和回读验证，不改变
  `security.output_root` 与不覆盖原则。

## 2026-11-19 实施补充

原决策中的命令、格式、列/单位语义、数据 JSON schema `1.0` 和插件调用方式继续有效。
manifest V2、同卷 hard-link no-replace 与 manifest-last 发布协议的当前设计见
[ADR 0012](0012-data-export-publication.md)。旧 manifest 仍按 legacy V1 校验；本补充不把
两文件发布描述为原子事务，也不扩展到 starter 或其他输出插件。
