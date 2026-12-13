# 吸附能为什么要先写出参考反应

## 先把一个超胞配平

列出吸附后表面、同一超胞的洁净表面和孤立参考物。标明吸附物个数、两面是否都吸附、覆盖度和自旋态。以两个表面 H 原子来自一个 H₂ 为例，整个超胞扣除一份 H₂。若报告每个 H 的吸附能，还要除以二。使用半个氢分子作每原子参考时，`reference_kind` 选 `half_diatomic` 并核实 `adsorbate_count`。

## 再检查各项能量

三项须采用同一种能量定义。TOTEN、无熵能量和展宽外推能量应分列。先用 `vasp.audit_static_terms` 复核版本、电子收敛、势证据、泛函、ENCUT、采样、展宽与晶胞。检查孤立参考的边界和真空收敛。工作台的静态组合只覆盖受限的中性非磁性 PBE 情形，不能为了通过检查就忽略必要的自旋或色散处理。

## 输出怎样写

用 `catalysis.adsorption_energy` 保留符号、单位和归一化分母。负值只表示选定参考下的能量降低。若输出缺值或指出冲突，列出涉及哪一项及缺什么证据。部分证据不足以直接排名，也无法给出指定温压的反应自由能。

For adsorption energy per adsorbate, match the clean slab, coverage and molecular reference. Keep TOTEN and energy without entropy separate.

单分子约定见 [VASP 表面吸附教程](https://vasp.at/tutorials/latest/surface/part2/)。教程材料和自旋设置的适用性需另查。
