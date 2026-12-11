import { spawn } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const PLUGIN_ID = 'cs-truth-guard';
const PLUGIN_VERSION = '0.6.1';
const HERE = path.dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = path.resolve(HERE, '..');
const SCRIPTS_DIR = path.join(REPO_ROOT, 'skills', 'cs-deep-verify', 'scripts');
const SKILL_DIR = path.join(REPO_ROOT, 'skills', 'cs-deep-verify');
const SKILL_FILE = path.join(SKILL_DIR, 'SKILL.md');
const SENTINEL_FILE = path.join(REPO_ROOT, 'rules', 'AGENTS.md');

const DSH_TOOL_ROUTING_ADDENDUM = [
  '',
  '## DeepSeek Harness (DSH) Native Engineering Verification Tools (`cs-truth-guard`)',
  'When working on software engineering & CS projects inside DSH, invoke these registered deterministic tools directly instead of guessing:',
  '- `truth_verify_project`: Ground answers in the current workspace (`package.json` scripts & package manager, `pyproject.toml`/`requirements.txt`/`go.mod`/`Cargo.toml` dependencies, `.env.example` keys, and verify repo-relative file paths or `npm run` scripts exist).',
  '- `truth_verify_snippet`: Pre-check Python code or Markdown `python` blocks for `SyntaxError`, bad imports, missing attributes, AND hallucinated function/method keyword arguments (`kwargs`) without executing candidate code (`pure_static: true` disables target module imports).',
  '- `truth_verify_cli_flags`: Non-destructively validate CLI or PowerShell `--flags` against local tool `--help` / `Get-Command` metadata.',
  '- `truth_inspect_python`: CWD-isolated Python module/class/function signature & attribute introspection (`symbol`, `env_overview`, or `ast_file` zero-exec AST check).',
  '- `truth_env_snapshot`: Fast `<1KB` local OS, Python, sibling venv/Conda, CLI & installed package version card.',
  '- `truth_verify_registry`: Check `github` repos (404/archived/stale), `pypi`/`npm` packages (with slopsquatting trust signals), public `url` liveness (SSRF-safe), or optional `arxiv`/`openalex`/`doi` references.',
].join('\n');

/** Normalize arbitrary values into strict plain JSON accepted by DSH's tool result validator. */
export function strictJsonValue(value) {
  if (value === null || typeof value === 'string' || typeof value === 'boolean') return value;
  if (typeof value === 'number') {
    if (!Number.isFinite(value)) return String(value);
    return Object.is(value, -0) ? 0 : value;
  }
  if (Array.isArray(value)) {
    return value.map((item) => (item === undefined ? null : strictJsonValue(item)));
  }
  if (value && typeof value === 'object') {
    const out = {};
    for (const [k, v] of Object.entries(value)) {
      if (v !== undefined) out[k] = strictJsonValue(v);
    }
    return out;
  }
  return String(value);
}

function textRender(_args, value) {
  return [{ type: 'text', text: JSON.stringify(value, null, 2) }];
}

function extractDirFromService(wdService, agent) {
  if (!wdService) return '';
  if (typeof wdService === 'string') return wdService;
  if (typeof wdService.for === 'function' && agent) {
    const sub = wdService.for(agent);
    if (typeof sub === 'string' && sub.trim()) return sub.trim();
    if (typeof sub?.cwd === 'string' && sub.cwd.trim()) return sub.cwd.trim();
  }
  if (typeof wdService.get === 'function') {
    try {
      const val = wdService.get(agent);
      if (typeof val === 'string' && val.trim()) return val.trim();
      if (typeof val?.cwd === 'string' && val.cwd.trim()) return val.cwd.trim();
    } catch { /* fallback */ }
  }
  if (typeof wdService.cwd === 'string' && wdService.cwd.trim()) return wdService.cwd.trim();
  if (typeof wdService.path === 'string' && wdService.path.trim()) return wdService.path.trim();
  return '';
}

