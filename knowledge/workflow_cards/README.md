# 用 12 张工作流卡离线复现检索

手头有一个已完成的计算，想知道先看什么证据、遇到缺项该停在哪里，可以直接读下表里的卡。想核对检索器能否找回对应来源，可以在 Windows、Linux 或 macOS 的仓库根目录用已有 Python 3.13 开发环境运行。

```powershell
.\.venv\Scripts\python.exe -B knowledge\workflow_cards\evaluate.py
.\.venv\Scripts\python.exe -B knowledge\workflow_cards\evaluate.py --query "NELM" --target-version 6.5.0
```

第一条命令离线建库、校验、评测并回放所有检索。第二条重新独立运行，最后额外查一个问题，显示至多五个标题、卡片路径、规范化正文的字符区间和片段编号。区间从零开始，含起点、不含终点。所有卡片版本适用性均为 `unknown`。例如带版本搜索 NELM 应给出 `partial`。请回到对应卡片和原始资料核对。

| 需要判断的问题 | 先读 |
|---|---|
| 作业正常结束，电子与离子分别收敛了吗 | [停止证据](cards/stopping.md) |
| 怎样配平两个吸附原子的气相参考 | [吸附能](cards/adsorption.md) |
| 续算后磁矩变了，SOC 投影怎样读 | [磁态与自旋](cards/spin.md) |
| 虚频能否直接取绝对值，局部 Hessian 能说明什么 | [振动](cards/modes.md) |
| 光谱峰展宽和空带数怎样排查 | [光学](cards/optics.md) |
| 气相校正需要哪些模式和质量依据 | [理想气体](cards/gas.md) |
| ACF.dat 的电子积分怎样对应结构位点 | [Bader](cards/basins.md) |
| 两帧间位移能否换算成实际时间 | [轨迹](cards/trajectory.md) |
| PWSCF 的末轮没输出力怎么办 | [末轮证据](cards/pwscf.md) |
| 数据表核验通过后为什么仍有缺项 | [回读与中断恢复](cards/verification.md) |
| 对齐能量零点后，能否从路径带隙推断绝缘 | [带边与参考](cards/edges.md) |
| 优化交给静态单点时怎样复核结构 | [阶段交接](cards/handoff.md) |

## 读懂报告

每次新建 `output/workflow-cards/<随机编号>/`。先按 `evaluate.py` 中的 SHA-256 核对固定的 [本地目录](catalog.toml)、[双语词表](vocabulary.toml)、[标注题](queries.toml) 和 12 张原创 Markdown 卡，拒绝字节变化及链接。只把核对过的副本登记到独立的 `home`。运行不读取用户配置，不安装依赖，不写 `config.toml`，不启动 PDF、OCR 或网络抓取。若提示指纹不符，先核对当前提交的文件及 LF 换行。已有结果保留，可用新目录复跑。

- `summary.json` 给出输入摘要、分语言指标、漏检与误报编号、逐题排序和 `citations`。用题号在题集找问法，用排序中的 `chunk_ids` 查引用。再按文档和修订号定位 `results/knowledge/normalized/<文档>/<修订>/document.txt`。程序检查每个片段的公开回读、位置和内容哈希，摘要不含片段正文。
- `bench_report` 指向 `results/knowledge/reports/bench-*.json`。该报告保留题目、标签、身份与时延。固定题集 SHA-256 为 `94102019fe32200fc78eaff210e7c9007d67a5fa811c0709f4bf3e3e54e2f89c`。中英文各 33 题，各有 27 题可回答、4 题无答案、2 题未标注。6 题带目标版本。主题筛选保留。
- 评分用 [metric 2.0](../../docs/KNOWLEDGE.md)。可答题前五条里任一备选文档出现就算命中。MRR@5 按第一个命中的片段名次算倒数，漏检记零。无答案题必须返回 `ok` 且零命中。未标注题只测运行。执行错误保留在原始报告，运行失败不发布成功摘要。题集与卡片同批编写，适合比较相同题目上的改动，不能代替外部盲测或真实用户验收。
- 加 `--synthetic` 单独压测一万和十万个合成片段。保留两个合成数据库，预留至少 150 MB 空间。合成查询不计入质量，时延不含 MCP 和模型生成。不同索引、机器、缓存状态下的时延不能直接比较。

## 开发核对

```powershell
.\.venv\Scripts\python.exe -m pytest -q knowledge\workflow_cards\test_workflow_cards.py
.\.venv\Scripts\ruff.exe check --no-cache knowledge\workflow_cards
```

上述示例仅在源码检出中提供。它与日常资料库、历史 121 题、离线 starter 六卡、Skill 安装包各自独立。示例未纳入 wheel 或 sdist。卡片原创文字按[项目许可证](../../LICENSE)提供。外部链接只用于查证，链接页面保留原有权利。涉及项目行为以同一提交的 [命令说明](../../docs/CLI.md)、[验证范围](../../docs/P0_STATUS.md) 与原始计算证据为准。
