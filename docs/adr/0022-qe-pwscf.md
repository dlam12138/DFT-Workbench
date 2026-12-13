# 0022 独立的 Quantum ESPRESSO PWSCF 文本引擎

2026-12-12 · Accepted

## 背景

[历史设计](../../PROJECT_SPEC.md)把第一阶段限制在 VASP。
[开发任务阶段 C 第 10 项](../DEVELOPMENT_TASKS.md)要求在第二个引擎上核实 Core 的边界。
选择 Quantum ESPRESSO 的 PWSCF 文本输出。已有可交叉检查的公开测试材料，
且自洽循环、变胞优化后的复算、能量和力的原子单位能检验既有抽象是否通用。

## 决定

- 增加可选内置引擎 `qe`。只启用它时，除 `core.echo` 外注册三个工具。
  通过现有配置、注册表、工作区和分页契约运行，共用三入口，不依赖 VASP 或外部可执行文件。
  文件只读，显式选名，单个输出只接受一次运行。
- 把电子迭代绑定到各自的 SCF 轮。区分迭代估计、带感叹号的总能、
  BFGS 最终能量与焓。[PWSCF 的电子输出](https://github.com/QEF/q-e/blob/develop/PW/src/electrons.f90)
  分开打印收敛结果和能量。只有末轮和完整运行的证据一致才提供最终电子总能。
  单独报告进程完成、电子收敛和几何优化，保留失败轨迹。
- [PWSCF 的原子力](https://github.com/QEF/q-e/blob/develop/PW/src/forces.f90)
  在应用固定坐标掩码前打印逐原子项。原始分量的范数和程序报告的总力分别保留。
  分解项不再累加。应力的两套单位与压力交叉检查。
- [变胞优化可能在新晶胞上再次自洽](https://github.com/QEF/q-e/blob/develop/PW/src/run_pwscf.f90)。
  由调用者提供[已知的目标压力](https://www.quantum-espresso.org/Doc/INPUT_PW.html)，
  同时检查优化结束轮与复算轮的力和标量压力。按
  [PWSCF 优化的焓定义](https://github.com/QEF/q-e/blob/develop/PW/src/move_ions.f90)
  核对优化轮的 E、外压功和打印焓。缺少目标时不自动采用零压。
  接近打印分辨率、分量可能受约束或有矛盾时保留不确定性，详见
  [数据定义](../DATA_SCHEMA.md#quantum-espresso)。

## 备选与后果

复用 VASP 比较规则会混淆判据、能量定义及赝势。仅取最后一条带标记能量也可能隐藏末轮失败。
因此核心保持引擎无关，暂不增加跨引擎比较、结构推断、XML 回退、赝势读取、输入写入或运行接口。
本决定扩展历史首期后的范围，沿用 ADR 0001–0005 和 0014，不替代已有 ADR。
[验收记录](../P0_STATUS.md#pwscf-公开归档回放)区分测试归档、文本与 XML 差异和未验证范围。
