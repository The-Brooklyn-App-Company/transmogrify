// mailroom-codex-watcher.cjs - EXPERIMENTAL: the Codex side's tier 1.
//
// Usage (from the Codex bridge chat's own command session, never detached;
// normally through `mailroom.sh arm-codex`):
//   <app's bundled node> mailroom-codex-watcher.cjs --dir RING_DIR --server SERVER_MJS
//
// It relies on an undocumented interface of the Codex desktop app: the
// bundled codex-app-tools MCP server (SERVER_MJS), which reaches the app over
// a pipe the app provides only to commands started inside one of its chats.
// So it dies when the app restarts and must be re-armed by the bridge chat
// (the supervisor asks once per app process: that re-arm turn is tier 2).
//
// Before watching it opens the MCP connection and checks it: the tool list
// must have send_message_to_thread and read_thread, and read_thread on its
// own chat (CODEX_THREAD_ID, or --self-thread) must succeed. It records a
// fingerprint of the tool server (.watcher/fingerprint: a hash of the tool
// list, the server's name and version) for the supervisor's version check.
// Then it watches RING_DIR (fs.watch, debounced) and handles waiting rings
// serially, oldest name first, including any already waiting at start:
//   <thread>--<label>--steer.md  sent once the target's route/holds allow and
//                                normal gates allow it, without waiting on
//                                the queued-handoff slot
//   <thread>--<label>--queue.md  sent when route/holds allow, the target's
//                                per-target fence is clear, and the target is
//                                idle; while busy (or unreadable state) the
//                                ring is held on the target's rollout until a
//                                task_complete event (10 min cap -> tier 3).
//   echo--canary-*               the supervisor's canary: one read_thread on
//                                the bridge's own chat, filed ok or failed
//
// Per-recipient queued-handoff fence (.watcher/fence/<target>.json via
// lib/mailroom-fence.py, shared with tier-3 direct fallback):
//   - Before any target dispatch, route/ownership and holds are freshly
//     checked via `mailroom.sh route-check <ring>`.
//   - Before a queued send, the exact target is reserved atomically with ring,
//     source digest, target, transport and attempt identity.
//   - Transport acceptance is NOT recipient input receipt: the fence stays
//     occupied until matching native/CLI input plus a same-turn terminal event
//     for that exact ring+source body appear in its stable rollout.
//     Timeout/crash/uncertain tool results remain
//     fenced and never replay. Only a definitive pre-dispatch refusal
//     releases that exact reserved attempt.
//
// Health: .watcher/heartbeat (ISO time and pid) every 60 s; .watcher/log.
// Start it only through `mailroom.sh arm-codex`, whose kernel lock makes it
// the one watcher per RING_DIR (.watcher/pid is for status). It exits
// non-zero, with a log line, when the app pipe closes.
//
// Exit codes: 0 stopped by a signal; 1 connection lost or repeated failure;
// 2 usage or preflight error; 3 another watcher is running.
'use strict';
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const crypto = require('node:crypto');
const { spawn, spawnSync } = require('node:child_process');
const readline = require('node:readline');

const ms = (name, dflt) => {
  const v = Number(process.env[name]);
  return Number.isFinite(v) && v > 0 ? v : dflt;
};
// Overridable for tests only.
const HEARTBEAT_MS = ms('AO_MR_HEARTBEAT_MS', 60000);
const HOLD_CAP_MS = ms('AO_MR_HOLD_CAP_MS', 600000);
const CALL_TIMEOUT_MS = ms('AO_MR_CALL_TIMEOUT_MS', 30000);
const RECHECK_MS = ms('AO_MR_RECHECK_MS', 5000);
const DEBOUNCE_MS = 150;
const MAX_LINE = 1 << 20;
const BUSY = /progress|running|active|started|pending/i;
const SAFE = /^[A-Za-z0-9._-]+$/;

const PYTHON = '/usr/bin/python3';
const FENCE_HELPER = path.join(__dirname, 'lib', 'mailroom-fence.py');
const MAILROOM_SH = path.join(__dirname, 'mailroom.sh');

