# 开发任务与后续范围

当前实现、验证结果及阶段 3 候选验收与最终制品边界唯一维护在 [P0_STATUS](P0_STATUS.md)。
本页列后续任务方向。当前功能以 [P0_STATUS](P0_STATUS.md) 为准。

## 本次阶段 3

1. 统一文档契约和设计/实施边界，保持旧证据可追溯。
2. 提供只含六张入门知识卡及词表的离线 starter 和新空 home 初始化命令。
3. 明确 wheel/sdist 资源 allowlist、固定构建依赖、双干净源重复构建和 hash。
4. 在源码之外独立 venv 非 editable 安装，验收核心 CLI/Python、MCP 与 starter 本地入库/检索/读取。
5. 冻结候选的独立回归/交付验收已按报告回填状态矩阵；最终制品从回填后快照构建，身份及定点复验以外置 release manifest/completion 为准。

构建/安装命令及排除资产见 [DELIVERY](DELIVERY.md)。本阶段不发布、不提交生产库迁移、不修改全局配置或 installed skills。

## Phase 3 原生读取、分析与导出

PR 1 增加 VASP 原生 DOSCAR、EIGENVAL、PROCAR 读取和有界电子上下文命令，保留原始单位、来源身份和分页。PR 2 已增加可选 `electronic_structure` 插件，提供 DOS/PDOS、line-mode bands、sampled-path band gap 和 d-band-center 分析；另增加按需调用它的 `data_export.export_electronic` 与严格电子 V2 manifest/独立验证。

两插件均复用 VASP 公共命令；`data_export` 不硬依赖 analysis 插件，关闭时电子导出在 staging 前失败。真实材料/版本、自旋布局、宿主与最终制品的接受范围只记在 [P0_STATUS](P0_STATUS.md)，PR 规划不替代这些证据。

## VASP 计算作业首版

- 根据用户的计算目标、已准备的 VASP 输入和资源需求，生成可审阅的运行脚本。
- 在用户授权的计算服务器上提交并跟踪作业，将选定的结果文件接入现有的检查、分析、导出和绘图流程。
- 首版接入 Slurm over SSH。取得站点资料后，按实际分区、账户、启动环境和数据回传范围进行联调。设计和配置见 [ADR 0013](adr/0013-vasp-compute-jobs.md) 与 [作业工作流](COMPUTE_JOBS.md)。

## 后续仍需独立授权/资料的事项

- 新体系、VASP 其他版本、自旋/SOC/hybrid、选择性动力学/非共线和更多复杂输出的科学回归。
- 其他 MCP SDK、完整聊天 UI/LLM 工作流与完整 Windows ACL 安全验收；非 Windows 本机不支持，也不作为后续验收目标。
- 完整扫描指纹/重复计算识别；更多论坛按帖登记、独立标注与冷缓存容量评估。
- OCR 的公式/表格可靠性不能由当前文本 OCR 通过推定；继续回原页核验。

当前范围外的事项包括原始输入改写、远程 MCP、第三方动态插件、CHG/CHGCAR/WAVECAR 解析和 Parquet。全布里渊区极值、SOC/hybrid/非共线布局及其他 VASP 版本/材料也没有由 PR 2 自动接受。
