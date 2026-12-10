import assert from 'node:assert/strict';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import test from 'node:test';
import * as plugin from '../dsh/index.js';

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

test('DSH Cordis plugin v0.6.0 registers 6 engineering tools, skill, /truth command, sentinel prompt, and disposes cleanly', async () => {
  const mock = createMockCordisContext();
  assert.equal(plugin.name, 'cs-truth-guard');
  plugin.apply(mock.ctx, {});

  assert.deepEqual(
    [...mock.registeredTools.keys()].sort(),
    [
      'truth_env_snapshot',
      'truth_inspect_python',
      'truth_verify_cli_flags',
      'truth_verify_project',
      'truth_verify_registry',
      'truth_verify_snippet',
    ],
  );
  assert.ok(mock.registeredSkills.has('cs-deep-verify'));
  assert.ok(mock.registeredCommands.has('truth'));
  assert.ok(mock.promptContexts.has('cs-truth-guard:sentinel'));

  // 1. `/truth status` and `/truth project` commands
  const statusReply = await mock.registeredCommands.get('truth').handler({ rawInput: 'status' });
  assert.equal(statusReply.kind, 'success');
  const statusObj = JSON.parse(statusReply.text);
  assert.equal(statusObj.version, '0.6.0');
  assert.equal(statusObj.tools.length, 6);

  const projReply = await mock.registeredCommands.get('truth').handler({ rawInput: `project ${REPO_ROOT}` });
  assert.equal(projReply.kind, 'success');
  const projSummary = JSON.parse(projReply.text);
  assert.ok(projSummary.ecosystems.includes('node'));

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

  // 6. Clean unload
  mock.ctx.disposeAll();
  assert.equal(mock.registeredTools.size, 0);
  assert.equal(mock.registeredSkills.size, 0);
  assert.equal(mock.registeredCommands.size, 0);
  assert.equal(mock.promptContexts.size, 0);
});
