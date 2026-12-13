# ADR 0019 — 从 OUTCAR 振动模式计算有条件的热力学校正

- 状态为 Accepted，日期为 2026-12-12。
- 扩展 [ADR 0001](0001-plugin-runtime-and-command-bus.md)、[ADR 0002](0002-plugin-manifest-and-tool-schema.md) 和 [ADR 0003](0003-workspace-and-path-security.md)。无被替代决定。

## 背景

吸附物的受限 Hessian、周期超胞的模式和孤立分子的频率表都可能出现虚频或接近零的频率。
依据能量排序删掉最小的若干模式会混淆内部软模、平移、转动和反应坐标。
电子能、温压、简并度、对称数和溶剂修正还具有不同的来源。

## 决定

`vasp.read_vibrations` 只读注册目录内一个 OUTCAR，逐行检查模式和位移。
按原子质量及打印位置投影到刚性运动子空间并报告覆盖误差。保留有界摘要和 SHA-256，
不把 3N × 3N 位移矩阵放进模型响应。参见 VASP 关于
[有限差分与方向选择](https://vasp.at/wiki/index.php/Phonons_from_finite_differences) 的说明。

`thermodynamics` 使用公开命令的完整连续页。用户明确选择温度、模型、排除的模式及其物理含义。
刚性运动排除需完整模式表、足够的投影和子空间覆盖，反应坐标仅接受单个有非零幅值的虚频。
未解决的零值、虚频和不完整证据保留空值。单分子模型要求分压和旋转、电子参数。
使用 [SI 定义](https://www.nist.gov/si-redefinition/definitions-si-base-units)
与 [CODATA 原子质量常数](https://physics.nist.gov/cgi-bin/cuu/Value?u)，
模型选择参考 [ASE 热化学说明](https://docs.ase-lib.org/ase/thermochemistry/thermochemistry.html)。
具体公式见 [数据定义](../DATA_SCHEMA.md#振动与热力学)。

## 短输出中的质量声明

同日追加。部分已存档的 OUTCAR 只列出势头默认质量。[VASP POMASS](https://vasp.at/wiki/index.php/POMASS)
允许用户按元素种类改写质量，因此势头本身不能证明实际质量。默认要求运行汇总。
仅当调用方明确采用未改写质量的假设、每类势头都可核对且无已知冲突时，才允许对缺失汇总的表
计算假设下的投影。重建、缓存、续页和校正结果都要区分质量来源。不得用这一选项替换已有运行汇总。
模式与外部对称数的含义另见 [NIST 统计热力学说明](https://cccbdb.nist.gov/thermox.asp)。

## 备选、理由与后果

只传手工频率列表容易丢失质量、符号与来源。默认移除最小的三个或六个频率也无法确认
平移与转动。当前选择保留观测和用户指定的排除理由，严格区分振动 Helmholtz 项与气相 Gibbs 校正。
投影不证明分子在周期边界内完整，低温转动、高压气体和低频谐振模型的适用性由研究者独立判断。
计时段不证明收敛。真实声子色散、鞍点路径、跨目录电子能和自由能闭合需要另外验证。
