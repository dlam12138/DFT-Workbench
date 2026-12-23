# Core 开发指令

由[根指令](../../../AGENTS.md)指定用于 `src/dft_workbench/core/`；本文件不是源码路径的自动祖先指令。先按根任务矩阵阅读 [ARCHITECTURE](../../ARCHITECTURE.md)、[PLUGINS](../../PLUGINS.md)、[API](../../API.md)、[DATA_SCHEMA](../../DATA_SCHEMA.md)、[SECURITY](../../SECURITY.md) 及 ADR 0001–0004、0014、0026。

## 入口、边界与关联

| 文件 | 需要维护的契约 |
|---|---|
| `runtime.py`、`context.py` | `call` 统一信封/错误/审计；`call_native` 供插件间调用并保留 handler 原返回值；顶层调用临时存储按 Runtime 与 owner 隔离、嵌套继承并在 `finally` 清理 |
| `registry.py`、`plugin_manager.py` | owner 作用域、依赖顺序、失败回滚、启停后命令及工具同时变化 |
| `tool_schema.py`、`tools.toml` | 有界扁平参数，默认值、nullable、拒绝未知字段及 MCP JSON Schema |
| `config.py`、`workspace.py`、`security.py`、`process.py` | 受支持宿主判定（`win32` / `linux` / `darwin`）与 `PLATFORM_UNSUPPORTED`、配置优先级、OS 默认 home（`DFTW_HOME` > `%APPDATA%` / `~/Library/Application Support` / `$XDG_CONFIG_HOME` 或 `~/.config`）、`msvcrt`/`fcntl.flock` 文件锁、`rename_directory_no_replace`、逐文件真实路径和大小守卫、macOS 根别名 ancestor-only 例外、进程树 containment（`WindowsJob` / `PosixProcessGroup` + `_posix_guardian.py`） |
| `models.py`、`errors.py`、`provenance.py`、`audit.py` | 版本化模型、稳定错误码、来源/输出哈希和日志边界 |

Core 不 import 科学插件内部逻辑或重型科学依赖。`plugin_manager.py` 的受限内置动态导入是发现机制，不是任意用户目录加载入口。插件权限字段目前是声明，不提供强 Python 沙箱，不能由 Manifest 推断进程隔离。

## 修改约束与已知风险

- 本机宿主支持 Windows、Linux 和 macOS（`SUPPORTED_PLATFORMS = {"win32", "linux", "darwin"}`）。`running_on_supported_platform()`/`require_supported_platform()` 是唯一判定入口（`running_on_windows()` 仅作兼容保留），`Config.load` 必须在读取配置前、`Runtime.__init__` 必须在创建 home 前调用；新增入口或后台启动路径不得绕过，其他 OS 一律拒绝，见 [ADR 0026](../../adr/0026-cross-platform-local-host.md)（取代 [ADR 0014](../../adr/0014-windows-host-only.md)）。
- `core.enabled_plugins` 是唯一启停真源；options 中不要再加并行的 enabled。配置相对路径以 home 为基准；`DFTW_CONFIG` 可独立影响配置选择，隔离验证应显式指定 config。
- owner 检查同时覆盖命令和工具注册；失败必须移除已注册能力。Schema 未声明的本地维护命令不经过模型工具参数规范化，不能直接扩为 MCP 工具。
- `Runtime.call` 用 `INVALID_ERROR_CODES` 映射 invalid/error；新增或调整映射须核对 API、CLI 退出码、MCP `isError` 和知识库错误表，不能只改某个入口。
- `PluginContext.temporary_storage` 只暴露本 owner 在当前顶层调用内的临时字典。Core 仅管理生命周期；不得把业务缓存、持久状态或跨请求游标放入 Core。`call_native` 独立调用也必须在返回/异常后释放自己创建的存储。
- 保护路径要核对目录、每个文件、links/junction、输出及 Windows 设备名（跨平台统一拦截保留组件字符/名，macOS 仅在祖先层级放行 `/tmp`、`/var`、`/etc` → `/private/*`）；仅检查字符串前缀不够。当前输出 guard 不是所有写入的竞争免疫证明，见 SECURITY。
- 新审计 sink 只接受固定且校验过的允许字段，日志异常消息与 traceback 禁止写入；失败以随机 `event_id` 关联。历史日志可能保留旧行，不自动迁移，详见 SECURITY §11。

## 验证与同步

在仓库根运行相应集合：

```powershell
.\.venv\Scripts\python.exe -m pytest -q tests/test_config.py tests/test_models.py tests/test_tool_schema.py tests/test_plugin_manifest.py tests/test_plugin_lifecycle.py tests/test_security_workspace.py
```

改 Runtime/信封还运行 `tests/test_interfaces.py`；改路径/配置再检查 `tests/test_vasp_p0.py`、`tests/test_data_export.py`、`tests/test_sumo.py`、`tests/test_knowledge.py` 和 starter。MCP 配置涉及生命周期时加 `tests/test_mcp_limits.py`。同步相应架构/API/安全/数据文档，重大边界变化追加 ADR，按根指令完成 Ruff 和结果分级。
