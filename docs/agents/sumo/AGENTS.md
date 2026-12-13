# Sumo adapter 开发指令

由[根指令](../../../AGENTS.md)指定用于 `src/dft_workbench/plugins/sumo/`。先读[插件能力说明](../../../src/dft_workbench/plugins/sumo/agent.md)、[SUMO_WORKFLOW](../../SUMO_WORKFLOW.md)、[SUMO_AGENT_GUIDE](../../SUMO_AGENT_GUIDE.md)、[SECURITY](../../SECURITY.md) §10 和 ADR 0008/0010；当前工程与科学证据分别查 P0_STATUS。

## 入口、边界与依赖

| 文件 | 职责 |
|---|---|
| `services.py`、`worker.py` | 旧五图/XML/CSV 路径与 schema 1.0；按预检将复杂电子输入转向 typed 操作 |
| `operation_services.py`、`operation_inputs.py`、`operation_catalog.py` | 六操作准入、显式/精确 companion、快照、预算、固定 worker、capabilities 与 schema 2.0 manifest |
| `operations_worker.py`、`worker_*.py` | 固定操作调度。各操作模块负责后端 API 映射及科学记录，输入校验、绘图数据与产物回读使用共享模块 |
| `artifact_validation.py` | 父进程可复用的独立产物重解析及双向覆盖 |
| `plugin.py`、`tools.toml` | 九个公开工具的注册与唯一参数声明 |

主运行时不 import Sumo/Matplotlib/Phonopy 等重型包；后端位于配置的可选解释器。不得 patch 已安装包或绕过服务将原始目录作为 backend cwd。CLI/MCP 只适配公共命令。

## 模块独有约束和已知风险

- capabilities 检查实际安装签名/disposition；未知参数不透传。temperature 是上游未实现，make_folders 固定 false，Questaal init 固定 preprocessor=False，禁止根据 PATH 启动 rdfile。
- 每项 companion 也经过 Registry；压缩和展开总量分别计费，复制时复验身份/hash/字节预算。新 run 与 `.inputs` 生命周期必须覆盖失败/超时，不复用已有空 run。
- band/DOS/split/bandstats 的结构、Hamiltonian、自旋、电子收敛和共同能量参考门禁不套用于多材料 optics 或 phonon overlay。默认 band VBM/Fermi、DOS reader 参考和旧 SCF 公共参考各有实际语义，不能统一猜一个零点。
- 保留 schema 1.0 与 2.0 验证分流；routed legacy wrapper 及 component 都要验证，旧结果字段不得悄然失效。
- 产物验证不信 saved boolean、label 或 caller 的豁免。source→artist 和 artist→source 绑定实际 axis/panel role/observable；重合、窗外、零权重的豁免必须由真实坐标/尺寸证明，装饰线不能充当科学曲线。
- Phonopy YAML 与旧无标签 JSON 的 THz 约定、目标单位换算、新 JSON 标签/web cm-1 约定须双向核查，force/CASTEP 不双换算。yscale 只除 DOS 轴限，不改密度数组。
- Questaal density Jacobian/归一化仍未科学确认；stacked spin 有上游限制。保留警告，不自行物理重归一化。源数据回读不是投影权重/材料科学认证。

## 验证与同步

```powershell
.\.venv\Scripts\python.exe -m pytest -q tests/test_sumo.py tests/test_sumo_operations.py
```

区分 mocked worker fixtures 与真实 backend 运行。修改映射/验证器必须核对受影响正例、缺 spin/branch/projection、zero-only、跨 panel/observable 冒充及重算 manifest hash 后的负例。真实后端需显式环境/输入；出图后实际查看图再记录视觉接受，不自动改 backend 标记。同步两个 Sumo 指南、API/DATA_SCHEMA/SECURITY、agent.md、相关 Skill 与 ADR；不能复用旧 wheel/宿主报告证明新实现。
