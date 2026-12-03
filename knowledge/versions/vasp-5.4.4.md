# VASP 5.4.4：SCAN 与 SCAN+rVV10 发布参考

## 官方版本说明

VASP 的 5.4.4.18Apr17 发布公告列出 SCAN meta-GGA 与 SCAN+rVV10。此处只记录公告列出的版本信息，不代表本 Workbench 或任意现有二进制已构建、安装或验证这些功能。

- [VASP 5.4.4 发布公告](https://vasp.at/info/post/new-release-vasp-544)

## 输入与适用条件

- 在选择该泛函前，确认实际二进制版本、编译能力、赝势兼容性及所需的交换关联设置；不要仅凭目录名或旧输入文件推断功能可用。
- 对 SCAN+rVV10，另核对所用版本文档对非局域相关处理的要求和输入写法。发布公告没有替具体体系给出统一的 ENCUT、网格或收敛阈值。
- 用官方参数页核对 SCAN 设置，并用非局域泛函专题页核对 SCAN+rVV10 的方法要求。[METAGGA](https://www.vasp.at/wiki/index.php/METAGGA) · [非局域 vdW-DF 泛函](https://www.vasp.at/wiki/index.php/Nonlocal_vdW-DF_functionals)

## 检查与失败分支

1. 先记录可执行文件报告的版本、编译来源和 POTCAR 身份，再确认目标泛函在该构建中可用。
2. 以官方参数页核对输入，并对截断能、k 点和电子收敛做体系内收敛检查。
3. 若标签被忽略、程序报错或能量与预期不一致，先检查版本、编译选项和输入拼写；不要通过放宽收敛阈值来掩盖功能缺失。

## 验证范围

本卡的版本状态为官方公告声明的 5.4.4 发布内容。没有提供特定体系的科学验证，也不声明 5.4.4 是 Workbench 当前支持目标。
