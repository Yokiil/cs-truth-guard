import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import test from 'node:test';
import * as plugin from '../dsh/index.js';
import { createProjectReader } from '../dsh/project-reader.js';

const REPO_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');

function createMockCordisContext() {
  const registeredTools = new Map();
  const registeredSkills = new Map();
  const registeredCommands = new Map();
  const promptContexts = new Map();
  const effectCleanups = [];
  const eventListeners = new Map();

  const services = {
    tools: {
      register(def) {
        assert.equal(typeof def.name, 'string');
        assert.equal(typeof def.execute, 'function');
        assert.equal(typeof def.output?.render, 'function');
        registeredTools.set(def.name, def);
        return () => registeredTools.delete(def.name);
      },
    },
    skills: {
      register(skill) {
        assert.equal(skill.name, 'cs-deep-verify');
        assert.equal(skill.source, 'bundled');
        registeredSkills.set(skill.name, skill);
        return () => registeredSkills.delete(skill.name);
      },
    },
    commands: {
      register(cmd) {
        registeredCommands.set(cmd.name, cmd);
        return () => registeredCommands.delete(cmd.name);
      },
    },
    systemPrompt: {
      context(spec) {
        promptContexts.set(spec.name, spec);
        return () => promptContexts.delete(spec.name);
      },
    },
    agents: {
      list() {
        return [];
      },
    },
  };

  const ctx = {
    tools: services.tools,
    get(name) {
      return services[name];
    },
    effect(fn) {
      const cleanup = fn();
      if (typeof cleanup === 'function') effectCleanups.push(cleanup);
    },
    inject(_deps, fn) {
      const scope = {
        ...services,
        get: (k) => services[k],
      };
      const cleanup = fn(scope);
      return {
        dispose() {
          if (typeof cleanup === 'function') cleanup();
        },
      };
    },
    on(event, handler) {
      const list = eventListeners.get(event) || [];
      list.push(handler);
      eventListeners.set(event, list);
      return () => {
        const idx = list.indexOf(handler);
        if (idx >= 0) list.splice(idx, 1);
      };
    },
    emit(event, payload) {
      for (const fn of eventListeners.get(event) || []) {
        fn(payload);
      }
    },
    disposeAll() {
      for (const cleanup of effectCleanups.splice(0).reverse()) {
        cleanup();
      }
    },
  };

  return {
    ctx,
    registeredTools,
    registeredSkills,
    registeredCommands,
    promptContexts,
  };
}

