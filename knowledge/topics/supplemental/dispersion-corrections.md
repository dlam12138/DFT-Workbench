# 专题：范德华（vdW）与色散修正方法选择

## 前置条件

范德华色散修正涵盖不同近似。先说明需要描述的是长程色散、非局域相关还是多体色散，再核对该方法的版本和编译支持。不要叠加多个色散方案来“增强修正”，除非官方定义及研究设计明确要求这种组合。

## 方法入口对照

- **IVDW**：按 [IVDW](https://www.vasp.at/wiki/index.php/IVDW) 选择其所定义的经验/半经验修正；相关贡献可影响能量、力和应力。Wiki 明确指出该类 IVDW 修正不用于 DFPT 声子计算。
- **非局域 vdW-DF**：[`LUSE_VDW`](https://www.vasp.at/wiki/index.php/LUSE_VDW) 控制非局域 vdW-DF 路径。检查相应核、参数和运行开销。
- **libMBD**：[`LIBMBD_METHOD`](https://www.vasp.at/wiki/index.php/LIBMBD_METHOD) 仅在 `IVDW=14` 的接口中使用；VASP 6.4.3 起的接口还要求实际构建启用 `-DLIBMBD`。输入存在不证明二进制已链接该库。

## 检查与失败分支

1. 核对 VASP 版本、编译选项、可执行文件与工作目录中的 INCAR。
2. 对优化或应力计算，确认方法是否提供所需的力/应力贡献；对 DFPT 声子，遵从官方对不兼容修正的限制。
3. 若 libMBD 初始化失败，检查编译身份、链接库和 IVDW 方法号；不要悄然切换到另一方法并保留旧标签。
4. 涉及 libMBD 几何松弛时，按 [Known issue 55](https://www.vasp.at/wiki/index.php/Known_issues#KnownIssue55) 核对版本：该问题在 6.4.3 首见，6.5.1 提供补丁，6.6.0 修复。验证输入结构、力和松弛结果，不把接口新增写成几何优化已验收。

## 验证范围

分别比较能量、力、应力及结构收敛，记录采用的方法与构建。整体版本适用性为 unknown；不同色散方法之间的数值不能在未确认定义和参数时直接排序。
