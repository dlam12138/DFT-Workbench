# 开发、验证与文档维护

先读[根 AGENTS](../AGENTS.md)，按源码路径打开其指定的模块指南和任务资料。以下命令从仓库根运行。改动前检查本地工作树和远端文件，保留与本任务无关的内容，避免自动 reset 或 clean。验证后按本轮授权范围提交和推送，并复核远端提交。

## 1. 环境与日常入口

Python 范围、依赖及工具配置以 [pyproject.toml](../pyproject.toml) 为准。开发示例：

```powershell
# Windows (PowerShell)
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[vasp,mcp,dev]"
.\.venv\Scripts\dftw.exe --help
.\.venv\Scripts\python.exe -m pytest --help
.\.venv\Scripts\ruff.exe --version
```

```bash
# Linux / macOS
python3.13 -m venv .venv
.venv/bin/python -m pip install -e ".[vasp,mcp,dev]"
.venv/bin/dftw --help
.venv/bin/python -m pytest --help
.venv/bin/ruff --version
```

安装会访问包源；已有环境无需为普通文档任务重建。Sumo 建议独立环境，PDF/OCR 为本地可选后端，不由运行时自动安装；详见 [Sumo](SUMO_WORKFLOW.md)、[OCR](../knowledge/OCR_BACKEND.md)。本机宿主支持原生 Windows、Linux 与 macOS（CPython 3.13）；其他操作系统上的入口和构建会以 `PLATFORM_UNSUPPORTED`/构建错误提前失败。[ADR 0026](adr/0026-cross-platform-local-host.md)（取代 [ADR 0014](adr/0014-windows-host-only.md)）

信任边界见 [SECURITY](SECURITY.md)。doctor/Runtime 会创建 home/日志，验证应显式选择临时 home 和 config，防止继承 `DFTW_CONFIG`：

```powershell
$dftwReviewRoot = Join-Path (Get-Location) ("output/review-" + [guid]::NewGuid().ToString('N'))
.\.venv\Scripts\dftw.exe --home $dftwReviewRoot --config (Join-Path $dftwReviewRoot 'config.toml') --json doctor
.\.venv\Scripts\dftw.exe --home $dftwReviewRoot --config (Join-Path $dftwReviewRoot 'config.toml') --json tools list
.\.venv\Scripts\dftw.exe --home $dftwReviewRoot --config (Join-Path $dftwReviewRoot 'config.toml') --json call core.echo --params '{"message":"hello"}'
```

`tests/` 的 pytest 用例默认清除继承的 `DFTW_CONFIG`。要验证环境配置，使用 `monkeypatch` 指向用例自己的临时文件。独立脚本和子进程仍须同时指定 home 及配置文件，单独指定 home 不会覆盖环境中的配置路径。

这个诊断 home 不用于 starter init。starter 另选新空 home，且先确认当前进程没有 DFTW_CONFIG；不能为初始化清空已有 home。示例路径/JSON 是占位或诊断输入，不代表当前用户的科学数据。

## 2. 变更流程和验证选择

1. 识别接口/源码/资料/分发影响，阅读相关文档和测试；不从历史任务清单接着执行未经本轮授权的工作。
2. 最小范围修改。Python 风格由现有源码和 Ruff 配置约束；类型注解和 pydantic 模型按模块惯例维护，不引入项目未配置的 type checker 作为“已通过”检查。
3. 根据下表选择有意义的正例/负例和跨模块测试。合成 fixture、mock worker、真实后端、真实私有数据、协议集成、宿主调用分别报告。
4. 复核公共 Schema、状态、单位、错误、来源和安全边界，更新相应文档；最后 Review diff 与实际检查结果。

