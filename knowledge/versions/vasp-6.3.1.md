# VASP 6.3.1：非共线 Wannier90 与混合泛函能带修复

## 官方版本说明

官方 Known issues 页将下列修复标在 6.3.1：issue 79 涉及非共线 Wannier90 输入中 spin axis 的读取；issue 80 涉及混合泛函能带在 Γ 点附近的 Coulomb divergence 处理。发布公告的下载句存在版本号不一致，因此本卡不以该下载句作为 6.3.1 证据。

- [VASP 6.3.1 发布公告](https://vasp.at/info/post/new-release-vasp-631)（仅作公告入口）
- [Known issue 79](https://www.vasp.at/wiki/index.php/Known_issues#KnownIssue79) 与 [Known issue 80](https://www.vasp.at/wiki/index.php/Known_issues#KnownIssue80)
- [混合泛函](https://www.vasp.at/wiki/index.php/Hybrid_functionals)、[HFRCUT](https://www.vasp.at/wiki/index.php/HFRCUT)

## 参数与适用条件

- 使用非共线 Wannier90 输入时，检查输入与生成文件中的 spin axis 是否按预期读取；记录确切 VASP 和 Wannier90 版本。
- 对 PBE0，issue 80 明确指出 `HFRCUT=-1` 的相关路径得到正确实现。HSE 的短程 Fock exchange 被说明为预计不受显著影响；这不是对任意混合泛函设置的普遍保证。
- 参数组合仍须遵从所用泛函的官方说明；不要把 6.3.1 的修复外推到所有编译版本或后续接口。

## 排错与验证

遇到非共线投影或近 Γ 能带异常时，先检查计算模式、spin axis、实际读取的输入、`LHFCALC`/`HFRCUT` 设置和 VASP 小版本。通过对照已知输入或更高采样密度验证变化，分别报告程序修复与物理收敛证据。

## 验证范围

版本结论限于官方 Known issues 对 issue 79/80 的修复标记。此卡不声明 Workbench 支持 6.3.1，也不证明任何特定材料计算正确。
