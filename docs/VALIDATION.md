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

私有 GaAs/Sumo 回归需要显式本地配置，不应把缺少私有数据的 skip 计作真实数据通过。
Windows 文件 symlink 权限不足可造成相应 skip；必须保留其原因。
历史 DSH tmp_path 兼容启动器只用于当时功能回归，不证明沙箱安全；当前阶段只按实际报告判断。

## 实际宿主与科学边界

[MCP](MCP.md) 记录 Windows、固定 SDK、DSH 隔离 bridge 与 Codex app-server 的具体调用/取消/断连差异。
不从服务端协议测试推断宿主协商版本，不把新 thread/连接恢复写成 Codex 自动重连。
原始 GaAs、POTCAR 正文及大文件保持既有只读/不读边界；模型和全局 profile 不为复验而变更。

## 阶段 3 独立候选与最终制品

冻结候选已由独立 tester 完成一次完整源码回归、Ruff、隔离 doctor 和离线可复现构建；资源/环境另经独立复核。实际结果、skip/warning 原因及原始报告统一在 [P0_STATUS](P0_STATUS.md)。
两条源码外非 editable 安装分别来自 direct-source wheel 与独立 sdist 派生 wheel，实际 console CLI、Python API、MCP 与 starter 闭环通过，环境不含可选科学后端。源码科学回归使用已有的显式本地环境，不能据此称新机科学环境全部重现，也未新增宿主/LLM/UI/视觉验收。
文档回填改变构建输入；该候选报告不自动覆盖最终制品。最终制品身份和定点复验结果只认外置 `output/stage3-20261113/release/manifest.json` 与 `output/stage3-20261113/completion.json`，不把最终 hash 写回 bundled docs。
NTFS hard link/no-replace 条件、部分写入残留与新空 home 恢复要求见 [DELIVERY](DELIVERY.md)。文档/链接检查不能替代最终包定点验收。
