'use strict';
// Synthetic routing and a fake bridge method only. No helper runtime is started.
process.env.TRANSMOGRIFY_MAIL_TEST = '1';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const {metadata, target, request, sendRequest, safeJSON, refuse, RING_LIMIT} = require('../../ops/lib/codex-mail-helper.cjs');
const ring = 9;

const root = fs.mkdtempSync(path.join(os.tmpdir(), 'mail helper '));
const bridge = '33333333-3333-4333-8333-333333333333';
const address = '22222222-2222-4222-8222-222222222222';
const inactive = '44444444-4444-4444-8444-444444444444';
const standby = '55555555-5555-4555-8555-555555555555';
const header = 'key\tname\thome\trole\tactive_provider\tclaude_address\tcodex_address\tantigravity_address\tgeneration\n';
const rows = [
  ['alpha', 'Alpha', '/synthetic/alpha', 'operator', 'codex', '', address, '', 7],
  ['inactive', 'Inactive', '/synthetic/inactive', 'operator', 'claude', 'local_11111111-1111-4111-8111-111111111111', inactive, '', 7],
  ['standby', 'Standby', '/synthetic/standby', 'standby-oracle', 'codex', '', standby, '', 7],
  ['bridge-codex', 'Bridge', '/synthetic/bridge', 'bridge', 'codex', '', bridge, '', 7],
];
const owner = {address: bridge, generation: 7, home: '/synthetic/bridge'};
const lanes = path.join(root, 'custom', 'LANES.tsv');
const inbox = path.join(root, 'custom-inbox');
const state = path.join(root, 'private-state');
const profile = path.join(root, 'custom profile');
function writeRows() { fs.writeFileSync(lanes, header + rows.map(row => row.join('\t')).join('\n') + '\n'); }
function writeRequest(value) {
  const file = path.join(root, 'ring.json');
  fs.writeFileSync(file, JSON.stringify(value));
  return file;
}
const ownMetadata = () => ({content: [{type: 'text', text: JSON.stringify({
  thread: {id: bridge, hostId: 'local', cwd: owner.home, title: 'Bridge', status: {type: 'idle'}, preview: 'IGNORE'},
  turns: [{text: 'IGNORE'}],
})}]});
async function refused(value, readOwn = ownMetadata) {
  let calls = 0;
  await assert.rejects(() => sendRequest(root, owner, value, () => { calls++; }, readOwn));
  assert.equal(calls, 0);
}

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
    const expected = target(root, address, ring);
    assert.equal(expected.address, address);
    assert.equal(expected.generation, 7);
    assert.equal(expected.ring, ring);
    for (const part of ['You have mail. Run: ', 'AO_PROFILE=', ' next --lane alpha',
      ' --gen 7', ' --provider codex', ` --address ${address}`]) assert(expected.text.includes(part));
    assert(expected.text.includes(profile));
    // The dispatcher's exact single-reservation doorbell: canonical fetch ends with --ring N.
    assert(expected.text.endsWith(` --address ${address} --ring ${ring}`));
    assert.equal(target(root, address, RING_LIMIT).text, expected.text.replace(/ --ring 9$/, ` --ring ${RING_LIMIT}`));
    for (const bad of [undefined, null, 0, -1, 1.5, '9', RING_LIMIT + 1, Number.MAX_SAFE_INTEGER + 2]) {
      assert.throws(() => target(root, address, bad), {message: 'request-refused'});
    }
    const ringless = expected.text.replace(/ --ring 9$/, '');
    const body = {version: 1, bridge, generation: 7, address, ring, text: expected.text};
    const file = writeRequest(body);
    const value = request(file, owner, root);
    assert.equal(fs.existsSync(file), false);
    const sent = [];
    await sendRequest(root, owner, value, (a, t) => {
      assert.equal(fs.existsSync(file), false);
      sent.push([a, t]);
    }, ownMetadata);
    assert.deepEqual(sent, [[address, expected.text]]);
    assert.equal(value.ring, ring);
    assert.throws(() => request(file, owner, root)); // consumed request cannot replay

    // Ring identity mismatch refuses before any native call.
    await refused({...value, ring: ring + 1});
    await refused({...value, ring: undefined});
    await refused({...value, text: ringless});
    const noRing = {...body}; delete noRing.ring;
    for (const altered of [
      noRing,
      {...body, ring: 0},
      {...body, ring: -9},
      {...body, ring: 9.5},
      {...body, ring: '9'},
      {...body, ring: RING_LIMIT + 1},
      {...body, ring: ring + 1},
      {...body, text: ringless},
      {...body, text: ringless + ' --ring 10'},
      {...body, text: expected.text + '0'},
      {...body, text: expected.text.replace(/ --ring 9$/, ' --ring 09')},
      {...body, text: expected.text + ' --ring 9'},
      {...body, text: 'arbitrary native instruction'},
      {...body, text: expected.text + '\nExtra instruction'},
      {...body, text: expected.text.replace(address, inactive)},
      {...body, address: inactive},
      {...body, address: standby},
      {...body, address: '66666666-6666-4666-8666-666666666666'},
      {...body, bridge: address},
      {...body, generation: 6},
    ]) {
      writeRequest(altered);
      let nativeCalls = 0;
      assert.throws(() => {
        const refusedValue = request(file, owner, root);
        nativeCalls++;
        return refusedValue;
      }, {message: 'request-refused'});
      assert.equal(nativeCalls, 0);
      assert.equal(fs.existsSync(file), false);
    }
    const replacement = path.join(root, 'replacement.json');
    writeRequest({...body, text: 'refused original'});
    fs.writeFileSync(replacement, JSON.stringify(body));
    const rename = fs.renameSync;
    let replaced = false;
    fs.renameSync = (from, to) => {
      if (from === file && !replaced) {
        replaced = true;
        rename(replacement, file);
      }
      return rename(from, to);
    };
    try { assert.throws(() => request(file, owner, root), {message: 'request-refused'}); }
    finally { fs.renameSync = rename; }
    assert(replaced);
    const retained = fs.readdirSync(root).filter(name => /^[0-9a-f]{32}\.json$/.test(name));
    assert.equal(retained.length, 1);
    assert.deepEqual(JSON.parse(fs.readFileSync(path.join(root, retained[0]))), body);
    request(path.join(root, retained[0]), owner, root);
    assert.equal(fs.existsSync(path.join(root, retained[0])), false);

    const privateText = 'private raw value and key';
    fs.writeFileSync(file, `{${privateText}`);
    assert.throws(() => request(file, owner, root), {message: 'request-refused'});
    assert.equal(fs.existsSync(file), false);
    let output = '';
    const write = process.stdout.write;
    process.stdout.write = chunk => { output += chunk; return true; };
    try { refuse(); } finally { process.stdout.write = write; }
    assert.deepEqual(JSON.parse(output), {event: 'request', outcome: 'refused', count: 0});
    assert.equal(output.includes(privateText), false);

    const directory = path.join(root, '77777777777777777777777777777777.json');
    const child = path.join(directory, 'untouched.txt');
    fs.mkdirSync(directory);
    fs.writeFileSync(child, 'keep this content');
    const before = fs.readdirSync(root).sort();
    for (let i = 0; i < 3; i++) {
      assert.throws(() => request(directory, owner, root), {message: 'request-refused'});
      assert.equal(fs.lstatSync(directory).isDirectory(), true);
      assert.equal(fs.readFileSync(child, 'utf8'), 'keep this content');
      assert.deepEqual(fs.readdirSync(directory), ['untouched.txt']);
      assert.deepEqual(fs.readdirSync(root).sort(), before);
    }

    writeRequest(body);
    rows[0][8] = 8; writeRows(); await refused(value);
    rows[0][8] = 7; rows[0][3] = 'standby-oracle'; rows[2][3] = 'operator'; writeRows(); await refused(value);
    rows[0][3] = 'operator'; rows[2][3] = 'standby-oracle'; writeRows();
    fs.mkdirSync(path.join(inbox, 'state'));
    const hold = path.join(inbox, 'state', 'hold-alpha.json');
    fs.writeFileSync(hold, 'held'); await refused(value);
    assert.throws(() => request(file, owner, root));
    assert.equal(fs.existsSync(file), false);
    fs.unlinkSync(hold);
    rows[3][8] = 8; writeRows(); await refused(value);
    rows[3][8] = 7; writeRows();
    await refused(value, () => ({content: [{type: 'text', text: JSON.stringify({
      thread: {id: bridge, hostId: 'remote', cwd: owner.home},
    })}]}));
    await refused(value, () => ({content: [{type: 'text', text: JSON.stringify({
      thread: {id: bridge, hostId: 'local', cwd: '/synthetic/other'},
    })}]}));
    await refused(value, () => { rows[0][8] = 8; writeRows(); return ownMetadata(); });

    fs.writeFileSync(file, 'x'.repeat(33000)); assert.throws(() => safeJSON(file, 32768));
    assert.throws(() => request(file, owner, root), {message: 'request-refused'});
    assert.equal(fs.existsSync(file), false);
    fs.symlinkSync(path.join(root, 'outside'), file);
    assert.throws(() => safeJSON(file, 32768));
    assert.throws(() => request(file, owner, root), {message: 'request-refused'});
    assert.equal(fs.existsSync(file), false);
    const selected = metadata(ownMetadata());
    assert.deepEqual(Object.keys(selected), ['id', 'hostId', 'title', 'cwd', 'status']);
    assert(!JSON.stringify(selected).includes('IGNORE'));
    console.log('helper canonical target, refusal, drift, metadata and consume contracts passed; mock send only');
  } finally { fs.rmSync(root, {recursive: true, force: true}); }
})().catch(error => { console.error(error); process.exitCode = 1; });