class Unknown extends Error {}

function parseArgs(argv) {
  const a = { dir: '', server: '', self: process.env.CODEX_THREAD_ID || '' };
  for (let i = 0; i < argv.length; i++) {
    const k = argv[i], v = argv[i + 1];
    if (k === '--dir' && v) { a.dir = v; i++; }
    else if (k === '--server' && v) { a.server = v; i++; }
    else if (k === '--self-thread' && v) { a.self = v; i++; }
    else return null;
  }
  return a.dir && a.server ? a : null;
}

const args = parseArgs(process.argv.slice(2));
if (!args) {
  process.stderr.write('usage: mailroom-codex-watcher.cjs --dir RING_DIR --server SERVER_MJS [--self-thread ID]\n');
  process.exit(2);
}
const DIR = path.resolve(args.dir);
const STATE = path.join(DIR, '.watcher');
const HOLDS = path.join(STATE, 'holding');
const SENDING = path.join(STATE, 'sending');
const RELEASED = path.join(STATE, 'released');
const UNKNOWN = path.join(STATE, 'unknown');
const DELIVERED = path.join(DIR, 'delivered');
const PIDFILE = path.join(STATE, 'pid');
const CODEX_HOME = process.env.CODEX_HOME || path.join(os.homedir(), '.codex');
const SESSIONS = path.join(CODEX_HOME, 'sessions');
const STARTED = Date.now();

const iso = () => new Date().toISOString();
function log(line) {
  try { fs.appendFileSync(path.join(STATE, 'log'), `${iso()} ${line}\n`); } catch (_) { /* best effort */ }
}
function writeAtomic(file, text) {
  const tmp = `${file}.tmp.${process.pid}`;
  fs.writeFileSync(tmp, text);
  fs.renameSync(tmp, file);
}
function returnClaimed(claimed, dest) {
  try {
    fs.linkSync(claimed, dest);
    fs.unlinkSync(claimed);
    return true;
  } catch (e) {
    if (e.code === 'ENOENT') return false;
    log(`cannot return ${path.basename(claimed)}: ${e.message}`);
    return false;
  }
}

// ------------------------------------------------------------- fence & route

function runFence(subcmd, extraArgs) {
  const res = spawnSync(PYTHON, ['-I', FENCE_HELPER, subcmd, '--dir', DIR, '--codex-home', CODEX_HOME, ...extraArgs], {
    encoding: 'utf8',
    env: process.env,
    stdio: ['ignore', 'pipe', 'pipe'],
  });
  if (res.error) return { status: 1, stdout: '', stderr: res.error.message };
  return { status: res.status === null ? 1 : res.status, stdout: res.stdout || '', stderr: res.stderr || '' };
}

function handleFenceReleases(stdout) {
  for (const line of stdout.split('\n')) {
    if (!line.startsWith('RELEASED\t')) continue;
    const parts = line.split('\t');
    const target = parts[1], oldState = parts[2], ring = parts[4], aid = parts[5];
    try { fs.unlinkSync(path.join(UNKNOWN, ring)); } catch (_) { /* none */ }
    if (oldState === 'unknown') {
      log(`fence late-receipt resolved ${ring} target=${target} attempt=${aid}`);
    } else {
      log(`fence receipt released ${ring} target=${target} attempt=${aid}`);
    }
    if (aid !== 'per-ring' && !fs.existsSync(path.join(STATE, 'fence', `${target}.json`))) dropFenceWatch(target);
  }
}

function routeCheck(name) {
  const res = spawnSync('/bin/sh', [MAILROOM_SH, 'route-check', name], {
    encoding: 'utf8',
    env: process.env,
    stdio: ['ignore', 'pipe', 'pipe'],
  });
  if (res.error) return { ok: false, kind: 'hold', detail: res.error.message };
  const line = (res.stdout || '').trim().split('\n')[0] || '';
  if (res.status === 0 && line.startsWith('ALLOW')) return { ok: true, kind: 'allow', detail: line };
  if (res.status === 11 || line.startsWith('REROUTED')) return { ok: false, kind: 'rerouted', detail: line };
  return { ok: false, kind: 'hold', detail: line || (res.stderr || '').trim() || `exit-${res.status}` };
}