test('DSH Cordis plugin v0.10.0 registers 9 engineering tools, skill, /truth command, root-only sentinel, and disposes cleanly', async () => {
  const mock = createMockCordisContext();
  assert.equal(plugin.name, 'cs-truth-guard');
  plugin.apply(mock.ctx, {});

  assert.deepEqual(
    [...mock.registeredTools.keys()].sort(),
    [
      'truth_check',
      'truth_env_snapshot',
      'truth_inspect_python',
      'truth_record',
      'truth_verify_cli_flags',
      'truth_verify_diff',
      'truth_verify_project',
      'truth_verify_registry',
      'truth_verify_snippet',
    ],
  );
  assert.ok(mock.registeredSkills.has('cs-deep-verify'));
  const skillObj = mock.registeredSkills.get('cs-deep-verify');
  assert.ok(skillObj.description.length > 30, 'Skill frontmatter description must not truncate to YAML folding token');
  assert.notEqual(skillObj.description, '>-');
  assert.ok(mock.registeredCommands.has('truth'));
  assert.ok(mock.promptContexts.has('cs-truth-guard:sentinel'));
  const sentinelText = mock.promptContexts.get('cs-truth-guard:sentinel').text();
  const sentinelBytes = Buffer.byteLength(sentinelText, 'utf8');
  assert.ok(sentinelBytes < 800, `Expected compact sentinel <800B, got ${sentinelBytes}B`);
  assert.match(sentinelText, /truth_record/);
  assert.match(sentinelText, /skill\("cs-deep-verify"\)/);
  assert.match(sentinelText, /todo_write/);

  // 1. `/truth status`, `/truth project`, and `/truth map` commands
  const statusReply = await mock.registeredCommands.get('truth').handler({ rawInput: 'status' });
  assert.equal(statusReply.kind, 'success');
  const statusObj = JSON.parse(statusReply.text);
  assert.equal(statusObj.version, '0.10.0');
  assert.equal(statusObj.tools.length, 9);
  assert.ok(statusObj.tools.includes('truth_record'));
  assert.equal(statusObj.readWorkerIdleMs, 60_000);

  const quickCheck = await mock.registeredCommands.get('truth').handler({ rawInput: 'check 运行 `npm run missing`', cwd: REPO_ROOT });
  assert.equal(JSON.parse(quickCheck.text).verdict, 'FAIL');
  const mixed = await mock.registeredTools.get('truth_check').execute({
    draft: '长草稿'.repeat(14000) + '\n运行 `npm run test:dsh`，查看 `dsh/index.js`。',
    code: 'import json; json.dumps(**opts)',
  }, { cwd: REPO_ROOT });
  assert.equal(mixed.verdict, 'PARTIAL');
  assert.equal(mixed.valid, null);
  assert.equal(mixed.summary.PASS, 1);
  assert.equal(mixed.summary.UNKNOWN, 1);
  assert.equal(mixed.checks[0].pure_static, true);

  const projReply = await mock.registeredCommands.get('truth').handler({ rawInput: `project ${REPO_ROOT}` });
  assert.equal(projReply.kind, 'success');
  const projSummary = JSON.parse(projReply.text);
  assert.ok(projSummary.ecosystems.includes('node'));

  const mapReply = await mock.registeredCommands.get('truth').handler({ rawInput: `map ${REPO_ROOT}` });
  assert.equal(mapReply.kind, 'success');
  const mapSummary = JSON.parse(mapReply.text);
  assert.ok(Array.isArray(mapSummary.repo_map?.files));
  assert.ok(mapSummary.repo_map.files.some((f) => f.path === 'dsh/index.js' && f.lines > 100));

  const batchReadRes = await mock.registeredTools.get('truth_verify_project').execute({
    project_root: REPO_ROOT,
    read_files: ['plugin.json', 'cordis.patch.yml'],
  });
  assert.equal(batchReadRes.batch_read.files_returned, 2);
  assert.equal(batchReadRes.batch_read.files[0].status, 'ok');

  // 1b. Root-only sentinel scoping: root agent gets sentinel & drops global fallback; child subagent stays unbloated
  const rootPrompts = new Map();
  const childPrompts = new Map();
  const rootAgent = {
    id: 'root-session-1',
    session: { header: {} },
    ctx: {
      systemPrompt: {
        context(spec) {
          rootPrompts.set(spec.name, spec);
          return () => rootPrompts.delete(spec.name);
        },
      },
    },
  };
  const childSubagent = {
    id: 'subagent-reader-2',
    session: { header: { parentSession: 'root-session-1' } },
    ctx: {
      systemPrompt: {
        context(spec) {
          childPrompts.set(spec.name, spec);
          return () => childPrompts.delete(spec.name);
        },
      },
    },
  };
  assert.equal(plugin.isRootDshAgent(mock.ctx, rootAgent), true);
  assert.equal(plugin.isRootDshAgent(mock.ctx, childSubagent), false);
  mock.ctx.emit('agent/created', { agent: rootAgent });
  mock.ctx.emit('agent/created', { agent: childSubagent });
  assert.equal(rootPrompts.has('cs-truth-guard:sentinel'), true);
  assert.equal(childPrompts.has('cs-truth-guard:sentinel'), false);
  assert.equal(mock.promptContexts.has('cs-truth-guard:sentinel'), false, 'Global fallback must drop once per-agent scoping works');

  // 2. Project grounding verifier catches missing script & missing repo path with closest suggestions
  const projCheck = await mock.registeredTools.get('truth_verify_project').execute({
    project_root: REPO_ROOT,
    check_scripts: ['test:dsh', 'build:nonexistent'],
    check_paths: ['dsh/index.js', 'scripts/install_nonexistent.ps1'],
  });
  assert.equal(projCheck.valid, false);
  const issueKinds = projCheck.issues.map((i) => i.kind);
  assert.ok(issueKinds.includes('project_script_not_found'));
  assert.ok(issueKinds.includes('project_path_not_found'));

  // 3. Snippet verifier catches hallucinated function call kwargs (`capture=True` on `subprocess.run`)
  const kwRes = await mock.registeredTools.get('truth_verify_snippet').execute({
    code: 'import subprocess\nsubprocess.run(["git", "status"], capture=True)\n',
  });
  assert.equal(kwRes.valid, false);
  assert.equal(kwRes.issues[0].kind, 'invalid_call_keyword_argument');
  assert.equal(kwRes.issues[0].unexpected_keyword, 'capture');
  assert.ok(kwRes.issues[0].closest_valid_parameters.includes('capture_output'));

  const unknown = await mock.registeredTools.get('truth_verify_snippet').execute({
    code: 'import json; json.dumps(**opts)',
  });
  assert.equal(unknown.valid, null);
  assert.equal(unknown.status, 'unknown');
  assert.equal(unknown.coverage.calls_unresolved, 1);

  // 4. Python introspection
  const inspectRes = await mock.registeredTools.get('truth_inspect_python').execute({
    symbol: 'json.dumps',
  });
  assert.equal(inspectRes.inspections[0].status, 'found');
  assert.match(inspectRes.inspections[0].signature, /allow_nan/);

  // 5. SSRF guard in verify_registry url mode
  const ssrfRes = await mock.registeredTools.get('truth_verify_registry').execute({
    registry: 'url',
    queries: ['http://127.0.0.1:8080/admin'],
  });
  assert.equal(ssrfRes.tool, 'verify_registry');
  assert.equal(ssrfRes.results[0].status, 'blocked_or_invalid');

  // 6. Active workspace `cwd` & local `.venv` Python resolution test
  const tmpWs = fs.mkdtempSync(path.join(os.tmpdir(), 'dsh-ws-test-'));
  try {
    fs.writeFileSync(path.join(tmpWs, 'local_helper_mod.py'), 'def run_job(task_id: str, retries: int = 3): return task_id\n', 'utf8');
    const diffReply = await mock.registeredCommands.get('truth').handler({ rawInput: 'diff', cwd: tmpWs });
    assert.equal(JSON.parse(diffReply.text).checks[0].status, 'git_root_required');
    const claims = await mock.registeredTools.get('truth_check').execute(
      { draft: '全部测试通过', policy: 'strict' }, { cwd: tmpWs },
    );
    assert.equal(claims.verdict, 'UNKNOWN');
    assert.equal(claims.decision, 'revise');
    const preflight = await mock.registeredTools.get('truth_check').execute(
      { check_paths: ['local_helper_mod.py'] }, { cwd: tmpWs },
    );
    assert.equal(preflight.verdict, 'PASS');
    // Verify `execution.cwd` routes `truth_inspect_python` to the caller's workspace rather than plugin root
    const astInWs = await mock.registeredTools.get('truth_inspect_python').execute(
      { ast_file: 'local_helper_mod.py' },
      { cwd: tmpWs },
    );
    assert.equal(astInWs.ast_inspections[0].status, 'parsed_statically');
    assert.equal(astInWs.ast_inspections[0].symbols[0].name, 'run_job');

    const reader = mock.registeredTools.get('truth_verify_project');
    const paths = ['local_helper_mod.py', '含 空格.py'];
    fs.writeFileSync(path.join(tmpWs, paths[1]), 'def first(): pass\n', 'utf8');
    const initial = await reader.execute({ repo_map: true, read_files: paths }, { cwd: tmpWs });
    assert.deepEqual(initial.repo_map.files.find((f) => f.path === paths[1]).symbols, ['first']);
    fs.writeFileSync(path.join(tmpWs, paths[1]), 'def newer(): pass\n', 'utf8');
    const [changed, slash, other] = await Promise.all([
      reader.execute({ repo_map: true, read_files: paths }, { cwd: tmpWs }),
      mock.registeredCommands.get('truth').handler({ rawInput: 'read local_helper_mod.py "含 空格.py"', cwd: tmpWs }),
      reader.execute({ read_files: [paths[1]] }, { cwd: REPO_ROOT }),
    ]);
    assert.deepEqual(changed.repo_map.files.find((f) => f.path === paths[1]).symbols, ['newer']);
    assert.match(changed.batch_read.files[1].content, /def newer/);
    assert.deepEqual(JSON.parse(slash.text).batch_read, changed.batch_read);
    assert.equal(other.batch_read.files[0].status, 'not_found');
    const cancelled = new AbortController();
    cancelled.abort();
    await assert.rejects(reader.execute({ repo_map: true }, { cwd: tmpWs, signal: cancelled.signal }), /cancelled/);
    const boundaries = await reader.execute({ read_files: ['.env', '../outside.py', 'local_helper_mod.py'] }, { cwd: tmpWs });
    assert.deepEqual(boundaries.batch_read.files.map((f) => f.status), ['blocked_sensitive_or_ignored', 'blocked_outside_workspace', 'ok']);
    // Verify local `.venv` Python executable discovery prefers workspace `.venv` when present
    const fakeVenvBin = process.platform === 'win32'
      ? path.join(tmpWs, '.venv', 'Scripts', 'python.exe')
      : path.join(tmpWs, '.venv', 'bin', 'python');
    fs.mkdirSync(path.dirname(fakeVenvBin), { recursive: true });
    fs.writeFileSync(fakeVenvBin, '');
    assert.equal(plugin.resolvePythonForWorkspace('/global/python', tmpWs, false), fakeVenvBin);
    assert.equal(plugin.resolvePythonForWorkspace('/explicit/python', tmpWs, true), '/explicit/python');
  } finally {
    fs.rmSync(tmpWs, { recursive: true, force: true });
  }

  // 7. Clean unload
  mock.ctx.disposeAll();
  assert.equal(mock.registeredTools.size, 0);
  assert.equal(mock.registeredSkills.size, 0);
  assert.equal(mock.registeredCommands.size, 0);
  assert.equal(mock.promptContexts.size, 0);
});


