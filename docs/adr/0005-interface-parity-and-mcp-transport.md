# ADR 0005 — 三入口一致性与 MCP stdio

> 2026-11-08 接口设计基线。当前 MCP 限额/生命周期及限定真实宿主路径见 [MCP](../MCP.md)，实现/验证状态唯一见 [P0_STATUS](../P0_STATUS.md)。下文未验收措辞仅对应原阶段。

- 状态：接受
- 日期：2026-11-08
- 关联：PROJECT_SPEC §4、§7.4

## 背景

Codex、DSH 和其他 Agent 都通过 MCP 连接本机 Workbench；人类用户和 Notebook
也需要同一能力。不同的入口如果出现参数/Schema/错误差异，会使科研结果不可复现。

## 决策

1. 采用 `CLI -> Runtime.call`、`MCP tools/call -> Runtime.call_mcp_tool -> Runtime.call`、`Python API -> Runtime.call` 的单一调用链。
2. MCP 使用官方 Python SDK 的 stdio transport，配置为本地进程；不开放远程 HTTP。
3. MCP 工具名是命令名的点转下划线映射；`tools/list` 只返回当前启用插件和 Core 诊断工具。
4. Phase 0 的 `core.echo` 作为三入口一致性验收命令；VASP 工具也走同一链路。
5. MCP 只返回结构化 JSON 文本和 `structuredContent`；不返回自然语言包装、堆栈或绝对路径。
6. 每个入口的进程退出码/错误码独立于业务状态：
   - CLI 0 成功，2 业务/参数错误，1 doctor 失败。
   - MCP JSON-RPC 错误由 SDK 管理；业务错误放在 `CallToolResult.isError` + envelope。

## 后果

- Codex 和 DSH 不需要各自实现 VASP Parser，只需配置同一个 stdio 命令。
- 客户端的协议版本兼容性仍需分别做真实连接测试；Phase 0 已验证 MCP SDK 2025-06-18 兼容握手，但未声称 Codex/DSH 客户端已验收。
- MCP Server 不能提供任意 Shell/Python 执行入口。
