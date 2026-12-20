import { spawn } from 'node:child_process';
import { createProjectReader } from './project-reader.js';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const PLUGIN_ID = 'cs-truth-guard';
const PLUGIN_VERSION = '0.10.0';
const HERE = path.dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = path.resolve(HERE, '..');
const SCRIPTS_DIR = path.join(REPO_ROOT, 'skills', 'cs-deep-verify', 'scripts');
const SKILL_DIR = path.join(REPO_ROOT, 'skills', 'cs-deep-verify');
const SKILL_FILE = path.join(SKILL_DIR, 'SKILL.md');

// Keep the root-only prompt compact. One request may contain several verification tasks.
const DSH_COMPACT_SENTINEL = [
  '## CS Truth Guard (Fast-Path)',
  '1. Native `truth_*` tools are already registered: call `truth_verify_project`, `truth_verify_diff`, or `truth_check` directly--do NOT load `skill("cs-deep-verify")` or run `todo_write` first.',
  '2. Read/Explore: trust local files; skip registry/env probes. Use `truth_verify_project` (`read_files`, plus `repo_map: true` once on unfamiliar repos).',
  '3. Preflight/Delivery: use `truth_check` for mixed drafts (explicit `commands`/`registry_checks` only when needed), `truth_verify_diff` for worktree changes, and `truth_record` (`begin`/`pytest`/`node-test`/`npm-build`/`python-build`/`remote`) for execution proof. PARTIAL/UNKNOWN/SKIPPED are not proof; never claim unexecuted tests passed; preserve exact numbers and inequalities.',
].join('\n');

const DSH_SKILL_TOOL_NOTE = [
  '',
  '## DSH Native Tools',
  'Use `truth_check` for combined preflight or a focused tool: `truth_verify_diff`, `truth_record`, `truth_verify_project`, `truth_verify_snippet`, `truth_verify_cli_flags`, `truth_inspect_python`, `truth_verify_registry`, `truth_env_snapshot`.',
].join('\n');

const RECORD_RUNNERS = ['begin', 'pytest', 'node-test', 'npm-build', 'python-build', 'remote'];
const ALLOWED_PYTEST_FLAGS = new Set(['-q', '-v', '-rs', '--tb=short', '--tb=no']);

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

