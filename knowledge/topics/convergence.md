# 专题：数值收敛（convergence）

## 这个专题回答什么问题

- `ENCUT`、k 点网格、`ISMEAR`/`SIGMA` 如何影响结果，如何做收敛测试？
- 收敛测试应该按什么顺序做，判据是什么？
- 官方默认值能不能直接当作“已收敛”？

## 前置条件

1. 固定结构与泛函；先做 `ENCUT`，再做 k 点，最后检查展宽对目标量的影响。
2. 目标量要先明确：总能差、晶格常数、带隙、DOS 形状还是力。
3. 收敛测试的每一步只改变一个变量，其余设置保持一致。

## 必须核对的参数

| 参数 | 官方页面 | 本卡立场 |
|---|---|---|
| `ENCUT` | https://www.vasp.at/wiki/index.php/ENCUT | 平面波截断能；必须对目标量收敛，不能只看默认值。 |
| `KPOINTS` | https://www.vasp.at/wiki/index.php/KPOINTS | k 点网格/路径；不同目标量需要不同密度。 |
| `ISMEAR` | https://www.vasp.at/wiki/index.php/ISMEAR | 展宽或四面体方法；金属与绝缘体选择不同。 |
| `SIGMA` | https://www.vasp.at/wiki/index.php/SIGMA | 展宽宽度；过大平滑掉细节，过小收敛困难。 |
| `PREC` | https://www.vasp.at/wiki/index.php/PREC | 精度预设会约束基组与 FFT 网格。 |

## 官方依据

- 截断能定义与默认行为见 [ENCUT](https://www.vasp.at/wiki/index.php/ENCUT)（official）。
- k 点文件格式、自动网格与路径模式见 [KPOINTS](https://www.vasp.at/wiki/index.php/KPOINTS)（official）。
- 展宽方法与推荐使用场景见 [ISMEAR](https://www.vasp.at/wiki/index.php/ISMEAR)（official）。注意：该页面曾在 2025-10 被错误替换为 `EFERMI_NEDOS` 页面，随后由 VASP 开发者回退；引用时以回退后的页面为准，并记录访问日期（official + case_observation，见论坛帖 t=20427）。
- 展宽宽度的定义见 [SIGMA](https://www.vasp.at/wiki/index.php/SIGMA)（official）。
- 规则 k 点网格的方法学来源见 Monkhorst & Pack 1976（`https://doi.org/10.1103/PhysRevB.13.5188`，method，仅登记 DOI）。
- Methfessel-Paxton 展宽的方法学来源见 `https://doi.org/10.1103/PhysRevB.40.3616`（method，仅登记 DOI）。

## 推荐的收敛测试（local_convention）

1. `ENCUT`：从官方建议的下限开始，按固定步长增加，记录目标量；当目标量变化小于设定阈值时认为收敛，并留出安全余量。
2. k 点：固定已收敛的 `ENCUT`，逐级加密网格，记录目标量；金属体系同时检查 `ISMEAR`/`SIGMA` 的影响。
3. 展宽：对金属检查 `SIGMA` 对能量与 DOS 的影响；对绝缘体优先考虑四面体方法（`ISMEAR=-5`）并注意其适用条件。
4. 每个测试都保留输入、输出摘要和绘图数据；报告“在什么范围内收敛”，而不是只给一个数。

## 验收标准

- 报告收敛曲线、测试范围、相邻两档的差值、最终采用的数值及安全余量。
- 明确说明收敛是针对哪个目标量；总能收敛不代表带隙或力收敛。
- 不同收敛档位下的结果不能混在一起比较。

## 失败分支

- 曲线非单调：检查 k 点网格与对称性、展宽、以及是否改变了其他参数。
- `ENCUT` 很低时结果“看起来收敛”：可能是基组误差相互抵消，需要扩大测试范围复核。
- 金属体系用四面体方法导致收敛问题：改用展宽方法并重新测试（official 建议，需按页面条件核对）。

## 适用范围

本卡的测试顺序是工程约定，不是官方强制流程；官方页面只定义参数行为与适用条件。
