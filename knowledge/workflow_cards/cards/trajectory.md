# XDATCAR 轨迹的帧号、跨界与均方位移

## 一帧经过了多长时间

先核对任务类型。分子动力学中的 POTIM 给时间步，结构优化中它可控制离子移动步幅。再检查实际输出间隔、NBLOCK、是否拼接重启和是否缺帧。配置编号只用于定位保存帧。没有每段的步长和采样证据时，不给横轴填飞秒。

## 原子穿过盒子边界

用 `vasp.read_xdatcar` 核对每帧晶格、元素和位点顺序。用 `structure_analysis.trajectory` 选择连续帧与周期方向。相邻步在到达帧晶格中比较分数坐标，扣除均匀形变。若两次保存之间移动过大，最近像可能漏掉一次或多次穿越。并列最近像会让位移方向不唯一。

## 均方位移为什么中断

第一帧没有前一步。选定的位点遇到歧义步，或选区内第一次发生变胞后，解包累计的均方位移保持空值。独立的位点对距离出现并列方向时也要说明歧义。核对 `pair` 和选区，保留采样与映射限制。导出表的部分状态不能通过补零消除，也不能据此拟合扩散系数。

XDATCAR saved frames alone do not establish physical time. Check POTIM in a relaxation, cell changes, ambiguous images and sampling before interpreting a partial trajectory or MSD after export.

依据见 [NBLOCK](https://vasp.at/wiki/index.php/NBLOCK) 和 [POTIM](https://vasp.at/wiki/index.php/POTIM)。
