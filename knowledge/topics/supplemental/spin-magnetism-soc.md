# 专题：自旋、磁性与自旋轨道耦合

## 回答范围与前置检查

先区分非自旋极化、共线自旋极化、非共线磁性和 SOC。它们描述不同的自由度，不能只根据最终总磁矩或一个标签推断计算模式。

- 共线计算中，`ISPIN=1` 表示非自旋极化，`ISPIN=2` 表示自旋极化。需要比较可磁化的初态时检查 `MAGMOM`。
- 非共线计算使用 `LNONCOLLINEAR`，磁矩按向量处理，VASP 忽略 `ISPIN`。从 6.5.0 起，同时指定 `LNONCOLLINEAR=.TRUE.`、`ISPIN=2` 和 `MAGMOM` 会报错。`LSORBIT` 启用 SOC 并要求 PAW 数据。
- 非共线/SOC 的自旋坐标轴还涉及 `SAXIS`。检查实际二进制模式、对称性处理及输出磁化分量。
- 依据：[ISPIN](https://www.vasp.at/wiki/index.php/ISPIN)、[MAGMOM](https://www.vasp.at/wiki/index.php/MAGMOM)、[LNONCOLLINEAR](https://www.vasp.at/wiki/index.php/LNONCOLLINEAR)、[LSORBIT](https://www.vasp.at/wiki/index.php/LSORBIT)、[Spin-orbit coupling](https://www.vasp.at/wiki/index.php/Spin-orbit_coupling)、[Magnetism](https://www.vasp.at/wiki/index.php/Category:Magnetism)。

## 工作流对照

1. **非磁基线**：先确认物理问题允许非自旋极化，核对未启用非共线和 SOC，再使用 `ISPIN=1` 并保留结构、赝势和电子设置。
2. **共线磁性**：记录每个原子的初始 MAGMOM、磁序假设及多个合理初态；收敛到某一磁态不证明它是基态。
3. **非共线/SOC**：明确磁矩方向与 SAXIS，打开相应非共线/SOC 设置，确认 PAW 和可执行文件满足要求，再核对矢量磁矩和能带/态密度输出。

本卡不为特定元素指定 MAGMOM，也不提供通用 U、磁序或 SOC 能量差阈值。数值需由体系和收敛研究确定。

## 常见失败分支

- 自旋态塌缩或依赖初值：检查 MAGMOM 的原子顺序、局域磁矩输出和对称性，并比较多个初态。
- SOC 结果方向异常：复核 SAXIS、矢量分量坐标、非共线输入和二进制版本；不要只检查总能量。
- DOS/能带缺少所需自旋分量：检查 `ISPIN`、`LNONCOLLINEAR`、`LSORBIT` 与 `LORBIT` 等输出设置，并确认使用了正确阶段的 CHGCAR/WAVECAR。

## 验证与版本范围

分别检查电子收敛、磁化分量、对称性、能量和所采样的 k 点。全布里渊区带隙或磁基态结论还需额外采样与多初态验证。本卡的整体版本适用性为 unknown；参数页若有明确版本说明，以对应官方页面为准。
