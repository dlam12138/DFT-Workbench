# 专题：HSE06 与 DFT+U 设置核对

## 先确定方法与问题

HSE06 属于屏蔽混合泛函；DFT+U 是对指定局域子空间施加修正。二者不是可互换的“带隙修正开关”。先说明所研究的物理量和所用方法，再依据官方定义搭建输入。

## HSE06 核对

HSE06 官方示例涉及 `LHFCALC=.TRUE.`、`GGA=PE` 和 `HFSCREEN=0.2`。这些是方法定义示例，不是对任意体系的收敛或精度保证。核对实际输入是否完整、赝势与基组是否一致，并按体系检查 k 点、截断能和带数。

- [List of hybrid functionals：HSE06](https://www.vasp.at/wiki/index.php/List_of_hybrid_functionals#HSE06)
- [HFSCREEN](https://www.vasp.at/wiki/index.php/HFSCREEN)、[Hybrid functionals](https://www.vasp.at/wiki/index.php/Hybrid_functionals)
- 官方资料没有在该方法条目中声明 HSE06 的起始 VASP 版本；对目标二进制应单独核实。

## DFT+U 核对

`LDAU` 启用方法后，`LDAUTYPE` 选择定义，`LDAUL` 指定受修正角动量通道，`LDAUU` 和 `LDAUJ` 给出对应参数。官方页面列出不同 `LDAUTYPE` 定义，包括 Liechtenstein、Dudarev、线性响应 U 与 type 1 的无交换分裂形式。按所研究的电子结构定义选择，不从其他材料复制 U/J 数值。

- [DFT+U](https://www.vasp.at/wiki/index.php/Category%3ADFT%2BU)、[LDAUTYPE](https://www.vasp.at/wiki/index.php/LDAUTYPE)
- 结合已有 [LDAU](https://www.vasp.at/wiki/index.php/LDAU)、[LDAUL](https://www.vasp.at/wiki/index.php/LDAUL)、[LDAUU](https://www.vasp.at/wiki/index.php/LDAUU)、[LDAUJ](https://www.vasp.at/wiki/index.php/LDAUJ) 页面核对数组长度和元素顺序。
- 对 d/f 态能带或非自洽计算，检查 [LMAXMIX](https://www.vasp.at/wiki/index.php/LMAXMIX)；Wiki 对 d/f 通道分别提示 4/6 的混合角动量上限要求，仍须结合计算路径确认。

## 失败分支与验证

- 结果对 U/J 极敏感：报告参数来源与敏感性，不挑选最接近预期的单点值。
- 非自洽 DOS/能带差异异常：检查前一自洽阶段的电荷密度、LMAXMIX 和泛函是否匹配。
- HSE 收敛困难：先核对混合泛函设置与版本能力，再检查电子算法、k 点、带数和初始波函数；不要把降低数值精度写成通用修复。

用结构、赝势、收敛参数和方法设置完整的计算记录验证。整体版本适用性为 unknown；除 meta-GGA 与 Hartree-Fock 混合明确自 VASP 6.4.0 起可用的说明外，不从该事实推断 HSE06 的起始版本。
