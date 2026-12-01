'use strict';
// Codex native transport only. The caller owns route/idle gates, custody,
// receipts and retries. Tool results and uncertain failures retain their
// original form; transport acceptance never proves recipient completion.
const { spawn } = require('node:child_process');
const readline = require('node:readline');
const CAPABILITIES = Object.freeze({nativeSend: true, status: true, queue: false,
  create: false, list: false, history: false, interrupt: false});
const BUSY = /progress|running|active|started|pending/i;
class Unknown extends Error {}

class CodexClientAdapter {
  constructor({serverPath, callerThread, timeoutMs, diagnostic = () => {}}) {
    this.callerThread = callerThread;
    this.timeoutMs = timeoutMs;
    this.nextId = 1;
    this.pending = new Map();
    this.closed = false;
    this.child = spawn(process.execPath, [serverPath], { stdio: ['pipe', 'pipe', 'pipe'], env: process.env });
    this.child.stderr.on('data', (b) => diagnostic(`server: ${String(b).trim().slice(0, 300)}`));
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
  get capabilities() { return CAPABILITIES; }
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
      }, this.timeoutMs);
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
    return this.request('tools/call', { name, arguments: a, _meta: { threadId: this.callerThread } });
  }
  readThread(threadId) {
    return this.call('read_thread', { threadId, turnLimit: 1, includeOutputs: false, maxOutputCharsPerItem: 0 });
  }
  send(threadId, prompt) {
    return this.call('send_message_to_thread', { threadId, hostId: 'local', prompt });
  }
  async status(thread) {
    let res;
    try {
      res = await this.readThread(thread);
    } catch (e) {
      if (this.closed) throw e;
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

  close() {
    this.closed = true;
    try { this.child.kill(); } catch (_) { /* gone */ }
  }
}

module.exports = { CodexClientAdapter, Unknown };