export function resolveActiveWorkspaceDir(ctx, execution, explicitDir) {
  if (typeof explicitDir === 'string' && explicitDir.trim()) {
    return path.resolve(explicitDir.trim());
  }
  const candidates = [
    execution?.cwd,
    execution?.agent?.cwd,
    extractDirFromService(execution?.agent?.ctx?.get?.('workingDirectory') ?? execution?.agent?.ctx?.workingDirectory, execution?.agent),
    extractDirFromService(ctx?.get?.('workingDirectory') ?? ctx?.workingDirectory, execution?.agent),
    process.cwd(),
  ];
  for (const cand of candidates) {
    if (typeof cand === 'string' && cand.trim() && fs.existsSync(cand.trim())) {
      return path.resolve(cand.trim());
    }
  }
  return process.cwd();
}

export function resolvePythonForWorkspace(basePythonExe, workspaceDir, hasExplicitPythonOverride = false) {
  if (hasExplicitPythonOverride || !workspaceDir) return basePythonExe;
  const roots = [workspaceDir, path.dirname(workspaceDir)];
  const relCandidates = process.platform === 'win32'
    ? [
        path.join('.venv', 'Scripts', 'python.exe'),
        path.join('venv', 'Scripts', 'python.exe'),
        path.join('.conda', 'python.exe'),
      ]
    : [
        path.join('.venv', 'bin', 'python'),
        path.join('.venv', 'bin', 'python3'),
        path.join('venv', 'bin', 'python'),
        path.join('.conda', 'bin', 'python'),
      ];
  for (const root of roots) {
    for (const rel of relCandidates) {
      const full = path.join(root, rel);
      if (fs.existsSync(full)) return full;
    }
  }
  return basePythonExe;
}
function resolvePythonExecutable(configuredPython) {
  if (typeof configuredPython === 'string' && configuredPython.trim()) {
    return configuredPython.trim();
  }
  if (process.env.CS_TRUTH_GUARD_PYTHON?.trim()) {
    return process.env.CS_TRUTH_GUARD_PYTHON.trim();
  }
  const pathEnv = process.env.PATH || '';
  const pathDirs = pathEnv.split(path.delimiter).filter(Boolean);
  const candidates = process.platform === 'win32'
    ? ['python.exe', 'python3.exe']
    : ['python3', 'python'];

  for (const dir of pathDirs) {
    for (const bin of candidates) {
      const full = path.join(dir, bin);
      // Skip Windows Store empty app-execution-alias stubs when real python exists elsewhere
      if (process.platform === 'win32' && /WindowsApps/i.test(full)) continue;
      if (fs.existsSync(full)) return full;
    }
  }

  // Fallback to DSH bundled primary-runtime Python
  const dshHome = process.env.DSH_HOME || path.join(os.homedir(), '.dsh');
  const bundledWin = path.join(dshHome, 'dsh-runtimes', 'dsh-primary-runtime', 'dependencies', 'python', 'python.exe');
  const bundledPosix = path.join(dshHome, 'dsh-runtimes', 'dsh-primary-runtime', 'dependencies', 'python', 'bin', 'python3');
  if (process.platform === 'win32' && fs.existsSync(bundledWin)) return bundledWin;
  if (process.platform !== 'win32' && fs.existsSync(bundledPosix)) return bundledPosix;

  return process.platform === 'win32' ? 'python' : 'python3';
}

