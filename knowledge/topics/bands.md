# 专题：能带（bands）

## 这个专题回答什么问题

- 能带计算与静态 SCF、DOS 计算如何衔接？
- 路径（line-mode `KPOINTS`）怎么给，为什么需要非自洽步骤？
- 原胞、常规胞和超胞对能带折叠有什么影响？
- 费米能/能量零点怎么统一，为什么不同图之间会对不齐？

## 前置条件与阶段依赖

1. 结构优化完成。
2. 完成收敛的静态 SCF（提供电荷密度、费米能参考）。
3. 用 line-mode `KPOINTS` 做非自洽计算（保持 `ICHARG` 读取电荷密度的语义）。
4. 需要投影能带时，同时设置 `LORBIT` 并保证 `NBANDS` 足够。

## 必须核对的参数

| 参数 | 官方页面 | 本卡立场 |
|---|---|---|
| `KPOINTS` | https://www.vasp.at/wiki/index.php/KPOINTS | 路径模式、高对称点与分段写法以页面为准。 |
| `NBANDS` | https://www.vasp.at/wiki/index.php/NBANDS | 空带不足会使导带与带隙判断错误。 |
| `LORBIT` | https://www.vasp.at/wiki/index.php/LORBIT | 投影能带/轨道信息需要。 |
| `EFERMI` | https://www.vasp.at/wiki/index.php/EFERMI | 能量参考；不同任务之间要对齐。 |
| `ISMEAR` | https://www.vasp.at/wiki/index.php/ISMEAR | 非自洽步骤通常用固定占据/展宽，需与页面条件核对。 |

## 官方依据

- line-mode 路径与高对称点的写法见 [KPOINTS](https://www.vasp.at/wiki/index.php/KPOINTS)（official）。
- 空带数目的定义与默认行为见 [NBANDS](https://www.vasp.at/wiki/index.php/NBANDS)（official）。
- 能量参考与费米能处理见 [EFERMI](https://www.vasp.at/wiki/index.php/EFERMI)（official）。
- 能带结构绘图的官方流程见 [Bulk tutorial Part 1](https://www.vasp.at/tutorials/latest/bulk/part1)（official tutorial，示例为 Si，不是 GaAs）。
- Sumo 能带绘图接口见 [sumo package reference](https://smtg-bham.github.io/sumo/sumo.html)（software docs）。

## 原胞、常规胞与能带折叠（GaAs 案例）

- GaAs 的常规胞（conventional cell）含 8 个原子，原胞（primitive cell）含 2 个原子；用常规胞算出的能带会相对原胞发生折叠，看起来“多出”分支。
- 折叠不是计算错误，但若直接与文献原胞能带比较，会产生误读。
- 已验证的 GaAs 6.5.0 案例在常规胞上计算并用共享费米能参考作图；该结论仅适用于该案例的设置（case_observation）。

## 验收标准

- 记录：结构（原胞/常规胞/超胞）、`KPOINTS` 路径与分段、`NBANDS`、`EFERMI`、能量零点。
- 检查带隙是否与体系预期一致；检查是否有明显缺失的分支。
- 图与数据都要保留；导出文件校验通过不代表图像正确，需要人工查看。

## 失败分支

- 能带图整体平移：能量零点不一致，先统一参考再比较。
- 导带分支缺失：`NBANDS` 不足或路径能量范围不够。
- 路径不连续：`KPOINTS` 分段写错或高对称点顺序不对。
- 常规胞与原胞结果“不一致”：先判断是否为折叠，再谈物理差异。

## 适用范围

本卡不把任何示例体系（Si、GaAs）的数值结论外推到其他体系或 VASP 版本。

## 常见误区（2026-11-10 补充）

把常规胞与超胞的能带图直接叠在原胞文献图上比较，是常见误读来源；先确认胞的类型与高对称路径，再讨论带隙或分支差异。
