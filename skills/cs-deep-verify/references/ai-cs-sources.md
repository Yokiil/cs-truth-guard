# Authoritative Primary Sources & Local Verification Recipes

Use this reference when executing Layer 1 (Local Oracles) or Layer 3 (Primary Web Retrieval).

## 1. Tier-1 Primary Documentation Domains (Prefer Over Blogs)

Prioritize official specifications, source repositories, and peer-reviewed/preprint archives over secondary tutorials:

| Domain Area | Tier-1 Authoritative Sources |
| :--- | :--- |
| **Academic AI & CS Papers** | `arxiv.org`, `openreview.net`, `aclanthology.org`, `dl.acm.org`, `ieeexplore.ieee.org` |
| **PyTorch & Ecosystem** | `pytorch.org`, `github.com/pytorch/pytorch` |
| **Hugging Face / Transformers** | `huggingface.co/docs`, `github.com/huggingface/transformers` |
| **LLM Serving & Frameworks** | `docs.vllm.ai`, `python.langchain.com`, `langchain-ai.github.io/langgraph`, `docs.llamaindex.ai` |
| **Frontier LLM Vendor Docs** | `ai.google.dev`, `cloud.google.com/vertex-ai`, `platform.openai.com/docs`, `docs.anthropic.com` |
| **Python Core & Packaging** | `docs.python.org`, `peps.python.org`, `pypi.org`, `docs.pydantic.dev`, `fastapi.tiangolo.com` |
| **Systems, Web & Languages** | `rfc-editor.org`, `man7.org`, `learn.microsoft.com`, `developer.mozilla.org`, `en.cppreference.com`, `doc.rust-lang.org`, `pkg.go.dev` |

**Source Rejection Rule:** Never treat AI-generated content farms, unattributed blog reposts, or Q&A answers written prior to major breaking versions as ground truth without cross-checking official documentation or local execution.

---

## 2. Quick Cross-Platform Local Verification Recipes

### Windows PowerShell
```powershell
# Note: Windows PowerShell 5.1 uses ';' rather than '&&'
Get-Command git -ErrorAction SilentlyContinue | Select-Object Source, Version
Get-Command Invoke-RestMethod -Syntax
```

### Linux / macOS Shell
```bash
command -v git && git --version
git log --help | head -n 40
```

### Python One-Liners (Cross-Platform)
```bash
# Check installed package version without heavy module initialization
python -c "import importlib.metadata as m; print(m.version('pydantic'))"

# Deterministically verify tensor broadcasting / shape transforms
python -c "import torch; a = torch.randn(2, 1, 4); b = torch.randn(3, 4); print((a + b).shape)"

# Deterministically verify regex edge cases
python -c "import re; pat = re.compile(r'...'); print([bool(pat.fullmatch(s)) for s in ['case1', 'case2']])"
```
