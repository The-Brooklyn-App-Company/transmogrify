'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const test = require('node:test');
const { spawn, resume, recover } = require('../scripts/lib/codex-adapter');
const { createParentContext } = require('../scripts/lib/dispatch');
const { exchangePreamble } = require('../scripts/lib/exchange');
const { listLanes, listOperations } = require('../scripts/lib/state');
const { verifyRecordedSeat } = require('../scripts/lib/worktree');
const { createRepoWithSeat } = require('./helpers/repo-fixture');
const { measuredReply } = require('./helpers/measured-codex');

test('Codex clone spawn keeps provenance, the unattributed preamble, and packet order at the provider boundary', async (t) => {
  const fixture = createRepoWithSeat(t);
  const parentContext = createParentContext({
    hostProvider: 'claude', hostApp: 'claude-desktop', displayName: 'Clone operator',
  }, fixture.env);
  const catalog = { data: [{
    id: 'sol', model: 'gpt-5.6-sol', displayName: 'GPT-5.6 Sol', description: 'Test model',
    hidden: false, isDefault: true,
    supportedReasoningEfforts: [{ reasoningEffort: 'low', description: 'Low' }],
    defaultReasoningEffort: 'low', serviceTiers: [], defaultServiceTier: null,
  }], nextCursor: null };
  let cwd;
  let name;
  let input;
  const calls = [];
  const result = await spawn({
    repoRoot: fixture.repoRoot, worktreesRoot: fixture.worktreesRoot,
    url: 'ws://127.0.0.1:9999', allowProtocolOnly: true,
    name: '::: clone boundary', input: 'Implement the clone packet.', parentContext,
    clientFactory(config) {
      return {
        verifiedRuntime: true,
        runtimeVersion: '0.151.0',
        userAgent: 'codex_cli_rs/0.151.0',
        runtimeIdentity: { endpoint: new URL(config.url).toString(), codexHome: '/tmp/fixture-codex', platformFamily: 'unix', platformOs: 'test' },
        async connect() { return { userAgent: 'codex_cli_rs/0.151.0' }; },
        close() {},
        async call(method, params) {
          // The compatibility gate probes the measured runtime before any mutation.
          const measured = measuredReply({ method, params });
          if (measured) {
            if (measured.error) { const error = new Error(measured.error.message); error.code = 'RPC_ERROR'; error.rpc = measured.error; throw error; }
            return measured.result;
          }
          calls.push(method);
          if (method === 'model/list') return catalog;
          if (method === 'thread/start') {
            cwd = params.cwd;
            assert.equal(fs.lstatSync(`${cwd}/.git`).isDirectory(), true);
            assert.equal(params.sandbox, 'workspace-write');
            assert.equal(params.approvalPolicy, 'never');
            assert.deepEqual(params.config, { sandbox_workspace_write: { writable_roots: [] } });
            return { cwd, thread: { id: 'clone-thread', cwd }, model: params.model, serviceTier: 'default' };
          }
          if (method === 'turn/start') {
            assert.deepEqual(params.sandboxPolicy, {
              type: 'workspaceWrite', writableRoots: [`${cwd}/.git`], networkAccess: false,
              excludeTmpdirEnvVar: false, excludeSlashTmp: false,
            });
            input = params.input[0].text;
            return { turn: {
              id: 'clone-turn', status: 'inProgress',
              items: [{ type: 'userMessage', id: 'input-item', clientId: params.clientUserMessageId,
                content: params.input }],
            } };
          }
          if (method === 'thread/name/set') { name = params.name; return {}; }
          if (method === 'thread/read') return { thread: { id: 'clone-thread', cwd, name, status: { type: 'idle' } } };
          throw new Error(`unexpected fixture method ${method}`);
        },
      };
    },
  }, fixture.env);
  assert.equal(result.ok, true);
  const [lane] = listLanes(fixture.repoRoot, fixture.env);
  assert.equal(lane.seat.kind, 'clone');
  assert.equal(verifyRecordedSeat(fixture.repoRoot, lane.seat).path, cwd);
  assert.match(input, /^╭─ Transmogrify/);
  assert.ok(input.includes(`\n\n${exchangePreamble(cwd, 'codex', fixture.env)}\n\nImplement the clone packet.`));
  assert.doesNotMatch(input, /Co-Authored-By:/);
  assert.match(input, /Add no Co-Authored-By trailer and no AI, agent or model attribution/);
  assert.equal(fs.readFileSync(result.exchange.packet, 'utf8'), 'Implement the clone packet.');
  assert.equal(calls.filter((method) => method === 'turn/start').length, 1);
});


