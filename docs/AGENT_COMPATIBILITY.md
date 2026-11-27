# Agent 指令、技能与宿主兼容性

核查日期：2026-11-14。本文区分文件可读、宿主发现/渲染、模型实际获得/遵守，以及 MCP 业务调用；四者不能互相代替。当前科研/MCP 宿主验收仍只看 [P0_STATUS](P0_STATUS.md) / [MCP](MCP.md)，不是本页的指令加载验收。

## 1. 跨 Agent 约定

项目真源为[根 AGENTS](../AGENTS.md)，模块范围由其表格映射到 `docs/agents/<scope>/AGENTS.md`。这些指南不在源码祖先链，**所有 Agent 都要按根表主动打开**。不把读取 `services.py` 后宿主可能加载局部规则作为保障。构建资源限制和布局取舍见 [ADR 0011](adr/0011-agent-native-documentation.md)。

若 checkout 处于上层工作区，显式阅读实际存在的上级指令。更高优先级的系统和用户指令始终优先。

## 2. 宿主指令与加载边界

- Codex 启动时按项目根到工作目录查找指令，请按当前安装版本核对来源、优先级和预算。模块指南位于源码路径的祖先链之外，需要显式读取。[Codex AGENTS 文档](https://developers.openai.com/codex/guides/agents-md)
- 开发期间在 DSH 0.2.2-rc.1 对隔离的 loader 做过测试。根 AGENTS 和 CLAUDE 可发现，在模块指南目录内还可发现该目录的 AGENTS。模型是否遵循与 profile 是否启用插件需在实际会话核对。
- checkout 包含 `CLAUDE.md` 指针。加载行为取决于 Claude Code 版本和配置。[Claude Code 项目记忆文档](https://code.claude.com/docs/en/memory)
- sdist 维护者可直接读取根 AGENTS 和 docs。wheel 提供运行资源。

## 3. Skill 发现与同步

[Skills](../skills/README.md) 提供 Sumo 和 Origin 的绘图工作流。两份 Skill 各自规定输入、步骤和验证要求。
宿主实际加载的列表由其环境决定。使用宿主支持的方式加载，或在会话中显式读取对应的 `SKILL.md`。
源文件检查、自动发现、激活与运行需要分别核对。

## 4. 复核和升级

更换 Agent 版本/profile/工作目录时重新核对根与模块来源、预算/截断、override 和可选技能。不要为证明加载而重启活跃会话、修改全局配置或重复安装科学环境。宿主自动加载未证实时，任务仍可通过显式读取完成；报告明确这一局限即可，不能假称完成端到端验证。