// ------------------------------------------------------------- MCP client

class AppTools {
  constructor(server) {
    this.nextId = 1;
    this.pending = new Map();
    this.closed = false;
    this.child = spawn(process.execPath, [server], { stdio: ['pipe', 'pipe', 'pipe'], env: process.env });
    this.child.stderr.on('data', (b) => log(`server: ${String(b).trim().slice(0, 300)}`));
    readline.createInterface({ input: this.child.stdout }).on('line', (line) => {
      let msg;
      try { msg = JSON.parse(line); } catch (_) { return; }
      const p = this.pending.get(msg.id);
      if (!p) return;
      this.pending.delete(msg.id);
      clearTimeout(p.timer);
      if (msg.error) p.reject(new Error(JSON.stringify(msg.error)));
      else p.resolve(msg.result);
    });
    this.child.on('error', (e) => this.lost(e));
    this.child.on('exit', () => this.lost(new Error('app tools server exited (app pipe closed?)')));
    this.child.stdin.on('error', (e) => this.lost(e));
  }
  lost(err) {
    if (this.closed) return;
    this.closed = true;
    for (const p of this.pending.values()) { clearTimeout(p.timer); p.reject(err); }
    this.pending.clear();
    if (this.onLost) this.onLost(err);
  }
  request(method, params) {
    if (this.closed) return Promise.reject(new Error('app tools connection closed'));
    const id = this.nextId++;
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        this.pending.delete(id);
        reject(new Unknown(`${method} timed out; outcome unknown`));
      }, CALL_TIMEOUT_MS);
      this.pending.set(id, { resolve, reject, timer });
      this.child.stdin.write(`${JSON.stringify({ jsonrpc: '2.0', id, method, params })}\n`);
    });
  }
  async initialize() {
    const r = await this.request('initialize', {
      protocolVersion: '2025-06-18', capabilities: {},
      clientInfo: { name: 'agent-operations-mailroom', version: '0.3.1' },
    });
    this.child.stdin.write(`${JSON.stringify({ jsonrpc: '2.0', method: 'notifications/initialized' })}\n`);
    return r || {};
  }
  call(name, a) {
    return this.request('tools/call', { name, arguments: a, _meta: { threadId: args.self } });
  }
  close() {
    this.closed = true;
    try { this.child.kill(); } catch (_) { /* gone */ }
  }
}

// ------------------------------------------------------------- state

let app = null;
let draining = false;
let again = false;
let debounce = null;
let recheckTimer = null;
const released = new Set();
const watching = new Map(); // ring name -> { thread, close() }: a hold tailing its target's rollout
const fenceWatching = new Map(); // thread -> { file, close() }: watching rollout for input/terminal evidence

function shutdown(code, why) {
  log(`stopping (${code}): ${why}`);
  clearTimeout(recheckTimer);
  for (const w of watching.values()) w.close();
  for (const w of fenceWatching.values()) w.close();
  try { if (fs.readFileSync(PIDFILE, 'utf8').trim() === String(process.pid)) fs.unlinkSync(PIDFILE); } catch (_) { /* none */ }
  if (app) app.close();
  process.exit(code);
}

function heartbeat() {
  try { writeAtomic(path.join(STATE, 'heartbeat'), `${iso()} ${process.pid}\n`); }
  catch (e) { log(`heartbeat failed: ${e.message}`); }
}

function waitingRings() {
  let names;
  try { names = fs.readdirSync(DIR); } catch (e) { shutdown(1, `cannot read ${DIR}: ${e.message}`); }
  return names.filter((n) => n.endsWith('.md') && !n.startsWith('.') && SAFE.test(n)
    && fs.lstatSync(path.join(DIR, n), { throwIfNoEntry: false })?.isFile()).sort();
}

