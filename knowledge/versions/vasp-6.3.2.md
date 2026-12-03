# VASP 6.3.2 的声子色散插值与 MLFF 重启修复

## 官方版本说明

VASP 6.3.2 引入 `LPHON_DISPERSION`，可从力常数计算声子色散。`QPOINTS` 指定插值所用的 q 点。

6.3.2 修复了 6.3.1 首次记录的 `ML_AB` 结构重排问题。典型触发顺序是先训练结构 A，接着续训结构 B，再用 `ML_ISTART=1` 回到结构 A。两次 A 的元素类型和每种元素的原子数相同。

- [VASP 6.3.2 发布公告](https://vasp.at/info/post/new-release-vasp-632)
- [LPHON_DISPERSION](https://www.vasp.at/wiki/index.php/LPHON_DISPERSION)、[QPOINTS](https://www.vasp.at/wiki/index.php/QPOINTS)
- [Known issue 82](https://www.vasp.at/wiki/index.php/Known_issues#KnownIssue82)

## 参数与前置条件

- 色散插值依赖前置力常数；先确认有限位移或 DFPT 阶段已完成并通过力常数检查，再准备 q 点路径。
- `LPHON_DISPERSION` 和 `QPOINTS` 不能替代力常数生成，也不能修复其数值噪声。
- MLFF 使用 `ML_ISTART=1` 时，检查 `ML_AB` 及训练顺序。若这次回到以前训练过的结构类型，按 issue 82 核对版本和触发条件。

## 检查与失败分支

色散缺失或 q 点不匹配时，检查 VASP 版本、`QPOINTS` 格式、前置力常数及所选计算流程。MLFF 重启失败时先核对 issue 82 的精确结构顺序和重启条件；不要仅通过重复提交同一重启目录处理。

## 验证范围

版本状态来自官方参数页和 Known issue。具体声子结果仍需收敛超胞、k 点、位移或 DFPT 设置；本卡不声明 Workbench 支持 6.3.2。
