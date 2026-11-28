# ADR 0006 — Research Skill 的适配与分发

- 状态：接受；本决定只适用于公开来源编写并列入当前分发清单的 Skill
- 日期：2026-11-28
- 关联：[Skills](../../skills/README.md)、[DELIVERY](../DELIVERY.md)

## 背景

研究 Skill 需要跨 Agent 宿主复用，同时保持方法论指引与工作台当前工具能力、验证范围相符。不同 Skill 的文件结构和宿主发现方式并不相同。

## 决策

1. 公开 VASP 研究流程 Skill 由公开参考资料独立编写，随 manifest 记录文件清单、用途和 LF/CRLF 哈希。
2. Windows manifest 安装器只复制清单中列出的文件；提供只读 -List、完整性 -Check 和精确 -TargetDir。默认拒绝覆盖；-Force 先暂存并验证替换目录，保留旧目录备份。
3. Sumo 和 Origin 绘图 Skill 保持独立的公开目录与宿主说明。它们尚无安装 manifest，因此由宿主支持的流程显式加载。
4. Skill 描述不得超出工作台已实现的公共工具能力和 P0_STATUS 接受范围。文件检查、宿主自动发现和科学结果分别验证。

## 后果

公开源码分发可以逐文件复核 VASP 研究流程包；绘图 Skill 继续以源目录和宿主文档交付。更新仓库文件不会自动覆盖用户已安装的副本，也不能证明某个宿主会自动加载它们。