function fileRing(name, tier, mode, status, step = '-', from = DIR) {
  fs.mkdirSync(DELIVERED, { recursive: true });
  const src = path.join(from, name);
  let pub = Date.now();
  try { pub = fs.statSync(src).mtimeMs; } catch (_) { /* gone below */ }
  try { fs.renameSync(src, path.join(DELIVERED, name)); }
  catch (e) { if (e.code === 'ENOENT') return false; throw e; }
  const now = new Date();
  fs.appendFileSync(path.join(DELIVERED, 'log.tsv'),
    `${now.toISOString()}\t${Math.floor(now.getTime() / 1000)}\t${name}\t${tier}\t${mode}\t${status}\t${Math.max(0, Math.round(now.getTime() - pub))}\t${step}\n`);
  dropHold(name);
  if (status === 'unknown') {
    // An alarm obligation the supervisor discharges once.
    try { fs.mkdirSync(UNKNOWN, { recursive: true }); fs.writeFileSync(path.join(UNKNOWN, name), ''); } catch (_) { /* best effort */ }
  }
  log(`filed ${name} tier=${tier} mode=${mode} status=${status} step=${step}`);
  if (app) kick();
  return true;
}

function holdSince(name) {
  try { return Number(fs.readFileSync(path.join(HOLDS, name), 'utf8').trim()) * 1000; }
  catch (_) { return 0; }
}
function dropHold(name) {
  const w = watching.get(name);
  if (w) { w.close(); watching.delete(name); }
  try { fs.unlinkSync(path.join(HOLDS, name)); } catch (_) { /* none */ }
}
function dropFenceWatch(thread) {
  const w = fenceWatching.get(thread);
  if (w) { w.close(); fenceWatching.delete(thread); }
}
function watchFence(thread) {
  const file = findRollout(thread);
  const cur = fenceWatching.get(thread);
  if (cur && cur.file === file) return;
  if (cur) { cur.close(); fenceWatching.delete(thread); }
  if (!file) return;
  let fw = null;
  const close = () => { try { if (fw) fw.close(); } catch (_) { /* closed */ } };
  try {
    fw = fs.watch(file, () => kick());
    fw.once('close', () => log(`closed queued rollout watch for ${thread}`));
    fw.on('error', () => { dropFenceWatch(thread); kick(); });
    fenceWatching.set(thread, { file, close });
  } catch (_) {
    /* recheck timer covers missing/transient rollout */
  }
}

// release NAME STEP  Leave a ring to tier 3 for good: recorded with its step
// in .watcher/released/, so a restarted watcher does not take it up again
// and the supervisor logs why.
function release(name, step) {
  released.add(name);
  dropHold(name);
  try { fs.mkdirSync(RELEASED, { recursive: true }); fs.writeFileSync(path.join(RELEASED, name), `${step}\n`); } catch (_) { /* best effort */ }
  log(`released ${name} to tier 3: ${step}`);
}

// threadState THREAD  'busy', 'idle' or 'unknown' from the target's latest
// turn status as read_thread reports it (shape not documented: unverified).
async function threadState(thread) {
  let res;
  try {
    res = await app.call('read_thread', { threadId: thread, turnLimit: 1, includeOutputs: false, maxOutputCharsPerItem: 0 });
  } catch (e) {
    if (app.closed) throw e;
    return 'unknown';
  }
  if (!res || res.isError) return 'unknown';
  let data;
  try { data = JSON.parse(((res.content || []).find((c) => c.type === 'text') || {}).text || ''); }
  catch (_) { return 'unknown'; }
  const turns = (data && (data.turns || (data.thread && data.thread.turns))) || [];
  const last = Array.isArray(turns) && turns.length ? turns[turns.length - 1] : null;
  const st = last && (typeof last.status === 'string' ? last.status : last.status && last.status.type);
  if (typeof st !== 'string') return 'unknown';
  return BUSY.test(st) ? 'busy' : 'idle';
}

