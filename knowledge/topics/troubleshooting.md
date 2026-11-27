# 专题：排错（troubleshooting）

## 这个专题回答什么问题

- 计算报错或结果异常时，先查什么、后查什么？
- “stress and forces are not correct” 这类警告意味着什么？
- 官方页面与教程/论坛说法冲突时，以什么为准？
- 如何把“这次能跑”与“这个设置正确”区分开？

## 排错顺序（local_convention）

1. **先看实际输入**：`INCAR`、`KPOINTS`、`POSCAR`、`POTCAR` 元数据是否与设想一致。
2. **再看程序输出**：`OUTCAR`/`OSZICAR` 的警告、电子步/离子步是否收敛、是否正常结束。
3. **再查官方定义**：参数行为以 VASP Wiki 对应页面为准。
4. **再查具体论坛回复**：只引用具体帖子与具体回复，记录作者身份与日期；论坛首页不算证据。
5. **最后才提出假设**：没有来源支持的修改只能标为 hypothesis，并设计验证实验。

## 常见现象与证据来源

| 现象 | 先核对 | 依据 |
|---|---|---|
| 力/应力被标记为不可用 | 计算类型、`NSW`/`IBRION`、输出警告 | [NSW](https://www.vasp.at/wiki/index.php/NSW)、[IBRION](https://www.vasp.at/wiki/index.php/IBRION)（official） |
| 电子步不收敛 | `EDIFF`、`ALGO`、`NELM`、初始电荷密度 | [Electronic minimization](https://www.vasp.at/wiki/index.php/Electronic_minimization)（official） |
| 离子步用尽 | `NSW`、`EDIFFG`、初始结构 | [EDIFFG](https://www.vasp.at/wiki/index.php/EDIFFG)（official） |
| ISMEAR 页面内容异常 | 页面是否被误替换、访问日期 | 论坛帖 [t=20427](https://www.vasp.at/forum/viewtopic.php?t=20427)（official forum，开发者回复） |
| VASP 5/6 力不一致 | 版本差异、`NSW` 依赖 | 论坛帖 [t=20300](https://www.vasp.at/forum/viewtopic.php?t=20300)（official forum，需读具体回复） |

## 官方说明与论坛回复的边界

- 官方页面定义“程序如何解释参数”；论坛回复解释“某个具体情形下发生了什么”。
- 论坛回复必须记录：帖子标题、回复作者（开发者/版主/普通用户）、日期、原帖条件。
- 开发者回复可以澄清文档错误（例如 ISMEAR 页面被误替换后回退），但不自动构成对所有版本的适用性声明。
- 教程示例往往绑定某个体系和一组设置；示例能跑通不等于参数对本体系最优。

## 验收标准

- 排错结论必须包含：现象、证据（文件/页面/帖子定位）、修改、修改后的验证结果。
- 未验证的修改只能写成“建议尝试”，不能写成“已解决”。
- 不得把一次成功运行当作科学正确性的证明。

## 失败分支

- 证据不足时，明确返回“证据不足”，而不是编造来源。
- 论坛帖子无法定位到具体回复时，只登记为链接，不作为结论依据。
- 输出文件缺失或损坏时，先修复数据获取，再谈物理解释。

## 适用范围

本卡是排错流程约定，不替代官方文档；任何数值建议都需要在本体系上实测。
