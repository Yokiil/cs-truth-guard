/** Local read benchmark. Exercise the DSH tool with real Python and no model calls. */
import assert from 'node:assert/strict';
import { fileURLToPath } from 'node:url';
import { apply } from '../dsh/index.js';

const root = fileURLToPath(new URL('../', import.meta.url));
const files = ['package.json', 'rules/AGENTS.md', 'hooks.json', 'plugin.json'];
const runs = 9;

function reader(readWorkerIdleMs) {
  const cleanup = [];
  const tools = new Map();
  apply({
    tools: { register(tool) { tools.set(tool.name, tool); } },
    effect(fn) { cleanup.push(fn()); },
    inject() { return null; },
  }, { readWorkerIdleMs, injectSentinel: false });
  return {
    read: (args) => tools.get('truth_verify_project').execute(args, { cwd: root }),
    close() { for (const fn of cleanup.reverse()) fn?.(); },
  };
}

for (const [name, request] of Object.entries({
  batch: { read_files: files },
  map: { repo_map: true },
  combined: { repo_map: true, read_files: files },
})) {
  const clients = [reader(0), reader(60_000)];
  const durations = [[], []];
  try {
    for (let i = 0; i <= runs; i++) {
      const responses = [];
      for (const j of [i % 2, 1 - i % 2]) {
        const start = performance.now();
        responses[j] = await clients[j].read(request);
        durations[j].push(performance.now() - start);
      }
      if (request.read_files) assert.equal(responses[0].batch_read.files.filter((f) => f.status === 'ok').length, files.length);
      if (request.repo_map) assert.ok(responses[0].repo_map.shown_files > 0);
      assert.deepEqual(responses[0], responses[1], 'Read results differ. Keep the worktree unchanged while benchmarking.');
    }
    const summary = ([first, ...warm]) => ({
      first_ms: Number(first.toFixed(1)),
      median_ms: Number(warm.sort((a, b) => a - b)[Math.floor(runs / 2)].toFixed(1)),
    });
    console.log(JSON.stringify({ name, runs, one_shot: summary(durations[0]), session: summary(durations[1]) }));
  } finally {
    for (const client of clients) client.close();
  }
}