// findRollout THREAD  The target's rollout file (sessions/YYYY/MM/DD/
// rollout-*-THREAD.jsonl), newest day first, read-only; null when none.
function findRollout(thread) {
  const list = (d) => { try { return fs.readdirSync(d).sort().reverse(); } catch (_) { return []; } };
  const suffix = `-${thread}.jsonl`;
  for (const y of list(SESSIONS)) {
    for (const m of list(path.join(SESSIONS, y))) {
      for (const d of list(path.join(SESSIONS, y, m))) {
        const dir = path.join(SESSIONS, y, m, d);
        const hit = list(dir).find((f) => f.startsWith('rollout-') && f.endsWith(suffix));
        if (hit) {
          const p = path.join(dir, hit);
          if (fs.lstatSync(p, { throwIfNoEntry: false })?.isFile()) return p;
        }
      }
    }
  }
  return null;
}

// tail NAME THREAD FILE  Watch FILE from its current end; each new complete
// turn-complete line ends the wait (the ring is then re-checked by a drain).
// A replaced or removed file is looked up again; none left: release.
function tail(name, thread, file) {
  let pos = fs.statSync(file).size;
  let part = '';
  let fw = null;
  let closed = false;
  const close = () => { closed = true; try { if (fw) fw.close(); } catch (_) { /* closed */ } };
  const done = (why) => {
    if (closed) return;
    close();
    watching.delete(name);
    log(`turn complete for ${thread} (${why}); checking ${name}`);
    kick();
  };
  const read = () => {
    if (closed) return;
    let st;
    try { st = fs.statSync(file); } catch (_) { return rebind(); }
    if (st.size < pos) { pos = 0; part = ''; return done('rollout truncated'); }
    if (st.size === pos) return;
    const fd = fs.openSync(file, 'r');
    try {
      const buf = Buffer.alloc(Math.min(st.size - pos, 4 * MAX_LINE));
      const n = fs.readSync(fd, buf, 0, buf.length, pos);
      pos += n;
      const lines = (part + buf.subarray(0, n).toString('utf8')).split('\n');
      part = lines.pop();
      if (part.length > MAX_LINE) part = '';
      for (const l of lines) {
        if (!l.includes('task_complete')) continue;
        let ev;
        try { ev = JSON.parse(l); } catch (_) { continue; }
        if (ev && ev.type === 'event_msg' && ev.payload && ev.payload.type === 'task_complete') return done('task_complete');
      }
    } finally { fs.closeSync(fd); }
  };
  const rebind = () => {
    if (closed) return;
    close();
    const againFile = findRollout(thread);
    if (!againFile) { watching.delete(name); release(name, 'no-rollout'); return; }
    closed = false;
    file = againFile;
    done('rollout replaced');
  };
  try {
    fw = fs.watch(file, (ev) => { if (ev === 'rename') rebind(); else read(); });
    fw.on('error', () => rebind());
  } catch (_) { release(name, 'no-rollout'); return; }
  watching.set(name, { thread, close });
}

function kick() {
  clearTimeout(debounce);
  debounce = setTimeout(drain, DEBOUNCE_MS);
}

// hold NAME THREAD STATE  Keep a queue ring until its target's next turn
// completes; the 10-minute cap counts from the first hold (kept across
// restarts) and is enforced by one timer, not a poll.
function hold(name, thread, state) {
  let since = holdSince(name);
  if (!since) {
    since = Date.now();
    fs.mkdirSync(HOLDS, { recursive: true });
    writeAtomic(path.join(HOLDS, name), `${Math.floor(since / 1000)}\n`);
    log(`holding ${name}: target ${state}`);
  }
  if (Date.now() - since >= HOLD_CAP_MS) { release(name, 'queue-cap'); return; }
  if (watching.has(name)) return;
  const file = findRollout(thread);
  if (!file) { release(name, 'no-rollout'); return; }
  tail(name, thread, file);
  const t = setTimeout(() => {
    if (watching.has(name) && fs.existsSync(path.join(DIR, name))) release(name, 'queue-cap');
  }, HOLD_CAP_MS - (Date.now() - since));
  t.unref();
}

