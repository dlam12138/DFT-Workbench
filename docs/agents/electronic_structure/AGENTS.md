# Electronic structure 开发指令

由[根 AGENTS](../../../AGENTS.md)指定用于 `src/dft_workbench/plugins/electronic_structure/`。先读插件能力说明（[agent.md](../../../src/dft_workbench/plugins/electronic_structure/agent.md)）、[ADR 0015](../../adr/0015-electronic-structure-phase3.md)、[API](../../API.md)、[DATA_SCHEMA](../../DATA_SCHEMA.md)、[SECURITY](../../SECURITY.md) 和 VASP 模块指南。

## 职责与调用边界

- `dos.py`、`bands.py` 是纯数值/行变换模块；`reference.py`、`dos_analysis.py`、`band_analysis.py` 分别承载费米/SCF 参考门禁、DOS/PDOS/d 带中心与能带/带隙/PROCAR 投影编排；`services.py` 保持公共 `ElectronicStructureService` 入口、分页与缓存；`plugin.py` 仅注册四条只读命令。所有工具参数唯一声明在本插件 `tools.toml`。
- 只能通过 `PluginContext.call("vasp.read_doscar")`、`read_eigenval`、`read_procar`、`read_electronic_context` 读取数据。不得 import VASP 内部模块、直接读写文件、访问网络或修改 calculation。`electronic_structure` 只硬依赖 `vasp`。
- 一次顶层调用中的分页必须校验 command、选择参数、`dataset_id`、连续 offset、页数和来源身份一致；利用 Runtime 调用期缓存，不能在插件间复制 reader、保存整份数组或把游标/结果跨请求持久化。
- 缺失、unknown、partial、unsupported layout 保持不同语义。有限参数不能替代深层数据的 NaN/Inf、维度、索引、重叠选择和预算检查；错误返回固定稳定码/原因，不回显正文或 traceback。

## 科学契约

- DOS/PDOS 用 DOSCAR 原始 states/eV 谱。元素与位点取交集；组展开不超过 64，元素/轨道列表与位点列表均有界。拒绝 `p` 与 `px` 这类重叠选择、空选择，以及对 TDOS 的位点/轨道筛选。保留下自旋源符号。
- `energy_reference` 固定为 `file`、`calculation_fermi`、`scf_fermi`；转换仅为 `energy_eV = energy_raw_eV - E0`。费米能观察按原始数字打印分辨率交叉核对。跨计算 SCF 零点先检查结构顺序/晶格/周期位置、NELECT、电荷/自旋、ENCUT/XC/U、电子收敛及静态常规网格 SCF 证据。缺少 XC 或 Hamiltonian 身份时保持 unknown；未知不提升为兼容，固定电荷 DOS/band 不能作为 SCF。
- bands 只接受可证明与 EIGENVAL 顺序映射的 reciprocal line-mode KPOINTS。保留重复端点与原标签，按 `B=2π A⁻ᵀ` 在每段内累计 `distance_inv_A`；断点不加距离。普通 bands 不读 PROCAR；显式投影核对 `(spin,k,band,ion)`、坐标、权重、能量和占据。
- `band_gap` 始终覆盖完整采样路径、全部带和自旋，采用 `majority_v1`。直接性须先按全部简并边缘判定再裁剪展示位置；结论标 `sampled_path`，不外推整个布里渊区。
- d 带中心固定使用 `piecewise_linear_moments_v1`，窗端插值后解析累计 M₀/M₁。要求 `e_min < e_max` 且窗完整位于采样能网。零权重、缺 d 轨道和负谱分别返回 null 与固定 reason；不得把 null 转成零。

## 验证与同步

```powershell
.\.venv\Scripts\python.exe -m pytest -q tests/test_electronic_structure.py tests/test_vasp_electronic_readers.py
.\.venv\Scripts\python.exe -m pytest -q tests/test_electronic_export.py tests/test_data_export_publication.py
```

闭式 oracle 必须独立于生产积分函数；真实数据用显式 `DFTW_PRIVATE_GAAS_ROOT` opt-in，保留文件 allowlist/hash 检查且不复制数据。接口、列、零点、状态或错误变化同步 API、DATA_SCHEMA、CLI/MCP、SECURITY、ADR 0015 和 P0_STATUS。分析命令接入导出时也按 data_export 指南验证独立回读和禁用插件路径。
