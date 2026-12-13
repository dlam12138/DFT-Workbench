# 作业结束后，先分开检查电子和离子停止条件

## 读哪份证据

打开同一次运行的末段。用 `vasp.check_convergence` 分别记录完成状态、末离子步的电子收敛和离子收敛。静态单点没有要优化的离子坐标时，离子判据可以是 `not_applicable`。运行末尾截断、关键标记缺失或来源冲突时保留 `unknown`。调度器显示成功也要做这一检查。

## 电子迭代碰到上限

核实实际生效的 EDIFF 和 NELM。通常既要检查连续电子步的自由能变化，也要检查能带能量变化。EDIFF 为零时会按设定步数迭代。触及步数上限是复核提示，不能单凭最后两个能量很接近就认定收敛。对照 OUTCAR 与 XML 的末步，先排除拼接运行和不完整文件。

## 为什么优化还没结束

看 EDIFFG 的符号。负值对应力范数的停止条件，正值对应相邻离子步能量变化。核对自由度、固定分量、是否用完 NSW 和明确的停止证据。只得到较小的均方根力，仍需检查最大的相关力。把这些证据与后续结构交接一起保存。

For an electronic convergence check, review the last SCF loop and NELM. Keep ionic stopping criteria separate from job completion.

依据见 VASP Wiki 的 [EDIFF](https://vasp.at/wiki/index.php/EDIFF) 与 [EDIFFG](https://vasp.at/wiki/index.php/EDIFFG)。此卡不指定通用阈值。
