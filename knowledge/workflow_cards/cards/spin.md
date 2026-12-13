# 磁性重启后磁矩变小，先查对称性和坐标基底

## 重启究竟继承了什么

先确认是否从已有磁化密度继续、是否从非磁性结果起步，以及元素和原子次序是否变化。新计算的 MAGMOM 可以给出初始磁矩并影响对称性。读取已有磁化密度时，MAGMOM 仍参与对称性判定。删掉它可能使原先区分的磁性位点被重新等同。核对实际生效的 ISPIN、读入记录和保留下来的对称操作。

## 总磁矩接近零

逐位点检查局域磁矩及正负排列。反向局域磁矩可以相互抵消。比较不同初始磁序时要同时记录结构、收敛、能量定义和投影方式。一次收敛不能证明找到了磁基态。

## SOC 图只有一个 up 标签

自旋轨道耦合和非共线计算要核实 LSORBIT、LNONCOLLINEAR 与 SAXIS。自旋磁矩的分量需要在给定的旋量基底中解释。单通道投影图里的 up 标签不能直接解释为独立的自旋向上通道。查看原始投影定义、轴方向和绘图告警，再决定哪些分量可以比较。

Review MAGMOM and symmetry on magnetic restart. Check the SAXIS spinor basis before interpreting magnetic moments or a spin projection.

依据见 [MAGMOM](https://vasp.at/wiki/index.php/MAGMOM) 和 [LSORBIT](https://vasp.at/wiki/index.php/LSORBIT)。
