# 光学峰的宽度变了，先查计算还是绘图

## 对齐比较对象

先看原始介电函数，核实能量单位、实部或虚部、晶向或平均方式、材料结构和能量网格。用相同的光学量比较同一分量。吸收系数、损失函数和介电函数的峰位不能直接混用。若只有截图，先索取曲线和实际计算设置。

## 两种展宽会叠加

检查 LOPTICS、ISMEAR、SIGMA 和 CSHIFT。使用高斯展宽时，除了 SIGMA 引入的展宽，复频移 CSHIFT 还会引入洛伦兹展宽。若两组展宽设置不同，先在同一条件下比较，再解释峰宽变化。不要把画图插值造成的平滑或数值展宽直接换算成寿命。

## 怎样复核

核对实际 NBANDS 和空带覆盖，用更多空带、更密的采样分别验证关注能区内的峰位和强度。保留未展宽处理前能够获得的原始数表。工作台可先查 `sumo.capabilities`，再用 `sumo.optplot` 读取已有光学数据，复查返回的单位、平均方式和各条曲线。缺少输入响应时无法从普通能带图补出光谱。

For LOPTICS optical response, check empty bands and NBANDS convergence. Gaussian and Lorentzian broadening can both affect a dielectric spectrum.

依据见 [VASP LOPTICS](https://vasp.at/wiki/index.php/LOPTICS)。
