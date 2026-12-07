'use strict';
// Holder-approval envelopes in the helper. Builds its own synthetic routing, profile
// and inbox fixture unconditionally (as codex-mail-helper.test.cjs does); the gate,
// queue and native sender are injected fakes. No helper runtime or codex CLI is started.
process.env.TRANSMOGRIFY_MAIL_TEST = '1';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const {request, sendRequest, target} = require('../../ops/lib/codex-mail-helper.cjs');

const root = fs.mkdtempSync(path.join(os.tmpdir(), 'helper approval '));
const bridge = '33333333-3333-4333-8333-333333333333';
const address = '22222222-2222-4222-8222-222222222222';
const standby = '55555555-5555-4555-8555-555555555555';
const header = 'key\tname\thome\trole\tactive_provider\tclaude_address\tcodex_address\tantigravity_address\tgeneration\n';
const rows = [
  ['alpha', 'Alpha', '/synthetic/alpha', 'operator', 'codex', '', address, '', 7],
  ['standby', 'Standby', '/synthetic/standby', 'standby-oracle', 'codex', '', standby, '', 7],
  ['bridge-codex', 'Bridge', '/synthetic/bridge', 'bridge', 'codex', '', bridge, '', 9],
];
const owner = {address: bridge, generation: 9, home: '/synthetic/bridge'};
const lanes = path.join(root, 'custom', 'LANES.tsv');
const inbox = path.join(root, 'custom-inbox');
const state = path.join(root, 'private-state');
const profile = path.join(root, 'custom profile');
const text = "The owner's words (verbatim):\nYes.\nDecision date: 2026-01-05\nAction: merge\nTarget: widget#12";
const envelope = () => ({version: 2, kind: 'holder-approval', created_at: '2026-01-10T00:00:00Z',
  date: '2026-01-05', action: 'merge', target: 'widget#12', text,
  snapshot: {bridge, bridge_generation: 9, provider: 'codex', address, generation: 7, lane: 'alpha'}});
const ownMetadata = () => ({content: [{type: 'text', text: JSON.stringify({thread: {id: bridge, hostId: 'local', cwd: owner.home}})}]});
function writeRows() { fs.writeFileSync(lanes, header + rows.map(row => row.join('\t')).join('\n') + '\n'); }
function write(value) {
  const file = path.join(root, 'a'.repeat(32) + '.json');
  fs.writeFileSync(file, JSON.stringify(value), {mode: 0o600});
  return file;
}
// Counting fakes: every case asserts exactly which of gate, queue and native sender ran.
function fakes({gate = () => {}, queue = () => {}} = {}) {
  const calls = {verify: [], queue: [], native: []};
  return {calls, sender: (a, t) => { calls.native.push([a, t]); },
    hooks: {verifyApproval: (r, e) => { calls.verify.push(e); gate(r, e); },
      enqueue: (a, t) => { calls.queue.push([a, t]); return queue(a, t); }}};
}
let cases = 0;
const pass = () => { cases++; };

