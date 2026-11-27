# ADR 0001 — 插件运行时与命令总线

- 状态：接受
- 日期：2026-11-08
- 关联：PROJECT_SPEC §2、§3、§4

## 背景

DFT Workbench 需要同时服务 CLI、MCP Client、Python Notebook 和未来的其他 Agent。
如果每个入口各自实现参数校验、路径检查或科研计算，就会出现行为漂移和重复维护。

参考 Personal-Assistant 的设计，功能应按插件目录隔离，插件通过统一命令总线注册能力。
但 DFT Workbench 不能引入 DSH/Codex 专属运行时，也不能让插件直接 import 另一个插件的内部模块。

## 决策

1. 所有公开能力注册为命令：`registry.command("vasp.inspect_calculation", handler, owner="vasp")`。
2. CLI、Python API、MCP Server 都调用 `Runtime.call(name, params)`，只有一套参数校验和执行逻辑。
3. 插件通过 `PluginContext.call()` 调用其他公开命令，不直接 import 其他插件。
4. 插件只能注册自己命名空间下的命令，重复命令直接失败。
5. Phase 0 只加载项目内置插件，不开放任意目录动态加载。
6. 插件加载失败不能被静默忽略；`doctor` 和 `plugins list` 必须显示失败状态。

## 备选方案

| 方案 | 否决原因 |
|---|---|
| 每个插件独立进程/RPC | Phase 0 过重，调试和打包成本高；待性能/安全证据再引入 |
| CLI/MCP/Python 各自实现业务逻辑 | 必然产生参数和错误语义漂移，违反单一实现原则 |
| 直接 import 其他插件 | 插件耦合，无法独立启停和测试 |
| 第三方目录动态加载 | 权限、版本、供应链风险未解决 |

## 后果

- 新增功能只需新增/修改插件目录，三个入口自动获得能力。
- 插件边界清晰，但也意味着所有跨插件调用必须走公开命令。
- 处理器接收 `dict` 参数，依赖 Core 的 Schema 校验保证类型安全。
- 插件初始化异常会返回稳定错误码，不把内部堆栈暴露给 Agent。

## 约束

- 命令名是公开契约，改名视为破坏性变更，需要 ADR。
- 插件不得读取任意绝对路径；必须通过 `WorkspaceRegistry` 解析。
- 插件不得把文件正文写日志。
