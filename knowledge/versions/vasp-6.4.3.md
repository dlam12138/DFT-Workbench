# VASP 6.4.3：BANDGAP 输出与 libMBD 接口

## 官方版本说明

VASP 6.4.3 增加了带隙分析和 libMBD 接口。带隙分析结果写入 `OUTCAR` 和 `vaspout.h5`，`BANDGAP` 控制报告方式。

- [VASP Changelog：6.4.3](https://www.vasp.at/wiki/index.php/Changelog#6.4.3)
- [BANDGAP](https://www.vasp.at/wiki/index.php/BANDGAP)、[LIBMBD_METHOD](https://www.vasp.at/wiki/index.php/LIBMBD_METHOD)
- [Known issue 55](https://www.vasp.at/wiki/index.php/Known_issues#KnownIssue55)：libMBD 几何松弛问题在 6.4.3 首见，6.5.1 有补丁，6.6.0 修复。

## 参数与检查

- 读取 `BANDGAP` 相关输出前，确认真实二进制版本、输出文件格式和文件是否完整；新输出字段不替代能带采样与带边解释。
- 使用 libMBD 时，核对官方 `IVDW`/`LIBMBD_METHOD` 组合说明及构建是否启用了 `-DLIBMBD`。只根据输入标签不能断言当前二进制带有该接口。
- 计算间比较时同时固定赝势、结构、截断能和 k 点等设置，并保留原始计算来源。

## 失败分支与验证

未见 `BANDGAP` 字段时，先确认版本和 OUTCAR/vaspout.h5 是否来自预期作业，再检查运行是否完成。libMBD 不可用时，核验编译身份与输入组合；不要静默改用另一种色散模型。

## 验证范围

版本状态来自官方 Changelog。Workbench 对 VASP 输出字段的实际读取能力须以其当前 P0 验收矩阵为准；本卡不扩展该支持范围。
