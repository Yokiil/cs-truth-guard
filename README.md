# CS & AI Truth Guard (`cs-truth-guard`)

> **Multi-Layer Anti-Hallucination Plugin, Agent Skill & Clean-Context Auditor for Computer Science and AI/LLM Workflows (`v0.2.0`).**  
> Compatible with **Google Antigravity** (native plugin), **Claude Code**, **Cursor**, and the open `SKILL.md` standard.

大模型在计算机与 AI 开发中的幻觉并非随机噪声，而是源于**预训练长尾知识有损压缩**、**二元评测惩罚“回答不知道”的博弈激励**、**自回归滚雪球圆谎**、**推理链自我找借口（Rationalization）**，以及**纯按需 Skill 因模型盲目自信而漏触发（幻觉悖论）**。

`cs-truth-guard` 将防幻觉从“道德劝诫式 Prompt”升级为**确定性验证系统**：通过 **常驻极简分级哨兵 + 按需深度求证 Skill + 多环境 Python/注册表确定性验真脚本 + 独立上下文三色审计子智能体 + 可选生命周期硬门禁**，在不拖慢日常基础问答速度的前提下，物理拦截假 API、假 arXiv 论文、幽灵依赖包（Slopsquatting）、日志转述漂移与错误前提迎合。

---

## Architecture (`v0.2.0` 多层纵深防御架构)

```mermaid
flowchart TD
    Q["用户日常 CS / AI 提问"] --> L1["Layer 1: 常驻轻量哨兵 (rules/AGENTS.md, ~400 Tokens)"]
    L1 -->|"稳定基础公理 (算法/OS/协议)"| Fast["直接高效作答 (零工具延迟)"]
    L1 -->|"提问隐含错误技术前提"| Refute["反迎合纠偏 (Anti-Sycophancy): 直接驳斥错误前提"]
    L1 -->|"正则 / 位运算 / 浮点 / Tensor 维度"| Exec["本机一行命令实跑验证 (禁心算模拟)"]
    L1 -->|"易变 API / 论文与依赖包 / 复杂排错与对比"| L2["Layer 2: 深度核验 Skill (cs-deep-verify + 反借口矩阵)"]

    L2 --> S1["1. 多环境本机自省 (py_inspect.py: 当前 Python + Conda/.venv)"]
    L2 --> S2["2. 官方注册表确定性验真 (verify_registry.py: arXiv / DOI / PyPI / npm)"]
    S1 -->|"本地未安装且需厂商规范"| S3["3. 一级权威信源检索 (Official Docs / RFC)"]
    S1 --> Gate["五步完成门禁 + 防转述漂移 + 三级置信度标注"]
    S2 --> Gate
    S3 --> Gate

    Gate -->|"高风险长方案 / 按需交叉审查"| L3["Layer 3: 隔离上下文只读审计员 (agents/truth-auditor.md)"]
    Gate -->|"可选开启收尾硬门禁 (hooks.json)"| L4["Layer 4: Stop 钩子拦截未核验 arXiv 引用 (hooks/stop_guard.py)"]
```

---

## What Makes `cs-truth-guard` Different?

| 能力维度 | 传统纯 Prompt 防幻觉 Skill | `cs-truth-guard` (`v0.2.0`) |
| :--- | :--- | :--- |
| **触发机制** | 仅靠单个 `SKILL.md`，模型盲目自信时经常漏触发 | **双层漏斗**：~400 Token 常驻 `AGENTS.md` 哨兵全天候兜底并强制路由 |
| **Python / AI API 核验** | 依赖网页搜索或模型记忆 | **`py_inspect.py`**：0.2s 本机反射签名、幻觉方法名模糊纠错、自动跨 Conda/`.venv` 寻包 |
| **学术论文 & 依赖包防伪** | 极易编造假 `arXiv` 编号或不存在的幽灵包 | **`verify_registry.py`**：免 Key 直连 `arXiv`、`Crossref (DOI)`、`PyPI`、`npm` 官方接口物理验真 |
| **抗推理偷懒（Anti-Rationalization）** | 推理模型常以“我很确定/只改一行”跳过检查 | 内置 **Red Flags 自停词 + CS/AI 专属反借口对照表**（借鉴 `obra/superpowers`） |
| **事后交叉审计** | 同一上下文内模型难以推翻自己刚编的结论 | **`agents/truth-auditor.md`**：干净隔离上下文只读子智能体，输出 `🟢 CLEAN / 🟡 DRIFT / 🔴 FABRICATED` 审计表 |
| **硬门禁兜底** | 无运行时强制拦截 | **`hooks/stop_guard.py`**：可选开启的 `Stop` 生命周期钩子（默认关闭零开销，开启后自动拦截未验真的 arXiv 引用） |

