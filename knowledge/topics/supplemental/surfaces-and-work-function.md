# 专题：表面偶极修正与功函数

## 体系前置条件

确认 slab 的法向、周期边界、真空层、表面两侧是否等价，以及是否存在净偶极。功函数是表面属性，需要真空区电势平台和一致定义的费米能级；薄 slab、真空不足或不对称表面可能没有可用的平台。

## 参数职责

- `IDIPOL` 选择偶极修正方向；方向应与实际 slab 法向一致。
- `LDIPOL` 启用势和力的偶极修正。官方页面提醒它可能使电子收敛变慢。
- `DIPOL` 可指定偶极中心；只有在几何与电荷分布需要时设置，并核对坐标系。
- 官方依据：[Electrostatic corrections](https://www.vasp.at/wiki/index.php/Electrostatic_corrections)、[IDIPOL](https://www.vasp.at/wiki/index.php/IDIPOL)、[LDIPOL](https://www.vasp.at/wiki/index.php/LDIPOL)、[DIPOL](https://www.vasp.at/wiki/index.php/DIPOL)、[Computing the work function](https://www.vasp.at/wiki/index.php/Computing_the_work_function)。

## 工作流与排错

1. 先检查 slab 中心、真空厚度和表面模型；确认修正方向而不是照抄另一晶面的 `IDIPOL`。
2. 若启用 `LDIPOL` 后难以收敛，检查初始结构、电子收敛和偶极中心，再用相同模型对照未修正结果；不能通过扩大电子步数代替诊断。
3. 从平面平均静电势检查真空平台，并检查 slab 厚度、真空厚度、k 点和表面构型收敛，再按官方定义计算功函数。
4. 对不对称 slab，分别检查两侧真空势；不存在稳定平台时，不报告单一功函数数值。

本卡不将某一 `IDIPOL` 数值、`DIPOL` 坐标或真空厚度作为通用推荐值。版本范围整体为 unknown，具体以参数页为准。
