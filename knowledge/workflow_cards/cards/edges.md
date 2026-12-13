# 路径带隙与态密度的能量零点

## 先确定采样范围

高对称线路径只包含一部分 k 点。用 `electronic_structure.band_gap` 查看采样范围、占据和警告。路径带隙为正仍可能遗漏其他位置的价带顶或导带底。需要全布里渊区判断时，另查覆盖充分的网格证据。展宽后的态密度看似非零也要先复核分辨率和展宽方法。

## 两张图的零点不同

记录能带与 DOS 各自使用的参考能量和来源。线模式采样给出的费米能一般不适合充当自洽参考。检查同一体系、晶格、电子结构设置、自旋和版本。若条件允许，使用可追溯的同一自洽费米能，将两份原始能量各减一次共同零点。

## 怎样排除重复平移

查看图数据与实际记录的零点。若后端已做平移，先还原其参考再转换。用已知原始能级逐点检查图上位置。看不出零点来源或存在不相容的计算设置时，保留各自参考分别报告。

A sampled path band gap can miss extrema. Check Fermi energy alignment for bands and DOS with a common SCF reference before combining plots.

依据见 [VASP 能带路径与规则网格说明](https://vasp.at/wiki/Band-structure_calculation_using_density-functional_theory)。
