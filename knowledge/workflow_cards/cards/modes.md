# 看见虚频后如何判读振动模式

## 先确认符号和覆盖范围

在 OUTCAR 的原始振动模式表中，f/i 表示虚频，能量列可以印成正的幅值。用 `vasp.read_vibrations` 保留 `kind`、模式序号、频率、能量和质量证据。不要对虚频取绝对值再当成稳定振子加入零点能。检查是否只计算了部分自由度、是否有质量处理后的重复表、电子步是否收敛。

## 极小值和候选过渡态

若目标是极小值，查看异常模式的原子位移方向，确认结构残余力、位移幅度、电子精度、超胞和采样是否足够。低频不自动等于刚体运动。候选过渡态要查看虚频方向是否沿预期反应坐标，并独立验证沿该方向两侧连接的稳定构型。仅凭一个虚频不足以确认鞍点。

## 哪些结论需要暂缓

局部 Hessian 只探测选中的自由度。单点或单个超胞的模式也不足以证明整个布里渊区的动力学稳定性。说明模式范围和排除原因，保留未确定项。已有力常数和合适的路径时再考虑声子色散。

An imaginary frequency in OUTCAR needs an eigenvector check. One imaginary mode alone cannot prove a saddle point. Report the sampled subspace and any mode exclusions.

依据见 [VASP 有限差分声子说明](https://vasp.at/wiki/index.php/Phonons_from_finite_differences)。
