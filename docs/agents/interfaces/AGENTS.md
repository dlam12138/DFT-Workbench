# Interfaces 开发指令

由[根指令](../../../AGENTS.md)指定用于 `src/dft_workbench/interfaces/`。必读 [API](../../API.md)、[CLI](../../CLI.md)、[MCP](../../MCP.md)、[SECURITY](../../SECURITY.md) 和 ADR 0005、0014、0026；本文件不依赖从源码目录自动发现。

## 文件、接口和依赖

- `python_api.py` 的 `Workbench` 是公开 Python 门面；`call` 返回 ResultEnvelope，`call_dict` 才返回 JSON 可序列化 dict；`close` 不持有后台会话。
- `cli.py` 配置 Runtime，并适配受信本地管理流程。`--home/--config/--json` 是顶层选项；通用业务入口是 `call COMMAND --params JSON`。
- `mcp_server.py` 生成工具列表/结果；`mcp_transport.py` 约束完整 UTF-8 帧；`mcp_process.py` 拥有独立 worker/进程树，`mcp_worker.py` 从固定协议快照恢复受限运行时。

不在本模块增加科学解析、另一套工具 Schema 或模型维护命令。新增公开签名需同步 Python 门面文档以及 CLI/Python/MCP 同参结果测试。

## 独有约束与风险

- stdout 只承载 MCP wire。完整序列化帧包含 text 和 structuredContent 两份数据及转义/元数据；不得只限制内层 JSON 或截断结果。短错误仍超限时关闭连接。入口平台拒绝也必须把诊断写到 stderr，即使显式传了顶层 `--json`；`mcp serve` 的 `WorkbenchError` 分支已按 `args.func` 固定走 stderr，普通 `--json` 仍输出 JSON 错误。
- 一条 MCP 连接最多一个执行中/回收中的工具调用；`tools/list` 保持响应。server 截止覆盖启动和执行，取消/EOF/服务死亡后的所有后代也要回收。
- worker 在进程约束准入前不得执行任务；Windows `WindowsJob`（`KILL_ON_JOB_CLOSE`）或 POSIX `PosixProcessGroup`（`start_new_session` + `_posix_guardian.py`）无法建立时拒绝执行，不退回后台线程。配置/工具/工作区使用连接启动时快照，活连接不能从磁盘扩权。
- MCP SDK 固定版本及私有 API 是明确耦合点；版本变更必须重验消息与进程边界。入站 `BoundedInput` 在 UTF-8/JSON 解析前独立执行有界深度上限 `MAX_JSON_DEPTH = 128`，避免 Linux 大栈上深度递归逃逸。本机支持 Windows、Linux 与 macOS；其他不受支持 OS 在读取配置、创建 home 或启动 worker 前被拒绝。[ADR 0026](../../adr/0026-cross-platform-local-host.md)（取代 [ADR 0014](../../adr/0014-windows-host-only.md)）
- `unknown`/`partial` 是有效业务结果，CLI 退出 0、MCP `isError=false`；只有 invalid/error 触发业务失败。不能从非空 data 推断成功。
- 取消和断连后的继续调用/重连取决于客户端；已有 DSH/Codex direct-call 记录不证明模型、UI 或指令加载。

## 必须验证与同步

```powershell
.\.venv\Scripts\python.exe -m pytest -q tests/test_interfaces.py tests/test_mcp_limits.py
```

CLI 管理项变化还检查 starter、配置、插件生命周期及 knowledge 相关测试。实际宿主测试先读 [DELIVERY](../../DELIVERY.md) 和 [Agent 兼容性](../../AGENT_COMPATIBILITY.md)，使用新隔离 scope/thread，不终止活跃会话。同步 API/CLI/MCP/SECURITY；协议/边界决策追加 ADR。不要把单元故障注入结果记作真实宿主验收。
