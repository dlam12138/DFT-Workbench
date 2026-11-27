# ADR 0002 — 插件 Manifest 与工具 Schema

- 状态：接受
- 日期：2026-11-08
- 关联：PROJECT_SPEC §3.3、§3.4、§6、§7

## 背景

需要让插件身份、版本、依赖、工具暴露范围和参数约束可审查、可验证。
如果把参数规则写在 Python 函数签名、CLI 参数和 MCP Schema 三处，最终会不一致。

## 决策

1. 每个插件目录包含 `plugin.toml`：
   - `schema_version = "1.0"`
   - `name`, `version`, `api_version`, `kind`, `description`
   - `entrypoint` 必须指向 `dft_workbench.plugins.<name>.plugin:register`
   - `depends`, `optional_dependencies`
   - `[permissions]` 声明读取、写入和网络意图（Phase 0 记录但不赋予额外能力）
2. 每个插件用 `tools.toml` 声明可暴露给模型的工具。声明只能引用该插件自己已注册的命令。
3. 工具 Schema 是唯一参数约束来源：
   - Core 用同一份声明做 CLI/Python/MCP 参数校验。
   - MCP `tools/list` 从声明生成 JSON Schema。
4. 工具名使用 `namespace.verb_noun`，MCP 名替换 `.` 为 `_`；映射冲突必须拒绝。
5. Phase 0 Schema 子集：`string`、`integer`、`number`、`boolean`、`array`（数组元素为标量），支持 `enum`、长度、范围、数量、`pattern`、`nullable` 和默认值；不支持任意嵌套对象。

## 后果

- 插件作者写一次声明，三个入口共享。
- 需要额外维护 TOML 和 Python handler 的一致性；测试覆盖所有权和 Schema。
- 未来加入写入类工具时，必须扩展权限模型和人工审批，不直接复用当前只读默认值。

## 拒绝的做法

- 从 Python 类型注解自动生成 Schema：Phase 0 可读性和跨语言审查不如显式 TOML。
- 允许插件声明其他插件的命令：破坏所有权和禁用语义。
- 允许任意 `object` 参数：难以做有界校验和 MCP 兼容。
