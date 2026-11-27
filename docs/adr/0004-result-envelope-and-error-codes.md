# ADR 0004 — 统一结果信封与错误码

- 状态：接受
- 日期：2026-11-08
- 关联：PROJECT_SPEC §6.2、§6.3、§6.5

## 背景

科研数据处理中，“解析失败”“文件缺失”“证据不足”和“执行成功但没有数据”是不同状态。
如果所有接口都只返回 Python 异常或自然语言，Agent 无法可靠地区分结果可信度。

## 决策

1. 所有命令返回 `ResultEnvelope`：

```json
{
  "schema_version": "1.0",
  "command": "vasp.inspect_calculation",
  "status": "ok | partial | unknown | invalid | error",
  "data": {},
  "warnings": [],
  "errors": [{"code": "STABLE_CODE", "message": "public-safe message"}]
}
```

2. `status` 语义：
   - `ok`：完整成功。
   - `partial`：核心数据可用，但缺少文件、字段或解析证据。
   - `unknown`：证据不足，不能判断。
   - `invalid`：输入或请求结构不满足要求。
   - `error`：执行/配置/插件失败。
3. 错误码集中在 `core/errors.py`，跨 CLI/MCP/Python 保持稳定。
4. `WorkbenchError` 只携带公开安全的 `message`；内部 traceback 写入本地审计日志，不进入 Agent 可见结果。
5. 数值字段带来源类型：`read`、`computed`、`interpreted`；缺失值保持 `null`/缺失，绝不填 0。
6. MCP `CallToolResult.isError` 只由 `invalid`/`error` 触发；`partial`/`unknown` 仍是有效结果，但必须读 warnings。

### 2026-11-16 现行实现补注

第 4 条保留“内部 traceback 不进入 Agent 可见结果”的约束，但本地审计也不再存 traceback。新审计行只记录固定且校验过的元数据；失败信封可通过 `errors[].details.event_id` 与日志关联，未知 command/tool 的 envelope command 固定为 `unregistered`。该随机关联字段是错误详情的增量字段，不改变稳定错误码、状态映射或 CLI/MCP 退出语义。旧日志不自动迁移；历史偏差与证据边界见 [SECURITY §11](../SECURITY.md)。

## 后果

- Agent 必须先看 `status` 和 `warnings`，不能只看 `data` 非空。
- 错误消息不能包含绝对路径或堆栈；调试需查本地审计日志。
- 未来增加错误码是向后兼容的；删除/重命名错误码需要 ADR。
