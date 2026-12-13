# 气相分子的热力学校正缺了什么

## 先核对分子和质量

只对几何完整、没有被周期边界拆开的孤立分子使用 `thermodynamics.ideal_gas`。核实电子态、几何和振动来源一致。先用 `vasp.read_vibrations` 看 `mass_evidence`。缺少运行 POMASS 汇总时，不能从势头默认值推定实际质量。只有独立确认没有质量覆盖、同位素替换等情况，才可考虑显式 `assume_default_masses`，并把假设写入报告。

## 哪些模式不属于内部振动

多原子线性分子有三个平移和两个刚体转动自由度，非线性分子有三个平移和三个刚体转动。结合质量加权投影和模式位移确认各自的序号。遇到未解释的虚频或局部振动表，保留未定状态。不要按数值大小机械地删最低若干个模式。

## 可复核的结果

写明温度 K、气体分压 Pa、分子构型、转动对称数、电子简并度和剔除的刚体模式。核实理想气体及经典转动近似。分子 Gibbs 校正不含静态电子能，不能单独代表反应自由能。合并之前要检查电子参考、零点能是否已计入、化学计量和标准态。

For an ideal gas, record geometry, symmetry number, molecular mass and pressure. A Gibbs correction excludes the electronic energy. Review imaginary mode exclusions individually.

方法背景见 [ASE 理想气体与热化学说明](https://haozeke.gitlab.io/ase/ase/thermochemistry/thermochemistry.html)。模式和质量的准入规则按本工作台命令核对。
