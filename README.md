# CS & Engineering Truth Guard (`cs-truth-guard`)

[![CI](https://github.com/Yokiil/cs-truth-guard/actions/workflows/ci.yml/badge.svg)](https://github.com/Yokiil/cs-truth-guard/actions/workflows/ci.yml)

**v0.10.0 · 多语言 Git 变更零执行预检、真实执行证据账本，以及零依赖 MCP / DSH 原生工具接入。**

`truth_check` 核对草稿、Python 调用、工程脚本、依赖与路径，支持对 Git 工作区中的多语言变更（Python、JSON、JS、TS、TOML、Shell）做零执行静态预检，并将交付声明与本地执行记录对照。现同时提供 DeepSeek Harness 9 个原生工具与纯标准库 MCP Stdio Server（`mcp/server.py`）。静态检查通过不意味着程序运行成功；没有执行记录时，工具会明确说明缺少哪些依据。

## 快速阅读仓库

**已经知道文件名时，直接批量读。** 在 DSH 里输入 `/truth read package.json hooks.json rules/AGENTS.md`，含空格的路径加双引号。只需要项目地图时用 `/truth map`。首次了解项目时，Agent 可以在一次 `truth_verify_project` 调用中同时获取地图和文件。

```json
{"repo_map": true, "read_files": ["README.md", "package.json"]}
```

DSH 默认按需启动一个只读 Python 进程，连续调用可复用。空闲 60 秒、切换工作区或解释器、卸载插件时退出。地图每次重新列出文件，按读取内容的哈希复用未变化的文件摘要。批量读取每次打开当前文件。`/truth status` 的 `readWorkerIdleMs` 默认值为 `60000`，在插件配置中设为 `0` 可关闭复用。带核验参数的请求仍独立执行。

**AGY 或普通终端**可在目标仓库根目录运行下面的命令。若脚本不在当前项目中，把脚本路径换成本机安装路径。命令行每次启动独立进程，合并首轮读取可节省一次调用。

```powershell
$reader = 'skills/cs-deep-verify/scripts/verify_project.py'
python -I -S -X utf8 $reader --root . --repo-map --read-files README.md package.json
python -I -S -X utf8 $reader --root . --read-files hooks.json rules/AGENTS.md plugin.json
```

在源码仓库运行 `node evals/bench_reads.mjs` 可对比当前版本关闭和启用复用时的延迟。脚本对批量读、地图和组合调用分别记录第一次耗时与随后 9 次的中位数，并逐次比对输出。测试期间请保持文件不变。计时范围是本地插件接口与 Python 子进程，不含模型生成或宿主界面。

## v0.10：检查实际交付

在目标 Git 仓库**根目录**运行。以下示例以本仓库为例；检查其他项目时，请把脚本路径改为插件的绝对路径。

```powershell
$tools = 'skills/cs-deep-verify/scripts'
# 只读检查当前工作树；不会运行测试、构建或连接远端
python "$tools/truth_check.py" --diff
python "$tools/truth_check.py" --draft '全部测试通过，构建成功。'
```

### 可选：从任务开始记录，到交付时核对

```powershell
# 1. 修改前记录基线，用来区分已有改动
$start = python "$tools/truth_record.py" begin | ConvertFrom-Json
# 2. 完成修改后，在可信且已获准执行测试的项目中运行
python "$tools/truth_record.py" pytest -q
# 3. 对比基线，要求测试证据；可附加 --markdown draft.md
python "$tools/truth_check.py" --since $start.since --require tests --policy strict
```

例如，实际结果是 **47 passed, 1 skipped**。声明「47 项通过，1 项跳过」与记录一致；「全部 48 项测试通过」得到 `FAIL / test_count_mismatch`。测试之后再改动受跟踪内容，旧证据为 `UNKNOWN / workspace_changed`，不是测试失败，也不再是当前版本通过的证明。

| 本地记录命令（接在 `truth_record.py` 后） | 实际动作和范围 |
| --- | --- |
| `begin` | 记录当前 HEAD 及已有变更的摘要，返回 `since`；新基线取代旧基线。 |
| `pytest -q`、`node-test` | 分别执行当前 Python 的 `-m pytest`、`node --test`。可指定仓库内测试路径；选定范围不能证明全量通过。 |
| `npm-build`、`python-build` | 运行项目的 npm 构建脚本或 `python -m build`，仅以退出状态证明该次构建是否成功。 |
| `remote` | **显式联网**，只读查询 `origin` 同名分支的提交。比较的是观测时的远端 HEAD，不证明谁执行了推送，也不覆盖尚未提交的变更。 |

**只有显式调用记录器（CLI `truth_record.py`、DSH 原生工具 `truth_record` / `/truth record ...`，或显式加 `--enable-record` 启动的 MCP `truth_record`）才会启动上述任务**，在可信项目中按授权使用。测试和构建会执行项目代码。记录器仅接受白名单运行器与工作区相对测试路径（绝不接受任意命令字符串），日志转发到标准错误，标准输出是 JSON。`truth_check`、`truth_verify_diff` 和 Stop Hook 绝不从草稿自动启动测试、构建、远端查询或推送。

### 检查范围与证据边界

- `--diff` / `verify_diff.py` / `truth_verify_diff`：对比当前 HEAD 与磁盘最终内容，包括已暂存、未暂存和 Git 未忽略的新文件；没有初始提交时同样支持，且**绝不执行候选代码**：
  - **Python（`.py` / `.pyi`）**：全文件 AST 解析，按变更位置筛选调用参数（`kwargs`）和导入问题；
  - **JSON 与 `package.json`**：验证 JSON 语法，`package.json` 比较依赖和脚本名，不输出脚本内容；
  - **JavaScript（`.js` / `.mjs` / `.cjs`）**：通过 `node --check` 校验语法（隔离 `NODE_OPTIONS`，遵循就近 `package.json` 的 `"type"` 模块语义）；
  - **TypeScript（`.ts` / `.mts` / `.cts`）**：通过 Node 原生 `node:module.stripTypeScriptTypes` 做零执行语法剥离检查（`.tsx` 明确标为 `SKIPPED`）；
  - **TOML（`.toml`）**：基于 `tomllib`（及 Python 3.10 严格无依赖解析回退）校验语法，并校验 `pyproject.toml` / `Cargo.toml` 顶层表结构；
  - **Shell（`.sh` / `.bash`）**：通过真实 `bash -n` 做只读语法检查（Windows 下自动跳过 `System32` / `WindowsApps` WSL 占位程序并优先定位 Git Bash，缺失时返回 `UNKNOWN`）。
  - 删除或其余未支持的文件类型仅列出变更，不作正确性保证；索引与磁盘不同的部分暂存文件会标注 `index_diverges`，不会声称单独验证过暂存区。
- `--since <id>` 隐含 `--diff`，过滤与基线相同的文件，可核对「修改了 N 个文件」。已有改动的文件被再次编辑时，仍相对 HEAD 分析并标出范围，不将每条诊断归因给本轮。文件数是基线后的净变化，不是操作次数或作者证明。
- `--require tests`、`--require build`、`--require push` 可重复，适合需要确定核验范围的场景。草稿仅识别部分中英文肯定句，不能代替显式要求。命名测试套件时分别读取 pytest / Node 最新记录，混合套件不要笼统宣称全部通过。
- 记录按工作树保存于 Git 元数据目录 `cs-truth-guard/`，不提交源码、完整命令或日志。绑定工作区、HEAD、分支、索引和变更内容摘要；运行期间发生变更、记录超过 24 小时、基线不符或记录损坏时不能作为当前证据。每种检查保留最近一次，基线保留变更文件名与摘要。可选 `hooks/stop_guard.py` 在 `.git/cs-truth-guard/` 缺少当前记录时，支持回退读取 `transcript.jsonl` 中经调用源认证的**本轮真实终端测试/构建运行**（区分全量 `default` 与单文件 `selected` 范围，拦截 `echo`/`read_file`/`|| true` 伪造，并在后续编辑文件后自动失效，且绝不覆盖更新的账本矛盾记录）。它依赖可信的本地工作区和运行器，不能抵御本机记录篡改。
- 工作区检查支持 Git 仓库根目录及其子目录（自动定位所属工作树）；忽略规则、缓存目录、已知敏感路径及 Git 忽略文件不在内容覆盖内。默认最多 200 个变更、每文件 512 KiB、总计 12 MiB。预算不足或不可读取时返回不确定结果。不会核验运行环境中所有外部状态。

### 策略与处置

| `--policy` | 行为 |
| --- | --- |
| `fast` | 不因草稿中的完成声明自动读取记录；显式要求仍检查。 |
| `balanced`（默认） | 确认矛盾时 `revise`，证据不足或仅为警告时 `review`。 |
| `strict` | 部分核验、缺少证据或警告也要求 `revise`；显式 diff 涉及 Python、JS、TS、MJS 或 package.json 时要求测试证据。 |

`decision` 是处置建议（`allow` / `review` / `revise`），不改变 `verdict` 或退出码。`SKIPPED` 不算通过。DSH `truth_check` 和 `--json` 可传 `diff`、`since`、`require` 数组和 `policy`。可选 Stop Hook 仅对最终回复中的声明做比对，不自动扫描整个 diff；`CS_TRUTH_GUARD_POLICY=strict` 可让未核验的完成声明也要求修正。`--strict-turn` 仍只影响引文核对。

## 从一次检查开始

在本仓库根目录使用 Python 3.10+，无需模型或 API Key：

```bash
python skills/cs-deep-verify/scripts/truth_check.py --root . --code "import json; json.dumps(42)" --check-scripts test:dsh --check-paths dsh/index.js
```

预期 `PASS`：一个 Python 片段和一组工程声明通过。把 `json.dumps(42)` 改成 `json.dumps()`，应得到 `FAIL` 和缺少 `obj` 的诊断。改成 `json.dumps(**options)`，则为 `PARTIAL`：工程声明能确认，动态参数未知。

### 输入方式

- `--draft "..."` 或 `--markdown draft.md`：识别围栏 Python、包管理器脚本、反引号文件路径和部分内联 CLI 参数。明确的反例、新建计划和否定语句不当作执行建议。识别基于语法和上下文规则，并非完整自然语言理解。
- `--code`、`--check-paths`、`--check-scripts`、`--check-deps`：可和草稿组合。`truth_check` 默认纯静态，`--live` 允许导入已安装的目标模块做反射。原有 `verify_snippet.py` 仍默认反射。
- `--command "git status -sb"`：显式要求查询本地命令帮助。未显式请求的内联参数可标为 `explicit_command_required`。`--registry pypi pydantic`：显式请求联网查询。两项可重复。草稿中的文本不自动授权命令探测或联网。
- `--json`：从标准输入读取 UTF-8 JSON，工作区由 `--root` 单独指定。DSH 工具 `truth_check` 也使用下列字段，工作区和解释器跟随当前会话。`commands`、`registry_checks` 可省略。

```json
{
  "draft": "运行 `npm run test:dsh`，打开 `dsh/index.js`。",
  "code": "import json; json.dumps(**options)",
  "pure_static": true,
  "check_paths": ["package.json"],
  "check_scripts": ["check:dsh"],
  "check_deps": ["@deepseek-ai/dsh"],
  "commands": [],
  "registry_checks": []
}
```

### 核验结果与退出码

| `verdict` | `valid` | 核验退出码 | 含义 |
| --- | --- | ---: | --- |
| `PASS` | `true` | 0 | 已检查的声明符合依据 |
| `FAIL` | `false` | 1 | 至少一项与核验依据不符，查看具体诊断 |
| `PARTIAL` | `null` | 2 | 部分有结果，其余证据不足 |
| `UNKNOWN` | `null` | 2 | 缺少可用签名、清单、帮助输出或远程响应等依据 |
| `SKIPPED` | `null` | 2 | 无适用检查，例如只包含反例 |

原有的细分 `status`、Markdown 和 CLI 的 `all_valid` 仍可读取。新调用方应读取 `verdict` 而不是只看退出码。`FAIL` 优先，`SKIPPED` 不抵消有效结果。`truth_check.summary` 按检查单元计数（每个片段、每组工程声明、每条显式命令或查询），工程组内另有逐项统计。`checks` 保留各项诊断。

**兼容性变化**：注册表与符号查询不再总是退出 `0`；未声明依赖的事实判断为 `FAIL`，但处置级别是 `warning`，不意味着禁止新增依赖。缺少清单时为 `UNKNOWN`。CLI 帮助未列出某选项不能证明所有版本均不支持。查询到包或论文不意味着它值得信任或支持某个论断。环境快照、清单和文件读取是查询，不按核验退出码解释。

## 宿主支持范围

| 入口 | 工具与行为 | 自动 Stop | 验证范围 |
| --- | --- | --- | --- |
| Python CLI | `truth_check.py`、`truth_record.py` 及各独立脚本 | 无 | 本地跨平台回归及离线基准 |
| DeepSeek Harness | 9 个原生工具（含 `truth_record`）、Skill、根会话精简哨兵（直调原生 `truth_*` 免预加载 Skill）、`/truth read`、`/truth check`、`/truth diff`、`/truth record` | 插件未注册自动 Stop | Mock Cordis + DSH Headless 实测 |
| MCP Stdio Server（Claude Code / Cursor / Antigravity / Codex） | `python mcp/server.py --root .`（零第三方依赖；默认 7 个只读 `truth_*` 工具，传 `--enable-record` 开启 `truth_record`） | 取决于宿主钩子配置 | 真实子进程双帧协议（NDJSON + `Content-Length`）回归测试 |
| Antigravity 原生插件 | 插件清单、规则、Skill 与可选 Stop Hook（支持账本与本轮认证终端回退） | 默认关闭；需宿主提供兼容 transcript 和工作区 | Windows 安装器与模拟 Hook / Transcript 输入 |
| 其他 Skill 宿主 | 通过 `SKILL.md` 引导调用本地脚本，取决于宿主支持 | 不随 Skill 自动安装 | 按宿主 CLI 支持运行 |

---

## Core Engineering Capabilities & Security Boundaries (核心能力与安全边界)

1. **工程上下文对齐与仓库地图（`verify_project.py` / `truth_verify_project`）**：
   - 自动识别当前工作区的 `package.json`（含根据锁文件识别 `pnpm`/`yarn`/`bun`/`npm` 及可用 `scripts`）、`pyproject.toml` / `requirements*.txt`、`go.mod`、`Cargo.toml`、`Makefile` 与 `.env.example` 键名（绝不读取真实 `.env` 或 `.local.json` 密钥），校验文件路径、脚本命令与依赖包是否真实存在于当前项目，缺失时自动给出最接近候选。
   - **仓库地图与批量读取**。`--repo-map` 与工程清单共用一次文件扫描，最多索引 4,000 个文件，默认展示 80 个文件的行数、摘要和符号。`--read-files` / `read_files` 每批最多 8 个文件，默认每个文件最多 24,000 字符，每批最多 40,000 字符（含行号，不含 JSON 包装）。检查 `truncated` 和 `deferred_next_batch` 确认内容是否完整。耗时取决于机器、解释器启动和仓库规模。
   - **DSH 常驻规则**。DSH 只向根会话注入小于 800 字节的精简规则。其他宿主可使用独立的 `rules/AGENTS.md`，两者内容和长度不同。
2. **代码语法、导入、属性与函数调用参数预检（`verify_snippet.py` / `py_inspect.py`）**：
   - **候选代码绝不执行，且默认隔离 CWD**：对候选脚本或 Markdown 代码块仅做 `ast.parse` 语法树与调用点分析，**绝不执行候选代码中的任何语句**；默认将当前工作目录（CWD）移出 `sys.path` 防止同名恶意模块被意外导入。
   - **支持 `ast.Call` 关键字参数（`kwargs`）与参数个数核验**：基于 `inspect.signature`（含标准库转发包装器与子类实例追踪）在贴出代码前直接拦截假参数名并返回 `closest_valid_parameters`（例如 `capture=True` → 提示 `capture_output`）。
   - **覆盖范围**：`coverage` 记录已核验（含确认出错）和未解析的调用；`skipped_builtin_calls` 单列未跟踪的内置调用。支持简单顶层函数和可证明的类实例。普通函数的返回类型无法确认时，后续方法标为 `receiver_type_unknown`，不再把 `json.loads(...).get(...)` 误判成不存在的 `json.loads.get`。
   - **默认反射模式与 `--pure-static` 纯静态边界**：默认模式下对 `site-packages` 中已安装第三方库做签名反射时，**目标库的顶层初始化代码（`__init__.py`）仍可能执行**（若显式加 `--allow-cwd` 则也可能导入工作目录模块）。在严格安全审计场景下需要完全禁止任何模块导入副作用时，请显式传入 **`verify_snippet.py --pure-static`** 或 **`py_inspect.py --ast <file.py>`**。
3. **开源选型、依赖供应链与外链存活核验（`verify_registry.py`）**：
   - **GitHub 仓库状态**：检测仓库是否 `404`、是否已被标记为 **`archived: true`（归档停更）** 或超过 2 年无提交（`STALE`），防止项目选型踩坑；
   - **PyPI / npm 防抢注（Slopsquatting）信号**：不仅检查包是否存在，还返回历史发版次数、首次发版日期与是否绑定公开源码仓库（`trust_signals`）；
   - **文档 URL 防死链（带 SSRF 私网地址拦截）**，以及按需可选的技术论文核验（`arxiv` / `openalex` / `doi`）；
   - **跨平台 TLS 证书与 GitHub 限流容错**：便携版 Python 遇到系统根证书缺失（`SSLCertVerificationError`）时自动按序回退 `certifi` 与系统原生证书库 `curl`（保持完整 TLS 证书校验与逐跳 SSRF 拦截，绝不关闭证书验证），`github` 核验遇到匿名 API 限流（`403/429`）时自动回退已登录的 `gh api`。
4. **交付前工程 `Stop` 门禁（`hooks/stop_guard.py`，可选开启）**：
   开启 `hooks.json` 后，在回答输出前自动执行纯静态兜底核验：
   - 拦截回答中 `python` 代码块的 `SyntaxError`、可确认的标准库符号和参数错误（自动跳过显式标注为“错误示例/反例”的代码块，且不误拦本机未装的远程第三方包）；
   - 当宿主传入工作区 `cwd` 时，按上下文识别并拦截 `package.json` 中不存在的 `npm/pnpm/yarn run <script>` 命令与不存在的工程内文件路径；只读对照 `.git/cs-truth-guard/` 交付记录，并在缺少新鲜账本时回退核验 `transcript.jsonl` 中经调用源认证的本轮终端测试/构建结果（识别失败退出码、计数不符或 `selected` 局部测试夸大声明，拒绝 `echo` / `read_file` 伪造），绝不自动运行项目命令或查询注册表；
   - 若回答显式引用了 `arXiv` 编号，实施**双重来源认证**（要求 `tool == "verify_registry"` + `registry == "arxiv"` + `status == "found"` 且校验 `transcript` 调用源防止 `read_file` / `echo` 污染账本）。
5. **安装脚本防误删保护**：
   `install-local.ps1`、`install-dsh.ps1` 与 `install-local.sh` 仅移除软链接/目录联接指针；若目标为非链接实目录，默认一律拒绝覆盖或删除（除非显式传入 `-Force` / `--force`）。

---

## Architecture (`v0.10.0` 低延迟工程核验闭环)

```mermaid
flowchart TD
    Q["日常软件工程 / CS / AI 开发任务"] --> L1["Layer 1: rules/AGENTS.md 或 DSH 根会话精简规则"]
    L1 -->|"阅读 / 总结 / 走查本地代码库"| ReadFast["只读快车道: 可选单次 --repo-map + 单轮并行批量读取 4-8 个文件"]
    L1 -->|"算法 / OS / 协议等稳定计算机基础"| Fast["直接作答 (零额外工具开销)"]
    L1 -->|"提问隐含错误 API / 错误技术前提"| Refute["反迎合纠偏: 先用实测证据驳斥错误前提再给方案"]
    L1 -->|"输出代码 / 项目命令 / CLI 参数 / 外部依赖选型"| L2["Layer 2: 使用 truth_check 组合核验或按需单项检查"]

    L2 --> P0["1. 当前仓库对齐 (verify_project.py: 依赖清单 / package.json 脚本 / 真实文件路径)"]
    L2 --> P1["2. 代码与 CLI 预检 (verify_snippet.py 语法+导入+kwargs 签名 / verify_cli_flags.py / py_inspect.py)"]
    L2 --> P2["3. 外部选型与外链核验 (verify_registry.py: GitHub 归档停更 / PyPI & npm 信任信号 / URL 防死链)"]

    L2 --> P3["4. Git 工作区变更与执行记录对照"]
    P3 --> Gate
    P0 --> Gate["按检查结果修正错误或说明未知项"]
    P1 --> Gate
    P2 --> Gate

    Gate -->|"大型架构/迁移方案按需复核"| L3["Layer 3: 隔离上下文只读审计员 (agents/truth-auditor.md)"]
    Gate -->|"可选开启 Stop 交付门禁"| L4["Layer 4: 代码块语法/假参数 + 项目脚本/路径 + 引用账本门禁 (hooks/stop_guard.py)"]
```

---

## Repository Layout

```text
cs-truth-guard/
├── .github/workflows/ci.yml                 # Windows / Ubuntu / macOS 多版本 Python + Node DSH 持续集成
├── package.json                             # DeepSeek Harness (DSH) 原生 Cordis 插件清单 (v0.10.0)
├── cordis.patch.yml                         # DSH Profile Bundle 注入声明
├── dsh/index.js                             # DSH 原生插件入口 (注册 9 个原生工具、Skill、仅根代理精简哨兵与 /truth 命令)
├── dsh/project-reader.js                    # DSH 会话内按需复用只读 Python 进程
├── mcp/server.py                            # 零依赖 MCP JSON-RPC 2.0 Stdio Server (支持 NDJSON 与 Content-Length 双帧协议)
├── plugin.json                              # Google Antigravity 原生插件清单 (v0.10.0)
├── hooks.json                               # 可选 Stop 工程交付门禁配置 (默认 enabled: false)
├── rules/AGENTS.md                          # [Layer 1] 常驻工程分级哨兵与危险词自停规则
├── skills/cs-deep-verify/
│   ├── SKILL.md                             # [Layer 2] 工程核验级联协议与实战反借口矩阵
│   ├── scripts/
│   │   ├── truth_check.py                   # 一次请求组合检查，支持 Markdown 和 JSON 标准输入
│   │   ├── verify_diff.py                   # 多语言 Git 变更零执行静态预检 (Python/JSON/JS/TS/TOML/Shell) 与内容指纹
│   │   ├── truth_record.py                  # 显式白名单运行器及本地证据记录
│   │   ├── delivery_claims.py               # 交付声明、证据与策略
│   │   ├── truth_contract.py                # 共享判定和退出码协议
│   │   ├── verify_project.py                # 跨语言工程清单 (Node/Python/Go/Rust)、脚本命令、依赖与路径真实性核验器
│   │   ├── verify_snippet.py                # Python 代码块语法、导入、属性与函数调用参数 (kwargs) 预检器 (支持 --pure-static)
│   │   ├── verify_cli_flags.py              # 非破坏性 CLI / PowerShell 命令参数合法性校验器
│   │   ├── py_inspect.py                    # CWD 隔离 Python 签名反射、--ast 纯静态解析与多虚拟环境寻包
│   │   ├── env_snapshot.py                  # <1KB 本机环境与虚拟环境速查快照卡生成器
│   │   └── verify_registry.py               # GitHub 归档/停更检测、PyPI/npm 供应链信号、URL 防死链及可选文献核验
│   └── references/ai-cs-sources.md          # 官方技术文档一级信源参考与跨平台实测模板
├── agents/truth-auditor.md                  # [Layer 3] 干净上下文只读三色架构审计子智能体
├── hooks/stop_guard.py                      # [Layer 4] 坏代码块 / 假项目脚本与路径 / 账本与本轮认证终端回退 Stop 门禁
├── scripts/
│   ├── install-dsh.ps1                      # DeepSeek Harness (~/.dsh) Profile 原生插件挂载 / 状态 / 卸载脚本
│   ├── install-local.ps1                    # Windows Antigravity 安全软链接挂载 / 卸载 / 钩子开关脚本
│   └── install-local.sh                     # macOS / Linux 安全挂载 / 卸载 / 钩子开关脚本
├── evals/                                   # 离线判分校准与 200 组多模型消融基准 (详见 evals/results/ABLATION_REPORT.md)
└── tests/
    ├── test_delivery.py                     # 变更范围、真实执行、旧证据与策略
    ├── test_polyglot_diff.py                # JS / TS / TOML / Shell 多语言零执行工作树静态预检测试
    ├── test_mcp_server.py                   # MCP Stdio Server 双帧协议、工具路由与 --enable-record 门控测试
    ├── test_dsh_plugin.mjs                  # DSH Cordis 插件生命周期与 9 个原生工具的模拟宿主测试
    ├── test_practical_tools_v05.py          # 项目清单/脚本/路径核验、函数 kwargs 预检、CLI 参数与 GitHub/SSRF 测试
    ├── test_py_inspect.py                   # 多环境定位、CWD 隔离与 AST 零执行单元测试
    ├── test_verify_registry_and_hooks.py    # Stop 门禁坏代码/假脚本/终端证据回退与来源伪造拦截测试
    └── test_installer_and_evals.py          # 跨平台安装防误删、判分校准与评测引擎测试
```

---

## Quick Installation

### 1. DeepSeek Harness (`DSH` Desktop / Web / Headless)

原生支持 DSH **Cordis 插件协议**，挂载后向 DSH 注册 9 个工具（`truth_check`、`truth_verify_diff`、`truth_record`、`truth_verify_project`、`truth_verify_snippet`、`truth_verify_cli_flags`、`truth_inspect_python`、`truth_env_snapshot`、`truth_verify_registry`）、内置 `cs-deep-verify` 技能、仅根会话精简哨兵及 `/truth` 斜杠命令：

```powershell
# 挂载到 ~/.dsh/plugins 与各 DSH Profile，重启 DSH Desktop 即可使用 (/truth status | /truth record begin | /truth diff | /truth check <草稿>)
.\scripts\install-dsh.ps1 -Action Link
.\scripts\install-dsh.ps1 -Action Status

# 卸载挂载
.\scripts\install-dsh.ps1 -Action Uninstall
```

### 2. MCP 客户端（Claude Code / Cursor / Antigravity / Codex）

内置零第三方依赖的 Python 3.10+ **MCP JSON-RPC 2.0 Stdio Server**（`mcp/server.py`），自动兼容换行分隔（NDJSON）与 `Content-Length` 两种帧格式。默认注册 7 个只读核验工具（`truth_check`、`truth_verify_diff`、`truth_verify_project`、`truth_verify_snippet`、`truth_verify_cli_flags`、`truth_verify_registry`、`truth_env_snapshot`）；如需允许通过 MCP 显式记录测试/构建/远端观测，在 `args` 末尾追加 `"--enable-record"` 即可启用 `truth_record`：

```json
{
  "mcpServers": {
    "cs-truth-guard": {
      "command": "python",
      "args": [
        "/path/to/cs-truth-guard/mcp/server.py",
        "--root",
        "."
      ]
    }
  }
}
```

### 3. Google Antigravity（原生插件与可选 Stop 门禁）

```powershell
.\scripts\install-local.ps1 -Action Link
.\scripts\install-local.ps1 -Action EnableStrictHook   # 可选：开启交付前代码块/项目脚本/交付记录 Stop 门禁
.\scripts\install-local.ps1 -Action Status
```

macOS / Linux：`./scripts/install-local.sh link`

### 4. 其他 Skill 宿主

可将本地 `skills/cs-deep-verify/` 目录交给支持该格式的宿主加载。安装远端内容前请确认目标提交已包含 `truth_check.py`；本地版本号不代表同名 Release 或 Tag 已经发布。

---

## Practical CLI Usage

```bash
# 1. 盘点当前工程项目的技术栈清单、生成全景文件/符号骨架图 (--repo-map)，或校验脚本命令与路径
python skills/cs-deep-verify/scripts/verify_project.py --root . --repo-map
python skills/cs-deep-verify/scripts/verify_project.py --root . --check-scripts test:dsh build:prod --check-paths dsh/index.js

# 2. 贴代码前预检语法、导入、类属性与函数关键字参数 kwargs（完全禁止目标包顶层导入副作用请加 --pure-static）
python skills/cs-deep-verify/scripts/verify_snippet.py --code "import subprocess; subprocess.run(['git', 'status'], capture=True)"
python skills/cs-deep-verify/scripts/verify_snippet.py --pure-static --markdown draft_answer.md

# 3. 非破坏性校验本机 CLI 或 Windows PowerShell 命令的 --flag 参数是否存在
python skills/cs-deep-verify/scripts/verify_cli_flags.py "git log --only-merged-prs --format=short"

# 4. CWD 隔离提取本机/兄弟虚拟环境 Python 函数签名，或检查 GitHub 开源库是否已归档停更、文档链接是否 404
python skills/cs-deep-verify/scripts/py_inspect.py pydantic.BaseModel.model_dump_json
python skills/cs-deep-verify/scripts/verify_registry.py github Yokiil/cs-truth-guard
python skills/cs-deep-verify/scripts/verify_registry.py pypi pydantic
python skills/cs-deep-verify/scripts/verify_registry.py url https://docs.pydantic.dev/latest/

# 5. 运行全量 Python + Node DSH 测试套件
python -m pytest -v
node --test tests/test_dsh_plugin.mjs
```

---

## v0.8 工程回归（离线）

运行 `python evals/run_engineering_eval.py`。目前 [固定用例](./evals/engineering_cases.json) 有 71 条，覆盖 Python、项目清单、草稿、命令行与混合请求，其中 38 条是良性对照。`false_positive_rate` 只统计良性对照中误判为 `FAIL` 的比例，另行核对每条预期判定和指定诊断，避免用全部返回 `UNKNOWN` 来降低误报。CI 要求至少 50 条、全部符合预期、良性误报率低于 5%。脚本使用临时工程和模拟的 CLI 帮助，不调用模型或联网，不能代表真实任务完成率。

## 历史消融实验（v0.5.0 配置）

[原始记录](./evals/results/raw/ablation_runs.jsonl) 包含 25 道题、4 组配置和 2 款模型，共 200 条记录。两款模型在 20 道对抗题上从 G0 的 13/20 提升到 G2 和 G3 的 20/20。5 道基础题中，G3 的确定性工具调用率分别为 DeepSeek 20%（1/5）和 GPT 0%（0/5）。

`gpt-6.1-sol` 的对抗题平均耗时从 G2 的 39.94 秒降至 G3 的 21.05 秒，但中位数从 14.22 秒升至 17.85 秒。G2 最慢的一题耗时 448.05 秒。逐题比较，G3 在 5/20 题中更快。这个样本不足以推断普遍加速。

`python evals/run_ablation_experiment.py --regrade-only` 仅用现有回答离线判分。[报告](./evals/results/ABLATION_REPORT.md) 标明配置差异、P50、P95 与配对结果。历史实验未评估当前工程清单、代码预检、仓库地图、批量读取或宿主审计子代理的增量收益。

---

## License

[MIT](./LICENSE)
