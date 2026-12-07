'use strict';
// Synthetic source/copy fixtures only. No dependency download or real installation.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { spawnSync } = require('node:child_process');
const test = require('node:test');
const ROOT = path.resolve(__dirname, '..');

function fixture(t) {
  const base = fs.mkdtempSync(path.join(os.tmpdir(), 'history-package-'));
  t.after(() => fs.rmSync(base, { recursive: true, force: true }));
  const source = path.join(base, 'source'); fs.mkdirSync(source);
  for (const name of ['scripts', 'docs', 'examples', 'ops', 'kit', 'skills', 'modules',
    'SKILL.md', 'SECURITY.md', 'CODE_OF_CONDUCT.md', 'CHANGELOG.md', 'LICENSE',
    'LICENSE-agent-operations', 'package.json', 'package-lock.json', 'README.md',
    'CONTRIBUTING.md', 'ROADMAP.md']) {
    fs.cpSync(path.join(ROOT, name), path.join(source, name), { recursive: true });
  }
  const poison = ['history/__pycache__/poison.pyc', 'corpus.jsonl', 'history.db',
    'config.toml', 'raw/manifest.json'];
  for (const name of poison) {
    const file = path.join(source, 'modules/history', name);
    fs.mkdirSync(path.dirname(file), { recursive: true });
    fs.writeFileSync(file, 'Synthetic runtime bytes; co_filename=/Users/example/fixture/source.py\n');
  }
  const home = path.join(base, 'home'); fs.mkdirSync(home);
  const env = { ...process.env, HOME: home, npm_config_userconfig: path.join(base, 'no-user-npmrc'),
    npm_config_globalconfig: path.join(base, 'no-global-npmrc') };
  return { base, source, home, env, poison };
}

test('history package omits synthetic bytecode, corpus, config and database output', (t) => {
  const f = fixture(t);
  const result = spawnSync('npm', ['--cache', path.join(f.base, 'npm-cache'), 'pack', '--dry-run',
    '--json', '--ignore-scripts', '--offline'], { cwd: f.source, env: f.env, encoding: 'utf8', timeout: 30000 });
  assert.equal(result.status, 0, result.stderr);
  const files = new Set(JSON.parse(result.stdout)[0].files.map((entry) => entry.path));
  assert(files.has('modules/history/history/cli.py'));
  assert(files.has('modules/history/templates/config.toml.example'));
  for (const name of f.poison) assert(!files.has(`modules/history/${name}`), name);
  assert(![...files].some((name) => name.includes('__pycache__') || /\.py[cod]$/.test(name)));
});

test('staged skill copy omits runtime poison without weakening source link checks', (t) => {
  const f = fixture(t);
  // An inert local fixture satisfies the installer’s existing locked-module contract.
  // It is not a downloaded dependency or proof of real runtime compatibility.
  const version = JSON.parse(fs.readFileSync(path.join(f.source, 'package-lock.json')))
    .packages['node_modules/ws'].version;
  const ws = path.join(f.source, 'node_modules/ws'); fs.mkdirSync(ws, { recursive: true });
  fs.writeFileSync(path.join(ws, 'package.json'), JSON.stringify({ name: 'ws', version, main: 'index.js' }));
  fs.writeFileSync(path.join(ws, 'index.js'), 'module.exports = { WebSocket: function SyntheticWebSocket() {} };\n');
  const result = spawnSync(process.execPath, [path.join(f.source, 'scripts/install.js'), '--target', 'codex'],
    { cwd: f.source, env: f.env, encoding: 'utf8', timeout: 30000 });
  assert.equal(result.status, 0, result.stderr);
  const installed = path.join(f.home, '.agents/skills/transmogrify/modules/history');
  assert(fs.existsSync(path.join(installed, 'history/cli.py')));
  for (const name of f.poison) assert(!fs.existsSync(path.join(installed, name)), name);
  assert(!fs.existsSync(path.join(f.home, '.continuity')));
  fs.symlinkSync(path.join(f.source, 'modules/history/history/cli.py'),
    path.join(f.source, 'modules/history/unsafe-link'));
  const refused = spawnSync(process.execPath, [path.join(f.source, 'scripts/install.js'), '--target', 'codex'],
    { cwd: f.source, env: f.env, encoding: 'utf8', timeout: 30000 });
  assert.equal(refused.status, 1);
  assert.match(refused.stderr, /packaged source entry is a symlink/);
});
