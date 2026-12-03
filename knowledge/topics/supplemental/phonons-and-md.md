# 专题：声子计算与从头算分子动力学

## 先分开两类任务

声子计算从力常数得到振动频率与模式；从头算分子动力学（AIMD）传播有限温度下的原子轨迹。AIMD 的时间平均不能替代谐波声子，声子色散也不能证明有限温度采样充分。

## 声子流程

- 选择有限位移或 DFPT，先收敛结构、力、超胞、k 点和电子精度；力常数的对称化与声学和规则检查也要留证。
- VASP 提供 [Phonons](https://www.vasp.at/wiki/index.php/Category:Phonons)、[DFPT](https://www.vasp.at/wiki/index.php/Phonons_from_density-functional-perturbation_theory)、[PHON_DOS](https://www.vasp.at/wiki/index.php/PHON_DOS) 等路径说明；按选定流程生成力常数和态密度。
- `LPHON_DISPERSION` 配合 `QPOINTS` 在力常数已准备好的基础上进行 q 点插值；该参数自 VASP 6.3.2 起可用。它不生成缺失的力常数。
- IVDW 的相关修正不用于 DFPT 声子；遇到色散力需求时，核对方法页面的限制及所选声子流程。

## AIMD 流程

`IBRION=0` 用于分子动力学路径，`MDALGO` 选择动力学/恒温器算法。根据目标系综核对 `TEBEG`、`TEEND`、`POTIM`、`NSW` 与热浴设置；官方 [MDALGO](https://www.vasp.at/wiki/index.php/MDALGO) 页面要求相关分子动力学功能以 `-Dtbdyn` 编译支持。默认 makefile 模板自 5.4.4 含该选项，不代表用户二进制一定启用。

- [Molecular dynamics](https://www.vasp.at/wiki/index.php/Category:Molecular_dynamics)、[IBRION](https://www.vasp.at/wiki/index.php/IBRION)、[POTIM](https://www.vasp.at/wiki/index.php/POTIM)、[NSW](https://www.vasp.at/wiki/index.php/NSW)。
- 使用 AIMD 前先验证模型、时间步和能量漂移；系综、温控方法、温度变化和采样长度由科学问题确定，不使用统一推荐值。

## 失败分支与验证

- 声子出现虚频：检查结构是否处于局部极小值、力和超胞收敛、声学和规则及 q 网格，不直接把虚频删除。
- AIMD 温度/能量异常：检查时间步、系综、温控参数和电子收敛，记录是否发生结构重构；不要通过短轨迹宣称平衡。
- 特定功能不可用：核对 VASP 版本与构建宏，再核实输入文件和前置输出。

本卡的整体版本适用性为 unknown。LPHON_DISPERSION 与 MDALGO 中逐项注明的版本/编译事实只适用于对应功能，不构成通用版本支持声明。