function runPythonScript(pythonExe, scriptName, args = [], { timeoutMs = 25_000, signal, cwd, input } = {}) {
  const scriptPath = path.join(SCRIPTS_DIR, scriptName);
  return new Promise((resolve, reject) => {
    if (signal?.aborted) {
      reject(new Error('Verification tool aborted'));
      return;
    }

    const childEnv = { ...process.env, PYTHONIOENCODING: 'utf-8', PYTHONUTF8: '1' };
    delete childEnv.NODE_TEST_CONTEXT;
    const child = spawn(pythonExe, ['-X', 'utf8', scriptPath, ...args], {
      cwd: cwd || REPO_ROOT,
      windowsHide: true,
      stdio: [input === undefined ? 'ignore' : 'pipe', 'pipe', 'pipe'],
      env: childEnv,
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
    if (input !== undefined) {
      // Large drafts should not go on the process command line (especially on Windows).
      child.stdin.on('error', (err) => {
        if (err.code !== 'EPIPE') child.emit('error', err);
      });
      child.stdin.end(JSON.stringify(input), 'utf8');
    }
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
  const fmLines = match[1].split(/\r?\n/);
  for (let i = 0; i < fmLines.length; i += 1) {
    const field = /^(name|description):\s*(.*)$/.exec(fmLines[i]);
    if (!field) continue;
    const key = field[1];
    const raw = field[2].trim();
    if (raw === '>-' || raw === '>' || raw === '|-' || raw === '|') {
      const folded = [];
      while (i + 1 < fmLines.length && /^\s+\S/.test(fmLines[i + 1])) {
        i += 1;
        folded.push(fmLines[i].trim());
      }
      fields[key] = folded.join(raw.startsWith('|') ? '\n' : ' ').trim();
    } else if ((raw.startsWith('"') && raw.endsWith('"')) || (raw.startsWith("'") && raw.endsWith("'"))) {
      fields[key] = raw.slice(1, -1);
    } else if (raw) {
      fields[key] = raw;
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
    content: `${match[2].trim()}\n${DSH_SKILL_TOOL_NOTE}`,
  };
}

export function isRootDshAgent(ctx, agent) {
  if (!agent) return false;
  if (agent.session?.header?.parentSession || agent.owner !== undefined || agent.parentId !== undefined) {
    return false;
  }
  try {
    const roots = ctx?.get?.('agents')?.roots?.();
    if (Array.isArray(roots)) return roots.includes(agent);
  } catch { /* fallback to header check */ }
  return true;
}

export function defineTruthGuardTools(cfg, ctx) {
  const { pythonExe, hasExplicitPython, timeoutMs } = cfg;

  const runtimeFor = (execution, explicitDir) => {
    const wsDir = resolveActiveWorkspaceDir(ctx, execution, explicitDir);
    const pyExe = resolvePythonForWorkspace(pythonExe, wsDir, hasExplicitPython);
    return { wsDir, pyExe };
  };

  const stringList = { type: 'array', items: { type: 'string', minLength: 1 } };
  const deliveryFields = {
    since: { type: 'string', description: 'Optional local truth_record.py begin token. Implies diff.' },
    require: { type: 'array', items: { type: 'string', enum: ['tests', 'build', 'push'] } },
    policy: { type: 'string', enum: ['fast', 'balanced', 'strict'], description: 'Defaults to balanced.' },
  };
  const runCheck = (args, execution) => {
    const { wsDir, pyExe } = runtimeFor(execution);
    return runPythonScript(pyExe, 'truth_check.py', ['--root', wsDir, '--json'], {
      timeoutMs, signal: execution?.signal, cwd: wsDir, input: args,
    });
  };
  return [
    {
      name: 'truth_verify_diff',
      description: 'Review final Git worktree changes (staged, unstaged and untracked), statically check Python/JSON/JS/TS/TOML/Shell and read local evidence. Does not launch tests, builds or remote checks.',
      parameters: { type: 'object', properties: deliveryFields, additionalProperties: false },
      output: { schema: { type: 'object', additionalProperties: true }, render: textRender },
      async execute({ since, require, policy } = {}, execution) {
        return runCheck({ diff: true, since, require, policy }, execution);
      },
    },
    {
      name: 'truth_record',
      description:
        'Explicitly record a task baseline (`begin`), execute workspace tests/builds (`pytest`, `node-test`, `npm-build`, `python-build`), or observe remote branch state (`remote`) into the local worktree ledger for `truth_verify_diff` and `truth_check`. Never runs arbitrary shell commands.',
      parameters: {
        type: 'object',
        properties: {
          runner: {
            type: 'string',
            enum: ['begin', 'pytest', 'node-test', 'npm-build', 'python-build', 'remote'],
            description: 'Allowed deterministic recorder runner.',
          },
          args: {
            type: 'array',
            items: { type: 'string', minLength: 1 },
            description: 'Optional workspace-relative test paths or allowed pytest display flags (`-q`, `-v`, `-rs`, `--tb=short`, `--tb=no`). Not accepted by `begin`, build runners, or `remote`.',
          },
        },
        required: ['runner'],
        additionalProperties: false,
      },
      output: { schema: { type: 'object', additionalProperties: true }, render: textRender },
      async execute(rawArgs = {}, execution) {
        const runner = typeof rawArgs?.runner === 'string' ? rawArgs.runner.trim() : '';
        if (!RECORD_RUNNERS.includes(runner)) {
          throw new Error(`Unsupported runner: ${runner || '(empty)'}. Expected one of: ${RECORD_RUNNERS.join(', ')}`);
        }
        if (rawArgs?.args !== undefined && !Array.isArray(rawArgs.args)) {
          throw new Error('`args` must be an array of strings when provided.');
        }
        const extraArgs = (rawArgs?.args ?? []).map((item) => {
          if (typeof item !== 'string') throw new Error('`args` items must be strings.');
          const trimmed = item.trim();
          if (!trimmed || trimmed.includes('\0')) {
            throw new Error('`args` items must be non-empty strings without NUL bytes.');
          }
          return trimmed;
        });
        const { wsDir, pyExe } = runtimeFor(execution);
        if (extraArgs.length > 0 && !['pytest', 'node-test'].includes(runner)) {
          throw new Error(`Runner \`${runner}\` does not accept extra arguments.`);
        }
        if (extraArgs.length > 0) {
          const wsReal = fs.existsSync(wsDir) ? fs.realpathSync(wsDir) : path.resolve(wsDir);
          for (const arg of extraArgs) {
            if (runner === 'pytest' && ALLOWED_PYTEST_FLAGS.has(arg)) continue;
            if (arg.startsWith('-')) {
              throw new Error('Only workspace-relative test paths and allowed pytest flags (-q, -v, -rs, --tb=short, --tb=no) are accepted.');
            }
            const relTarget = arg.split('::', 1)[0];
            if (!relTarget || path.isAbsolute(relTarget) || /^[A-Za-z]:/.test(relTarget)) {
              throw new Error('Test paths must be relative to the workspace root.');
            }
            const candidate = path.resolve(wsReal, relTarget);
            const relToWs = path.relative(wsReal, candidate);
            if (!relToWs || relToWs.startsWith('..') || path.isAbsolute(relToWs)) {
              throw new Error('Test path escapes workspace root.');
            }
          }
        }
        return runPythonScript(pyExe, 'truth_record.py', ['--root', wsDir, runner, ...extraArgs], {
          timeoutMs: Math.max(timeoutMs, 120_000),
          signal: execution?.signal,
          cwd: wsDir,
        });
      },
    },
    {
      name: 'truth_check',
      description: 'One preflight for Python code, Markdown, workspace paths/scripts/dependencies and optional probes. Static Python by default. Only explicit commands probe local help; only registry_checks query external services. Inspect checks, not just the overall verdict.',
      parameters: {
        type: 'object',
        properties: {
          ...deliveryFields,
          diff: { type: 'boolean', description: 'Check the Git worktree at the active workspace root.' },
          draft: { type: 'string', description: 'Markdown answer including Python, project and delivery claims.' },
          code: { type: 'string', description: 'Additional Python source.' },
          pure_static: { type: 'boolean', description: 'Defaults to true. False permits installed module imports.' },
          check_paths: stringList,
          check_scripts: stringList,
          check_deps: stringList,
          commands: { ...stringList, description: 'Explicit local CLI help checks.' },
          registry_checks: {
            type: 'array',
            items: {
              type: 'object',
              properties: {
                registry: { type: 'string', enum: ['arxiv', 'openalex', 'doi', 'pypi', 'npm', 'github', 'url'] },
                query: { type: 'string', minLength: 1 },
              },
              required: ['registry', 'query'], additionalProperties: false,
            },
          },
        },
        additionalProperties: false,
      },
      output: { schema: { type: 'object', additionalProperties: true }, render: textRender },
      async execute(args = {}, execution) {
        return runCheck(args, execution);
      },
    },
    {
      name: 'truth_verify_project',
      description:
        'Inspect workspace manifests (`package.json`, `pyproject.toml`, `go.mod`, `Cargo.toml`, `Makefile`), generate a ranked `repo_map` of files & symbols, batch-read up to 8 workspace files per call (`read_files`), or verify whether repo file paths, `npm/pnpm` scripts, and dependencies exist.',
      parameters: {
        type: 'object',
        properties: {
          project_root: {
            type: 'string',
            description: 'Workspace root directory (defaults to active session working directory).',
          },
          repo_map: {
            type: 'boolean',
            description: 'Set true to include a ranked map of repository files, line counts, and top-level classes/functions.',
          },
          read_files: {
            type: 'array',
            maxItems: 8,
            items: { type: 'string' },
            description: 'Read up to 8 text files with line numbers, up to 24,000 characters each and 40,000 total. Can be combined with repo_map. Check `truncated` and `deferred_next_batch`.',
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
        if (args.repo_map === true) cliArgs.push('--repo-map');
        const paths = Array.isArray(args.read_files)
          ? args.read_files.map((x) => String(x || '').trim()).filter(Boolean) : [];
        if (paths.length) cliArgs.push('--read-files', ...paths);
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
        const options = { timeoutMs, signal: execution?.signal, cwd: wsDir };
        const once = () => runPythonScript(pyExe, 'verify_project.py', cliArgs, options);
        const hasChecks = args.check_paths?.length || args.check_scripts?.length
          || args.check_deps?.length || args.markdown_path;
        if (cfg.reader && !hasChecks && (paths.length || args.repo_map || args.summary_only)) {
          const request = { repo_map: args.repo_map === true, summary_only: args.summary_only === true, read_files: paths };
          return strictJsonValue(await cfg.reader.request(pyExe, wsDir, request, options, once));
        }
        return once();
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
        'Verify Python code snippet syntax, imports, 1-hop imported symbol attributes, AND function/method call keyword arguments (`kwargs` & arity) BEFORE presenting code, without executing a single line of the candidate snippet. Use `pure_static: true` to avoid importing target modules. A null `valid` means incomplete verification. Check `coverage` and `unresolved`.',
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
  const idleMs = Number(config.readWorkerIdleMs ?? 60_000);
  const cfg = {
    reader: idleMs > 0 ? createProjectReader(path.join(SCRIPTS_DIR, 'verify_project.py'), idleMs) : null,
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

  // 1. Register all 9 deterministic verification tools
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
        description: 'CS & Engineering Truth Guard: 查看插件状态、当前工程技术栈清单、项目文件/符号骨架图、本机 Python 快照，或快速核验 CLI 参数 / GitHub / PyPI。',
        input: { hint: 'status | check <draft> | diff [since] | record <begin|pytest|node-test|npm-build|python-build|remote> [test_paths...] | project [dir] | map [dir] | read <paths> | env | flags <cmd> | github <owner/repo> | pypi <pkg> | arxiv <query>' },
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
                readWorkerIdleMs: cfg.reader ? idleMs : 0,
                tools: [...toolCatalog.keys()],
                skill: 'cs-deep-verify',
              };
              return { kind: 'success', text: JSON.stringify(payload, null, 2) };
            }
            if (action === 'diff') {
              const res = await toolCatalog.get('truth_verify_diff').execute({ since: rest || undefined }, invocation);
              return { kind: 'success', text: JSON.stringify(res, null, 2) };
            }
            if (action === 'record') {
              const tokens = [...rest.matchAll(/"([^"]*)"|'([^']*)'|([^\s'"]+)/g)]
                .map((m) => m[1] ?? m[2] ?? m[3]).filter(Boolean);
              if (!tokens.length) {
                throw new Error('用法：/truth record <begin|pytest|node-test|npm-build|python-build|remote> [test_paths...]');
              }
              const [runner, ...recArgs] = tokens;
              const res = await toolCatalog.get('truth_record').execute(
                { runner: runner.toLowerCase(), args: recArgs.length ? recArgs : undefined },
                invocation,
              );
              return { kind: 'success', text: JSON.stringify(res, null, 2) };
            }
            if (action === 'check') {
              if (!rest) throw new Error('用法：/truth check <draft>');
              const res = await toolCatalog.get('truth_check').execute({ draft: rest }, invocation);
              return { kind: 'success', text: JSON.stringify(res, null, 2) };
            }
            if (action === 'project') {
              const res = await toolCatalog.get('truth_verify_project').execute(
                { project_root: rest || undefined, summary_only: true },
                invocation,
              );
              return { kind: 'success', text: JSON.stringify(res, null, 2) };
            }
            if (action === 'read') {
              const files = [...rest.matchAll(/"([^"]*)"|'([^']*)'|([^\s'"]+)/g)]
                .map((m) => m[1] ?? m[2] ?? m[3]).filter(Boolean);
              if (!files.length || files.length > 8) throw new Error('用法：/truth read <1–8 个相对路径，含空格的路径请加引号>');
              const res = await toolCatalog.get('truth_verify_project').execute({ read_files: files }, invocation);
              return { kind: 'success', text: JSON.stringify(res, null, 2) };
            }
            if (action === 'map') {
              const res = await toolCatalog.get('truth_verify_project').execute(
                { project_root: rest || undefined, repo_map: true },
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
            throw new Error('用法：/truth status | check <draft> | diff [since] | record <begin|pytest|node-test|npm-build|python-build|remote> [test_paths...] | project [dir] | map [dir] | read <paths> | env | flags <cmd> | github <owner/repo> | pypi <pkg> | arxiv <query>');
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

  // 4. Inject compact Fast-Path Sentinel on ROOT agents only (never bloat delegated subagents)
  if (cfg.injectSentinel) {
    const sentinelText = DSH_COMPACT_SENTINEL;
    let fallbackGlobalRemove = null;

    const attachRootAgentSentinel = (agent) => {
      if (!isRootDshAgent(ctx, agent) || !agent?.id || agentPromptDisposers.has(agent.id)) return false;
      const sysPrompt = agent.ctx?.get?.('systemPrompt') ?? agent.ctx?.systemPrompt;
      if (typeof sysPrompt?.context !== 'function') return false;
      try {
        const remove = sysPrompt.context({
          name: `${PLUGIN_ID}:sentinel`,
          order: 205,
          interpolate: false,
          text: () => sentinelText,
        });
        if (typeof remove === 'function') {
          agentPromptDisposers.set(agent.id, remove);
          // Once per-agent scoped systemPrompt is confirmed working, drop global fallback so subagents stay clean
          if (typeof fallbackGlobalRemove === 'function') {
            fallbackGlobalRemove();
            fallbackGlobalRemove = null;
          }
          return true;
        }
      } catch {
        // Optional per-agent context hook must never disrupt agent creation
      }
      return false;
    };

    if (typeof ctx.on === 'function') {
      disposers.push(
        ctx.on('agent/created', ({ agent }) => attachRootAgentSentinel(agent)),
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
        for (const agent of list) attachRootAgentSentinel(agent);
      }),
    );

    // Fallback to global systemPrompt only when no per-agent systemPrompt scopes have attached yet
    fibers.push(
      ctx.inject(['systemPrompt'], (scope) => {
        if (agentPromptDisposers.size > 0) return undefined;
        const sysPrompt = scope.get?.('systemPrompt') ?? scope.systemPrompt;
        if (typeof sysPrompt?.context !== 'function') return undefined;
        const remove = sysPrompt.context({
          name: `${PLUGIN_ID}:sentinel`,
          order: 205,
          interpolate: false,
          text: () => sentinelText,
        });
        fallbackGlobalRemove = remove;
        return () => {
          if (typeof fallbackGlobalRemove === 'function') {
            fallbackGlobalRemove();
            fallbackGlobalRemove = null;
          }
        };
      }),
    );
  }

  ctx.effect(() => () => {
    cfg.reader?.dispose();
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
