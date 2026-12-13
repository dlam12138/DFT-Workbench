# Knowledge corpus 维护指令

由[根指令](../../../AGENTS.md)指定用于仓库 `knowledge/` 的受控资料，不代表授权维护生产语料。先读 [KNOWLEDGE](../../KNOWLEDGE.md)、[OCR_BACKEND](../../../knowledge/OCR_BACKEND.md)、[DELIVERY](../../DELIVERY.md) 和 ADR 0006/0009。

## 文件与使用者

- `catalog/sources.toml` 是完整来源目录；`catalog/starter.toml` 是仅六张自有卡的本地子集；`vocabulary.toml` 参与同一建索引/查询策略。
- `topics/*.md` 是六张入门卡，`topics/supplemental/` 和 `versions/` 是完整目录的补充专题和版本卡。`cases/gaas-6.5.0-summary.md` 是限定材料/版本的脱敏案例；`evaluation/queries.toml` 与 `environment.md` 记录标注和评测范围。
- [workflow_cards](../../../knowledge/workflow_cards/README.md) 是源码示例，具有独立目录、词表、输入哈希和固定题集。用其 `evaluate.py` 与 `test_workflow_cards.py` 在隔离目录复验。变更输入时核对哈希和版本依据，分别保留原始与变更后的评分，避免混入日常库、历史题集或 starter。
- `catalog/ocr-model.json` 与 `scripts/` 是可选 OCR 身份/安装核验资料，模型与安装 site 不进仓库。
- 使用者是 knowledge 插件、研究 Skill 和 starter。starter 的八项源资源在 `starter.py` 与 pyproject 映射/构建白名单中交叉验证。

## 资料规则与风险

- 新来源核对 schema、集合、source_type、access、redistribution、版本证据、reviewed_at 与 ingest。登记 link_only 不等于已抓取或已索引；不把未知版本写成已验证。
- 卡片写清依据、前置条件、失败分支、验证方式；官方说明、本地约定和单一案例分开。不要从 OCR 公式/数字或 GaAs 经验创造通用参数。
- URL 登记不自动授权网络抓取；本次文档任务不 fetch/rebuild/tombstone/unlock 生产库，也不联系历史任务书中的会话。变更 catalog 会即时影响访问守卫，撤回/恢复须先确认维护范围。
- 标注 expect 是替代支持文档集，主指标为 Hit@5；不能把它改称标准 Recall，不能为凑分修改无答案/冲突集。人工标注与合成容量数据分开。
- 源代码、目录和版本化自有卡可审查提交；快照、提取正文、索引、OCR 页面、第三方/私有材料留在忽略的 output。可构建不等于已获公开再分发许可。

## 验证与同步

卡片/目录变更先用隔离 catalog/home 验证，不向生产索引写入。执行适用的 `tests/test_knowledge.py`；starter 六卡/词表或映射变更加 `tests/test_starter.py tests/test_delivery.py`，保留 known/unknown 适用性。OCR 安装/校验步骤只在维护任务明确需要时执行。同步 KNOWLEDGE、OCR_BACKEND、相关 Skill 和实际证据；历史质量数字不刷新成当前快照。
