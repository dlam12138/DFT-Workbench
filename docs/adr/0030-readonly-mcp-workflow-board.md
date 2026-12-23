# ADR 0030 — 可选只读 MCP 研究任务看板投影插件（`workflow_board`）

- **状态**：Accepted（2026-12-23 实施）
- **日期**：2026-12-23
- **关联**：[插件与 Schema](0002-plugin-manifest-and-tool-schema.md)、[路径安全](0003-workspace-and-path-security.md)、[接口同路与 MCP](0005-interface-parity-and-mcp-transport.md)、[三分区工作区](0016-user-workspace.md)、[确定性工序与 Policy Seam](0028-engineered-workflows-and-policy-seam.md)、[受控派生输入](0029-controlled-derived-input-generation.md)

## 背景

[ADR 0028](0028-engineered-workflows-and-policy-seam.md) §4 在 `runs/<task>/` 下建立了版本化科研任务看板、哈希链 `events.jsonl` 与统一审批闸（Policy Seam），并在决策中明确预留了一项窄扩展契约：未来若允许模型侧观察任务板状态与暂停门禁原因，必须只开放**只读投影**，严禁把 `approve`、`reject`、`run`、`review` 或任何副作用跃迁暴露为模型工具。

此前只有受信本机 CLI（`dftw workflow list/status`）可查看任务状态，模型在 MCP 会话中无法直接获知当前有哪些任务停留在 `pending_approval`、`pending_review`（`visual_review`、`diagnosis`、`input_review`）或 `failed`。

## 决定

### 1. 新增默认禁用的可选内置插件 `workflow_board`

在 `src/dft_workbench/plugins/workflow_board/` 下新增内置只读插件（`kind = "integration"`、`permissions` 全 `false`），**默认不加入 `core.enabled_plugins`**：

- 保持默认配置工具数为 **23**、独立 `starter` 工具数为 **3**（`core_echo`、`knowledge_search`、`knowledge_read`）。
- 启用全部内置插件后：内置插件 **11 → 12**、公开工具 **55 → 57**、wheel 运行时资源 **34 → 37**（`force-include` 映射 **42 → 45**）。
- 仅暴露两个 `read_only = true` 的模型工具：
  - `workflow_board.list`（MCP：`workflow_board_list`）：按工作区枚举 `runs/` 下任务板摘要，支持 `state`、`recipe_name` 筛选、`limit`/`offset` 分页、200 项 `issues` 上限与 192 KiB 响应预算；损坏目录以 `status = "partial"` 显式报告。
  - `workflow_board.status`（MCP：`workflow_board_status`）：返回单任务白名单字段投影、结构化 `pause_reasons`、步骤/清单 SHA-256 摘要、关联 Slurm 归档摘要；当 `include_events = true` 时校验 `events.jsonl` 哈希链并与 `workflow_state.json` 链尾一致后再返回有界尾部事件切片（`events_limit`）。

### 2. 冻结 MCP 工作区快照隔离

- `workspace_layout.configuration.get_user_workspace_paths` 与 `workflows.board` 的只读入口新增可选 `workspace_registry: WorkspaceRegistry | None = None` 参数。
- 当传入 `workspace_registry`（如 `workflow_board` 传入 `self.context.workspaces`）时，在读取磁盘 `workspace_layouts.toml` 之前优先核验 `workspace_registry.get(workspace_id)`；因此 MCP 连接启动后磁盘新注册的工作区在当前会话内仍以 `WORKSPACE_NOT_FOUND` 拒绝，防止经任务看板投影扩权。

### 3. 严格脱敏与零写权限边界

- 投影采用显式字段白名单：**永不返回**人类自由文本字段（`approval.reason`、`reviews[].note`、`events[].note`）和本机绝对路径（`inbox_path`、`runs_path`、`deliverables_path`）。
- 不提供任何准备、审批、执行、断点续跑、审阅、拒绝或关联作业工具；`pause_reasons[].required_action` 仅作只读引导提示，实际跃迁仍仅限受信本机 `dftw workflow`。
- `src/dft_workbench/core/audit.py` 的 `_BUILTIN_PLUGINS` 登记 `"workflow_board"`，审计日志沿用脱敏固定字段规范。

## 备选与理由

- **将 `workflow_board.list/status` 放入 `core/tools.toml`**：被否决。会直接打破 `starter` 仅暴露 3 个工具与默认配置仅暴露 23 个工具的既有交付契约。
- **在 MCP 中同时开放 `workflow.approve` / `workflow.run` / `workflow.review`**：被否决。违反 [ADR 0028](0028-engineered-workflows-and-policy-seam.md) “副作用与人工审批闸仅属受信本机入口”的信任边界。
- **直接透传完整 `workflow_state.json` 与 `events.jsonl`**：被否决。可能把人类审批理由、审阅备注和绝对路径泄漏进模型上下文。

## 后果与边界

- **收益**：启用该插件的 Agent 会话可在不获得写权限、不绕过审批闸的前提下，只读查询研究任务板进度、暂停门禁与经过哈希链校验的事件摘要，并与 CLI / Python 保持同参同结果。
- **边界**：只读状态投影不替代独立 `dftw workflow verify --verify-exports`，也不构成科学适用性或图像视觉审核通过。
