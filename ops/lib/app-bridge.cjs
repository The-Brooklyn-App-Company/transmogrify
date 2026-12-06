'use strict';
// Minimal JSON-RPC (MCP stdio) client for ChatGPT's bundled codex-app-tools server.
// The server reaches the app over the socket named in CODEX_APP_TOOLS_PIPE_PATH, inherited from the launching
// exec_command session's environment. Nothing here stores, prints or logs that path.
const fs = require('node:fs');
const path = require('node:path');
const {spawn} = require('node:child_process');
const readline = require('node:readline');
const {EventEmitter} = require('node:events');

const DEFAULT_SERVER = process.env.AO_MAIL_CODEX_SERVER || '';
const PIPE_ERROR = /pipe closed|EPIPE|ECONNRESET|ECONNREFUSED|ENOENT|ENOTCONN|socket|Connection closed/i;
const PRE_DISPATCH = new Set([-32700, -32600, -32601, -32602]); // rejected before the app sees the call

// kind: 'explicit'  = the app (or the server, before dispatch) said no: not delivered.
//       'ambiguous' = request written but no trustworthy answer (timeout, internal error): never resend.
//       'pipe'      = the native app pipe is gone: fatal, and ambiguous for any send in flight.
class BridgeError extends Error {
  constructor(kind, message) { super(message); this.kind = kind; }
}

class AppBridge extends EventEmitter {
  constructor({serverPath = DEFAULT_SERVER, nodePath = process.execPath, env = process.env,
    callerThread, timeoutMs = 30000} = {}) {
    super();
    if (!callerThread) throw new Error('AppBridge needs callerThread');
    Object.assign(this, {serverPath, nodePath, env, callerThread, timeoutMs});
    this.nextId = 1; this.pending = new Map(); this.closed = false; this.child = null;
    this.exited = Promise.resolve(); this.pipeWatch = null;
  }

  // The bundled server's pipe client does not exit when the app's socket goes away while idle, so watch the
  // socket's directory and stop if the socket is removed or replaced (app quit/restart).
  watchPipe() {
    const pipe = (this.env.CODEX_APP_TOOLS_PIPE_PATH || '').trim();
    if (!pipe) throw new Error('CODEX_APP_TOOLS_PIPE_PATH is not set');
    const st = fs.lstatSync(pipe); // throws if missing
    if (!st.isSocket()) throw new Error('CODEX_APP_TOOLS_PIPE_PATH is not a socket');
    const base = path.basename(pipe);
    const check = () => {
      let now = null;
      try { now = fs.lstatSync(pipe); } catch {}
      if (!now || !now.isSocket() || now.ino !== st.ino || now.dev !== st.dev) this.lost('native app pipe removed or replaced');
    };
    this.pipeWatch = fs.watch(path.dirname(pipe), {persistent: true}, (ev, name) => { if (name == null || String(name) === base) check(); });
    this.pipeWatch.on('error', e => this.lost(`native app pipe watch error (${e.code || e.message})`));
  }

  spawn() {
    const child = spawn(this.nodePath, [this.serverPath], {stdio: ['pipe', 'pipe', 'pipe'], env: this.env});
    this.child = child;
    // Settles on exit, or on a spawn error (no 'exit' ever comes then).
    this.exited = new Promise(resolve => {
      child.once('exit', (code, signal) => resolve({code, signal}));
      child.once('error', () => { if (child.pid === undefined) resolve({code: null, signal: null}); });
    });
    this.stderrTail = '';
    child.stderr.on('data', b => { this.stderrTail = (this.stderrTail + b.toString('utf8')).slice(-500); });
    child.stdin.on('error', e => this.lost(`app bridge stdin error: ${e.code || e.message}`));
    this.lines = readline.createInterface({input: child.stdout});
    this.lines.on('line', line => this.onLine(line));
    child.on('error', e => this.lost(`app bridge spawn error: ${e.code || e.message}`));
    child.on('exit', (code, signal) => this.lost(`app bridge exited (code ${code}, signal ${signal})`));
    this.exitHook = () => { try { child.kill('SIGKILL'); } catch {} }; // a crash of this process must not orphan it
    process.once('exit', this.exitHook);
  }