function runPythonScript(pythonExe, scriptName, args = [], { timeoutMs = 25_000, signal, cwd } = {}) {
  const scriptPath = path.join(SCRIPTS_DIR, scriptName);
  return new Promise((resolve, reject) => {
    if (signal?.aborted) {
      reject(new Error('Verification tool aborted'));
      return;
    }

    const child = spawn(pythonExe, ['-X', 'utf8', scriptPath, ...args], {
      cwd: cwd || REPO_ROOT,
      windowsHide: true,
      stdio: ['ignore', 'pipe', 'pipe'],
      env: { ...process.env, PYTHONIOENCODING: 'utf-8', PYTHONUTF8: '1' },
    });

    const stdoutChunks = [];
    const stderrChunks = [];
    let settled = false;

    const timer = setTimeout(() => {
      if (!settled) {
        settled = true;
        try { child.kill(); } catch { /* ignore */ }
        reject(new Error(`${scriptName} timed out after ${timeoutMs}ms`));
      }
    }, timeoutMs);

    const onAbort = () => {
      if (!settled) {
        settled = true;
        clearTimeout(timer);
        try { child.kill(); } catch { /* ignore */ }
        reject(new Error(`${scriptName} cancelled by signal`));
      }
    };
    signal?.addEventListener?.('abort', onAbort, { once: true });

    child.stdout.on('data', (chunk) => stdoutChunks.push(chunk));
    child.stderr.on('data', (chunk) => stderrChunks.push(chunk));
    child.on('error', (err) => {
      if (!settled) {
        settled = true;
        clearTimeout(timer);
        signal?.removeEventListener?.('abort', onAbort);
        reject(err);
      }
    });
    child.on('close', (code) => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      signal?.removeEventListener?.('abort', onAbort);
      const stdout = Buffer.concat(stdoutChunks).toString('utf8').trim();
      const stderr = Buffer.concat(stderrChunks).toString('utf8').trim();
      if (stdout) {
        try {
          resolve(strictJsonValue(JSON.parse(stdout)));
          return;
        } catch {
          resolve(strictJsonValue({ status: code === 0 ? 'ok' : 'non_zero_exit', exitCode: code ?? 0, output: stdout }));
          return;
        }
      }
      resolve(strictJsonValue({
        status: code === 0 ? 'ok' : 'error',
        exitCode: code ?? 1,
        error: stderr || `${scriptName} exited with code ${code}`,
      }));
    });
  });
}

function loadBundledSkill() {
  const text = fs.readFileSync(SKILL_FILE, 'utf8');
  const match = /^---\r?\n([\s\S]*?)\r?\n---\r?\n([\s\S]+)$/.exec(text);
  if (!match) throw new Error('cs-deep-verify SKILL.md requires YAML frontmatter');
  const fields = {};
  for (const line of match[1].split(/\r?\n/)) {
    const field = /^(name|description):\s*(.+)$/.exec(line);
    if (field) {
      const raw = field[2].trim();
      fields[field[1]] = (raw.startsWith('"') && raw.endsWith('"')) ? JSON.parse(raw) : raw;
    }
  }
  const skillName = fields.name || 'cs-deep-verify';
  return {
    name: skillName,
    description: fields.description || 'Verification-assisted workflow for Computer Science & AI/LLM engineering.',
    source: 'bundled',
    path: SKILL_FILE,
    resourceBase: { kind: 'directory', path: SKILL_DIR },
    invocation: { modelInvocable: true, userInvocable: true },
    content: `${match[2].trim()}\n${DSH_TOOL_ROUTING_ADDENDUM}`,
  };
}

function loadSentinelInstructions() {
  const base = fs.existsSync(SENTINEL_FILE) ? fs.readFileSync(SENTINEL_FILE, 'utf8').trim() : '';
  return `${base}\n${DSH_TOOL_ROUTING_ADDENDUM}`.trim();
}

