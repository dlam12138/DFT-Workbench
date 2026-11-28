# Agent 指令、技能与宿主兼容性

更新于 2026-11-28。本文区分文件存在、宿主发现、模型实际读取/遵守和业务工具调用；其中一项不能替代其他项。当前能力与验收边界见 [P0_STATUS](P0_STATUS.md) 和 [MCP](MCP.md)。

## 仓库指令

仓库根目录的 AGENTS.md 是项目工作指引，按任务表链接到 docs/agents 下的模块指南。模块指南位于源码目录之外，执行相关工作时应按根文件主动读取。上级工作区若提供额外指令，应由当前宿主按其规则加载。

Codex、Claude Code 和其他 Agent 宿主的自动发现行为取决于具体版本、工作目录和配置。需要某项规则或 Skill 时，显式打开文件并确认内容可读；文件存在或工具调用成功不能证明自动加载。

## 三套公开 Skill

[skills/README](../skills/README.md) 列出当前公开的三套 Skill：

- vasp-research-workflow：通用 VASP 研究流程及证据审查。
- vasp-sumo-plots：Sumo 绘图与分析操作。
- vasp-origin-tutorial-plots：可选 Origin 绘图及 OPJU 工作流。

Windows 下的 scripts/install-skills.ps1 使用 manifest 对文件逐项校验，提供 -List、-Check、-TargetDir 和默认拒绝覆盖的安装流程；-Force 会保留旧目录备份。当前 manifest 安装器面向 vasp-research-workflow。Sumo 与 Origin Skill 可由宿主按其支持的方式显式加载。

## 复核边界

文件库存、YAML frontmatter、manifest 哈希和本地链接测试只验证源文件结构。宿主发现、自动触发、执行步骤和实际科学结果需分别验证。不要将一次模型调用、单元测试或 fixture 通过写成所有宿主均已验收。
