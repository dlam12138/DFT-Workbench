# 验证方法与证据入口

当前实现/验证矩阵、最新接受的测试数字、宿主版本及阶段 3 候选/最终制品边界统一在 [P0_STATUS](P0_STATUS.md)。
历史记录不属于当前验收范围；本页不重复维护历史测试数字。
本页说明如何解释证据，不另维护当前测试统计。

开发者按 [CONTRIBUTING](CONTRIBUTING.md) 选择模块测试、隔离诊断 home 及可复用的链接/工具表/版本/静态依赖检查；[API](API.md) 是待核对的公共入口。当前产品科学/宿主验收范围以 [P0_STATUS](P0_STATUS.md) 为准。

## 验证层次

1. 解析/行为回归验证明确输入、缺失/非法/越界与错误码；合成 fixture 不替代真实材料。
2. 真实 VASP 验证保留版本、材料、参数、源哈希、独立读取与科学限制，不把正常退出当收敛。
3. 接口验证比较 CLI/Python/MCP 的同一命令结果；宿主 direct-call 不替代 LLM/UI 工作流。
4. 导出/绘图分别核对文件哈希、数值回读、呈现和科学适用性；verified 不自动表示 visual_reviewed。
5. knowledge 验证不可变引用、A→B→A 当前选择、legacy 基线、失败 orphan、撤回与失败恢复、版本双侧过滤、OCR 身份/限额和分页。
6. MCP 验证完整 UTF-8 帧字节限额、单在途、硬超时/标准取消、启动竞争、EOF/服务死亡及 worker 后代回收；作用终止不等于输出回滚。
7. 交付验证在源码外、非 editable、无 system-site-packages 的独立 venv 进行；重复构建、资源扫描、安装与 starter 日志分别保留，见 [DELIVERY](DELIVERY.md)。

Phase 3 PR 1 的原生 reader 工程回归应分别覆盖 DOSCAR、EIGENVAL、PROCAR 的已支持布局、截断/尾随/坏值/尺寸限制、来源分页身份、POTCAR 等禁读哨兵，以及 CLI/Python/MCP 同参行为。合成 fixture 仅证明受测的格式处理，不扩大 VASP 版本、材料或 SOC/hybrid 科学接受范围。真实 GaAs 原生数据需通过显式 `DFTW_PRIVATE_GAAS_ROOT` opt-in 模块，并以 XML/Pymatgen 独立对照；结果更新到 [P0_STATUS](P0_STATUS.md)。

Phase 3 PR 2 的工程回归包含独立闭式 oracle 对 DOS/PDOS 选择与聚合、占据/带隙/简并、d-band M₀/M₁ 的核对，以及四类电子导出在 CSV/JSON 下的列、全行覆盖、独立 validate 和重哈希语义篡改。真实 GaAs opt-in 对照只读取 allowlist 内的 `5-scf`、`6-dos`、`7-band` 文件，并保留前后 hash；它不代表其他版本、材料、SOC/hybrid 或全布里渊区结论。成功的磁盘 `verified` 与科学状态分别记录，外部安装/构建及宿主验收不能由源码测试推断。PR 2 的实际验证命令、结果和范围记录在 [P0_STATUS](P0_STATUS.md)。

## 开发回归命令

```powershell
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\ruff.exe check src tests
$dftwReviewRoot = Join-Path (Get-Location) ("output/review-" + [guid]::NewGuid().ToString('N'))
.\.venv\Scripts\dftw.exe --home $dftwReviewRoot --config (Join-Path $dftwReviewRoot 'config.toml') doctor
```

[知识卡源码示例](../knowledge/workflow_cards/README.md)在默认 `tests/` 之外。另跑 `python -m pytest -q knowledge/workflow_cards/test_workflow_cards.py` 和 `python -B knowledge/workflow_cards/evaluate.py`，核对隔离运行、引用身份、实际漏检与误报。

私有 GaAs/Sumo 回归需要显式本地配置，不应把缺少私有数据的 skip 计作真实数据通过。
设定 `DFTW_PRIVATE_GAAS_ROOT` 后运行 `tests/test_private_gaas_data.py`。
分别核对 OUTCAR 运行头计数、XML 生成器、两份来源的相对路径和实际 SHA-256。
正常 EATOM 动能修正不能单独触发告警。检查和力导出须逐算例核对状态、告警与数值，
无效力不得写出文件。含额外错误的同一行和独立错误行由 `tests/test_vasp_p0.py` 覆盖。
Windows 文件 symlink 权限不足可造成相应 skip；必须保留其原因。
历史 DSH tmp_path 兼容启动器只用于当时功能回归，不证明沙箱安全；当前阶段只按实际报告判断。

## 科学数据表回归