export function defineTruthGuardTools(cfg, ctx) {
  const { pythonExe, hasExplicitPython, timeoutMs } = cfg;

  const runtimeFor = (execution, explicitDir) => {
    const wsDir = resolveActiveWorkspaceDir(ctx, execution, explicitDir);
    const pyExe = resolvePythonForWorkspace(pythonExe, wsDir, hasExplicitPython);
    return { wsDir, pyExe };
  };

  return [
    {
      name: 'truth_verify_project',
      description:
        'Inspect the current project workspace manifests (`package.json`, `pyproject.toml`, `requirements*.txt`, `go.mod`, `Cargo.toml`, `Makefile`, `.env.example`) and deterministically verify whether repo-relative file paths, `npm/pnpm/yarn run` scripts, or third-party dependencies exist in the project.',
      parameters: {
        type: 'object',
        properties: {
          project_root: {
            type: 'string',
            description: 'Workspace root directory (defaults to active session working directory).',
          },
          summary_only: {
            type: 'boolean',
            description: 'Set true to return only the compact project manifest, package manager, scripts, and dependencies overview.',
          },
          check_paths: {
            type: 'array',
            items: { type: 'string' },
            description: 'Repo-relative file or directory paths to verify (returns closest existing paths if missing).',
          },
          check_scripts: {
            type: 'array',
            items: { type: 'string' },
            description: 'Script names (e.g. `build`, `test:unit`) to verify against `package.json` or `Makefile`.',
          },
          check_deps: {
            type: 'array',
            items: { type: 'string' },
            description: 'Third-party package names to check against declared project dependencies.',
          },
          markdown_path: {
            type: 'string',
            description: 'Optional Markdown draft file to scan for non-existent `npm run` scripts and repo file paths.',
          },
        },
        additionalProperties: false,
      },
      output: { schema: { type: 'object', additionalProperties: true }, render: textRender },
      async execute(args = {}, execution) {
        const { wsDir, pyExe } = runtimeFor(execution, args.project_root);
        const cliArgs = ['--root', wsDir];
        if (args.summary_only === true) cliArgs.push('--summary-only');
        if (Array.isArray(args.check_paths) && args.check_paths.length > 0) {
          cliArgs.push('--check-paths', ...args.check_paths.map((x) => String(x || '').trim()).filter(Boolean));
        }
        if (Array.isArray(args.check_scripts) && args.check_scripts.length > 0) {
          cliArgs.push('--check-scripts', ...args.check_scripts.map((x) => String(x || '').trim()).filter(Boolean));
        }
        if (Array.isArray(args.check_deps) && args.check_deps.length > 0) {
          cliArgs.push('--check-deps', ...args.check_deps.map((x) => String(x || '').trim()).filter(Boolean));
        }
        if (typeof args.markdown_path === 'string' && args.markdown_path.trim()) {
          cliArgs.push('--markdown', args.markdown_path.trim());
        }
        return runPythonScript(pyExe, 'verify_project.py', cliArgs, {
          timeoutMs,
          signal: execution?.signal,
          cwd: wsDir,
        });
      },
    },
    {
      name: 'truth_env_snapshot',
      description:
        'Collect a fast (<1KB) deterministic snapshot of the local OS, active workspace Python, discovered Conda/.venv environments, core CLI tools, and installed AI/CS package versions.',
      parameters: {
        type: 'object',
        properties: {
          cwd: {
            type: 'string',
            description: 'Optional workspace directory (defaults to active session working directory).',
          },
        },
        additionalProperties: false,
      },
      output: { schema: { type: 'object', additionalProperties: true }, render: textRender },
      async execute(args = {}, execution) {
        const { wsDir, pyExe } = runtimeFor(execution, args.cwd);
        return runPythonScript(pyExe, 'env_snapshot.py', ['--json'], {
          timeoutMs,
          signal: execution?.signal,
          cwd: wsDir,
        });
      },
    },
    {
      name: 'truth_inspect_python',
      description:
        'Deterministically inspect the active workspace Python environment (`env_overview: true`), CWD-isolated module/class/function signatures & real attributes (`symbol`), or zero-execution pure AST symbols of an untrusted `.py` file (`ast_file`). Automatically prefers the active project `.venv` if present.',
      parameters: {
        type: 'object',
        properties: {
          symbol: {
            type: 'string',
            description: "Dotted Python module, class, or function path (e.g. 'pydantic.BaseModel.model_dump_json', 'json.dumps').",
          },
          env_overview: {
            type: 'boolean',
            description: 'Set true to list Python runtime, installed AI/CS package versions, and discovered sibling environments.',
          },
          ast_file: {
            type: 'string',
            description: 'Path to a local `.py` file for pure static AST symbol inspection with zero code execution.',
          },
          allow_cwd: {
            type: 'boolean',
            description: 'Allow importing modules from current working directory (default false for CWD isolation safety).',
          },
          cwd: {
            type: 'string',
            description: 'Optional subproject directory (defaults to active session working directory).',
          },
        },
        additionalProperties: false,
      },
      output: { schema: { type: 'object', additionalProperties: true }, render: textRender },
      async execute(args = {}, execution) {
        const { wsDir, pyExe } = runtimeFor(execution, args.cwd);
        const cliArgs = [];
        if (args.allow_cwd === true) cliArgs.push('--allow-cwd');
        if (typeof args.ast_file === 'string' && args.ast_file.trim()) {
          cliArgs.push('--ast', args.ast_file.trim());
        } else {
          if (args.env_overview === true) cliArgs.push('--env');
          if (typeof args.symbol === 'string' && args.symbol.trim()) cliArgs.push(args.symbol.trim());
          if (cliArgs.length === 0 || (cliArgs.length === 1 && cliArgs[0] === '--allow-cwd')) {
            cliArgs.push('--env');
          }
        }
        return runPythonScript(pyExe, 'py_inspect.py', cliArgs, {
          timeoutMs,
          signal: execution?.signal,
          cwd: wsDir,
        });
      },
    },
    {
      name: 'truth_verify_snippet',
      description:
        'Verify Python code snippet syntax, imports, 1-hop imported symbol attributes, AND function/method call keyword arguments (`kwargs` & arity) BEFORE presenting code, without executing a single line of the candidate snippet. Pass `pure_static: true` for strict zero-module-import AST checking.',
      parameters: {
        type: 'object',
        properties: {
          code: {
            type: 'string',
            description: 'Inline Python source snippet to verify.',
          },
          markdown_path: {
            type: 'string',
            description: 'Optional path to a Markdown file whose ```python fenced blocks should all be verified.',
          },
          pure_static: {
            type: 'boolean',
            description: 'Disable even CWD-isolated site-packages reflection and use pure filesystem/AST checks only.',
          },
          allow_cwd: {
            type: 'boolean',
            description: 'Allow resolving local modules in CWD (trusted repositories only; default false).',
          },
          cwd: {
            type: 'string',
            description: 'Optional subproject directory (defaults to active session working directory).',
          },
        },
        additionalProperties: false,
      },
      output: { schema: { type: 'object', additionalProperties: true }, render: textRender },
      async execute(args = {}, execution) {
        const { wsDir, pyExe } = runtimeFor(execution, args.cwd);
        const cliArgs = [];
        if (args.pure_static === true) cliArgs.push('--pure-static');
        if (args.allow_cwd === true) cliArgs.push('--allow-cwd');
        if (typeof args.markdown_path === 'string' && args.markdown_path.trim()) {
          cliArgs.push('--markdown', args.markdown_path.trim());
        } else if (typeof args.code === 'string' && args.code.trim()) {
          cliArgs.push('--code', args.code);
        } else {
          throw new Error('Provide either `code` (Python snippet string) or `markdown_path`.');
        }
        return runPythonScript(pyExe, 'verify_snippet.py', cliArgs, {
          timeoutMs,
          signal: execution?.signal,
          cwd: wsDir,
        });
      },
    },
    {
      name: 'truth_verify_cli_flags',
      description:
        'Non-destructively verify whether CLI or Windows PowerShell `--flags` / `-Parameters` actually exist in the locally installed version of a command (via `--help` / `Get-Command`, never executing destructive subcommands).',
      parameters: {
        type: 'object',
        properties: {
          command: {
            type: 'string',
            description: "Full CLI or PowerShell command line to validate, e.g. 'git log --only-merged-prs --format=short'.",
          },
        },
        required: ['command'],
        additionalProperties: false,
      },
      output: { schema: { type: 'object', additionalProperties: true }, render: textRender },
      async execute(args = {}, execution) {
        const { wsDir, pyExe } = runtimeFor(execution);
        const cmd = typeof args.command === 'string' ? args.command.trim() : '';
        if (!cmd) throw new Error('`command` must be a non-empty string.');
        return runPythonScript(pyExe, 'verify_cli_flags.py', [cmd], {
          timeoutMs,
          signal: execution?.signal,
          cwd: wsDir,
        });
      },
    },
    {
      name: 'truth_verify_registry',
      description:
        'Deterministically query authoritative public registries to verify academic papers (`arxiv`, `openalex`, `doi`), package existence & slopsquatting supply-chain trust signals (`pypi`, `npm`), GitHub repository existence/archived/stale status (`github`), or public documentation URLs (`url`, with SSRF protection).',
      parameters: {
        type: 'object',
        properties: {
          registry: {
            type: 'string',
            enum: ['arxiv', 'openalex', 'doi', 'pypi', 'npm', 'github', 'url'],
            description: 'Target authoritative registry or link verifier.',
          },
          queries: {
            type: 'array',
            minItems: 1,
            maxItems: 10,
            items: { type: 'string' },
            description: 'One or more arXiv IDs, exact paper titles, DOIs, package names, `<owner>/<repo>` strings, or `https://` URLs.',
          },
        },
        required: ['registry', 'queries'],
        additionalProperties: false,
      },
      output: { schema: { type: 'object', additionalProperties: true }, render: textRender },
      async execute(args = {}, execution) {
        const reg = typeof args.registry === 'string' ? args.registry.trim() : '';
        const queries = Array.isArray(args.queries)
          ? args.queries.map((q) => String(q || '').trim()).filter(Boolean)
          : [];
        if (!['arxiv', 'openalex', 'doi', 'pypi', 'npm', 'github', 'url'].includes(reg)) {
          throw new Error(`Unsupported registry: ${reg}`);
        }
        if (queries.length === 0) {
          throw new Error('`queries` must contain at least one non-empty query string.');
        }
        return runPythonScript(pythonExe, 'verify_registry.py', [reg, ...queries], {
          timeoutMs,
          signal: execution?.signal,
        });
      },
    },
  ];
}

