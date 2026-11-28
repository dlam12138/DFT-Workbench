# 当前实现与验证矩阵

更新于 2026-11-28。本文件是唯一当前实现与验证状态矩阵。实现、测试、宿主调用、文件核验和科学适用性分别记录；未链接的历史证据不作为当前验收依据。

## 当前范围

| 能力 | 实现 | 验证与证据 | 限制 |
|---|---|---|---|
| Core、插件运行时、CLI/Python/MCP | 已实现；本机入口和构建仅支持原生 Windows | 三入口共用 Runtime；核心接口、配置和生命周期有自动化测试 | 仅内置插件；非 Windows 本机不受支持 |
| VASP 基础读取、收敛与比较 | 七类 P0 输入读取、逐文件守卫、收敛证据与可比性判断已实现 | VASP 6.5.0 GaAs 完整计算/XML 样本；缺失值、收敛状态和比较边界有合成回归 | 真实数据接受限 VASP 6.5.0；不读取 POTCAR 正文、WAVECAR 或 CHG/CHGCAR |
| 原生电子结构读取与分析 | 电子上下文、DOSCAR、EIGENVAL、PROCAR 只读读取；独立分析插件支持 DOS/PDOS、bands、采样路径带隙和 d 带中心 | 合成布局、三入口及 CSV/JSON 回读覆盖；VASP 6.5.0 GaAs 对照覆盖 DOS/PDOS、投影、能量参考和导出 | 真实数据限 ISPIN=1 且无 SOC/hybrid；采样路径结果不代表整个布里渊区 |
| CSV/JSON、manifest 与回读 | 逐文件 no-replace 发布、manifest-last、V1/V2 校验和电子结构 V2 数据集已实现 | 合成成功/失败、并发发布、独立进程校验和语义篡改反例 | 中断时可能只留下数据文件；verified 表示文件检查通过，不表示科学结论正确 |
| Sumo 六操作与旧 XML 五图 | 固定 typed 操作和兼容入口均已实现 | 工程测试验证输入映射、图表产物回读和负例 | 外部后端需单独配置；科学和视觉接受范围按实际输入限定 |
| Knowledge 检索、修订和引用 | FTS5 检索、不可变修订、当前状态、撤回与引用守卫已实现 | 隔离测试覆盖修订身份、检索、撤回/恢复和来源校验 | 命中不是科学结论；未知适用性不提升为版本确认 |
| PDF 与 OCR | 原生 PDF 提取、可选离线 OCR 和 MinerU PDF worker 已实现 | 合成原生文本、扫描页、页码引用、缺模型和输入上限回归 | OCR 文本不建立公式或参数事实；可选模型环境需另行配置 |
| Slurm 作业 | 可选 compute_jobs 插件提供桌面设置、只读预检、逐作业批准、SSH 提交、查询和结果取回 | Windows 本机设置保存/重开、离线预检，以及同一 Slurm 站点的低成本 VASP 作业验证 | 需要用户配置 SSH、站点和 VASP 环境；作业完成不等于科学收敛 |
| Slurm band 结果集 | schema 3.0 定义 band 结果集合，包含 EIGENVAL 与可选 PROCAR | 同一 Slurm 站点现场取回 8 个文件，其中 EIGENVAL 为 94,273 字节；清单如实记录 missing_files=["PROCAR"]。vasp.read_eigenval 回读通过；结果经三分区用户工作区归档 | PROCAR 取回和线路径 KPOINTS 的能带分析尚未现场验证；尚未验证第二个站点 |
| 三分区用户工作区 | workspace init/paths/collect 管理只读 inbox、输出根内的 runs 与 deliverables；收集使用 no-replace 和路径/大小守卫 | 自动化工作区与路径安全测试通过；现场归档包含计划、结果清单和 8 个结果文件 | 跨文件系统、不同 ACL 配置和既有用户数据迁移未接受 |
| 公开 Skills | 公开 VASP 研究流程、Sumo 绘图和 Origin 绘图三套 Skill 已纳入源码分发 | 公开文件清单、frontmatter、manifest 哈希和本地链接可自动核对 | 宿主是否自动发现或触发 Skill 需在各宿主独立验证 |
| v0.2.0 公开候选 | 源码、示例、演示图、公开 Skill、安装器及文档已同步；wheel 资源仍为 19 项运行资源和 8 项 starter 资源 | 本次公开测试、Ruff、只读文档检查与脱敏扫描结果见下节 | 本轮未执行完整可复现构建、源码外安装或正式发布 |
| 本机平台与交付 | 非 Windows 入口/构建提前拒绝；标准 wheel 使用 Windows 平台标签 | 定向平台测试和打包 allowlist 检查 | Windows x64 / CPython 3.13 是支持目标；其他本机平台未验证 |

### v0.2.0 公开候选验证

公开候选核心 pytest 为 257 passed、3 skipped（Sumo 可选后端缺失 1 项；当前平台无法无特权创建 symlink 2 项）；Ruff 为 `All checks passed!`。只读检查覆盖 55 份文档、433 个本地链接、87 个源码文件和 33 个公开工具，`errors=[]`、`unavailable_local_evidence=[]`。脱敏扫描覆盖 248 个文本文件，6 个命中均位于允许的审计/拒绝测试文件，意外命中为 0，禁用路径为 0。当前 Windows checkout 按 CRLF 行尾规则执行 `git diff --check`，退出码为 0。完整可复现构建、源码外安装和正式发布尚未执行。

## 现场结果摘要

band 结果集在同一 Slurm 站点以 schema 3.0 取回 8 个已核验文件。EIGENVAL 大小为 94,273 字节；由于本次输入未生成 PROCAR，结果清单保留 missing_files=["PROCAR"]。vasp.read_eigenval 成功读取该文件。计划、manifest 和结果文件经用户工作区收集流程归档到 inbox、runs 与 deliverables 三个分区；不据此声称 PROCAR 或线路径能带分析已验证。

## 验证边界

本矩阵记录当前实现范围，不替代该版本制品身份、可复现构建、可选科学后端、Origin 视觉检查或其他站点的独立验收。具体命令和接受条件见 [VALIDATION](VALIDATION.md)、[DELIVERY](DELIVERY.md) 与 [CONTRIBUTING](CONTRIBUTING.md)。
