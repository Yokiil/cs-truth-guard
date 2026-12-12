# CS & Engineering Truth Guard (`cs-truth-guard`)

[![CI](https://github.com/Yokiil/cs-truth-guard/actions/workflows/ci.yml/badge.svg)](https://github.com/Yokiil/cs-truth-guard/actions/workflows/ci.yml)

> **Practical Anti-Hallucination & Low-Latency Engineering Verification Toolchain for Software Development and AI/CS Projects (`v0.7.0`).**  
> Native plugin for **DeepSeek Harness (`DSH`)** and **Google Antigravity**, plus full compatibility with **Claude Code**, **Cursor**, and `SKILL.md`.

日常用大模型写计算机工程项目时，真正拖慢开发进度的往往不是理论概念，而是 **4 类高频“工程翻车幻觉”**：
1. **假函数参数与过期 API**：函数名存在，但编造了不存在的关键字参数（如 `subprocess.run(cmd, capture=True)`、`Path.write_text(s, append=True)`、`lru_cache(maxsize=128, ttl=60)`）；
2. **脱离当前仓库技术栈瞎写**：无视项目自身的 `package.json` / `pyproject.toml` / `go.mod` / `Cargo.toml`，随手 `import` 项目未声明的依赖、编造不存在的 `npm run build:prod` 脚本或虚构工程内文件路径；
3. **编造 CLI / PowerShell 参数**：跨版本记忆串台，给出本地根本跑不通的 `git` / `docker` / PowerShell `--flag`；
4. **推荐已归档停更（Archived）开源库、幽灵包（Slopsquatting）或 404 死链文档**。

`cs-truth-guard` 将**项目仓库清单感知**、**零执行代码与函数参数签名预检**、**CLI 参数实测**、**开源库维护状态/供应链核验**与**交付前 `Stop` 代码门禁**封装为一套毫秒级确定性工具链。

---

## Core Engineering Capabilities & Security Boundaries (核心能力与安全边界)

1. **工程上下文对齐与毫秒级全景骨架图（`verify_project.py` / `truth_verify_project`）**：
   - 自动识别当前工作区的 `package.json`（含根据锁文件识别 `pnpm`/`yarn`/`bun`/`npm` 及可用 `scripts`）、`pyproject.toml` / `requirements*.txt`、`go.mod`、`Cargo.toml`、`Makefile` 与 `.env.example` 键名（绝不读取真实 `.env` 或 `.local.json` 密钥），校验文件路径、脚本命令与依赖包是否真实存在于当前项目，缺失时自动给出最接近候选。
   - **全景文件与符号骨架图 + 单次多文件批量直读（`--repo-map` + `--read-files` / `read_files`）**：基于 `git ls-files` 快速索引与静态 AST/符号提取，在 `<0.1s` 内单次输出项目文件列表、行数、模块摘要与顶层类/函数清单，并支持单次调用安全批量直读最多 15 个工作区源码文件（严格拦截 `../` 越界及 `.env`/`.local.json`），彻底消除 20+ 轮逐文件串行探索与分段翻页延迟。
   - **只读快车道与子代理去膨胀**：常驻规则压至 `<800B`，仅在根会话（Root Agent）注入，绝不污染委派子智能体（Subagents），且在纯代码阅读/走查任务中严禁触发环境探测或外部注册表仪式。
2. **代码语法、导入、属性与函数调用参数预检（`verify_snippet.py` / `py_inspect.py`）**：
   - **候选代码绝不执行，且默认隔离 CWD**：对候选脚本或 Markdown 代码块仅做 `ast.parse` 语法树与调用点分析，**绝不执行候选代码中的任何语句**；默认将当前工作目录（CWD）移出 `sys.path` 防止同名恶意模块被意外导入。
   - **支持 `ast.Call` 关键字参数（`kwargs`）与参数个数核验**：基于 `inspect.signature`（含标准库转发包装器与子类实例追踪）在贴出代码前直接拦截假参数名并返回 `closest_valid_parameters`（例如 `capture=True` → 提示 `capture_output`）。
   - **默认反射模式与 `--pure-static` 纯静态边界**：默认模式下对 `site-packages` 中已安装第三方库做签名反射时，**目标库的顶层初始化代码（`__init__.py`）仍可能执行**（若显式加 `--allow-cwd` 则也可能导入工作目录模块）。在严格安全审计场景下需要完全禁止任何模块导入副作用时，请显式传入 **`verify_snippet.py --pure-static`** 或 **`py_inspect.py --ast <file.py>`**。
3. **开源选型、依赖供应链与外链存活核验（`verify_registry.py`）**：
   - **GitHub 仓库状态**：检测仓库是否 `404`、是否已被标记为 **`archived: true`（归档停更）** 或超过 2 年无提交（`STALE`），防止项目选型踩坑；
   - **PyPI / npm 防抢注（Slopsquatting）信号**：不仅检查包是否存在，还返回历史发版次数、首次发版日期与是否绑定公开源码仓库（`trust_signals`）；
   - **文档 URL 防死链（带 SSRF 私网地址拦截）**，以及按需可选的技术论文核验（`arxiv` / `openalex` / `doi`）；
   - **跨平台 TLS 证书与 GitHub 限流容错**：便携版 Python 遇到系统根证书缺失（`SSLCertVerificationError`）时自动按序回退 `certifi` 与系统原生证书库 `curl`（保持完整 TLS 证书校验与逐跳 SSRF 拦截，绝不关闭证书验证），`github` 核验遇到匿名 API 限流（`403/429`）时自动回退已登录的 `gh api`。
4. **交付前工程 `Stop` 门禁（`hooks/stop_guard.py`，可选开启）**：
   开启 `hooks.json` 后，在回答输出前自动执行纯静态兜底核验：
   - 拦截回答中 `python` 代码块的 `SyntaxError`、不存在的标准库符号及标准库假关键字参数（自动跳过显式标注为“错误示例/反例”的代码块，且不误拦本机未装的远程第三方包）；
   - 当宿主传入工作区 `cwd` 时，自动拦截 `package.json` 中不存在的 `npm/pnpm/yarn run <script>` 命令与不存在的工程内文件路径；
   - 若回答显式引用了 `arXiv` 编号，实施**双重来源认证**（要求 `tool == "verify_registry"` + `registry == "arxiv"` + `status == "found"` 且校验 `transcript` 调用源防止 `read_file` / `echo` 污染账本）。
5. **安装脚本防误删保护**：
   `install-local.ps1`、`install-dsh.ps1` 与 `install-local.sh` 仅移除软链接/目录联接指针；若目标为非链接实目录，默认一律拒绝覆盖或删除（除非显式传入 `-Force` / `--force`）。

---

## Architecture (`v0.7.0` 低延迟工程核验闭环)

```mermaid
flowchart TD
    Q["日常软件工程 / CS / AI 开发任务"] --> L1["Layer 1: <800B 根会话轻量哨兵 (rules/AGENTS.md / DSH Root Only)"]
    L1 -->|"阅读 / 总结 / 走查本地代码库"| ReadFast["只读快车道: 可选单次 --repo-map (<0.1s) + 单轮并行批量读取 4-8 个文件"]
    L1 -->|"算法 / OS / 协议等稳定计算机基础"| Fast["直接作答 (零额外工具开销)"]
    L1 -->|"提问隐含错误 API / 错误技术前提"| Refute["反迎合纠偏: 先用实测证据驳斥错误前提再给方案"]
    L1 -->|"输出代码 / 项目命令 / CLI 参数 / 外部依赖选型"| L2["Layer 2: 单跳按症状精准核验 (cs-deep-verify)"]

    L2 --> P0["1. 当前仓库对齐 (verify_project.py: 依赖清单 / package.json 脚本 / 真实文件路径)"]
    L2 --> P1["2. 代码与 CLI 预检 (verify_snippet.py 语法+导入+kwargs 签名 / verify_cli_flags.py / py_inspect.py)"]
    L2 --> P2["3. 外部选型与外链核验 (verify_registry.py: GitHub 归档停更 / PyPI & npm 信任信号 / URL 防死链)"]

    P0 --> Gate["证据锚定交付 + 零转述漂移"]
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
├── package.json                             # DeepSeek Harness (DSH) 原生 Cordis 插件清单 (v0.7.0)
├── cordis.patch.yml                         # DSH Profile Bundle 注入声明
├── dsh/index.js                             # DSH 原生插件入口 (注册 6 个 truth_* 工具、Skill、仅根代理哨兵与 /truth 命令)
├── plugin.json                              # Google Antigravity 原生插件清单 (v0.7.0)
├── hooks.json                               # 可选 Stop 工程交付门禁配置 (默认 enabled: false)
├── rules/AGENTS.md                          # [Layer 1] 常驻工程分级哨兵与危险词自停规则
├── skills/cs-deep-verify/
│   ├── SKILL.md                             # [Layer 2] 工程核验级联协议与实战反借口矩阵
│   ├── scripts/
│   │   ├── verify_project.py                # 跨语言工程清单 (Node/Python/Go/Rust)、脚本命令、依赖与路径真实性核验器
│   │   ├── verify_snippet.py                # Python 代码块语法、导入、属性与函数调用参数 (kwargs) 预检器 (支持 --pure-static)
│   │   ├── verify_cli_flags.py              # 非破坏性 CLI / PowerShell 命令参数合法性校验器
│   │   ├── py_inspect.py                    # CWD 隔离 Python 签名反射、--ast 纯静态解析与多虚拟环境寻包
│   │   ├── env_snapshot.py                  # <1KB 本机环境与虚拟环境速查快照卡生成器
│   │   └── verify_registry.py               # GitHub 归档/停更检测、PyPI/npm 供应链信号、URL 防死链及可选文献核验
│   └── references/ai-cs-sources.md          # 官方技术文档一级信源参考与跨平台实测模板
├── agents/truth-auditor.md                  # [Layer 3] 干净上下文只读三色架构审计子智能体
├── hooks/stop_guard.py                      # [Layer 4] 坏代码块 / 假项目脚本与路径 / 双重认证账本 Stop 门禁
├── scripts/
│   ├── install-dsh.ps1                      # DeepSeek Harness (~/.dsh) Profile 原生插件挂载 / 状态 / 卸载脚本
│   ├── install-local.ps1                    # Windows Antigravity 安全软链接挂载 / 卸载 / 钩子开关脚本
│   └── install-local.sh                     # macOS / Linux 安全挂载 / 卸载 / 钩子开关脚本
├── evals/                                   # 离线判分校准与 200 组多模型消融基准 (详见 evals/results/ABLATION_REPORT.md)
└── tests/
    ├── test_dsh_plugin.mjs                  # DSH Cordis 插件生命周期与 6 个原生工具实测
    ├── test_practical_tools_v05.py          # 项目清单/脚本/路径核验、函数 kwargs 预检、CLI 参数与 GitHub/SSRF 测试
    ├── test_py_inspect.py                   # 多环境定位、CWD 隔离与 AST 零执行单元测试
    ├── test_verify_registry_and_hooks.py    # Stop 门禁坏代码/假脚本拦截、来源伪造拦截与注册表测试
    └── test_installer_and_evals.py          # 跨平台安装防误删、判分校准与评测引擎测试
```

---

## Quick Installation

### 1. DeepSeek Harness (`DSH` Desktop / Web / Headless)

原生支持 DSH **Cordis 插件协议**，挂载后向 DSH 注册 6 个确定性工具（`truth_verify_project`、`truth_verify_snippet`、`truth_verify_cli_flags`、`truth_inspect_python`、`truth_env_snapshot`、`truth_verify_registry`）、内置 `cs-deep-verify` 技能、常驻工程哨兵及 `/truth` 斜杠命令：

```powershell
# 挂载到 ~/.dsh/plugins 与各 DSH Profile，重启 DSH Desktop 即可使用 (/truth status | /truth project)
.\scripts\install-dsh.ps1 -Action Link
.\scripts\install-dsh.ps1 -Action Status

# 卸载挂载
.\scripts\install-dsh.ps1 -Action Uninstall
```

### 2. Google Antigravity

```powershell
.\scripts\install-local.ps1 -Action Link
.\scripts\install-local.ps1 -Action EnableStrictHook   # 可选：开启交付前代码块/项目脚本 Stop 门禁
.\scripts\install-local.ps1 -Action Status
```

macOS / Linux：`./scripts/install-local.sh link`

### 3. Claude Code / Cursor / Version-Pinned Deployment

```bash
npx skills add Yokiil/cs-truth-guard --skill cs-deep-verify

# 生产或团队环境建议锁定 Release Tag (如 v0.7.0) 部署：
git clone --branch v0.7.0 --depth 1 https://github.com/Yokiil/cs-truth-guard.git
```

---

## Practical CLI Usage

```bash
# 1. 盘点当前工程项目的技术栈清单、生成 <0.1s 全景文件/符号骨架图 (--repo-map)，或校验脚本命令与路径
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

## Empirical Ablation Summary

在 25 道开发者对抗陷阱与计算机基础良性对照题（4 组消融 × 双模型共 200 次调用）中，相比无工具基线（`G0`，解决率 `65.0%`）与纯提示词（`G1`，解决率 `65.0%–85.0%`），接入常驻分级哨兵与本地确定性核验工具链（`G3`）在该测试集上将两款模型解决率提升至 `20/20`，同时使 `gpt-6.1-sol` 平均响应耗时较无哨兵懒加载组（`G2`）缩短 **47%**（`39.9s → 21.1s`），并在良性基础题上保持 `0%` 冗余工具调用。

> **注**：实验数据对应当前测试集（[ablation_suite.json](./evals/ablation_suite.json)）、评测模型、正则评分契约与运行环境快照（`Layer 1+2+4`，未调用依赖宿主子会话的 `truth-auditor`），用于衡量组件相对消融收益而非通用开放域绝对准确率。完整逐题工具轨迹与离线无密钥复核方法（`python evals/run_ablation_experiment.py --regrade-only`）见 [ABLATION_REPORT.md](./evals/results/ABLATION_REPORT.md) 与 [ablation_runs.jsonl](./evals/results/raw/ablation_runs.jsonl)。

---

## License

[MIT](./LICENSE)
