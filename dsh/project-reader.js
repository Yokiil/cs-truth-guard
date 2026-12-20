import { spawn } from 'node:child_process';
import { createInterface } from 'node:readline';

/** One ordered, read-only Python session per plugin. Never share it across worktrees. */
export function createProjectReader(script, idleMs) {
  let worker;
  let idleTimer;
  let disposed = false;
  let queue = Promise.resolve();

  function stop(reason) {
    clearTimeout(idleTimer);
    const current = worker;
    worker = undefined;
    if (!current) return;
    current.child.kill();
    current.pending?.(reason);
  }

  function start(python, cwd) {
    const child = spawn(python, ['-I', '-S', '-B', '-X', 'utf8', script, '--read-worker', cwd], {
      windowsHide: true,
      stdio: ['pipe', 'pipe', 'ignore'],
    });
    const current = { python, cwd, child };
    const failed = () => {
      if (worker === current) stop(new Error('Project reader stopped'));
    };
    child.on('error', failed);
    child.stdin.on('error', failed);
    child.stdout.on('error', failed);
    child.on('close', failed);
    const lines = createInterface({ input: child.stdout, crlfDelay: Infinity });
    lines.on('error', failed);
    lines.on('line', (line) => {
      if (worker !== current || !current.pending) return;
      try {
        const { result } = JSON.parse(line);
        if (result) current.pending(null, result);
        else failed();
      } catch {
        failed();
      }
    });
    return current;
  }

  function read(python, cwd, request, { timeoutMs, signal }) {
    if (disposed || signal?.aborted) throw new Error('Project read cancelled');
    clearTimeout(idleTimer);
    if (!worker || worker.python !== python || worker.cwd !== cwd) {
      stop();
      worker = start(python, cwd);
    }
    const current = worker;
    const { child } = current;
    child.ref();
    child.stdin.ref?.();
    child.stdout.ref?.();
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => stop(new Error('Project read timed out')), timeoutMs);
      const abort = () => stop(new Error('Project read cancelled'));
      signal?.addEventListener('abort', abort, { once: true });
      current.pending = (err, result) => {
        current.pending = undefined;
        clearTimeout(timer);
        signal?.removeEventListener('abort', abort);
        if (err) {
          reject(err);
          return;
        }
        // An idle session must not keep a CLI host open after its last request.
        child.unref();
        child.stdin.unref?.();
        child.stdout.unref?.();
        idleTimer = setTimeout(stop, idleMs);
        idleTimer.unref();
        resolve(result);
      };
      child.stdin.write(JSON.stringify(request) + '\n');
    });
  }

  return {
    async request(python, cwd, request, options, fallback) {
      const result = queue.then(() => read(python, cwd, request, options));
      queue = result.then(() => {}, () => {});
      try {
        return await result;
      } catch (err) {
        if (disposed || options.signal?.aborted || err.message === 'Project read timed out') throw err;
        // A failed transport may be retried once using the regular read-only CLI.
        return fallback();
      }
    },
    dispose() {
      disposed = true;
      stop(new Error('Project reader disposed'));
    },
  };
}