| 变更范围 | 相关现有测试（文件均在 tests/） |
|---|---|
| Core 配置/模型 | test_config、test_models；受影响配置消费者 |
| 注册/Schema/插件启停 | test_tool_schema、test_plugin_manifest、test_plugin_lifecycle；test_interfaces |
| 路径/输入/隐私 | test_security_workspace、test_potcar_metadata、test_vasp_p0、相关导出/Sumo/knowledge |
| CLI/Python/MCP | test_interfaces；MCP 限额/进程再加 test_mcp_limits |
| VASP/导出 | test_vasp_p0、test_vasp_vasprun、test_potcar_metadata、test_data_export |
| Sumo | test_sumo、test_sumo_operations；真实后端执行和图像审核另列 |
| 知识库/资料 | test_knowledge、test_knowledge_mineru、test_knowledge_lifecycle、test_knowledge_bench，资源变化加 test_starter、test_delivery。源码示例另跑 [工作流卡回归](../knowledge/workflow_cards/README.md#开发核对) |
| 计算作业 / Slurm | test_compute_jobs、test_compute_jobs_cli、test_compute_settings、test_slurm_transport |
| 确定性工序 / 治理审查 | test_workflows、test_governance_audit、test_workspace_layout、test_skill_package |
| starter/打包/Skills | test_starter、test_delivery、test_skill_package；发布需完整隔离交付验证 |
| 文档/指令 | 本页只读检查、命令/签名核对；影响 sdist 输入加 test_delivery，技能资料加 test_skill_package |

上表的 test 名均指对应 `test_*.py`；已注册的 pytest marker 包括 `unit`（未标其他 marker 时由 `tests/conftest.py` 自动赋予的纯进程内快速测试）、`subprocess`（子进程 / CLI / MCP / worker / shell 集成用例）与 `external_backend`（可选本地后端或私有数据用例）。日常开发可先跑 `-m unit` 快速回归，全量验证仍运行不带筛选的 `pytest -q`。运行示例：

```powershell
.\.venv\Scripts\python.exe -m pytest -q -m unit
.\.venv\Scripts\python.exe -m pytest -q -m subprocess
.\.venv\Scripts\python.exe -m pytest -q tests/test_delivery.py tests/test_skill_package.py
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\ruff.exe check --no-cache src tests
```

原有 `scripts/dev.ps1` 可在 Windows 上执行这些检查，但它只串行调用 native 命令，不能依赖它最后的退出码代表前面每一步成功；独立记录每条命令的退出码。`.github/workflows/windows-ci.yml` 与 `.github/workflows/posix-ci.yml` 分别覆盖 `windows-2025`（x64）与 `ubuntu-24.04` / `macos-15` 在面向任意分支的 pull request 和推送到 `main` 时的 CPython 3.13 检查：执行 Ruff、公开测试、合成 Slurm 测试，以及基于依赖锁的可复现构建和两次独立的源码外安装验证。Slurm 测试要求实际执行本地脚本用例且没有跳过项（Windows 上将 Git for Windows `usr/bin` 加入 `PATH`）。测试和交付报告随运行保留。成功运行还会保存直建 `py3-none-any` wheel、第一份 sdist 和清单。取用时按 [DELIVERY](DELIVERY.md#公开发行复验) 核对提交、运行身份和 SHA-256。

### 可选与真实环境

- `DFTW_PRIVATE_GAAS_ROOT` 启用只读私有 GaAs 测试；`DFTW_SUMO_PYTHON` 同时配置后才能运行旧五图的真实后端测试。默认未配置的 skip 不是科学回归通过。
- PDF 测试使用 `DFTW_TEST_PDF_PYTHON` 或本机 `.venv-sumo/Scripts/python.exe`（POSIX 为 `.venv-sumo/bin/python`；自动探测会先检查 `pymupdf` 是否可导入，仅安装 `sumo` 时自动跳过）；OCR 使用 `DFTW_TEST_OCR_SITE` 或本机 `.ocr-site`。这些自动探测可能让普通 pytest 实际启动可选后端，报告须按本轮环境记录。
- Windows 文件 symlink 可能因权限 skip，保留原因，不为通过测试修改系统 ACL。测试中的本地 HTTP server 不等于外部联网抓取验收。
- 测试 fixture/home 与生产 catalog/index/config 分离。运行真实数据回归前核对只读范围，不复制原始材料，也不读 POTCAR 正文或大波函数/电荷文件。

当前接受的产品状态只回填 [P0_STATUS](P0_STATUS.md)；某次维护报告可保留自己的命令结果，但要绑定日期/源码范围，不能覆盖旧冻结记录。[VALIDATION](VALIDATION.md) 解释证据层次。

## 3. 可复用的只读文档/架构检查

以下 PowerShell 命令仅以标准库读取文档、源码 AST 和 TOML：检查本地 Markdown 链接、公开工具表的必填参数、版本一致性，以及 Core/接口不静态依赖插件、插件不跨插件静态 import。历史 output/.validation 证据缺失单独报告；没有把它们当随包文档。不访问网络或运行科学插件。

```powershell
@'
from pathlib import Path
from urllib.parse import urlsplit, unquote
from importlib.util import resolve_name
import ast
import json
import re
import tomllib

root = Path.cwd()
assert (root / "pyproject.toml").is_file(), "Run from the repository root"
errors, unavailable_evidence = [], []
docs = [root / n for n in ("AGENTS.md", "README.md", "CHANGELOG.md", "skills/README.md")]
docs += sorted((root / "docs").rglob("*.md"))
docs += sorted((root / "src/dft_workbench/plugins").glob("*/agent.md"))
if (root / "CLAUDE.md").exists():
    docs.append(root / "CLAUDE.md")
links = 0
for doc in docs:
    body = re.sub(r"(?ms)^```[^\n]*\n.*?^```[^\n]*$", "", doc.read_text(encoding="utf-8"))
    for raw in re.findall(r"\[[^\]\n]*\]\(([^)\n]+)\)", body):
        target = raw.strip().split(' "', 1)[0].strip("<>")
        parsed = urlsplit(target)
        if parsed.scheme or not parsed.path:
            continue
        links += 1
        resolved = (doc.parent / unquote(parsed.path)).resolve()
        if not resolved.exists():
            item = f"{doc.relative_to(root)} -> {target}"
            (unavailable_evidence if {"output", ".validation"} & set(resolved.parts) else errors).append(item)

src = root / "src"
trees = {p: ast.parse(p.read_text(encoding="utf-8")) for p in src.rglob("*.py")}
for path, tree in trees.items():
    parts = path.relative_to(src).with_suffix("").parts
    package = ".".join(parts[:-1])
    owner = parts[2] if len(parts) > 2 and parts[1] == "plugins" else None
    for node in ast.walk(tree):
        targets = []
        if isinstance(node, ast.Import):
            targets = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            base = resolve_name("." * node.level + (node.module or ""), package) if node.level else node.module or ""
            targets = [base, *(base + "." + a.name for a in node.names)]
        for target in targets:
            if target.startswith("dft_workbench.plugins."):
                dependency = target.split(".")[2]
                if parts[1] in {"core", "interfaces", "workflows"} or owner and owner != dependency:
                    errors.append(f"Forbidden static dependency: {path.relative_to(root)} -> {target}")

project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
runtime_tree = trees[src / "dft_workbench/core/runtime.py"]
version = next(n.value.value for n in runtime_tree.body if isinstance(n, ast.Assign)
               and any(isinstance(t, ast.Name) and t.id == "WORKBENCH_VERSION" for t in n.targets))
if version != project["project"]["version"]:
    errors.append("Runtime and package version differ")
schema_paths = [src / "dft_workbench/core/tools.toml", *sorted((src / "dft_workbench/plugins").glob("*/tools.toml"))]
api = (root / "docs/API.md").read_text(encoding="utf-8")
tool_count = 0
for schema in schema_paths:
    for name, tool in tomllib.loads(schema.read_text(encoding="utf-8"))["tools"].items():
        tool_count += 1
        row = next((line for line in api.splitlines() if line.startswith(f"| `{name}` |")), "")
        required = ", ".join(tool.get("required", [])) or "无"
        if not row or row.split("|")[2].strip() != required:
            errors.append(f"API required parameters differ: {name}")
print(json.dumps({"documents": len(docs), "local_links": links, "source_files": len(trees),
                  "public_tools": tool_count, "errors": errors,
                  "unavailable_local_evidence": unavailable_evidence}, ensure_ascii=False, indent=2))
raise SystemExit(bool(errors))
'@ | .\.venv\Scripts\python.exe -B -
```

边界：这不是 Markdown 语法/锚点/外部网址有效性检查，也不能拦截动态 import、任意文件 I/O 或证明架构安全。现有运行测试负责 owner/schema/guard；更全面的持久 lint、依赖规则、CI、API 自动文档生成需要后续单独实施，本次没有改业务或验证脚本。

## 4. 文档、决策与交接

AGENTS 规定工作方式；README 讲安装/用户入口；ARCHITECTURE 讲依赖/数据流；API + tools.toml 讲调用；专题文档讲具体行为；P0_STATUS 讲当前验收；历史记录不可改写成当前；Skills 封装科研方法，不复制项目治理规则。

维护触发按根矩阵执行。公共接口/错误/单位变化同步 API/DATA_SCHEMA/CLI/MCP；架构边界变化更新 ARCHITECTURE 并追加 ADR；用户流程变更检查 README；发布维护 CHANGELOG。ADR 用下一个空闲编号，记录背景、决定、备选、理由、后果、状态和替代关系，不覆盖旧决定。普通 Bug 不建 ADR，也不自动变成长期 AGENTS 规则。

提交/PR 若在任务授权范围，描述具体触发问题、变更后行为、实际检查和局限；遵循现有历史中的 `feat:` 等简短意图前缀，但仓库当前没有 commitlint、PR 模板或强制分支规范。检查 private/derived 输出不被混入；不为文档整理自行 bump 0.1.0 或宣称发布。

会话/Agent 交接至少包含目标、适用指令与已读章节、已改路径、保留的已有变更、已执行命令及退出码、证据位置、未完成项与下一步。并行工作须指定互不冲突的编辑范围，汇合前核对当前文件和测试；本项目提供协作规则，不要求每次启动多 Agent。只将已验证且长期有效的经验写入最小适用规则；最终报告列出全部文档改动。

## 5. 构建与发布

可复现构建、固定依赖、干净安装和 starter 流程全部使用 [DELIVERY](DELIVERY.md)。构建命令中的旧 release 目录是历史例子，实际复验必须选择新空输出目录，不能覆盖既有证据。

文档改变 sdist 输入，可能改变制品 hash；单元测试/链接检查不等于重新构建、源码外安装或科学环境重现。发布前分别取得这些证据，实际 final identity 留在外置 release manifest/completion，不在 bundled docs 内循环回填本包 hash。
