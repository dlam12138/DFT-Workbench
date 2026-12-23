# Delivery 与本地自动化开发指令

由[根指令](../../../AGENTS.md)指定用于 `scripts/`、`src/dft_workbench/starter.py`、pyproject 及依赖锁。先读 [DELIVERY](../../DELIVERY.md)、[CONTRIBUTING](../../CONTRIBUTING.md)、[SECURITY](../../SECURITY.md)、[Agent 兼容性](../../AGENT_COMPATIBILITY.md) 和 [ADR 0026](../../adr/0026-cross-platform-local-host.md)（取代 [ADR 0014](../../adr/0014-windows-host-only.md)）；宿主测试还读 MCP。

## 入口及依赖

- `build_delivery.py` 冻结允许输入、双干净源构建、库存/凭据模式审计和字节复验；创建输出前断言受支持平台（`win32`、`linux`、`darwin`）及 CPython 3.13。`smoke_delivery.py` 在源码外验证已安装 CLI/Python/MCP/starter。
- `hatch_build.py` 是 `pyproject.toml` 声明的固定 Hatchling build hook：禁止在不支持的操作系统上构建，标准纯 Python wheel 保持通用标签（`py3-none-any`），不覆写平台特定 tag；不要另加自定义后端或第二种打包勾子。
- `prepare_host_acceptance.py`、`host_acceptance_support.py`、`verify_codex_host.py`、`verify_dsh_host.mjs` 是显式本地宿主验证流程（Windows 宿主测试仍需 Windows Job），不能当普通单元测试自动调用。
- `configure_sumo.py` 写本地配置/注册表；`install-skills.ps1`（Windows）与 `install-skills.sh`（Linux/macOS，依赖 bash + Python 3）按清单复制用户/项目技能；`dev.ps1` 为 Windows 串行调用脚本，没有汇总每个 native 命令失败的 fail-fast 逻辑。
- `starter.py` 导出同一八项资源 allowlist，并以同卷 hard link/no-replace 发布新 home 的配置和注册表；原有 home 不作为初始化目标。

## 独有约束与风险

- Runtime 非 Python 资源采用显式 allowlist，当前清单见 [DELIVERY](../../DELIVERY.md)。新增插件运行文档时逐项登记对应资源。开发指令放在 `docs/agents/`，避免把它们纳入运行包白名单。
- 当前十二个内置插件各显式分发 `plugin.toml`、`tools.toml`、`agent.md`。连同 `core/tools.toml` 共 37 个非 Python runtime 资源。starter 仍从原八项资源启用 knowledge。
- wheel 只含运行资源，sdist 含 docs/skills 等维护材料；未显式列入 sdist 的根文件不会自动分发。新文档的关键规则放已纳入的 docs；checkout-only `CLAUDE.md` 只是兼容指针。
- 构建输入/锁/固定 epoch 与制品 identity 分开；文档是 sdist 输入。不能把旧候选 hash 或旧 wheel 验收用于含新文档/六操作的制品。
- 根 `.gitattributes` 固定文本检出为 LF。比较不同 Git 换行配置时，用同一提交的独立干净检出和同一锁定 wheelhouse。发布选用完成烟测和库存核验的实际制品。
- build/smoke 用独立 venv/cwd、无 system-site-packages/PYTHONPATH/用户凭证；输出必须新/空，禁止重用非空历史 release 目录。
- 交付目标覆盖 Windows x64、Linux 与 macOS（CPython 3.13）：`requirements-smoke.lock` 锁定三平台官方 wheel SHA-256（`pywin32` 仅限 `sys_platform == "win32"`），标准 release wheel 与 editable 均为 `py3-none-any`，但禁止将 editable 安装当作发布制品。不受支持操作系统上的源码入口和构建均提前失败。
- starter 不接受 --config/DFTW_CONFIG，不得先在目标 home 执行 doctor；NTFS 已验证的 hard-link 条件不能外推到其他文件系统。失败仅清理可证明属于本次调用的完整文件，残留先核查，不递归删除 home 重试。
- 技能安装默认拒绝覆盖；Force 路径会递归删除目的副本，不能在例行文档验证中执行。安装器当前只处理 research-workflow，一个技能成功不等于三个都已安装。
- 宿主/配置/OCR/Sumo 环境和全局技能同步是独立维护操作。普通文档验证只用 help、list 或临时配置，不重启 provider、不复制凭证、不复用活跃会话。

## 验证与同步

```powershell
.\.venv\Scripts\python.exe -m pytest -q tests/test_delivery.py tests/test_starter.py tests/test_skill_package.py
```

若改构建行为，按 DELIVERY 实际重复构建并源码外安装，不能仅跑资源单元测试。宿主结果按客户端/版本/连接/取消/模型和 UI 分项记录。同步 DELIVERY、README/CLI、API、相关 skills README；发行版本同步 pyproject/runtime 版本与 CHANGELOG，未发布的文档整理不自行升版本。
