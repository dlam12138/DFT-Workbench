# 专题：态密度（DOS）

## 这个专题回答什么问题

- 做 DOS 之前需要哪些计算阶段？
- `NEDOS`、`LORBIT`、`ISMEAR`、`NBANDS`、`ISPIN` 各自影响什么？
- 能量零点（费米能）应该怎么对齐，为什么不能默认用某一个值？
- 投影态密度（PDOS）需要额外什么设置？

## 前置条件与阶段依赖

1. 已完成结构优化。
2. 已完成一次收敛的静态 SCF，并保留 `CHGCAR`（以及需要时的 `WAVECAR`）。
3. 需要 PDOS 时，静态计算就要设置 `LORBIT`，否则后续无法补出投影信息。

## 必须核对的参数

| 参数 | 官方页面 | 本卡立场 |
|---|---|---|
| `NEDOS` | https://www.vasp.at/wiki/index.php/NEDOS | DOS 输出网格点数；影响曲线分辨率，不改变物理。 |
| `LORBIT` | https://www.vasp.at/wiki/index.php/LORBIT | 控制分波/投影输出；PDOS 必须设置。 |
| `ISMEAR` | https://www.vasp.at/wiki/index.php/ISMEAR | DOS 常用四面体方法，但有适用条件。 |
| `NBANDS` | https://www.vasp.at/wiki/index.php/NBANDS | 空带数目不足会导致高能区 DOS 不完整。 |
| `ISPIN` | https://www.vasp.at/wiki/index.php/ISPIN | 自旋极化体系要分别画自旋向上/向下。 |
| `EFERMI` | https://www.vasp.at/wiki/index.php/EFERMI | 费米能/能量参考的处理方式。 |

## 官方依据

- DOS 相关流程与绘图说明见 [Density of states](https://www.vasp.at/wiki/index.php/Density_of_states)（official，category 页面，指导章节可引用）。
- `NEDOS`、`LORBIT`、`NBANDS`、`ISPIN`、`EFERMI` 的定义分别以对应参数页面为准（official）。
- 展宽方法与 DOS 的关系见 [ISMEAR](https://www.vasp.at/wiki/index.php/ISMEAR) 与 [SIGMA](https://www.vasp.at/wiki/index.php/SIGMA)（official）。
- Sumo 的 DOS 绘图接口见 [sumo package reference](https://smtg-bham.github.io/sumo/sumo.html)（software docs）。

## 能量零点（重要）

- 不同来源可能用不同的能量参考：绝对本征值、静态 SCF 的费米能、或 `EFERMI` 指定的值。
- 画图与比较时必须显式记录用了哪一个参考；不能把不同参考的曲线直接叠在一起。
- GaAs 6.5.0 案例使用静态 SCF 的费米能作为共享参考（case_observation，仅限该案例的已验证范围）。

## 验收标准

- 记录：`ISMEAR`、`SIGMA`、`NEDOS`、`LORBIT`、`NBANDS`、`ISPIN`、能量参考来源。
- 检查 DOS 积分与价电子数是否大致一致（工程检查，不是官方判据）。
- 检查高能区是否因为空带不足而截断。
- 图形结果需要人工查看；文件校验通过不等于曲线正确。

## 失败分支

- PDOS 缺失：静态计算未设置 `LORBIT`，需要重算，不能事后补。
- DOS 曲线锯齿严重：检查 `NEDOS`、展宽与 k 点密度。
- 费米能处 DOS 不为零但体系应是绝缘体：检查展宽、k 点与自旋设置，而不是直接移动曲线。

## 适用范围

本卡不声明任何数值默认值适用于 6.5；所有具体取值以对应页面和本体系测试为准。
