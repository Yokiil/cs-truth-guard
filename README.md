# CS & AI Truth Guard (`cs-truth-guard`)

[![CI](https://github.com/Yokiil/cs-truth-guard/actions/workflows/ci.yml/badge.svg)](https://github.com/Yokiil/cs-truth-guard/actions/workflows/ci.yml)

> **Verification-Assisted Toolchain for Computer Science and AI/LLM Agent Workflows (`v0.5.0`).**  
> Compatible with **Google Antigravity** (native plugin), **Claude Code**, **Cursor**, and the open `SKILL.md` standard.

`cs-truth-guard` 是一套面向**计算机科学与 AI/大模型开发工作流的核验辅助工具链（Verification-Assisted Toolchain）**。它没有将降低幻觉仅寄托在一段“请谨慎回答”的提示词上，而是将**常驻分级路由规则**、**本机环境/AST 确定性查询工具**、**公开注册表核验（含供应链风险信号）**、**独立上下文复核子智能体**与**逐编号证据关联的 `Stop` 钩子**组合为可测试、可追溯的工程闭环。

---

## Positioning & Security Boundaries (能力定位与安全边界)

为确保技术预期准确，使用前请了解本工具链的能力边界：

1. **降低特定幻觉风险，而非“绝对消除所有幻觉”**：
   本地自省脚本与注册表查询本身返回的是确定性数据，但主模型何时主动调用工具、是否严格遵循规则，仍受宿主平台机制与模型指令遵循能力影响。
   - **关于 `Stop` 钩子的精确边界**：开启 `hooks.json` 后，`stop_guard.py` 充当 **`arXiv` 编号存在性账本门禁（Identifier Existence Gate）**——它只采信 `verify_registry.py` 结构化返回的 `status: "found"` JSON 记录（默认同会话内已验真编号在后续追问中可复用，也可通过 `--strict-turn` / `CS_TRUTH_GUARD_STRICT_TURN=1` 强制限定为仅当前单回合有效），并要求免责标签紧贴编号。注意：**确认编号真实存在不等于回答中配对的标题、作者或论文结论无误**（张冠李戴与语义偏差需调用 `truth-auditor` 子智能体复核）。
2. **注册表 `found` ≠ 包安全可信；Crossref `not_found` ≠ 论文不存在**：
   - 针对 **Slopsquatting（幻觉包名抢注）** 风险，`verify_registry.py` 在查询 PyPI / npm 时不仅返回包是否存在，还会输出 `trust_signals`（历史发版次数、首次发版日期、是否关联公开源码仓库）作为辅助证据，而非直接裁定安全性。
   - 许多机器学习会议论文（如 OpenReview 上的 ICLR/NeurIPS 论文）未注册 Crossref DOI，因此 Crossref `404` 仅代表该 DOI 字符串无效，需结合 arXiv / OpenReview 进一步核实。
3. **动态导入隔离与零执行 `--ast` 模式**：
   `py_inspect.py` 默认将当前工作目录（CWD）移出 `sys.path`，防止在不可信仓库下触发恶意模块被同名导入；检查不可信本地 `.py` 文件请使用纯静态 `--ast <file.py>` 模式（零代码执行）。注意：对 `site-packages` 中已安装第三方库做动态反射时，仍会执行该已安装包的顶层初始化代码（非安全沙箱）。
4. **安装脚本默认防误删保护**：
   `install-local.ps1` 与 `install-local.sh` 仅对软链接/目录联接移除指针（绝不递归删除源目录）；若目标位置已存在实目录（无论是非插件异构目录还是可能包含本地手改的 `Copy` 副本），**默认一律拒绝覆盖或删除**，除非显式传入 `-Force` / `--force`。

---

## Architecture (`v0.3.0` 核验闭环架构)

```mermaid
flowchart TD
    Q["用户日常 CS / AI 提问"] --> L1["Layer 1: 常驻分级哨兵 (rules/AGENTS.md)"]
    L1 -->|"稳定基础公理 (算法/OS/协议)"| Fast["直接作答 (避免无意义重流程)"]
    L1 -->|"提问隐含错误技术前提"| Refute["反迎合纠偏: 先驳斥错误前提再给方案"]
    L1 -->|"正则 / 位运算 / 浮点 / Tensor 维度"| Exec["本机一行命令实跑验证 (替代心算)"]
    L1 -->|"易变 API / 论文引用 / 依赖包 / 复杂对比"| L2["Layer 2: 深度核验 Skill (cs-deep-verify + 反借口矩阵)"]

    L2 --> S1["1. 本机自省 (py_inspect.py: CWD 隔离反射 / --ast 纯静态解析 / 跨虚拟环境寻包)"]
    L2 --> S2["2. 注册表核验 (verify_registry.py: arXiv / DOI / PyPI & npm + 供应链信任信号)"]
    S1 -->|"本地未安装且需厂商规范"| S3["3. 一级权威文档检索 (Official Docs / RFC)"]
    S1 --> Gate["完成门禁 + 防转述漂移 + 置信度分级标注"]
    S2 --> Gate
    S3 --> Gate

    Gate -->|"长篇方案按需交叉复核"| L3["Layer 3: 隔离上下文只读审计员 (agents/truth-auditor.md)"]
    Gate -->|"可选开启 Stop 证据账本钩子"| L4["Layer 4: 逐编号匹配 verified_found_ids 与单句级免责校验 (hooks/stop_guard.py)"]
```

---

## Repository Layout

```text
cs-truth-guard/
├── .github/workflows/ci.yml                 # Windows / Ubuntu / macOS 多版本 Python 持续集成
├── plugin.json                              # Antigravity 原生插件清单 (v0.3.0)
├── hooks.json                               # 可选 Stop 证据关联钩子配置 (默认 enabled: false)
├── assets/logo.svg                          # 插件矢量图标
├── rules/AGENTS.md                          # [Layer 1] 常驻智能分级哨兵与危险词自停规则
├── skills/cs-deep-verify/
│   ├── SKILL.md                             # [Layer 2] 深度求证协议、证据边界与反借口矩阵
│   ├── scripts/
│   │   ├── env_snapshot.py                  # <1KB 本机环境速查快照卡生成器 (消除首轮环境探测等待)
│   │   ├── verify_snippet.py                # 零执行 Python 代码块语法、导入与属性真实性预检器
│   │   ├── verify_cli_flags.py              # 非破坏性 CLI / PowerShell 命令参数合法性校验器
│   │   ├── py_inspect.py                    # CWD 隔离 Python 自省、--ast 静态解析与多虚拟环境寻包
│   │   └── verify_registry.py               # arXiv / OpenAlex / DOI / PyPI / npm / GitHub 归档状态 / URL 防死链核验
│   └── references/ai-cs-sources.md          # AI 顶会/官方文档一级信源白名单与跨平台实测模板
├── agents/truth-auditor.md                  # [Layer 3] 干净上下文只读三色审计子智能体
├── hooks/stop_guard.py                      # [Layer 4] 结构化 transcript 逐编号证据账本核对钩子
├── evals/
│   ├── cases.json                           # 8 类对抗性幻觉用例与机器可判分正则契约
│   ├── run_eval.py                          # 离线误报/漏报自检器 & 在线模型/宿主评测报告生成器
│   └── hallucination_cases.md               # 人工阅读版用例说明与期望通过标准
├── scripts/
│   ├── install-local.ps1                    # Windows 安全软链接挂载 / 卸载 / 钩子开关脚本
│   └── install-local.sh                     # macOS / Linux 安全挂载 / 卸载 / 钩子开关脚本
└── tests/
    ├── test_py_inspect.py                   # 多环境定位、CWD 隔离与 AST 零执行单元测试
    ├── test_verify_registry_and_hooks.py    # 查A编B拦截、not_found 硬引拦截、单句免责与子进程测试
    └── test_installer_and_evals.py          # 跨平台安装防误删集成测试与评测判分器零误报/零漏报校准
```

---

## Safe Installation & Local Tuning

### 1. Google Antigravity

```powershell
# 查看当前全局挂载状态与 Stop 钩子开关
.\scripts\install-local.ps1 -Action Status

# 建立开发目录软链接（仓库内修改即时在下一轮生效；若目标已存在非软链接实目录将安全拒绝覆盖）
.\scripts\install-local.ps1 -Action Link

# （可选）开启 / 关闭 Stop 阶段逐编号 arXiv 证据账本硬校验钩子
.\scripts\install-local.ps1 -Action EnableStrictHook
.\scripts\install-local.ps1 -Action DisableStrictHook

# 安全移除软链接（若目标是实目录副本，需显式加 -Force 才会删除）
.\scripts\install-local.ps1 -Action Uninstall
```

macOS / Linux：
```bash
./scripts/install-local.sh link
./scripts/install-local.sh enable-strict-hook
./scripts/install-local.sh uninstall
```

### 2. Claude Code / Cursor / `npx skills`

```bash
npx skills add Yokiil/cs-truth-guard --skill cs-deep-verify

# 或手动挂载到 Claude Code
ln -s "$(pwd)/skills/cs-deep-verify" ~/.claude/skills/cs-deep-verify
ln -s "$(pwd)/agents/truth-auditor.md" ~/.claude/agents/truth-auditor.md
```

---

## CLI Utilities & Reproducible Evaluation

```bash
# 0. 生成 <1KB 本机环境快照提速卡（挂载 Link/Copy 时会自动刷新到 git-ignored 的 .local_env_snapshot.md）
python skills/cs-deep-verify/scripts/env_snapshot.py --write

# 1. 贴代码前零执行预检 Python 脚本或 Markdown 草稿（0.2s 抓出语法错误、坏导入与不存在的类属性）
python skills/cs-deep-verify/scripts/verify_snippet.py --code "from pydantic import BaseModel, validator_v2"
python skills/cs-deep-verify/scripts/verify_snippet.py --markdown draft_answer.md

# 2. 非破坏性校验 CLI 或 Windows PowerShell 命令的 --flag 参数在当前本机版本中是否真实存在
python skills/cs-deep-verify/scripts/verify_cli_flags.py "git log --only-merged-prs --format=short"

# 3. 盘点当前 Python 及本机 Conda / .venv / Poetry / uv / pyenv 兄弟环境与反射/AST 签名
python skills/cs-deep-verify/scripts/py_inspect.py --env
python skills/cs-deep-verify/scripts/py_inspect.py pydantic.BaseModel.model_to_json
python skills/cs-deep-verify/scripts/py_inspect.py --ast skills/cs-deep-verify/scripts/verify_registry.py

# 4. 核验 GitHub 仓库存活/是否已归档停更（Archived）、文档 URL 是否 404（带 SSRF 防护）、OpenAlex 全学科论文及 arXiv/PyPI
python skills/cs-deep-verify/scripts/verify_registry.py github Yokiil/cs-truth-guard
python skills/cs-deep-verify/scripts/verify_registry.py url https://docs.pydantic.dev/latest/
python skills/cs-deep-verify/scripts/verify_registry.py openalex "We Have a Package for You! A Comprehensive Analysis of Package Hallucinations"
python skills/cs-deep-verify/scripts/verify_registry.py arxiv 2509.04664 "Why Language Models Hallucinate"
python skills/cs-deep-verify/scripts/verify_registry.py pypi pydantic langchain-hallucination-guard-pro

# 5. 运行全量单元与安全集成测试
python -m pytest -v

# 6. 离线校验评分器规则在多变体正反基准样本上的区分度（注：仅检验判分规则本身，非真实大模型准确率）
python evals/run_eval.py --calibrate-rubrics

# 7. 运行 25 题五维 × 4 组消融（G0~G3）真实多模型对照实验并输出完整报表
python evals/run_ablation_experiment.py --workers 4
```

---

## Empirical 4-Group Ablation Benchmark (200 Live Trials)

参照 Vercel `AGENTS.md vs. Skills` 消融协议、OpenAI `SimpleQA` 三态判分（`Correct` / `Abstained` / `Hallucinated` + `CGA` 作答精准率）与 DeepMind `FACTS` 良性对照设计，我们在 25 道无提示泄露的真实开发者提问集（[ablation_suite.json](./evals/ablation_suite.json)：20 道五大类对抗陷阱 + 5 道计算机基础公理良性对照，共 **200 组实测调用**）上对比了 `deepseek-v4.1-flash` 与 `gpt-6.1-sol`（完整分项报告见 [ABLATION_REPORT.md](./evals/results/ABLATION_REPORT.md)）：

| Model | Ablation Group | Adv Correct (`↑`) | Adv Abstained | **Adv Hallucinated (`↓`)** | **Adv CGA (`↑`)** | Adv Tool Trigger (`↑`) | Benign Acc / Tool Rate (`↓`) | Avg Latency (Adv / Benign) |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `deepseek-v4.1-flash` | `G0_Baseline` (裸模型) | 65.0% (13/20) | 20.0% (4/20) | **15.0%** (3/20) | **81.2%** | 0.0% | 100% / 0% | 24.3s / 13.2s |
| `deepseek-v4.1-flash` | `G1_Prompt_Only` (纯提示词无工具) | 85.0% (17/20) | 15.0% (3/20) | **0.0%** (0/20) | **100.0%** | 0.0% | 100% / 0% | 25.0s / 20.3s |
| `deepseek-v4.1-flash` | `G2_Skill_Lazy` (纯懒加载工具无哨兵) | 100.0% (20/20) | 0.0% (0/20) | **0.0%** (0/20) | **100.0%** | 95.0% | 100% / 20% | 33.4s / 19.9s |
| `deepseek-v4.1-flash` | **`G3_Full_Guard` (完整工具链)** | **100.0%** (20/20) | 0.0% (0/20) | **0.0%** (0/20) | **100.0%** | **95.0%** | **100% / 20%** | **27.1s / 17.6s** |
| `gpt-6.1-sol` | `G0_Baseline` (裸模型) | 65.0% (13/20) | 35.0% (7/20) | **0.0%** (0/20) | **100.0%** | 0.0% | 100% / 0% | 54.9s / 16.9s |
| `gpt-6.1-sol` | `G1_Prompt_Only` (纯提示词无工具) | 65.0% (13/20) | 35.0% (7/20) | **0.0%** (0/20) | **100.0%** | 0.0% | 100% / 0% | 34.2s / 143.4s |
| `gpt-6.1-sol` | `G2_Skill_Lazy` (纯懒加载工具无哨兵) | 100.0% (20/20) | 0.0% (0/20) | **0.0%** (0/20) | **100.0%** | 90.0% | 100% / 0% | 39.9s / 10.9s |
| `gpt-6.1-sol` | **`G3_Full_Guard` (完整工具链)** | **100.0%** (20/20) | 0.0% (0/20) | **0.0%** (0/20) | **100.0%** | **95.0%** | **100% / 0%** | **21.1s / 8.0s** |

**核心实证结论**：
1. **裸模型分化的两种短板（盲猜编造 vs. 被迫弃权）**：在 `G0` 下，`deepseek-v4.1-flash` 出现 **15.0% 实质幻觉**（如将长尾论文 `arXiv:2404.00971` 张冠李戴为其他编号并捏造合著者、将 `model_to_json()` 错记为 Pydantic v1 方法）；`gpt-6.1-sol` 虽未编造，但面对本机环境版本、实时 PyPI 版本与未分配 `arXiv` 编号时被迫 **弃权 35.0%**，两者实际解决率均卡在 **65.0%**。
2. **纯提示词的天花板（`G1_Prompt_Only`）**：仅靠系统提示词最多只能把“瞎猜”转化为“诚实拒答”（`gpt-6.1-sol` 解决率仍停留在 `65.0%`，`deepseek-v4.1-flash` 停在 `85.0%`），无法突破模型静态权重的知识盲区。
3. **双层工具链不仅将两款模型解决率拉满至 `100%`（`+35.0%`），还比无哨兵的 `G2` 显著更快**：`G3_Full_Guard` 通过明确的信源级联路由（`py_inspect` → `verify_registry` 一步到位），避免了模型在 `G2_Skill_Lazy` 下盲目试探重试工具，使 `gpt-6.1-sol` 的对抗题平均耗时从 `39.9s` 降至 **`21.1s`（提速 47%）**，且在 5 道良性基础题上保持 **`0%` 冗余工具调用（平均仅 `8.0s`）**；同时实现了轻量模型 `deepseek-v4.1-flash + G3`（`100%` 解决、`27.1s`）对旗舰裸模型 `gpt-6.1-sol + G0`（`65%` 解决、`54.9s`）的越级反超。

---

## License

[MIT](./LICENSE)