async function canary(name) {
  let ok = false;
  try {
    const r = await app.call('read_thread', { threadId: args.self, turnLimit: 1, includeOutputs: false, maxOutputCharsPerItem: 0 });
    ok = Boolean(r && !r.isError);
  } catch (e) {
    if (app.closed) throw e;
  }
  fileRing(name, 't1-native', 'canary', ok ? 'ok' : 'failed', ok ? '-' : 'read-thread');
}

async function handle(name, heldTargets, fencedTargets) {
  const file = path.join(DIR, name);
  if (name.startsWith('echo--canary-')) { await canary(name); return false; }
  if (name.startsWith('echo--')) { fileRing(name, 'none', 'echo', 'ok'); return false; }
  const thread = name.split('--')[0];
  const mode = name.endsWith('--steer.md') ? 'steer' : 'queue';

  // If this target is already known fenced in this drain pass, wait.
  if (mode === 'queue' && fencedTargets.has(thread)) {
    watchFence(thread);
    return true;
  }

  // Fresh route/ownership/hold check before inspecting or dispatching.
  const rc0 = routeCheck(name);
  if (!rc0.ok) {
    if (rc0.kind === 'rerouted') dropHold(name);
    log(`blocked ${name} before check: ${rc0.detail}`);
    return true;
  }

  // Reconcile the target's shared per-target fence (including conservative
  // active queued adoption). Only queued handoffs wait for this slot;
  // urgent native steer retains its independent per-ring claim.
  if (mode === 'queue') {
    const rec = runFence('reconcile', ['--target', thread]);
    handleFenceReleases(rec.stdout);
    if (rec.status !== 0) {
      fencedTargets.add(thread);
      watchFence(thread);
      return true;
    }
  }

  if (mode === 'queue') {
    // FIFO per target: a later queue ring waits behind a held one.
    if (heldTargets.has(thread)) return false;
    if (watching.has(name)) { heldTargets.add(thread); return false; }
    const state = await threadState(thread);
    // Unknown counts as busy: a queue ring is sent only to a thread seen idle.
    if (state !== 'idle') {
      hold(name, thread, state);
      if (watching.has(name)) heldTargets.add(thread);
      return false;
    }
  }

  let mtime = Date.now();
  try { mtime = fs.statSync(file).mtimeMs; } catch (_) { /* taken */ }
  const caughtUp = mtime < STARTED - 1000 && !holdSince(name);

  // Claim the ring (an atomic rename) so tier 3 cannot send it too; a ring
  // someone else took is skipped.
  const claimed = path.join(SENDING, name);
  try { fs.renameSync(file, claimed); } catch (e) { if (e.code === 'ENOENT') { dropHold(name); return false; } throw e; }

  const tier = caughtUp ? 't2-bridge' : 't1-native';
  const step = caughtUp ? 'watcher-down' : '-';

  // Atomically reserve the exact target fence before sending.
  let attemptId = '';
  if (mode === 'queue') {
    const rsv = runFence('reserve', [
      '--target', thread,
      '--ring', name,
      '--ring-file', claimed,
      '--transport', tier,
    ]);
    handleFenceReleases(rsv.stdout);
    if (rsv.status !== 0) {
      returnClaimed(claimed, file);
      fencedTargets.add(thread);
      watchFence(thread);
      log(`fence blocked ${name} on reserve: ${(rsv.stdout || rsv.stderr).trim().slice(0, 200)}`);
      return true;
    }
    const rsvLine = rsv.stdout.split('\n').find((l) => l.startsWith('RESERVED\t')) || '';
    attemptId = rsvLine.split('\t')[1] || '';
    if (!attemptId) {
      returnClaimed(claimed, file);
      fencedTargets.add(thread);
      log(`fence reserve returned no attempt id for ${name}`);
      return true;
    }
  }

  // Final pre-dispatch route/hold guard at the actual send point.
  const rc2 = routeCheck(name);
  if (!rc2.ok) {
    const returned = returnClaimed(claimed, file);
    if (returned && attemptId) runFence('release-refused', ['--target', thread, '--attempt', attemptId]);
    if (rc2.kind === 'rerouted') dropHold(name);
    log(`blocked ${name} at send point: ${rc2.detail}`);
    return true;
  }

  const body = fs.readFileSync(claimed, 'utf8').replace(/\r\n/g, '\n').trim();
  let res;
  try {
    res = await app.call('send_message_to_thread', { threadId: thread, hostId: 'local', prompt: `Doorbell [${name}]: ${body}` });
  } catch (e) {
    // A timeout, a protocol error or a closed pipe may come after the app
    // took the message: record unknown on this exact attempt, keep fenced,
    // never re-send automatically (K-28).
    if (attemptId) runFence('record-outcome', ['--target', thread, '--attempt', attemptId, '--outcome', 'unknown']);
    if (attemptId) { fencedTargets.add(thread); watchFence(thread); }
    log(`send outcome unknown for ${name}: ${e.message}`);
    fileRing(name, tier, mode, 'unknown', step, SENDING);
    if (app.closed) throw e;
    return false;
  }

  if (res && typeof res === 'object' && !res.isError) {
    // Transport acceptance is NOT recipient input receipt: store accepted on
    // this exact attempt and keep the target fenced until the matching input turn completes or aborts.
    if (attemptId) runFence('record-outcome', ['--target', thread, '--attempt', attemptId, '--outcome', 'accepted']);
    if (attemptId) { fencedTargets.add(thread); watchFence(thread); }
    fileRing(name, tier, mode, 'ok', step, SENDING);
    return false;
  }

  // Uncertain tool error or malformed response: keep fenced, never replay.
  const detail = JSON.stringify(res && res.content || res || 'malformed-response').slice(0, 200);
  if (attemptId) runFence('record-outcome', ['--target', thread, '--attempt', attemptId, '--outcome', 'unknown']);
  if (attemptId) { fencedTargets.add(thread); watchFence(thread); }
  log(`send outcome uncertain for ${name}: ${detail}`);
  fileRing(name, tier, mode, 'unknown', step, SENDING);
  return false;
}