test('disabling the read worker keeps one-shot project results identical', async () => {
  const regular = createMockCordisContext();
  const session = createMockCordisContext();
  plugin.apply(regular.ctx, { readWorkerIdleMs: 0 });
  plugin.apply(session.ctx, {});
  try {
    const read = (host, args) => host.registeredTools.get('truth_verify_project').execute(args, { cwd: REPO_ROOT });
    for (const args of [
      { read_files: ['README.md', 'rules/AGENTS.md'] },
      { repo_map: true, read_files: ['hooks.json'] },
      { summary_only: true },
      { check_scripts: ['test:dsh', 'missing'], read_files: ['plugin.json'] },
    ]) {
      assert.deepEqual(await read(session, args), await read(regular, args));
    }
  } finally {
    session.ctx.disposeAll();
    regular.ctx.disposeAll();
  }
});

test('read session recovers from idle expiry, supports cancellation and closes on unload', async () => {
  const mock = createMockCordisContext();
  plugin.apply(mock.ctx, {});
  const status = await mock.registeredCommands.get('truth').handler({ rawInput: 'status' });
  mock.ctx.disposeAll();
  const python = JSON.parse(status.text).pythonExe;
  const script = path.join(REPO_ROOT, 'skills/cs-deep-verify/scripts/verify_project.py');
  const reader = createProjectReader(script, 30);
  const read = (signal) => reader.request(python, REPO_ROOT, { read_files: ['hooks.json'] },
    { timeoutMs: 5000, signal }, () => assert.fail('unexpected one-shot fallback'));
  try {
    const first = await read();
    await new Promise((resolve) => setTimeout(resolve, 80));
    const abort = new AbortController();
    const pending = read(abort.signal);
    queueMicrotask(() => abort.abort());
    await assert.rejects(pending, /cancelled/);
    assert.deepEqual(await read(), first);
  } finally {
    reader.dispose();
  }
  await assert.rejects(read(), /cancelled/);
});

