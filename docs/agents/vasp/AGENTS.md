# VASP 开发指令

由[根指令](../../../AGENTS.md)指定用于 `src/dft_workbench/plugins/vasp/`。先读[插件能力说明](../../../src/dft_workbench/plugins/vasp/agent.md)、[DATA_SCHEMA](../../DATA_SCHEMA.md)、[API](../../API.md)、[VALIDATION](../../VALIDATION.md) 与当前 P0_STATUS 的 VASP 范围。

## 职责、入口与依赖

`plugin.py` 注册 P0 命令、独立结构读取与四个电子结构读取命令（另含 `plugin_info`），`tools.toml` 声明参数。`services.py` 负责 P0 逐文件守卫、序列与比较（比较规则与来源绑定谓词拆分为 `comparison_policy.py` 与 `comparison_evidence.py`）。`scan_fingerprints.py` 维护 P0 名单和可选的[归档指纹](../../adr/0024-archive-fingerprints.md)。默认扫描不得读取计算文件正文，指纹不得扩大到 POTCAR 或其他文件。版本、参数和势文件元数据由 `inspection_evidence.py` 组合，能量对齐由 `energy_evidence.py` 计算，收敛和交接复用 `convergence_evidence.py`。`vibrations.py` 读取单个 OUTCAR 的完整模式表，`parser/rigid.py` 验证质量加权投影。含虚频时保留 f/i，不自行选择平移或反应坐标。运行质量汇总优先，势头默认质量需显式声明假设并隔离缓存。见 [ADR 0019](../../adr/0019-vibration-thermochemistry.md)。`static_terms.py` 复用 P0 守卫与解析，限七个文件，禁止探查 POTCAR。静态组合的逐元素势信息、静态中性和角色检查由 [ADR 0018](../../adr/0018-static-chemistry.md) 与 [ADR 0032](../../adr/0032-catalysis-ts-spin-free-energy.md) 约束（默认 `neutral-static-pbe-v1` 保持不变，opt-in `catalysis-static-pbe-v2` 支持共线 `ISPIN=2`/`spin_audit`、`IVDW` 0/10/11/12、`LDIPOL`/`IDIPOL`/`DIPOL`、`ISMEAR` 0/1/2 与 `ALGO`/`IALGO` 匹配），不得在 R1 通用入口增加放宽排序的用途。`neb.py`（`vasp.read_neb`）只读 `00..N+1` 白名单图像文件并严禁接触 `POTCAR`/`WAVECAR`/`CHG`/`CHGCAR`/`LOCPOT`，实施 256 MiB 预算与 TOCTOU 复核。`bader.py` 只读既有 ACF.dat，不推断密度类型、单位或净电荷。固定文件和调用内缓存见 `table_reader.py`，归属条件见 [ADR 0021](../../adr/0021-bader-tables.md)。`trajectory.py` 只读 XDATCAR，重复头需同序元素和计数，保留文件帧次序和打印编号。轨迹页按位点分块，见 [ADR 0020](../../adr/0020-xdatcar.md)。`structure.py` 只读取明确选定的结构文件，验证计数与直接坐标约束并输出有界位点页。`electronic.py` 编排受限上下文和分页。`parser/` 按源文件处理原生格式与有界读取。结构、输入和 XML 继续使用各自声明的解析器。

本插件不依赖其他插件内部模块。下游 `data_export` 调用 `vasp.extract_series`，接口/知识卡/科学技能依赖输出含义；修改列名、来源、能量定义或状态时一并检查它们。

## 独有数据约束与历史问题

- 七个 P0 文件分别解析、逐个限额，不因目录已通过 guard 就绕过文件守卫。POTCAR 只走旧 P0 TITEL/ENMAX 元数据读取；外部解析器须禁用自动寻找/解析其正文。新电子结构命令必须使用固定 basename allowlist，不得调用会遍历 POTCAR 的 `inspect` 路径，也不得读取或散列 POTCAR/WAVECAR/CHG/CHGCAR/LOCPOT。
- 原生电子数据按 [ADR 0015](../../adr/0015-electronic-structure-phase3.md) 的固定格式、列布局、预算和分页契约解析。DOSCAR 位点谱单位是 states/eV，PROCAR 权重无量纲并区分 `ion`/`block_total`；禁止把 PROCAR 汇总行加到离子行。`occupation_raw` 不能被重标化或丢弃。
- `read_electronic_context` 保留 INCAR 请求与 XML/OUTCAR 报告；执行报告字段需合并且逐来源记冲突。费米观察的 `resolution_eV` 来自原始数值 token 的末位，用于按打印舍入核对，不能用固定宽松阈值掩盖冲突。
- Core 临时存储仅用于一次顶层 Runtime 调用；VASP owner 可存有界稀疏索引/摘要，不得跨请求保存游标、整份数值数组或计算结果。
- TOTEN、without entropy、sigma→0 与 pymatgen final_energy 是不同定义。force RMS 是原子向量范数的 RMS，不能变成逐分量 RMS。
- 保留电子、离子、完成三个证据轴；P0 的 `NSW=0` 或 `IBRION=-1` 静态语义与 Sumo worker 的局部判定分别测试，不能随意相互复制。
- 比较要求绑定 OUTCAR 的精确版本。解析成功的 XML 版本观察也绑定来源哈希，任一目录内的已知版本冲突阻断比较。OUTCAR 终态证据限最新运行及末步，警告使用固定文案。
- OUTCAR 的 `stress and forces are not correct` 导致相关力/应力不可用；保持 null，不用最后一块数值或零填充。没有 OUTCAR 时按已实现的 XML fallback 报告来源和局限。
- 比较要保留 composition、atom_count、Hamiltonian/阈值、KPOINTS mesh/shift、体积、ISIF/IBRION/ICHARG 与收敛差异；band 路径不同不能直接视为总能量趋势。
- 实际版本/材料接受只认 P0_STATUS；新增 synthetic fixture 不自动扩大 VASP 兼容矩阵。

## 验证与同步

```powershell
.\.venv\Scripts\python.exe -m pytest -q tests/test_vasp_p0.py tests/test_vasp_vasprun.py tests/test_potcar_metadata.py tests/test_vasp_fingerprints.py
```

序列/字段变化再运行 `tests/test_data_export.py` 和 `tests/test_interfaces.py`。原生 reader 变更还运行 `tests/test_vasp_electronic_readers.py`；`tests/test_private_gaas_electronic.py` 仅在显式本地数据条件下运行，skip 必须报告为未运行真实回归，私有数据不复制进仓库。同步 DATA_SCHEMA、API、插件 `agent.md`、相关技能/案例；读取器工程验证与更广的科学分析验收分开记录。
