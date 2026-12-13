# PWSCF 输出结束了，为什么末态还不能用

## 从哪个自洽轮次取数

先用 `qe.inspect_calculation` 查看 JOB DONE、电子证据和离子证据。用 `qe.read_scf` 分开查看轮次和电子步。每轮电子迭代重新编号，普通能量估计和带标记的总能要分开，保留 Ry 或 eV 单位。收敛失败后的估计值不能代替自洽总能。

## 末轮没有力

用 `qe.read_forces` 核对最后观测轮次、力的单位和完整性。若末轮缺力，记录缺失。确实要回顾旧几何时才指定 `cycle_index`，并标明轮次。受约束的分量可能导致逐原子力与程序汇总范数不同，需回查固定坐标和输入证据。

## 变胞目标压力

变胞 BFGS 结束后可能还有最终自洽复算。优化时报告的焓与末轮电子总能要分别说明，并核对体积和外压项。有已知输入和变胞压力判据时，才把目标压力换成 kbar 传给 `target_pressure_kbar`。不从输出瞬时压力猜目标。检查 `diagnostics` 中的缺项或矛盾，再决定能否报告终态。

Quantum ESPRESSO PWSCF review separates the JOB DONE marker from ionic convergence. Check the pressure target for variable cell BFGS, enthalpy, final SCF and any constrained forces.

依据见 [Quantum ESPRESSO pw.x 输入说明](https://www.quantum-espresso.org/Doc/INPUT_PW.html)中的 press、press_conv_thr 和 forc_conv_thr。
