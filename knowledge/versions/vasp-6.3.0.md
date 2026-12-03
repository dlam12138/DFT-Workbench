# VASP 6.3.0：KPOINTS_OPT 与能带流程

## 官方版本说明

`KPOINTS_OPT` 自 VASP 6.3.0 起可用于在均匀网格自洽计算之后，对指定路径或额外 k 点执行一次非自洽计算。它不替代 SCF 网格，也不把路径采样变成全布里渊区积分。

- [VASP 6.3.0 发布公告](https://vasp.at/info/post/new-release-vasp-630)
- [KPOINTS_OPT](https://www.vasp.at/wiki/index.php/KPOINTS_OPT)
- [Known issue 77](https://www.vasp.at/wiki/index.php/Known_issues#KnownIssue77)：Wannier90 `exclude_bands` 与 UNK 输出问题自 VASP 6.3.0 修复。

## 参数与前置条件

- [KPOINTS](https://www.vasp.at/wiki/index.php/KPOINTS) 保留用于常规 SCF 网格；`KPOINTS_OPT` 文件定义额外采样。
- 先得到与能带计算使用的结构、赝势和电子设置一致的收敛电荷密度，再运行 one-shot 阶段。
- 核对实际可执行文件版本，以及本地工作目录中两份 k 点输入是否属于同一计算阶段。

## 检查与失败分支

若 `KPOINTS_OPT` 被忽略或输出路径不符合预期，先确认版本不少于 6.3.0、文件名与格式正确，并检查读取的电荷密度。Wannier90 使用 `exclude_bands` 且依赖 UNK 文件时，按 Known issue 77 核对修复版本和输出条件；不要把路径能带与全区带边或 DOS 证据混为一谈。

## 验证范围

版本状态来自官方发布公告和参数页。具体能带质量仍需检查 k 点路径、带数、费米能参考和体系内收敛；本卡不声明 Workbench 支持 6.3.0。
