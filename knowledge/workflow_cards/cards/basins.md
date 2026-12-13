# Bader 盆积分怎样对应到原子位点

## 必须知道积分的是什么

先记录产生 ACF.dat 的计算、实际积分的场、划分盆的参考密度、长度单位及结构版本。用 `vasp.read_bader` 读原表。CHARGE 只是积分列名，电子数密度和自旋密度的积分含义不同。确认哪些电子计入、价电子参考与正负号约定之前，不给原子贴净电荷或氧化态标签。

## 先查总量，再查位置

逐行相加并计入真空项，将残差与各打印列的舍入界比较。缺少真空项或精度不足时明确写出限制。已知密度种类和长度单位时，再用 `structure_analysis.bader_sites` 指明 POSCAR 或 CONTCAR。检查原子数、原顺序最近像、最大位置误差以及原子盆体积加真空体积与晶胞体积的一致性。

## 位置和体积一起不符

优先复核 Å 与 bohr 声明、计算目录和位点次序。换算体积要用长度因子的三次方。不要仅因另一种单位能通过检查就反推单位。若 `blocking_reasons` 非空，保留未归属的原表，并独立检查网格收敛。

For Bader charge transfer, check the reference and sign convention. Vacuum charge and rounding balance alone cannot identify the integrated field.

密度文件背景见 [VASP CHGCAR](https://vasp.at/wiki/index.php/CHGCAR)。这里的检查只读既有 ACF.dat 和指定结构，不加载密度网格。