  onLine(line) {
    let msg;
    try { msg = JSON.parse(line); } catch { return; }
    if (msg === null || typeof msg !== 'object' || !('id' in msg)) return;
    const p = this.pending.get(msg.id);
    if (!p) return; // late answer to a timed-out request: already recorded as ambiguous
    this.pending.delete(msg.id); clearTimeout(p.timer);
    if (!msg.error) return p.resolve(msg.result);
    const text = `rpc error ${JSON.stringify(msg.error).slice(0, 300)}`;
    const m = String(msg.error.message || '');
    if (PIPE_ERROR.test(m)) { p.reject(new BridgeError('pipe', text)); this.lost(`native app pipe: ${m.slice(0, 120)}`); }
    else p.reject(new BridgeError(PRE_DISPATCH.has(msg.error.code) ? 'explicit' : 'ambiguous', text));
  }

  lost(reason) {
    if (this.closed) return;
    this.closed = true;
    for (const p of this.pending.values()) { clearTimeout(p.timer); p.reject(new BridgeError('pipe', reason)); }
    this.pending.clear();
    this.emit('close', reason);
  }

  write(obj) { this.child.stdin.write(JSON.stringify(obj) + '\n'); }

  request(method, params) {
    if (this.closed) return Promise.reject(new BridgeError('explicit', 'app bridge is closed; request not sent'));
    const id = this.nextId++;
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        this.pending.delete(id);
        reject(new BridgeError('ambiguous', `timed out after ${this.timeoutMs} ms; outcome unknown`));
      }, this.timeoutMs);
      this.pending.set(id, {resolve, reject, timer});
      this.write({jsonrpc: '2.0', id, method, params});
    });
  }

  async call(name, args) {
    const result = await this.request('tools/call', {name, arguments: args, _meta: {threadId: this.callerThread}});
    if (!result || result.isError || !Array.isArray(result.content)) {
      throw new BridgeError('explicit', `${name} returned isError: ${JSON.stringify(result && result.content).slice(0, 300)}`);
    }
    return result;
  }

  // Pipe socket present -> spawn -> initialize -> tools/list (both tools, schema) -> read_thread on the caller.
  async start() {
    this.watchPipe();
    this.spawn();
    await this.request('initialize', {protocolVersion: '2025-06-18', capabilities: {},
      clientInfo: {name: 'codex-doorbell-watcher', version: '2.0.0'}});
    this.write({jsonrpc: '2.0', method: 'notifications/initialized'});
    const list = await this.request('tools/list', {});
    const tools = Array.isArray(list && list.tools) ? list.tools : [];
    const send = tools.find(t => t.name === 'send_message_to_thread');
    if (!send) throw new Error('send_message_to_thread missing from tools/list');
    if (!tools.some(t => t.name === 'read_thread')) throw new Error('read_thread missing from tools/list');
    const props = Object.keys((send.inputSchema && send.inputSchema.properties) || {});
    for (const k of ['threadId', 'prompt']) if (!props.includes(k)) throw new Error(`send_message_to_thread schema lacks ${k}`);
    await this.readThread(this.callerThread);
    return {sendSchemaKeys: props};
  }

  readThread(threadId) {
    return this.call('read_thread', {threadId, hostId: 'local', includeTurns: false, includeOutputs: false, maxOutputCharsPerItem: 0});
  }

  // Native send. No mode argument: the exposed schema has none, and none is invented here.
  async send(threadId, prompt) {
    await this.call('send_message_to_thread', {threadId, hostId: 'local', prompt});
    return {ok: true};
  }

  // Stops the server and waits for it (SIGKILL after graceMs). Safe to call more than once, and before start.
  async close(graceMs = 2000) {
    this.closed = true;
    for (const p of this.pending.values()) { clearTimeout(p.timer); p.reject(new BridgeError('ambiguous', 'bridge closing')); }
    this.pending.clear();
    if (this.pipeWatch) { try { this.pipeWatch.close(); } catch {} this.pipeWatch = null; }
    const child = this.child;
    if (!child) return;
    if (this.lines) this.lines.close();
    if (child.pid !== undefined && child.exitCode === null && child.signalCode === null) {
      try { child.stdin.end(); } catch {}
      try { child.kill('SIGTERM'); } catch {}
      const t = setTimeout(() => { try { child.kill('SIGKILL'); } catch {} }, graceMs);
      await this.exited;
      clearTimeout(t);
    } else await this.exited;
    process.removeListener('exit', this.exitHook);
  }
}

module.exports = {AppBridge, BridgeError, DEFAULT_SERVER};