for (const externalSeat of [undefined, 'clone', 'worktree']) {
  test(`Codex ${externalSeat ? `external ${externalSeat}` : 'managed clone'} sends exact seat-only turn params on spawn, resume, and recovery`, async (t) => {
    const { createCloneProviderFixture } = require('./helpers/clone-provider-fixture');
    const fixture = await createCloneProviderFixture(t, externalSeat);
    const sandboxPolicy = {
      type: 'workspaceWrite', writableRoots: externalSeat ? [] : [fixture.seat.gitDir], networkAccess: false,
      excludeTmpdirEnvVar: false, excludeSlashTmp: false,
    };
    assert.equal(fixture.turnRequests.length, 1);
    const spawnOperation = listOperations(fixture.repoRoot, fixture.env).find((operation) => operation.type === 'spawn');
    assert.deepEqual(fixture.turnRequests[0], {
      threadId: fixture.lane.providerId, cwd: fixture.seat.path, sandboxPolicy,
      input: [{ type: 'text', text: `${exchangePreamble(fixture.seat.path, 'codex', fixture.env)}\n\n${fixture.options.input}` }],
      clientUserMessageId: spawnOperation.operationId,
    });
    if (!externalSeat) {
      assert.equal(fixture.seat.kind, 'clone');
      assert.equal(fixture.seat.managed, true);
    } else {
      assert.equal(fixture.seat.managed, false);
      assert.equal(fixture.seat.kind, externalSeat === 'clone' ? 'clone' : undefined);
    }
    for (const [index, dispatch] of [resume, recover].entries()) {
      await fixture.finishTurn();
      const message = `Complete fixture turn ${index + 1}.`;
      const result = await dispatch({ ...fixture.options, laneId: fixture.lane.laneId,
        message,
      }, fixture.env);
      assert.equal(result.operation, index === 0 ? 'resume' : 'recover');
      assert.deepEqual(fixture.turnRequests[index + 1], {
        threadId: fixture.lane.providerId, cwd: fixture.seat.path, sandboxPolicy,
        input: [{ type: 'text', text: message }], clientUserMessageId: result.operationId,
      });
    }
    assert.equal(fixture.turnRequests.length, 3);
    // Codex adds turn roots to the thread's configured roots, so the thread itself must start and resume with none.
    assert.deepEqual(fixture.threadRequests.map((request) => request.method), ['thread/start', 'thread/resume', 'thread/resume']);
    for (const request of fixture.threadRequests) {
      assert.deepEqual(request.params.config, { sandbox_workspace_write: { writable_roots: [] } });
    }
    for (const request of fixture.turnRequests) {
      assert.deepEqual(request.sandboxPolicy, sandboxPolicy);
      if (!externalSeat) {
        assert.equal(request.sandboxPolicy.writableRoots[0], `${fixture.seat.path}/.git`);
      }
    }
  });
}

test('Codex resume and recovery of an earlier managed linked worktree send an explicit seat-only policy', async (t) => {
  const { createCloneProviderFixture } = require('./helpers/clone-provider-fixture');
  const fixture = await createCloneProviderFixture(t, 'legacy-worktree');
  assert.equal(verifyRecordedSeat(fixture.repoRoot, fixture.lane.seat).managed, true);
  for (const [index, dispatch] of [resume, recover].entries()) {
    await fixture.finishTurn();
    const message = 'Resume the legacy fixture.';
    const result = await dispatch({ ...fixture.options, laneId: fixture.lane.laneId, message }, fixture.env);
    assert.deepEqual(fixture.turnRequests[index], {
      threadId: fixture.lane.providerId, cwd: fixture.seat.path,
      sandboxPolicy: {
        type: 'workspaceWrite', writableRoots: [], networkAccess: false,
        excludeTmpdirEnvVar: false, excludeSlashTmp: false,
      },
      input: [{ type: 'text', text: message }], clientUserMessageId: result.operationId,
    });
  }
  assert.equal(fixture.turnRequests.length, 2);
  const resumes = fixture.threadRequests.filter((request) => request.method === 'thread/resume');
  assert.equal(resumes.length, 2);
  for (const request of resumes) {
    assert.deepEqual(request.params.config, { sandbox_workspace_write: { writable_roots: [] } });
  }
});
