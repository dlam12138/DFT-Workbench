# 专题：静态 SCF（static SCF）

## 这个专题回答什么问题

- 优化之后如何做一次干净的静态自洽计算？
- `NSW=0`、`ISTART`、`ICHARG` 应该怎么配合？
- 为什么静态计算的“收敛”不能只看 `general timing` 正常结束？
- 静态 SCF 的能量应该引用哪一个定义？

## 前置条件与阶段依赖

1. 结构已经优化（或明确固定为某个实验结构）。
2. `ENCUT`、k 点、展宽已经确定，并在同一批计算中保持一致。
3. 静态 SCF 通常作为 DOS、能带和非自洽计算的电荷密度来源。

## 必须核对的参数

| 参数 | 官方页面 | 本卡立场 |
|---|---|---|
| `NSW` | https://www.vasp.at/wiki/index.php/NSW | `NSW=0` 表示不更新离子，是静态计算的基本标志。 |
| `EDIFF` | https://www.vasp.at/wiki/index.php/EDIFF | 电子自洽判据；静态能量对它的敏感度需要单独测试。 |
| `ISTART` | https://www.vasp.at/wiki/index.php/ISTART | 是否从 `WAVECAR` 读取波函数；影响初值与耗时。 |
| `ICHARG` | https://www.vasp.at/wiki/index.php/ICHARG | 初始电荷密度的构造方式；决定是否从 `CHGCAR` 读取。 |

## 官方依据

- 电子步收敛与算法背景见 [Electronic minimization](https://www.vasp.at/wiki/index.php/Electronic_minimization)（official，category 页面，理论章节可引用）。
- `EDIFF`、`ISTART`、`ICHARG`、`NSW` 的定义分别以对应参数页面为准（official）。
- 迭代自洽方法的方法学背景见 Kresse & Furthmüller 1996（`https://doi.org/10.1103/PhysRevB.54.11169`，method，仅登记 DOI）。

## 常见误区

- 把“任务正常结束”当成“电子自洽已收敛”。完成状态与收敛状态是两件事（official/工程约定）。
- 为了让流程跑通而放宽 `EDIFF`，然后在不同任务之间直接比较总能量（不应这样做）。
- 静态计算后继续用 `CHGCAR` 做非自洽计算，却没有记录能量零点与费米能参考（后续 DOS/能带对齐会出错）。

## 验收标准

- 记录电子步数、最终能量、`EDIFF`、`ISMEAR`、`SIGMA`、`NBANDS`。
- 需要比较能量时，确认成分、赝势、`ENCUT`、k 点一致；否则只报告数值，不做排序。
- 需要后续 DOS/能带时，确认 `CHGCAR`、`WAVECAR` 与静态 SCF 的设置一致。

## 失败分支

- 电子步用尽仍未收敛：检查 `ALGO`、`NELM`、混合参数和初始电荷密度，而不是只加大 `NELM`。
- 磁性体系收敛到不同磁态：记录初始磁矩与最终磁矩，不能默认得到基态（hypothesis，需多初值验证）。
- 警告提示力/应力不可用时，后续优化结论无效。

## 适用范围

本卡描述通用流程。具体数值（如 `EDIFF=1E-6`）属于 local_convention，必须由本体系的收敛测试确认，不能写成官方默认值。
