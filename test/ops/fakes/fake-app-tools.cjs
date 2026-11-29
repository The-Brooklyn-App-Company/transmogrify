// fake-app-tools.cjs - stands in for the desktop app's codex-app-tools MCP
// server in tests (stdio JSON-RPC). Never talks to an app or a model.
//
// Every tools/call is appended to $FAKE_APP_LOG as one JSON line. A thread
// is busy while the file $FAKE_APP_BUSY_DIR/<thread> exists. FAKE_APP_MODE:
//   ok (default)      every call succeeds
//   senderror         send_message_to_thread returns isError (not proof of no dispatch)
//   uncertain-error   send_message_to_thread returns uncertain timeout isError
//   nolist            tools/list lacks send_message_to_thread
//   die-on-send       exit (pipe closed) at the first send
//   hang-on-send      never answer a send (the caller times out)
//   rpcerror-on-send  answer a send with a JSON-RPC internal error
//   nostatus          read_thread answers with no turn status
// Optional test sync hooks (all off by default):
//   FAKE_APP_SEND_DELAY_MS  delay ms before answering send_message_to_thread
//   FAKE_APP_READ_MARK / FAKE_APP_READ_GO  pause non-self read_thread until GO file exists
//   FAKE_APP_SEND_MARK / FAKE_APP_SEND_GO  pause send_message_to_thread until GO file exists
'use strict';
const fs = require('node:fs');
const path = require('node:path');
const readline = require('node:readline');

const mode = process.env.FAKE_APP_MODE || 'ok';
const logf = process.env.FAKE_APP_LOG || '/dev/null';
const busyDir = process.env.FAKE_APP_BUSY_DIR || '';
const sendDelayMs = Number(process.env.FAKE_APP_SEND_DELAY_MS) || 0;
const readMark = process.env.FAKE_APP_READ_MARK || '';
const readGo = process.env.FAKE_APP_READ_GO || '';
const sendMark = process.env.FAKE_APP_SEND_MARK || '';
const sendGo = process.env.FAKE_APP_SEND_GO || '';
const reply = (id, result) => process.stdout.write(`${JSON.stringify({ jsonrpc: '2.0', id, result })}\n`);
const text = (o, isError = false) => ({ content: [{ type: 'text', text: JSON.stringify(o) }], isError });

function waitForFile(goPath, fn) {
  if (!goPath) return fn();
  const deadline = Date.now() + 3000;
  const poll = () => {
    if (fs.existsSync(goPath) || Date.now() >= deadline) return fn();
    setTimeout(poll, 25);
  };
  poll();
}

readline.createInterface({ input: process.stdin }).on('line', (line) => {
  let m;
  try { m = JSON.parse(line); } catch (_) { return; }
  if (m.id === undefined) return;
  if (m.method === 'initialize') return reply(m.id, { protocolVersion: '2025-06-18', capabilities: {}, serverInfo: { name: 'fake' } });
  if (m.method === 'tools/list') {
    const tools = [{ name: 'read_thread' }];
    if (mode !== 'nolist') tools.push({ name: 'send_message_to_thread' });
    return reply(m.id, { tools });
  }
  if (m.method !== 'tools/call') return reply(m.id, {});
  const { name, arguments: a, _meta: meta } = m.params;
  fs.appendFileSync(logf, `${JSON.stringify({ t: Date.now(), name, args: a })}\n`);
  if (name === 'read_thread') {
    const respond = () => {
      if (mode === 'nostatus') return reply(m.id, text({ thread: { id: a.threadId } }));
      const busy = busyDir && fs.existsSync(path.join(busyDir, a.threadId));
      return reply(m.id, text({ thread: { id: a.threadId }, turns: [{ id: 't1', status: busy ? 'inProgress' : 'completed' }] }));
    };
    const isSelf = meta && meta.threadId && a.threadId === meta.threadId;
    if (!isSelf && readMark && !fs.existsSync(readMark)) {
      fs.writeFileSync(readMark, `${a.threadId}\n`);
      return waitForFile(readGo, respond);
    }
    return respond();
  }
  if (name === 'send_message_to_thread') {
    const finish = () => {
      if (mode === 'die-on-send') process.exit(0);
      if (mode === 'hang-on-send') return;
      if (mode === 'rpcerror-on-send') return process.stdout.write(`${JSON.stringify({ jsonrpc: '2.0', id: m.id, error: { code: -32603, message: 'internal' } })}\n`);
      if (mode === 'senderror') return reply(m.id, text({ error: 'thread not found' }, true));
      if (mode === 'uncertain-error') return reply(m.id, text({ error: 'timeout waiting for thread' }, true));
      return reply(m.id, text({ threadId: a.threadId }));
    };
    if (sendMark && !fs.existsSync(sendMark)) {
      fs.writeFileSync(sendMark, `${a.threadId}\n`);
      return waitForFile(sendGo, finish);
    }
    if (sendDelayMs > 0) return setTimeout(finish, sendDelayMs);
    return finish();
  }
  return reply(m.id, text({ error: 'unknown tool' }, true));
});
