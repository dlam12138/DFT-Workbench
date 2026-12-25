# ADR 0034 — 显式多段 XDATCAR 重启衔接与中间帧原子交换核验

- **状态** Accepted
- **日期** 2026-12-25
- **关联** [结构分析](0017-structure-analysis.md)、[XDATCAR 轨迹读取](0020-xdatcar.md)、[同元素松弛位点顺序核查](0025-relaxation-site-order.md)

## 背景

[ADR 0020](0020-xdatcar.md) 的 `vasp.read_xdatcar` 严格面向单个编号 Direct `XDATCAR`，会拒绝重启编号回退（`trajectory_sequence`）；而 [ADR 0025](0025-relaxation-site-order.md) 的 `check_site_order` 仅比较松弛起止端点，无法区分两段连续保存帧之间的**协同物理原子交换**与**中途/接缝处的位点重排**。

此外，在缺少已验证 `POTIM`、采样间隔与统计收敛证据的前提下拟合扩散系数极易产出误导性数值。因此本决定仅收敛保留**显式多段重启衔接**与**中间帧原子交换核验**，明确裁剪物理时间推断与扩散系数拟合。

## 决定

在**零新增内置插件、零新增公开工具、零改动 `plugins/vasp/` 或 `plugins/data_export/`、零新增 wheel 非 `.py` 运行资源**（保持 12 个内置插件、59 个公开工具、默认 24 个、starter 3 个、37 项 wheel 运行资源）的前提下，在既有只读工具 `structure_analysis.trajectory` 上新增 4 个向后兼容的 opt-in 参数：

- `segment_paths`（可选字符串数组，2–16 个规范且互异的相对计算目录；与非 `.` 的 `calculation_path` 互斥）
- `seam_overlap_tolerance_a`（可选有限浮点数，范围 `0..1` Å；仅多段模式允许，默认 `0.0001` Å）
- `deduplicate_overlap`（布尔值，默认 `false`；仅多段模式允许为 `true`）
- `check_site_exchange`（布尔值，默认 `false`；单段与多段模式均可用）

省略 `segment_paths` 且 `check_site_exchange=false` 时，单段行为保持 `layout_version = "trajectory-1"`，其 `dataset_id`、`metadata`、`rows` 及 `data_export.export_table(dataset="trajectory")` 契约保持 100% 字节向后兼容。

### 1. 显式多段 `XDATCAR` 重启衔接（`layout_version = "trajectory-2"`）

- **纯公开页消费与完整物种核对**：逐段经 `PluginContext.call("vasp.read_xdatcar", ...)` 读取；即使调用方仅选定 `site_indices` 子集，仍通过 `read_full_species` 核对每段全部 `atom_count` 个原子的有序元素序列完全一致（不一致报 `CALCULATION_INVALID / segment_species_mismatch`）。复用单段解析缓存避免重复打开同一段 `XDATCAR`。
- **共享资源预算**：所有分段共用同一个 `ImageBudget`（`1,000,000` 候选镜像），合计限制原始位置数 `<= 512,000`（超限报 `record_limit`）、选中位置数 `<= 131,072`（超限报 `trajectory_limit`）。
- **接缝分类与受控去重**：逐接缝比对前段末帧与后段首帧（`cell_match`: `lattice_max_diff_A <= 1e-6` Å、`seam_step` 在后段首帧晶格下计算、`duplicate_source_sha256`、`configuration_relation`）：
  - `overlap_duplicate`：`cell_match` 且 `seam_step.maximum_A <= seam_overlap_tolerance_a` 且 `seam_step.ambiguous_sites == 0`；
  - `ambiguous_seam`：`seam_step.ambiguous_sites > 0`；
  - `cell_change_at_seam`：`not cell_match`；
  - `continued_step`：其余情况。
  仅在 `deduplicate_overlap=true` 且接缝分类为 `overlap_duplicate` 时剔除后段重复边界帧；绝不静默丢弃非重合帧或歧义帧，也绝不自动发现重启目录。若 1 帧重合段被去重至 0 帧，其 `linked_start_frame` / `linked_end_frame` 记为 `null`。
