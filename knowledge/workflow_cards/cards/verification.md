# 科学数据表已校验，为什么还是 partial

## 先看两个状态

`data_export.validate` 回读相邻数据和清单。顶层状态与 `data.verified` 表示文件能否通过核验，`data.status` 保留导出时的科学状态。例子是位点轨迹能正常导出，但只采到了离散帧。即使 CSV 逐值相符，采样引起的限制仍在。

## 导出中断只剩一个文件

检查返回的相对路径、操作编号、阶段和残留记录。数据文件先发布，名称追加 `.manifest.json` 的清单随后提交。单独一个文件没有证明整对已发布。遇到 OUTPUT_EXISTS 先检查两者，保留现场。需要重新导出时给出全新的输出名，不覆盖已有产物。两份文件都在时，保持相邻关系与原相对路径再验证。

## 数据交给别人之前

核对数据集、来源相对路径及 SHA-256、筛选条件、单位、行数和警告。CSV 空格子表示缺失，JSON 对应 null。不要补成零。校验关系可重算，若要确认来源另与可信归档比对。原始文件缺失时只能复核清单能表达的关系。

A CSV manifest may be verified while the scientific status stays partial. After OUTPUT_EXISTS check both files. Never overwrite an earlier result during recovery.

依据为本项目 ADR 0012、ADR 0023 及 `data_export.export_table` 和 `data_export.validate` 契约。