test('truth_record tool and /truth record command record baselines/tests and reject unsafe runners or args', async () => {
  const mock = createMockCordisContext();
  plugin.apply(mock.ctx, {});
  const recorder = mock.registeredTools.get('truth_record');
  const checker = mock.registeredTools.get('truth_check');
  const slash = mock.registeredCommands.get('truth');

  const tmpRepo = fs.mkdtempSync(path.join(os.tmpdir(), 'dsh-record-test-'));
  try {
    execFileSync('git', ['init', '-q', tmpRepo]);

    // 1. Reject arbitrary shell commands, disallowed flags, --root injection, extra build args, and path traversal
    for (const badCall of [
      { runner: 'bash' },
      { runner: 'rm -rf /' },
      { runner: '' },
      { runner: 'begin', args: ['extra'] },
      { runner: 'npm-build', args: ['--watch'] },
      { runner: 'python-build', args: ['--sdist'] },
      { runner: 'remote', args: ['origin'] },
      { runner: 'pytest', args: ['--collect-only'] },
      { runner: 'pytest', args: ['--root', os.tmpdir()] },
      { runner: 'node-test', args: ['-e', 'process.exit(0)'] },
      { runner: 'pytest', args: ['../outside_test.py'] },
      { runner: 'pytest', args: [path.join(tmpRepo, 'abs_test.py')] },
    ]) {
      await assert.rejects(recorder.execute(badCall, { cwd: tmpRepo }));
    }

    const emptySlash = await slash.handler({ rawInput: 'record', cwd: tmpRepo });
    assert.equal(emptySlash.kind, 'error');
    const badSlash = await slash.handler({ rawInput: 'record sh -c id', cwd: tmpRepo });
    assert.equal(badSlash.kind, 'error');

    // 2. Record baseline via `truth_record`, add Python & Node test files, and record selected vs full runs
    fs.writeFileSync(path.join(tmpRepo, 'preexisting.py'), 'x = 1\n', 'utf8');
    const beginRes = await recorder.execute({ runner: 'begin' }, { cwd: tmpRepo });
    assert.equal(beginRes.status, 'baseline_created');
    assert.match(beginRes.since, /^[0-9a-f]{32}$/);

    fs.mkdirSync(path.join(tmpRepo, 'tests'), { recursive: true });
    fs.writeFileSync(
      path.join(tmpRepo, 'tests', 'test_math.py'),
      'def test_add():\n    assert 2 + 2 == 4\n',
      'utf8',
    );
    fs.writeFileSync(
      path.join(tmpRepo, 'tests', 'space case.test.mjs'),
      "import test from 'node:test';\nimport assert from 'node:assert/strict';\ntest('ok', () => assert.equal(1, 1));\n",
      'utf8',
    );

    const selectedNode = await slash.handler({
      rawInput: 'record node-test "tests/space case.test.mjs"',
      cwd: tmpRepo,
    });
    assert.equal(selectedNode.kind, 'success');
    const selectedNodeObj = JSON.parse(selectedNode.text);
    assert.equal(selectedNodeObj.runner, 'node-test');
    assert.equal(selectedNodeObj.scope, 'selected');
    assert.equal(selectedNodeObj.exit_code, 0);
    assert.equal(selectedNodeObj.counts.passed, 1);

    // Selected single-file test cannot satisfy an unqualified "All tests passed." claim
    const overclaim = await checker.execute({ draft: 'All tests passed.', policy: 'strict' }, { cwd: tmpRepo });
    assert.equal(overclaim.decision, 'revise');
    assert.equal(overclaim.checks[0].status, 'selected_tests_only');

    // Full pytest run with allowed display flag `-q` records `scope: default` and satisfies strict preflight + file count
    const fullPytest = await recorder.execute({ runner: 'pytest', args: ['-q'] }, { cwd: tmpRepo });
    assert.equal(fullPytest.runner, 'pytest');
    assert.equal(fullPytest.scope, 'default');
    assert.equal(fullPytest.exit_code, 0);
    assert.equal(fullPytest.counts.passed, 1);

    const verified = await checker.execute(
      { since: beginRes.since, draft: 'Changed 2 files. pytest: 1 passed.', policy: 'strict' },
      { cwd: tmpRepo },
    );
    assert.equal(verified.verdict, 'PASS');
    assert.equal(verified.decision, 'allow');
  } finally {
    mock.ctx.disposeAll();
    fs.rmSync(tmpRepo, { recursive: true, force: true });
  }
});