- **连续性与输出字段**：`trajectory-2` 保留 `source_files[]` 与 `source_dataset_ids[]`，逐行附加 `segment_index`（1 起）与 `segment_frame_index`（1 起），在 `metadata.segment_continuity` 汇总 `segments[]` 与 `seams[]`；`configuration_interval` 与 `elapsed_time_fs` 固定为 `null`。

### 2. 中间帧原子交换核验（`check_site_exchange=true`）

- 复用 [ADR 0025](0025-relaxation-site-order.md) 的精确整数缩放匈牙利最小权指派与约化代价交替环歧义检测（`site_order._assignment`），在每一对相邻保存帧（使用抵达帧晶格）以及起止端点（使用末帧晶格）上执行同元素最小平方位移匹配。
- 沿相邻帧逐步复合追踪置换 $\Pi_{\text{tracked}} = \pi_{T-1} \circ \dots \circ \pi_0$（任一步存在歧义即置 `None`），并给出 6 档确定性判定（按优先级）：
  1. `not_applicable`（少于 2 帧）
  2. `ambiguous_intermediate_step`（至少一个中间步出现近似等优置换）
  3. `step_reassignment_detected`（至少一个中间步出现更低 RMS 的改配置换，逐事件记录 `frame_index`、`from_frame_index`、`at_segment_seam`、置换环 `cycles`；同时捕获换后换回与 2 帧突变重标）
  4. `physical_exchange_supported`（全部中间步唯一且符合文件顺序，而起止端点存在唯一非平凡改配置换环）
  5. `endpoint_ambiguous_steps_consistent`（全部中间步唯一且符合文件顺序，但起止端点对称/歧义）
  6. `no_exchange_detected`（全部中间步与起止端点均唯一且符合文件顺序）
- **资源预算**：单步沿用 ADR 0025 限制（单元素 ≤ 128 位点、单步对数平方和 ≤ 32,768，超限报 `site_match_limit`）；另设全轨迹总评估预算 `len(frames) * pairs_per_step <= 131,072`（含起止端点检查，超限报 `site_exchange_limit`）。`reassignment_events` 与 `ambiguous_step_frames` 最多保留前 64 项并置 `events_truncated`。
- **诚实边界**：仅选定子集位点时 `scope="selected_sites"` 并告警未检查选区外同元素交换；采样间隔内发生的极快互换无法排除。

### 3. 明确裁剪与非目标

- 不推断 `POTIM` 或物理时间（`elapsed_time_fs` 始终为 `null`），不提供任何扩散系数或 MSD 斜率拟合。
- 不自动扫描或猜测多段重启目录，不自动重排原子坐标或编号，不修改原 `XDATCAR` 文件。

## 备选方案与取舍

- **扩展 `vasp.read_xdatcar` 自动拼接多个 `XDATCAR`**：被否决。破坏单文件哈希与 `xdatcar-1` 契约，且在重启检测失败时容易掩盖截断/错位。
- **仅靠起止端点判定原子交换**：被否决。两帧突变或换后换回都会误判。
- **加入假设 `POTIM` 的扩散拟合**：被否决。缺乏可验证时间步、温度/系综与统计误差证据时极易误导科学结论。

## 验证与后果

- **收益**：在不增加任何插件、工具或解析器耦合的前提下，支持显式多段重启连续性审查与中间帧/接缝原子交换核验，保持单段契约 100% 向后兼容。
- **边界**：当前通过 macOS arm64 合成轨迹、三入口同参及回归测试验证；尚未在真实多段重启 MD 集群归档上回放，亦未在 Windows/Linux 复跑。验证结果统一维护于 [P0_STATUS](../P0_STATUS.md)。

关联文档：[API](../API.md#轨迹检查) · [数据契约](../DATA_SCHEMA.md#轨迹检查) · [安全边界](../SECURITY.md#只读结构分析) · [当前状态](../P0_STATUS.md)
