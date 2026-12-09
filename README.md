# CS & AI Truth Guard (`cs-truth-guard`)

> **Dual-Layer Anti-Hallucination Plugin & Agent Skill for Computer Science and AI/LLM Workflows.**  
> Compatible with **Google Antigravity** (native plugin), **Claude Code**, **Cursor**, and the open `SKILL.md` standard.

大模型在计算机与 AI 开发中的幻觉往往源于**预训练长尾知识模糊**、**二元评测惩罚“回答不知道”的激励错位**、**自回归滚雪球圆谎**以及**按需 Skill 因模型盲目自信而漏触发（幻觉悖论）**。

本项目采用 **“极简常驻哨兵（Rule）+ 按需深度求证协议（Skill）+ 本机确定性自省脚本”** 双层架构，在不拖慢日常基础问答速度的前提下，系统性拦截假 API、过期版本记忆、假论文引用、心算翻车与错误前提迎合。

---

## Architecture (双层防幻觉漏斗)

```mermaid
flowchart TD
    Q["用户日常 CS / AI 提问"] --> L1["Layer 1: 常驻轻量哨兵 (rules/AGENTS.md, ~350 Tokens)"]
    L1 -->|"稳定基础理论 (算法/OS/协议公理)"| Fast["直接高效作答 (零额外延迟)"]
    L1 -->|"提问隐含错误技术前提"| Refute["反迎合纠偏 (Anti-Sycophancy): 直接指出前提谬误"]
    L1 -->|"正则 / 位运算 / 浮点 / Tensor 维度"| Exec["本机一行命令实跑验证 (禁心算模拟)"]
    L1 -->|"易变 API / 框架排错 / 论文参数 / 架构对比"| L2["Layer 2: 激活深度核验 Skill (cs-deep-verify)"]

    L2 --> S1["1. 零成本本机自省 (py_inspect.py / CLI --help)"]
    S1 -->|"本地未安装或需外部文献"| S2["2. 一手权威信源检索 (Official Docs / arXiv / RFC)"]
    S1 --> Gate["完成前证据门禁 & 三级置信度标注"]
    S2 --> Gate
    Gate -->|"证据确凿"| Verified["输出带实证锚点的结论"]
    Gate -->|"查无实据"| Abstain["合法弃权: 显式标注 [未找到确切官方依据]"]
```

---

## Repository Layout

```text
cs-truth-guard/
├── plugin.json                              # Antigravity 原生插件清单
├── assets/
│   └── logo.svg                             # 插件图标
├── rules/
│   └── AGENTS.md                            # [Layer 1] 极简常驻分级哨兵 (~350 Tokens)
├── skills/
│   └── cs-deep-verify/
│       ├── SKILL.md                         # [Layer 2] 深度求证协议 (遵循开放 SKILL.md 规范)
│       ├── scripts/
│       │   └── py_inspect.py                # 零依赖 Python/AI 符号自省与幻觉属性纠错工具
│       └── references/
│           └── ai-cs-sources.md             # AI 顶会/官方文档一级信源表与跨平台实测模板
├── evals/
│   └── hallucination_cases.md               # 对抗性幻觉回归测试题集（供迭代调优使用）
├── scripts/
│   ├── install-local.ps1                    # Windows 本地开发软链接挂载 / 卸载工具
│   └── install-local.sh                     # macOS / Linux 本地挂载 / 卸载工具
└── tests/
    └── test_py_inspect.py                   # py_inspect.py 单元测试套件
```

---

## Quick Start & Local Tuning Workflow (本地调优指南)

默认情况下，本仓库仅作为普通代码仓库存放，**不会自动注入你的全局环境**。当你准备测试或调优时，可通过自带脚本一键建立开发软链接（Junction / Symlink）：

### 1. Google Antigravity（推荐开发挂载方式）

在仓库根目录执行（Windows PowerShell）：

```powershell
# 查看当前全局挂载状态
.\scripts\install-local.ps1 -Action Status

# 建立开发目录软链接（推荐：仓库内修改 rules 或 SKILL.md 后下一轮对话即时生效！）
.\scripts\install-local.ps1 -Action Link

# 随时卸载移出全局环境（仅移除软链接，绝不删除本仓库任何文件）
.\scripts\install-local.ps1 -Action Uninstall
```

macOS / Linux：
```bash
./scripts/install-local.sh link
./scripts/install-local.sh uninstall
```

### 2. Claude Code / Cursor / `npx skills` 生态

因为 `skills/cs-deep-verify/SKILL.md` 完全兼容开放 Agent Skills 标准，发布到 GitHub 后也可单独安装 Skill 模块：

```bash
# 通过 skills CLI 安装
npx skills add Yokiil/cs-truth-guard --skill cs-deep-verify

# 或手动软链接到 Claude Code / Cursor
ln -s "$(pwd)/skills/cs-deep-verify" ~/.claude/skills/cs-deep-verify
```

---

## Deterministic Python/AI Introspector (`py_inspect.py`)

`py_inspect.py` 用于终结大模型在快节奏 Python / AI 库（`torch`, `transformers`, `vllm`, `openai`, `pydantic`, `langchain` 等）上的跨版本 API 编造：

```bash
# 1. 秒级盘点当前 Python 解释器与已安装 AI/CS 核心包版本
python skills/cs-deep-verify/scripts/py_inspect.py --env

# 2. 提取真实函数/类签名；若模型记错属性名，自动模糊匹配推荐最接近的真实 API
python skills/cs-deep-verify/scripts/py_inspect.py pydantic.BaseModel.model_to_json
```

当传入幻觉方法名 `pydantic.BaseModel.model_to_json` 时，工具会直接返回 `status: "attribute_not_found"` 并把真实方法 `model_dump_json` 列在推荐首位。

---

## Iterative Tuning Guide (后续调优建议)

1. **调整日常拦截松紧度**：编辑 `rules/AGENTS.md` 中的 `1. Tiered Verification Routing`。如果觉得某些子领域（例如 Rust、Kubernetes、CUDA）经常出现模型瞎猜，把该领域关键词加入 `Volatile Technical Facts` 列表。
2. **扩充本机包扫描清单**：编辑 `skills/cs-deep-verify/scripts/py_inspect.py` 顶部的 `COMMON_CS_AI_PACKAGES` 列表，加入你常用的专属框架。
3. **扩充一手权威文档域名**：编辑 `skills/cs-deep-verify/references/ai-cs-sources.md`。
4. **回归评测**：每次改完规则后，用 `evals/hallucination_cases.md` 中的 6 类经典陷阱题实测对比效果，并运行 `pytest` 确保脚本稳健。

---

## License

[MIT](./LICENSE)