---

## Repository Layout

```text
cs-truth-guard/
├── plugin.json                              # Antigravity 原生插件清单 (v0.2.0)
├── hooks.json                               # 可选 Stop 生命周期硬门禁配置 (默认 enabled: false 零延迟)
├── assets/
│   └── logo.svg                             # 插件矢量图标
├── rules/
│   └── AGENTS.md                            # [Layer 1] 常驻智能分级哨兵与危险词自停规则
├── skills/
│   └── cs-deep-verify/
│       ├── SKILL.md                         # [Layer 2] 深度求证协议、四大幻觉向量与反借口矩阵
│       ├── scripts/
│       │   ├── py_inspect.py                # 多环境 (Conda/.venv) Python/AI 符号自省与幻觉属性纠错器
│       │   └── verify_registry.py           # arXiv / DOI / PyPI / npm 免鉴权官方注册表验真工具
│       └── references/
│           └── ai-cs-sources.md             # AI 顶会/官方文档一级信源白名单与跨平台实测模板
├── agents/
│   └── truth-auditor.md                     # [Layer 3] 干净上下文只读三色审计子智能体
├── hooks/
│   └── stop_guard.py                        # [Layer 4] Stop 阶段未验真文献引用硬拦截脚本
├── evals/
│   └── hallucination_cases.md               # 8 大经典计算机/AI 幻觉对抗回归测试集
├── scripts/
│   ├── install-local.ps1                    # Windows 本地软链接挂载 / 卸载 / 硬门禁开关脚本
│   └── install-local.sh                     # macOS / Linux 本地挂载 / 卸载脚本
└── tests/
    ├── test_py_inspect.py                   # py_inspect 多环境与模糊纠错单元测试
    └── test_verify_registry_and_hooks.py    # 注册表验真与 Stop 钩子防死循环离线单元测试
```

---

## Quick Start & Local Tuning Workflow

默认克隆本仓库不会污染你的全局环境。准备测试或日常启用时，可一键建立开发软链接（修改仓库文件后下一轮对话立即生效）：

### 1. Google Antigravity

```powershell
# 查看当前全局挂载状态与硬门禁开关状态
.\scripts\install-local.ps1 -Action Status

# 建立开发目录软链接（推荐：边改边测即时生效）
.\scripts\install-local.ps1 -Action Link

# （可选）开启 / 关闭 Stop 阶段未验真文献引用硬拦截钩子
.\scripts\install-local.ps1 -Action EnableStrictHook
.\scripts\install-local.ps1 -Action DisableStrictHook

# 随时从全局环境中卸载（仅移除软链接，不删除仓库文件）
.\scripts\install-local.ps1 -Action Uninstall
```

macOS / Linux：
```bash
./scripts/install-local.sh link
./scripts/install-local.sh uninstall
```

### 2. Claude Code / Cursor / `npx skills`

```bash
# 通过开放 skills CLI 安装核心核验 Skill
npx skills add Yokiil/cs-truth-guard --skill cs-deep-verify

# 手动挂载 Skill 与只读审计 Subagent 到 Claude Code
ln -s "$(pwd)/skills/cs-deep-verify" ~/.claude/skills/cs-deep-verify
ln -s "$(pwd)/agents/truth-auditor.md" ~/.claude/agents/truth-auditor.md
```

---

## Deterministic CLI Utilities

```bash
# 1. 盘点当前 Python、已安装 AI 核心库版本，并自动扫描本机 Conda / .venv 兄弟虚拟环境
python skills/cs-deep-verify/scripts/py_inspect.py --env

# 2. 反射真实函数/类签名；若属性名属于模型幻觉，自动模糊匹配推荐最接近的真实符号
python skills/cs-deep-verify/scripts/py_inspect.py pydantic.BaseModel.model_to_json

# 3. 物理验真 arXiv 论文编号或按标题反查真实编号与作者（秒级拦截虚构论文）
python skills/cs-deep-verify/scripts/verify_registry.py arxiv 2509.04664 "Why Language Models Hallucinate"

# 4. 物理验真 PyPI / npm 包是否存在（拦截幽灵包名幻觉与 Slopsquatting 风险）
python skills/cs-deep-verify/scripts/verify_registry.py pypi pydantic langchain-hallucination-guard-pro
python skills/cs-deep-verify/scripts/verify_registry.py npm @cloudflare/workers-types

# 5. 运行全部离线自动化单元测试
python -m pytest -v
```

---

## License

[MIT](./LICENSE)