export const name = PLUGIN_ID;
export const inject = ['tools'];

export function apply(ctx, config = {}) {
  const hasExplicitPython = Boolean(
    (typeof config.pythonExe === 'string' && config.pythonExe.trim())
      || process.env.CS_TRUTH_GUARD_PYTHON?.trim(),
  );
  const cfg = {
    pythonExe: resolvePythonExecutable(config.pythonExe),
    hasExplicitPython,
    timeoutMs: Number(config.timeoutMs ?? 25_000),
    injectSentinel: config.injectSentinel !== false,
  };

  const toolDefs = defineTruthGuardTools(cfg, ctx);
  const toolCatalog = new Map(toolDefs.map((d) => [d.name, d]));
  const disposers = [];
  const fibers = [];
  const agentPromptDisposers = new Map();

  // 1. Register all 5 deterministic verification tools
  ctx.effect(() => {
    const registered = [];
    try {
      for (const def of toolDefs) {
        const remove = ctx.tools.register(def);
        if (typeof remove === 'function') registered.push(remove);
      }
    } catch (err) {
      for (const remove of registered.reverse()) remove();
      throw err;
    }
    return () => {
      for (const remove of registered.reverse()) remove();
    };
  }, `${PLUGIN_ID}: register deterministic tools`);

  // 2. Register bundled `cs-deep-verify` skill
  fibers.push(
    ctx.inject(['skills'], (scope) => {
      const skillsService = scope.get?.('skills') ?? scope.skills;
      if (typeof skillsService?.register !== 'function') return undefined;
      const skill = loadBundledSkill();
      const remove = skillsService.register(skill);
      return () => {
        if (typeof remove === 'function') remove();
      };
    }),
  );

  // 3. Register `/truth` interactive slash command
  fibers.push(
    ctx.inject(['commands'], (scope) => {
      const commandsService = scope.get?.('commands') ?? scope.commands;
      if (typeof commandsService?.register !== 'function') return undefined;
      const command = {
        name: 'truth',
        description: 'CS & Engineering Truth Guard: 查看插件状态、当前工程技术栈清单、本机 Python 快照，或快速核验 CLI 参数 / GitHub / PyPI。',
        input: { hint: 'status | project [dir] | env | flags <cmd> | github <owner/repo> | pypi <pkg> | arxiv <query>' },
        async handler(invocation) {
          try {
            const raw = String(invocation?.rawInput || '').trim();
            const match = /^(\S+)?(?:\s+([\s\S]+))?$/.exec(raw);
            const action = (match?.[1] || 'status').toLowerCase();
            const rest = (match?.[2] || '').trim();

            if (action === 'status') {
              const payload = {
                plugin: PLUGIN_ID,
                version: PLUGIN_VERSION,
                pythonExe: cfg.pythonExe,
                injectSentinel: cfg.injectSentinel,
                tools: [...toolCatalog.keys()],
                skill: 'cs-deep-verify',
              };
              return { kind: 'success', text: JSON.stringify(payload, null, 2) };
            }
            if (action === 'project') {
              const res = await toolCatalog.get('truth_verify_project').execute(
                { project_root: rest || process.cwd(), summary_only: true },
                invocation,
              );
              return { kind: 'success', text: JSON.stringify(res, null, 2) };
            }
            if (action === 'env') {
              const res = await toolCatalog.get('truth_env_snapshot').execute({}, invocation);
              return { kind: 'success', text: JSON.stringify(res, null, 2) };
            }
            if (['arxiv', 'openalex', 'doi', 'pypi', 'npm', 'github', 'url'].includes(action)) {
              if (!rest) throw new Error(`用法：/truth ${action} <查询内容>`);
              const res = await toolCatalog.get('truth_verify_registry').execute(
                { registry: action, queries: [rest] },
                invocation,
              );
              return { kind: 'success', text: JSON.stringify(res, null, 2) };
            }
            if (action === 'flags') {
              if (!rest) throw new Error('用法：/truth flags <CLI命令>');
              const res = await toolCatalog.get('truth_verify_cli_flags').execute({ command: rest }, invocation);
              return { kind: 'success', text: JSON.stringify(res, null, 2) };
            }
            throw new Error('用法：/truth status | project [dir] | env | flags <cmd> | github <owner/repo> | pypi <pkg> | arxiv <query>');
          } catch (err) {
            return { kind: 'error', text: String(err?.message ?? err) };
          }
        },
      };
      const remove = commandsService.register(command);
      return () => {
        if (typeof remove === 'function') remove();
      };
    }),
  );

  // 4. Inject Layer-1 Sentinel + DSH Tool Routing into systemPrompt context
  if (cfg.injectSentinel) {
    const sentinelText = loadSentinelInstructions();
    let globalPromptRegistered = false;

    fibers.push(
      ctx.inject(['systemPrompt'], (scope) => {
        const sysPrompt = scope.get?.('systemPrompt') ?? scope.systemPrompt;
        if (typeof sysPrompt?.context !== 'function') return undefined;
        const remove = sysPrompt.context({
          name: `${PLUGIN_ID}:sentinel`,
          order: 205,
          interpolate: false,
          text: () => sentinelText,
        });
        globalPromptRegistered = true;
        return () => {
          globalPromptRegistered = false;
          if (typeof remove === 'function') remove();
        };
      }),
    );

    const attachAgentSentinel = (agent) => {
      if (globalPromptRegistered || !agent?.id || agentPromptDisposers.has(agent.id)) return;
      const sysPrompt = agent.ctx?.get?.('systemPrompt') ?? agent.ctx?.systemPrompt;
      if (typeof sysPrompt?.context !== 'function') return;
      try {
        const remove = sysPrompt.context({
          name: `${PLUGIN_ID}:sentinel`,
          order: 205,
          interpolate: false,
          text: () => sentinelText,
        });
        if (typeof remove === 'function') agentPromptDisposers.set(agent.id, remove);
      } catch {
        // Optional per-agent context hook must never disrupt agent creation
      }
    };

    if (typeof ctx.on === 'function') {
      disposers.push(
        ctx.on('agent/created', ({ agent }) => attachAgentSentinel(agent)),
        ctx.on('agent/disposed', ({ agent }) => {
          const remove = agent?.id ? agentPromptDisposers.get(agent.id) : undefined;
          if (typeof remove === 'function') remove();
          if (agent?.id) agentPromptDisposers.delete(agent.id);
        }),
      );
    }

    fibers.push(
      ctx.inject(['agents'], (scope) => {
        const agents = scope.get?.('agents') ?? scope.agents;
        const list = typeof agents?.list === 'function' ? agents.list() : [];
        for (const agent of list) attachAgentSentinel(agent);
      }),
    );
  }

  ctx.effect(() => () => {
    for (const remove of disposers.splice(0).reverse()) {
      if (typeof remove === 'function') remove();
    }
    for (const remove of agentPromptDisposers.values()) {
      if (typeof remove === 'function') remove();
    }
    agentPromptDisposers.clear();
    for (const fiber of fibers.splice(0).reverse()) {
      try { fiber?.dispose?.(); } catch { /* ignore */ }
    }
  });
}