async function drain() {
  if (draining) { again = true; return; }
  draining = true;
  let needRecheck = false;
  try {
    do {
      again = false;
      for (const thread of [...fenceWatching.keys()]) {
        if (!fs.existsSync(path.join(STATE, 'fence', `${thread}.json`))) {
          dropFenceWatch(thread);
          continue;
        }
        const result = runFence('reconcile', ['--target', thread]);
        handleFenceReleases(result.stdout);
        if (result.status === 0) dropFenceWatch(thread);
        else watchFence(thread);
      }
      const heldTargets = new Set();
      const fencedTargets = new Set();
      for (const name of waitingRings()) {
        if (released.has(name)) continue;
        if (await handle(name, heldTargets, fencedTargets)) needRecheck = true;
      }
    } while (again);
  } catch (e) {
    shutdown(1, `delivery stopped: ${e.message}`);
  } finally {
    draining = false;
  }
  clearTimeout(recheckTimer);
  if (needRecheck) {
    recheckTimer = setTimeout(drain, RECHECK_MS);
    recheckTimer.unref();
  }
  // Holds whose ring is gone (filed by tier 3 meanwhile) are dropped.
  let held = [];
  try { held = fs.readdirSync(HOLDS).filter((n) => !n.includes('.tmp.')); } catch (_) { /* none */ }
  for (const n of held) if (!fs.existsSync(path.join(DIR, n))) dropHold(n);
}

