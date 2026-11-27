# 专题：结构优化（relaxation）

## 这个专题回答什么问题

- 给定一个初始结构，如何用 VASP 得到可信的平衡结构？
- `IBRION`、`ISIF`、`NSW`、`EDIFFG` 之间是什么关系？
- 什么时候需要优化晶胞，什么时候只优化离子位置？
- 优化结束的标志是什么，`reached required accuracy` 能说明什么、不能说明什么？

## 前置条件与阶段依赖

1. 先确定体系、自旋状态、交换关联泛函和赝势，再谈优化参数。
2. 优化前必须已经做过 `ENCUT` 与 k 点收敛测试；否则“优化收敛”只对当前数值设置成立。
3. 优化结果通常作为后续静态 SCF、DOS、能带的输入结构，不要在同一目录里反复覆盖原始输入。

## 必须核对的参数

| 参数 | 官方页面 | 本卡立场 |
|---|---|---|
| `IBRION` | https://www.vasp.at/wiki/index.php/IBRION | 决定离子如何更新；不同算法对初始结构敏感度不同。 |
| `ISIF` | https://www.vasp.at/wiki/index.php/ISIF | 决定是否放开晶胞形状/体积；只有需要晶格常数时才放开。 |
| `NSW` | https://www.vasp.at/wiki/index.php/NSW | 离子步上限；`NSW=0` 表示不做离子更新（静态计算）。 |
| `EDIFFG` | https://www.vasp.at/wiki/index.php/EDIFFG | 离子收敛判据；符号决定用能量差还是最大力作为判据。 |

## 官方依据

- `IBRION` 的算法选项、默认行为和适用场景以 [IBRION](https://www.vasp.at/wiki/index.php/IBRION) 页面为准（official）。
- 晶胞自由度与应力张量的关系以 [ISIF](https://www.vasp.at/wiki/index.php/ISIF) 页面为准（official）。
- 离子步数与静态计算的定义以 [NSW](https://www.vasp.at/wiki/index.php/NSW) 页面为准（official）。
- 离子收敛判据的符号约定以 [EDIFFG](https://www.vasp.at/wiki/index.php/EDIFFG) 页面为准（official）。

以上页面在采集时都没有声明适用的 VASP 版本，因此适用性记为 `unknown`；本项目只在 VASP 6.5.0 的 GaAs 案例上做过实际验证（case_observation）。

## 推荐的验证顺序（local_convention，需按体系实测）

1. 固定实验/文献晶格常数，只优化离子位置（放开坐标，不放开晶胞）。
2. 用优化后的结构做 `ENCUT` 与 k 点收敛测试。
3. 需要晶格常数时再做 `ISIF` 放开晶胞的优化，并检查残余应力是否可接受。
4. 最后做静态 SCF，作为能量与电子结构参考。

## 收敛与验收

- 优化“正常结束”只表示 VASP 走完了允许的离子步；是否真的收敛要看力/能量判据和 `reached required accuracy` 的信息。
- 验收时必须同时记录：最终结构、最大力、应力、`EDIFFG`、`ISIF`、`NSW`、以及是否触发步数上限。
- 如果 `NSW` 用尽仍未达到判据，应报告“未收敛”，不能把最后一帧当作平衡结构。

## 失败分支

- 力与应力被 VASP 标记为不可用时，不得用零值代替；先检查计算设置与输出警告。
- 优化震荡或离子步用尽：先检查初始结构、`ISIF` 是否放得过宽、`EDIFF` 是否过松。
- `IBRION` 算法与体系不匹配时，改用更稳的算法并减小初始步长（hypothesis，需实测）。

## 适用范围

本卡是流程性约定，不替代官方参数定义。GaAs 6.5.0 的具体数值只在该案例范围内成立，不外推到其他体系或版本。