(async () => {
  try {
    fs.mkdirSync(path.dirname(lanes));
    fs.mkdirSync(inbox);
    fs.mkdirSync(state);
    fs.writeFileSync(profile, 'oracle_home=' + root + '\nmailroom_version=1\n');
    Object.assign(process.env, {
      AO_PROFILE: profile, AO_MAIL_LANES: lanes, AO_MAIL_INBOX: inbox,
      AO_MAIL_LEGACY_STATE: state, AO_MAIL_LEGACY_HOOKS: path.join(root, 'fixture-hooks'),
    });
    writeRows();

    // 1. Ordinary ring is unchanged: native sender once, approval gate and queue never.
    {
      const expected = target(root, address, 4);
      const file = write({version: 1, bridge, generation: 9, address, ring: 4, text: expected.text});
      const value = request(file, owner, root);
      const f = fakes();
      assert.equal(await sendRequest(root, owner, value, f.sender, ownMetadata, f.hooks), 'native');
      assert.deepEqual(f.calls, {verify: [], queue: [], native: [[address, expected.text]]});
      pass();
    }

    // 2. One-shot: a qualifying envelope is consumed before any send is attempted.
    const file = write(envelope());
    const value = request(file, owner, root);
    assert.equal(fs.existsSync(file), false);
    assert.deepEqual([value.kind, value.address, value.text], ['holder-approval', address, text]);
    assert.throws(() => request(file, owner, root)); // consumed: no replay
    pass();

    // 3. Malformed or wrong-bridge envelopes are consumed and refused, never replayed.
    for (const bad of [{...envelope(), extra: 1},
      {...envelope(), snapshot: {...envelope().snapshot, bridge: address}},
      {...envelope(), snapshot: {...envelope().snapshot, bridge_generation: 8}},
      {...envelope(), snapshot: {...envelope().snapshot, provider: 'claude'}},
      {...envelope(), snapshot: {...envelope().snapshot, address: 'not-a-uuid'}},
      {...envelope(), text: ''},
      {...envelope(), text: text + '\0'}]) {
      const f = write(bad);
      assert.throws(() => request(f, owner, root), {message: 'request-refused'});
      assert.equal(fs.existsSync(f), false);
      pass();
    }

    // 4. Gate refusal stops before the queue; nothing native.
    {
      const f = fakes({gate: () => { throw Error('approval-refused'); }});
      await assert.rejects(() => sendRequest(root, owner, value, f.sender, ownMetadata, f.hooks), /approval-refused/);
      assert.equal(f.calls.verify.length, 1);
      assert.deepEqual([f.calls.queue, f.calls.native], [[], []]);
      pass();
    }

    // 5. Exactly one queue call with the exact body and the snapshot address; never the native sender.
    {
      const f = fakes();
      assert.equal(await sendRequest(root, owner, value, f.sender, ownMetadata, f.hooks), 'queue');
      assert.deepEqual(f.calls.verify, [value.envelope]);
      assert.deepEqual(f.calls.queue, [[address, text]]);
      assert.deepEqual(f.calls.native, []);
      pass();
    }

    // 6. A queue outcome that is unknown is reported, not retried, and the envelope is already gone.
    {
      const unknown = Object.assign(Error('queue-unknown'), {kind: 'queue-unknown'});
      const f = fakes({queue: () => { throw unknown; }});
      await assert.rejects(() => sendRequest(root, owner, value, f.sender, ownMetadata, f.hooks), /queue-unknown/);
      assert.equal(f.calls.queue.length, 1);
      assert.deepEqual(f.calls.native, []);
      assert.equal(fs.existsSync(file), false);
      pass();
    }

    // 7. Wrong bridge identity or a moved bridge refuses before the gate or queue.
    for (const readOwn of [
      () => ({content: [{type: 'text', text: JSON.stringify({thread: {id: bridge, hostId: 'remote', cwd: owner.home}})}]}),
      () => ({content: [{type: 'text', text: JSON.stringify({thread: {id: bridge, hostId: 'local', cwd: '/synthetic/other'}})}]}),
      () => ({content: [{type: 'text', text: JSON.stringify({thread: {id: address, hostId: 'local', cwd: owner.home}})}]}),
    ]) {
      const f = fakes();
      await assert.rejects(() => sendRequest(root, owner, value, f.sender, readOwn, f.hooks));
      assert.deepEqual(f.calls, {verify: [], queue: [], native: []});
      pass();
    }
    {
      rows[2][8] = 10; writeRows();
      const f = fakes();
      await assert.rejects(() => sendRequest(root, owner, value, f.sender, ownMetadata, f.hooks), /bridge-moved/);
      assert.deepEqual(f.calls, {verify: [], queue: [], native: []});
      rows[2][8] = 9; writeRows();
      pass();
    }
    {
      const f = fakes();
      await assert.rejects(() => sendRequest(root, {...owner, address}, value, f.sender,
        () => ({content: [{type: 'text', text: JSON.stringify({thread: {id: address, hostId: 'local', cwd: owner.home}})}]}),
        f.hooks), /bridge-moved/);
      assert.deepEqual(f.calls, {verify: [], queue: [], native: []});
      pass();
    }

    console.log(`helper holder-approval: ${cases} cases passed; synthetic routing, injected gate/queue/sender only`);
  } finally { fs.rmSync(root, {recursive: true, force: true}); }
})().catch(error => { console.error(error); process.exitCode = 1; });