`tests/test_table_export.py` 覆盖十种数据的 CSV 和 JSON，检查禁用依赖、缺失值、完整翻页、
上游修改、证据互斥、错误单位、无效数据和限额。改动数据后同时重算文件摘要、暂存记录和
表摘要，再断言不可接受的科学关系仍被识别。使用没有原始工作区的默认配置回读。
结合 `tests/test_interfaces.py` 验证不同入口的相同表值、独立操作 ID 和校验结果。
真实回放须分别统计行、文件、科学状态和拒绝项，复算关键数值，并检查原件哈希。
[归档证据](P0_STATUS.md#科学数据表回放)

## Quantum ESPRESSO 回归

`tests/test_qe.py` 覆盖独立启用、单文件守卫、记录限额、分页身份、数值和单位、末轮电子失败、
本征值告警、BFGS 计数与复算、目标压力和焓、力分项和可能的约束、两套应力冲突及截断。
`tests/test_interfaces.py -k qe_` 比较三入口的完整结构和失败原因。
`tests/test_delivery.py` 从源码运行 QE 独立分发冒烟函数。安装后的验证仍需执行分发流程。

复核真实输出时独立分轮，逐步核对估计、标记总能、自洽证据和力分项。若有外部验证用 XML，
先核对文件配对、迭代和 k 点数，注意其 Hartree 与文本 Ry 的二倍关系。不同常数组的
eV 参考值不能直接用作 Ry 打印精度的误差上限。产品不读取旁边的 XML。
[公开测试归档和冲突样本](P0_STATUS.md#pwscf-公开归档回放)

## Bader 回归

`tests/test_bader.py` 核对七列表、尾部、打印精度、带符号积分抵消、真空缺失、体积与单位、
周期边界和重合位点、同目录身份、跨页一致性、只读和禁读文件。三入口核对见
`tests/test_interfaces.py`。真实样本独立按打印位数重算残差，再核对配套结构。
[表与结构证据](P0_STATUS.md#bader-表回放)

## 轨迹回归

`tests/test_trajectory.py` 检查单帧、固定和变胞、负体积缩放、跨周期运动、偏斜晶胞、方向并列、
分块、损坏尾帧与跨页数据不一致。`tests/test_pagination.py` 验证嵌套数据与源缓存隔离。
`tests/test_interfaces.py` 验证三个入口的一致性。[真实轨迹核对](P0_STATUS.md#轨迹回放)

## 振动热力学回归

`tests/test_thermodynamics.py` 验证模式序号、四种频率单位、向量、投影完整性、截断、虚频和续页身份。
独立配分函数复核线性分子和谐振子，惯量张量特征值复核非线性转动，另查压力、简并度与对称数的方向。
`tests/test_interfaces.py` 覆盖 Python、CLI 和 MCP。真实固体回放只验证报告模式的数值和缺失处理。
另检查缺运行质量汇总时默认拒算、显式假设、汇总优先、重复或冲突记录及缓存隔离。
[气相数值复验](P0_STATUS.md#气相分子条件校正) · [验证范围](P0_STATUS.md#振动模式回放)

## 松弛位点顺序核查

`tests/test_structure_analysis.py` 穷举小矩阵的所有排列，另检查相近最优解、三方循环、
元素隔离、固定分量、选定周期方向、变胞、资源上限和分页。三入口比较见
`tests/test_interfaces.py -k structure_tools`。真实归档应独立求解位点指派并检查次优解，
还要确认默认查询的位移、约束与分页身份没有变化。[现有证据](P0_STATUS.md#结构分析回放)

## 静态能量回归

`tests/test_catalysis.py` 以合成 OUTCAR、XML、结构和输入覆盖半分子、整数反应配平、
正反候选能垒与来源拒绝。另用穷举排列核对同元素换序、跨边界平移和扰动，检查邻近候选
的一一对应、预算耗尽、硬链接与整组文件变化。配合 `tests/test_interfaces.py` 和 `tests/test_vasp_comparison.py`
验证真实 stdio 传输和原 R1 用途。真实归档的拒算不能替代同一研究体系的正向验收。
[当前证据](P0_STATUS.md#静态组合回放)

## 实际宿主与科学边界

[MCP](MCP.md) 记录 Windows、固定 SDK、DSH 隔离 bridge 与 Codex app-server 的具体调用/取消/断连差异。
不从服务端协议测试推断宿主协商版本，不把新 thread/连接恢复写成 Codex 自动重连。
原始 GaAs、POTCAR 正文及大文件保持既有只读/不读边界；模型和全局 profile 不为复验而变更。

## 阶段 3 独立候选与最终制品

冻结候选已由独立 tester 完成一次完整源码回归、Ruff、隔离 doctor 和离线可复现构建；资源/环境另经独立复核。实际结果、skip/warning 原因及原始报告统一在 [P0_STATUS](P0_STATUS.md)。
两条源码外非 editable 安装分别来自 direct-source wheel 与独立 sdist 派生 wheel，实际 console CLI、Python API、MCP 与 starter 闭环通过，环境不含可选科学后端。源码科学回归使用已有的显式本地环境，不能据此称新机科学环境全部重现，也未新增宿主/LLM/UI/视觉验收。
文档回填改变构建输入；该候选报告不自动覆盖最终制品。最终制品身份和定点复验结果只认外置 `output/stage3-20261113/release/manifest.json` 与 `output/stage3-20261113/completion.json`，不把最终 hash 写回 bundled docs。
NTFS hard link/no-replace 条件、部分写入残留与新空 home 恢复要求见 [DELIVERY](DELIVERY.md)。文档/链接检查不能替代最终包定点验收。

## 归档指纹验证

`tests/test_vasp_fingerprints.py` 验证默认扫描零正文读取、路径无关摘要、同尺寸异内容、
空输出和不完整集合、大小写、硬链接、读取前及汇总前变化、字节和目录上限。
结合 `tests/test_interfaces.py` 的 `scan_workspace` 用例核对 CLI、Python 与 MCP。
对只读归档需独立枚举七类 P0 文件，重算[规范摘要](DATA_SCHEMA.md#归档指纹)，核对每组路径、字节数和原件前后哈希。
容量实验应区分新进程、重复读取和可控存储冷缓存。只启动新进程无法消除操作系统缓存。
