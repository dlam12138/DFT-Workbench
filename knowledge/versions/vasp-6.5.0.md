# VASP 6.5.0：电子声子带隙重整化与库仑截断

## 官方版本说明

VASP Changelog 的 6.5.0 条目记录电子声子相关的带隙重整化能力和 Coulomb kernel truncation。截断方法依赖几何、边界条件和所选核；Known issue 32 记录二维截断的盒长限制，6.5.1 对相关 slab/盒尺寸限制有后续修正，因此不能把 6.5.0 的条目概括成对任意二维体系均无尺寸风险。

同一 Known issues 页还记录 `PROCAR_OPT` 投影路径问题（issue 45，6.6.0 修复）、`ELPH_MODE=renorm` 崩溃（issue 35，6.5.1 修复），以及二维截断的盒长限制（issue 32）。这些问题各有触发条件，应按锚点核对，不以功能发布记录替代缺陷适用性检查。

- [VASP Changelog：6.5.0](https://www.vasp.at/wiki/index.php/Changelog#6.5.0) 与 [6.5.1](https://www.vasp.at/wiki/index.php/Changelog#6.5.1)
- [KERNEL_TRUNCATION/LTRUNCATE](https://www.vasp.at/wiki/index.php/KERNEL_TRUNCATION/LTRUNCATE)
- [Known issue 32](https://www.vasp.at/wiki/index.php/Known_issues#KnownIssue32)、[issue 35](https://www.vasp.at/wiki/index.php/Known_issues#KnownIssue35)、[issue 45](https://www.vasp.at/wiki/index.php/Known_issues#KnownIssue45)

## 适用条件与检查

- 电子声子带隙重整化需要对应的电子、声子和温度处理流程。先按官方页面核对输入、采样、所需数据和构建能力，再确认输出量的定义及参考态。
- 对 Coulomb kernel truncation，先确定体系维度与周期边界，再核对所选截断核的几何前提和有限尺寸影响；slab 计算应特别检查横向尺寸和真空/盒尺寸收敛。
- 固定软件版本与计算设置，分别验证电子、声子及截断误差；不得把路径采样带隙等同于全区带隙。

## 失败分支与验证

若功能入口不存在，检查二进制版本、构建能力和官方参数页。若二维结果随盒尺寸明显变化，应先进行尺寸收敛并检查 6.5.1 后续修复说明，不要从 6.5.0 的版本条目推断结果已收敛。

## 验证范围

版本状态仅为官方 Changelog 对 6.5.0 的声明，不是特定材料结果，也不扩展 Workbench 的 VASP 支持范围。当前产品目标及真实数据验收见 [P0_STATUS](../../docs/P0_STATUS.md)。