async function main() {
  if (!args.self) { process.stderr.write('no CODEX_THREAD_ID: run this from the bridge chat\'s own command session\n'); process.exit(2); }
  if (!fs.statSync(DIR, { throwIfNoEntry: false })?.isDirectory()) { process.stderr.write(`not a directory: ${DIR}\n`); process.exit(2); }
  if (!fs.existsSync(args.server)) { process.stderr.write(`server not found: ${args.server}\n`); process.exit(2); }
  for (const d of [HOLDS, SENDING, DELIVERED, RELEASED]) fs.mkdirSync(d, { recursive: true });
  // Pid for status only: the kernel lock `mailroom.sh arm-codex` holds
  // through exec is what makes this the only watcher.
  writeAtomic(PIDFILE, `${process.pid}\n`);
  // Holds keep their start time across restarts (the 10-minute cap is per
  // ring, not per watcher); releases stay released while the ring waits.
  for (const f of fs.readdirSync(RELEASED)) {
    if (fs.existsSync(path.join(DIR, f))) released.add(f); else fs.unlinkSync(path.join(RELEASED, f));
  }
  for (const f of fs.readdirSync(HOLDS)) if (!fs.existsSync(path.join(DIR, f))) dropHold(f);
  // A send interrupted by a crash may have landed: transition/adopt into the
  // per-target fence and file as unknown (or ok if post-acceptance), never re-sent.
  for (const f of fs.readdirSync(SENDING)) {
    if (!f.endsWith('.md')) continue;
    const thread = f.split('--')[0];
    const mi = f.endsWith('--queue.md') ? runFence('mark-interrupted', [
      '--target', thread, '--ring', f,
      '--ring-file', path.join(SENDING, f), '--transport', 't1-native',
    ]) : { status: 0, stdout: `INTERRUPTED\t${f}\tunknown\tt1-native` };
    if (mi.status !== 0) { log(`interrupted custody retained for ${f}`); continue; }
    const parts = mi.stdout.trim().split('\t');
    const exact = parts[0] === 'INTERRUPTED' && parts[1] === f;
    const st = exact ? parts[2] : 'unknown';
    const tier = exact && ['t1-native', 't2-bridge'].includes(parts[3]) ? parts[3] : 't1-native';
    fileRing(f, tier, 'interrupted', st === 'accepted' ? 'ok' : 'unknown', 'interrupted', SENDING);
  }
  process.on('SIGTERM', () => shutdown(0, 'SIGTERM'));
  process.on('SIGINT', () => shutdown(0, 'SIGINT'));
  process.on('SIGHUP', () => shutdown(0, 'SIGHUP'));

  app = new AppTools(args.server);
  app.onLost = (e) => shutdown(1, `connection lost: ${e.message}`);
  try {
    const info = await app.initialize();
    const list = await app.request('tools/list', {});
    const tools = (list && list.tools) || [];
    const names = new Set(tools.map((t) => t.name));
    for (const t of ['send_message_to_thread', 'read_thread']) if (!names.has(t)) throw new Error(`tool ${t} missing`);
    const pre = await app.call('read_thread', { threadId: args.self, turnLimit: 1, includeOutputs: false, maxOutputCharsPerItem: 0 });
    if (!pre || pre.isError) throw new Error('read_thread preflight on the bridge chat failed');
    const shape = JSON.stringify(tools.map((t) => [t.name, t.inputSchema || null]).sort((a, b) => (a[0] < b[0] ? -1 : 1)));
    const si = info.serverInfo || {};
    const clean = (v) => String(v || 'unknown').replace(/[^A-Za-z0-9._-]/g, '-');
    writeAtomic(path.join(STATE, 'fingerprint'),
      `tools=${crypto.createHash('sha256').update(shape).digest('hex').slice(0, 12)} server=${clean(si.name)}-${clean(si.version)}\n`);
  } catch (e) {
    process.stderr.write(`preflight failed: ${e.message}\n`);
    shutdown(2, `preflight failed: ${e.message}`);
  }
  heartbeat();
  setInterval(heartbeat, HEARTBEAT_MS);
  fs.mkdirSync(path.join(STATE, 'fence'), { recursive: true });
  const fenceStateWatch = fs.watch(path.join(STATE, 'fence'), () => kick());
  fenceStateWatch.on('error', (e) => shutdown(1, `fence watch failed: ${e.message}`));
  const w = fs.watch(DIR, () => kick());
  w.on('error', (e) => shutdown(1, `watch failed: ${e.message}`));
  log(`armed pid=${process.pid} dir=${DIR}`);
  process.stdout.write(`armed: pid ${process.pid}, watching ${DIR}\n`);
  drain();
}

main().catch((e) => shutdown(1, e.stack || e.message));
