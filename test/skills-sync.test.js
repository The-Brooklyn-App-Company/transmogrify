'use strict';

// Public contract tests for ops/skills-sync.py: runs the real Python script in
// isolated temporary directories and fixture HOME folders (never touching the
// host's real HOME or any live skill root).

const assert = require('node:assert/strict');
const { spawnSync } = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const test = require('node:test');

const REPO_ROOT = path.resolve(__dirname, '..');
const SCRIPT = path.join(REPO_ROOT, 'ops', 'skills-sync.py');
const TEMPLATE = path.join(REPO_ROOT, 'ops', 'templates', 'skills', 'MANIFEST.tsv');
// Test-only interpreter override (e.g. to exercise other installed Python 3 versions);
// production interpreter selection is unchanged and the default stays /usr/bin/python3.
const PYTHON = process.env.SKILLS_SYNC_TEST_PYTHON || '/usr/bin/python3';
if (!path.isAbsolute(PYTHON)) {
  throw new Error(`SKILLS_SYNC_TEST_PYTHON must be an absolute path, got ${JSON.stringify(PYTHON)}`);
}

function makeTempDir(t, prefix = 'skills-sync-') {
  const dir = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), prefix)));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  return dir;
}

function writeFile(filePath, content) {
  fs.mkdirSync(path.dirname(filePath), { recursive: true });
  fs.writeFileSync(filePath, content, 'utf8');
}

function createSkill(dir, name, body = 'Example skill body.\n', extraFiles = {}) {
  const skillDir = path.join(dir, name);
  writeFile(
    path.join(skillDir, 'SKILL.md'),
    `---\nname: ${name}\ndescription: Synthetic fixture skill.\n---\n\n${body}`,
  );
  for (const [rel, content] of Object.entries(extraFiles)) {
    writeFile(path.join(skillDir, rel), content);
  }
  return skillDir;
}

function writeManifest(filePath, rows) {
  const header = 'kind\tname\tpath\tuse\towner\tnote';
  writeFile(filePath, [header, ...rows].join('\n') + '\n');
  return filePath;
}

function runSync(args, { home, cwd = REPO_ROOT, python = PYTHON } = {}) {
  const env = { ...process.env };
  if (home) {
    env.HOME = home;
  }
  const result = spawnSync(python, ['-I', SCRIPT, ...args], {
    cwd,
    env,
    encoding: 'utf8',
    timeout: 15000,
  });
  assert.equal(result.error, undefined, `spawn failed: ${result.error}`);
  return {
    code: result.status,
    stdout: result.stdout,
    stderr: result.stderr,
  };
}

function findBackupLeaf(backupRoot, rootId, skillName) {
  const stamps = fs.readdirSync(backupRoot);
  assert.equal(stamps.length, 1, `expected one backup stamp in ${backupRoot}`);
  return path.join(backupRoot, stamps[0], rootId, skillName);
}

test('missing or invalid manifest, provider, root, or backup-dir refuses with exit 2 and no writes', (t) => {
  const base = makeTempDir(t);
  const home = path.join(base, 'home');
  fs.mkdirSync(home, { recursive: true });

  // Missing --manifest flag
  const noManifest = runSync(['check'], { home });
  assert.equal(noManifest.code, 2);

  // Non-existent manifest path
  const missingManifest = runSync(['--manifest', path.join(base, 'nope.tsv'), 'install'], { home });
  assert.equal(missingManifest.code, 2);
  assert.match(missingManifest.stderr, /manifest unreadable/);

  // Bad column count
  const badCols = writeFile(path.join(base, 'bad-cols.tsv'), 'root\tonly-two\n') || path.join(base, 'bad-cols.tsv');
  assert.equal(runSync(['--manifest', badCols, 'check'], { home }).code, 2);

  // Unknown root reference on skill row
  const badRootRef = writeManifest(path.join(base, 'bad-root-ref.tsv'), [
    'root\tclaude-skills\t~/.claude/skills\tclaude\towner\tnote',
    'skill\talpha\t./alpha\tmissing-root\towner\tnote',
  ]);
  const badRootRes = runSync(['--manifest', badRootRef, 'install'], { home });
  assert.equal(badRootRes.code, 2);
  assert.match(badRootRes.stderr, /unknown root/);
  assert.equal(fs.existsSync(path.join(home, '.claude')), false);

  // Glob root referenced by skill install
  const globSkill = writeManifest(path.join(base, 'glob-skill.tsv'), [
    'root\twork-skills\t~/workspaces/*/skills\tclaude\towner\tnote',
    'skill\talpha\t./alpha\twork-skills\towner\tnote',
  ]);
  const globRes = runSync(['--manifest', globSkill, 'install'], { home });
  assert.equal(globRes.code, 2);
  assert.match(globRes.stderr, /concrete root/);

  // Bad provider syntax in manifest
  const badProviderRow = writeManifest(path.join(base, 'bad-provider-row.tsv'), [
    'root\tclaude-skills\t~/.claude/skills\tBad/Provider\towner\tnote',
  ]);
  const badProviderRowRes = runSync(['--manifest', badProviderRow, 'check'], { home });
  assert.equal(badProviderRowRes.code, 2);
  assert.match(badProviderRowRes.stderr, /bad provider/);

  // Duplicate skill rows and no-root manifests refuse
  const noRoots = writeManifest(path.join(base, 'no-roots.tsv'), [
    '# comments only',
  ]);
  assert.equal(runSync(['--manifest', noRoots, 'check'], { home }).code, 2);
  const dupSkills = writeManifest(path.join(base, 'dup-skills.tsv'), [
    'root\tclaude-skills\t~/.claude/skills\tclaude\towner\tnote',
    'skill\talpha\t./alpha\tclaude-skills\towner\tnote',
    'skill\talpha\t./alpha\tclaude-skills\towner\tnote',
  ]);
  assert.equal(runSync(['--manifest', dupSkills, 'check'], { home }).code, 2);

  // Valid manifest for CLI-level refusals
  createSkill(base, 'alpha');
  const valid = writeManifest(path.join(base, 'valid.tsv'), [
    'root\tclaude-skills\t~/.claude/skills\tclaude\towner\tnote',
    'skill\talpha\t./alpha\tclaude-skills\towner\tnote',
  ]);

  // Unknown --provider refuses without writes
  const unknownProvider = runSync(['--manifest', valid, 'install', '--provider', 'unknown-client'], { home });
  assert.equal(unknownProvider.code, 2);
  assert.match(unknownProvider.stderr, /unknown provider/);
  assert.equal(fs.existsSync(path.join(home, '.claude')), false);

  // --dry-run is refused for non-install commands
  const badDryRun = runSync(['--manifest', valid, 'check', '--dry-run'], { home });
  assert.equal(badDryRun.code, 2);
  assert.match(badDryRun.stderr, /--dry-run is only valid with install/);

  // --backup-dir inside a configured root refuses without writes
  const insideRoot = path.join(home, '.claude', 'skills', 'backups');
  const badBackup = runSync(['--manifest', valid, 'install', '--backup-dir', insideRoot], { home });
  assert.equal(badBackup.code, 2);
  assert.match(badBackup.stderr, /invalid backup directory/);
  assert.equal(fs.existsSync(path.join(home, '.claude')), false);

  // --backup-dir equal to a configured root refuses without writes
  const equalRoot = runSync(['--manifest', valid, 'install', '--backup-dir', path.join(home, '.claude', 'skills')], { home });
  assert.equal(equalRoot.code, 2);
  assert.match(equalRoot.stderr, /invalid backup directory/);

  // --backup-dir pointing to an existing regular file refuses
  const fileBackup = path.join(base, 'not-a-dir');
  writeFile(fileBackup, 'plain file\n');
  const fileBackupRes = runSync(['--manifest', valid, 'install', '--backup-dir', fileBackup], { home });
  assert.equal(fileBackupRes.code, 2);
  assert.match(fileBackupRes.stderr, /not a directory/);
});

test('relative canonical resolution, ~ expansion, dry-run, symlink install, rerun, and inventory', (t) => {
  const base = makeTempDir(t);
  const home = path.join(base, 'home');
  const otherCwd = path.join(base, 'elsewhere');
  fs.mkdirSync(home, { recursive: true });
  fs.mkdirSync(otherCwd, { recursive: true });

  const canonicalAlpha = createSkill(path.join(base, 'catalog'), 'alpha', 'Alpha instructions.\n');
  const manifestPath = writeManifest(path.join(base, 'registry', 'MANIFEST.tsv'), [
    'root\tclaude-skills\t~/.claude/skills\tclaude\towner\tHome tilde root',
    'root\tcodex-skills\t../roots/codex\tcodex\towner\tManifest-relative root',
    'skill\talpha\t../catalog/alpha\tclaude-skills,codex-skills\towner\tRelative canonical path',
  ]);

  // Initial check detects both missing installs from an unrelated cwd
  const initialCheck = runSync(['--manifest', manifestPath, 'check'], { home, cwd: otherCwd });
  assert.equal(initialCheck.code, 1);
  assert.match(initialCheck.stdout, /FAIL alpha: not installed in claude-skills/);
  assert.match(initialCheck.stdout, /FAIL alpha: not installed in codex-skills/);

  // Dry-run previews both links and writes nothing
  const dry = runSync(['--manifest', manifestPath, 'install', '--dry-run'], { home, cwd: otherCwd });
  assert.equal(dry.code, 0);
  assert.match(dry.stdout, /would link .*\.claude\/skills\/alpha -> /);
  assert.match(dry.stdout, /would link .*roots\/codex\/alpha -> /);
  assert.equal(fs.existsSync(path.join(home, '.claude')), false);
  assert.equal(fs.existsSync(path.join(base, 'roots')), false);

  // Real install creates both symlinks and passes post-install check
  const installed = runSync(['--manifest', manifestPath, 'install'], { home, cwd: otherCwd });
  assert.equal(installed.code, 0);
  assert.match(installed.stdout, /skills: 2 installs verified for all providers; 0 drift, 0 warnings/);

  const claudeLink = path.join(home, '.claude', 'skills', 'alpha');
  const codexLink = path.join(base, 'roots', 'codex', 'alpha');
  assert.equal(fs.lstatSync(claudeLink).isSymbolicLink(), true);
  assert.equal(fs.lstatSync(codexLink).isSymbolicLink(), true);
  assert.equal(fs.realpathSync(claudeLink), fs.realpathSync(canonicalAlpha));
  assert.equal(fs.realpathSync(codexLink), fs.realpathSync(canonicalAlpha));

  // Idempotent rerun does nothing and verifies clean
  const rerun = runSync(['--manifest', manifestPath, 'install'], { home, cwd: otherCwd });
  assert.equal(rerun.code, 0);
  assert.match(rerun.stdout, /skills: nothing to install/);
  assert.match(rerun.stdout, /skills: 2 installs verified for all providers; 0 drift, 0 warnings/);

  // Inventory reports root symlinks and canonical hash
  const inv = runSync(['--manifest', manifestPath, 'inventory'], { home, cwd: otherCwd });
  assert.equal(inv.code, 0);
  const lines = inv.stdout.trim().split('\n');
  const claudeLine = lines.find((line) => line.startsWith('claude-skills\t'));
  const canonicalLine = lines.find((line) => line.startsWith('canonical\talpha\t'));
  assert.ok(claudeLine, 'inventory includes claude-skills entry');
  assert.ok(canonicalLine, 'inventory includes canonical alpha entry');
  const linkHash = claudeLine.split('\t')[3];
  const canonicalHash = canonicalLine.split('\t')[3];
  assert.match(canonicalHash, /^[0-9a-f]{12}$/);
  assert.equal(linkHash, canonicalHash);
});

test('byte-identical real copy requires outside-catalog --backup-dir and is preserved when replaced', (t) => {
  const base = makeTempDir(t);
  const home = path.join(base, 'home');
  const backupDir = path.join(base, 'backups');
  fs.mkdirSync(home, { recursive: true });

  const extra = { 'notes/ref.txt': 'Reference text.\n' };
  const canonical = createSkill(path.join(base, 'skills'), 'alpha', 'Exact content.\n', extra);
  const destRoot = path.join(home, '.claude', 'skills');
  const identicalCopy = createSkill(destRoot, 'alpha', 'Exact content.\n', extra);

  const manifestPath = writeManifest(path.join(base, 'MANIFEST.tsv'), [
    'root\tclaude-skills\t~/.claude/skills\tclaude\towner\tPersonal skills',
    'skill\talpha\t./skills/alpha\tclaude-skills\towner\tCanonical skill',
  ]);

  // Check flags identical real copy
  const checked = runSync(['--manifest', manifestPath, 'check'], { home });
  assert.equal(checked.code, 1);
  assert.match(checked.stdout, /holds a real copy \(identical; run install with --backup-dir\)/);

  // Install without --backup-dir refuses and preserves real copy untouched
  const noBackup = runSync(['--manifest', manifestPath, 'install'], { home });
  assert.equal(noBackup.code, 1);
  assert.match(noBackup.stdout, /REFUSED alpha: identical real copy/);
  assert.equal(fs.lstatSync(identicalCopy).isSymbolicLink(), false);
  assert.equal(fs.lstatSync(identicalCopy).isDirectory(), true);

  // Dry-run with --backup-dir previews move + link without writing
  const dry = runSync(['--manifest', manifestPath, 'install', '--dry-run', '--backup-dir', backupDir], { home });
  assert.equal(dry.code, 0);
  assert.match(dry.stdout, /would move identical copy /);
  assert.match(dry.stdout, /would link /);
  assert.equal(fs.existsSync(backupDir), false);
  assert.equal(fs.lstatSync(identicalCopy).isSymbolicLink(), false);

  // Install with --backup-dir moves identical copy to backup and links canonical
  const applied = runSync(['--manifest', manifestPath, 'install', '--backup-dir', backupDir], { home });
  assert.equal(applied.code, 0);
  assert.match(applied.stdout, /move identical copy /);
  assert.match(applied.stdout, /skills: 1 installs verified for all providers; 0 drift, 0 warnings/);

  assert.equal(fs.lstatSync(identicalCopy).isSymbolicLink(), true);
  assert.equal(fs.realpathSync(identicalCopy), fs.realpathSync(canonical));

  const preserved = findBackupLeaf(backupDir, 'claude-skills', 'alpha');
  assert.equal(
    fs.readFileSync(path.join(preserved, 'SKILL.md'), 'utf8'),
    fs.readFileSync(path.join(canonical, 'SKILL.md'), 'utf8'),
  );
  assert.equal(fs.readFileSync(path.join(preserved, 'notes', 'ref.txt'), 'utf8'), 'Reference text.\n');
});

test('divergent folders, extra files, foreign links, broken links, and regular files stay untouched', (t) => {
  const base = makeTempDir(t);
  const home = path.join(base, 'home');
  const backupDir = path.join(base, 'backups');
  const destRoot = path.join(home, '.claude', 'skills');
  fs.mkdirSync(destRoot, { recursive: true });

  createSkill(path.join(base, 'skills'), 'divergent', 'Canonical text.\n');
  createSkill(path.join(base, 'skills'), 'extra-file', 'Canonical text.\n');
  createSkill(path.join(base, 'skills'), 'foreign-link', 'Canonical text.\n');
  createSkill(path.join(base, 'skills'), 'broken-link', 'Canonical text.\n');
  createSkill(path.join(base, 'skills'), 'plain-file', 'Canonical text.\n');

  const divergentDest = createSkill(destRoot, 'divergent', 'Local edit that must not be lost.\n');
  const extraFileDest = createSkill(destRoot, 'extra-file', 'Canonical text.\n', { 'extra.txt': 'local note\n' });
  const foreignTarget = createSkill(path.join(base, 'other'), 'foreign-target', 'External target.\n');
  const foreignDest = path.join(destRoot, 'foreign-link');
  fs.symlinkSync(foreignTarget, foreignDest);
  const brokenTarget = path.join(base, 'missing-target');
  const brokenDest = path.join(destRoot, 'broken-link');
  fs.symlinkSync(brokenTarget, brokenDest);
  const fileDest = path.join(destRoot, 'plain-file');
  writeFile(fileDest, 'keep me intact\n');

  const manifestPath = writeManifest(path.join(base, 'MANIFEST.tsv'), [
    'root\tclaude-skills\t~/.claude/skills\tclaude\towner\tPersonal skills',
    'skill\tdivergent\t./skills/divergent\tclaude-skills\towner\tnote',
    'skill\textra-file\t./skills/extra-file\tclaude-skills\towner\tnote',
    'skill\tforeign-link\t./skills/foreign-link\tclaude-skills\towner\tnote',
    'skill\tbroken-link\t./skills/broken-link\tclaude-skills\towner\tnote',
    'skill\tplain-file\t./skills/plain-file\tclaude-skills\towner\tnote',
  ]);

  const res = runSync(['--manifest', manifestPath, 'install', '--backup-dir', backupDir], { home });
  assert.equal(res.code, 1);
  assert.match(res.stdout, /REFUSED divergent: divergent real copy/);
  assert.match(res.stdout, /REFUSED extra-file: divergent real copy/);
  assert.match(res.stdout, /REFUSED foreign-link: foreign link/);
  assert.match(res.stdout, /REFUSED broken-link: broken link/);
  assert.match(res.stdout, /REFUSED plain-file: a file sits at/);

  // Nothing was modified, unlinked, or backed up
  assert.equal(fs.existsSync(backupDir), false);
  assert.equal(fs.lstatSync(divergentDest).isDirectory(), true);
  assert.match(fs.readFileSync(path.join(divergentDest, 'SKILL.md'), 'utf8'), /Local edit that must not be lost/);
  assert.equal(fs.readFileSync(path.join(extraFileDest, 'extra.txt'), 'utf8'), 'local note\n');
  assert.equal(fs.readlinkSync(foreignDest), foreignTarget);
  assert.equal(fs.readlinkSync(brokenDest), brokenTarget);
  assert.equal(fs.readFileSync(fileDest, 'utf8'), 'keep me intact\n');

  // Check also reports all five as drift
  const checked = runSync(['--manifest', manifestPath, 'check'], { home });
  assert.equal(checked.code, 1);
  assert.match(checked.stdout, /FAIL divergent: claude-skills holds a divergent real copy/);
  assert.match(checked.stdout, /FAIL extra-file: claude-skills holds a divergent real copy/);
  assert.match(checked.stdout, /FAIL foreign-link: claude-skills links elsewhere/);
  assert.match(checked.stdout, /FAIL broken-link: claude-skills holds a broken link/);
  assert.match(checked.stdout, /FAIL plain-file: claude-skills holds a divergent file copy/);
});

test('ignored entries, stray detection, external bundle version warnings, and external non-copying', (t) => {
  const base = makeTempDir(t);
  const home = path.join(base, 'home');
  const claudeRoot = path.join(home, '.claude', 'skills');
  const codexRoot = path.join(home, '.agents', 'skills');
  const wsRoot = path.join(home, 'workspaces', 'demo', 'skills');
  fs.mkdirSync(claudeRoot, { recursive: true });
  fs.mkdirSync(codexRoot, { recursive: true });
  fs.mkdirSync(wsRoot, { recursive: true });

  // External source checkout at 2.1.0, installed bundle copies at 2.0.1
  const checkoutDir = path.join(base, 'transmogrify-checkout');
  writeFile(path.join(checkoutDir, 'package.json'), JSON.stringify({ name: 'transmogrify', version: '2.1.0' }) + '\n');
  for (const root of [claudeRoot, codexRoot]) {
    writeFile(path.join(root, 'transmogrify', 'SKILL.md'), '# External bundle\n');
    writeFile(
      path.join(root, 'transmogrify', '.transmogrify-install.json'),
      JSON.stringify({ version: '2.0.1' }) + '\n',
    );
  }

  // Ignored folders in concrete and glob roots, plus one unignored stray
  createSkill(claudeRoot, 'scratch-pad', 'Ignored concrete entry.\n');
  createSkill(wsRoot, 'repo-local', 'Ignored glob entry.\n');
  const strayDir = createSkill(claudeRoot, 'untracked-stray', 'Stray copy.\n');

  const manifestPath = writeManifest(path.join(base, 'MANIFEST.tsv'), [
    'root\tclaude-skills\t~/.claude/skills\tclaude\towner\tClaude root',
    'root\tagents-skills\t~/.agents/skills\tcodex\towner\tCodex root',
    'root\tworkspace-skills\t~/workspaces/*/skills\tclaude\towner\tWorkspace glob root',
    'external\ttransmogrify\t./transmogrify-checkout\tclaude-skills,agents-skills\tpackage\tExternal bundle',
    'ignore\tscratch-pad\t-\tclaude-skills\towner\tIgnored local skill',
    'ignore\trepo-local\t-\tworkspace-skills\towner\tIgnored workspace skill',
  ]);

  // Stray causes check failure while ignored entries do not; version drift warns
  const withStray = runSync(['--manifest', manifestPath, 'check'], { home });
  assert.equal(withStray.code, 1);
  assert.match(withStray.stdout, /FAIL stray real in claude-skills: .*untracked-stray/);
  assert.doesNotMatch(withStray.stdout, /scratch-pad/);
  assert.doesNotMatch(withStray.stdout, /repo-local/);
  assert.match(
    withStray.stdout,
    /WARN transmogrify: installed 2\.0\.1, source checkout 2\.1\.0; update through its installer, not by copying/,
  );

  // Removing the stray leaves only the version warning -> exit 0
  fs.rmSync(strayDir, { recursive: true, force: true });
  const warnOnly = runSync(['--manifest', manifestPath, 'check'], { home });
  assert.equal(warnOnly.code, 0);
  assert.match(warnOnly.stdout, /WARN transmogrify: installed 2\.0\.1, source checkout 2\.1\.0/);
  assert.match(warnOnly.stdout, /skills: 2 installs verified for all providers; 0 drift, 1 warnings/);

  // Install never copies or upgrades external bundles
  const installAttempt = runSync(['--manifest', manifestPath, 'install'], { home });
  assert.equal(installAttempt.code, 0);
  assert.match(installAttempt.stdout, /skills: nothing to install/);
  const stillInstalled = JSON.parse(
    fs.readFileSync(path.join(claudeRoot, 'transmogrify', '.transmogrify-install.json'), 'utf8'),
  );
  assert.equal(stillInstalled.version, '2.0.1');

  // Divergent external copies across roots fail check
  writeFile(path.join(codexRoot, 'transmogrify', 'SKILL.md'), '# Different copy\n');
  const mismatch = runSync(['--manifest', manifestPath, 'check'], { home });
  assert.equal(mismatch.code, 1);
  assert.match(mismatch.stdout, /FAIL transmogrify: installer copies differ across/);

  // Missing external copy is never hand-copied by install and fails verification
  fs.rmSync(path.join(codexRoot, 'transmogrify'), { recursive: true, force: true });
  const missingExtInstall = runSync(['--manifest', manifestPath, 'install'], { home });
  assert.equal(missingExtInstall.code, 1);
  assert.match(missingExtInstall.stdout, /FAIL transmogrify: installer copy missing in agents-skills/);
  assert.equal(fs.existsSync(path.join(codexRoot, 'transmogrify')), false);
});

test('provider filtering scopes install, check, and inventory to one provider', (t) => {
  const base = makeTempDir(t);
  const home = path.join(base, 'home');
  fs.mkdirSync(home, { recursive: true });

  createSkill(path.join(base, 'skills'), 'alpha', 'Alpha.\n');
  createSkill(path.join(base, 'skills'), 'codex-only', 'Codex only.\n');

  const manifestPath = writeManifest(path.join(base, 'MANIFEST.tsv'), [
    'root\tclaude-skills\t~/.claude/skills\tclaude\towner\tClaude root',
    'root\tagents-skills\t~/.agents/skills\tcodex\towner\tCodex root',
    'skill\talpha\t./skills/alpha\tclaude-skills,agents-skills\towner\tShared skill',
    'skill\tcodex-only\t./skills/codex-only\tagents-skills\towner\tCodex skill',
  ]);

  // Install only claude
  const claudeInstall = runSync(['--manifest', manifestPath, 'install', '--provider', 'claude'], { home });
  assert.equal(claudeInstall.code, 0);
  assert.match(claudeInstall.stdout, /skills: 1 installs verified for claude; 0 drift, 0 warnings/);
  assert.equal(fs.lstatSync(path.join(home, '.claude', 'skills', 'alpha')).isSymbolicLink(), true);
  assert.equal(fs.existsSync(path.join(home, '.agents')), false);

  // Check codex still fails while check claude passes
  const codexCheck = runSync(['--manifest', manifestPath, 'check', '--provider', 'codex'], { home });
  assert.equal(codexCheck.code, 1);
  assert.match(codexCheck.stdout, /FAIL alpha: not installed in agents-skills/);
  assert.match(codexCheck.stdout, /FAIL codex-only: not installed in agents-skills/);

  // Inventory filtered to claude omits agents-skills and codex-only
  const claudeInv = runSync(['--manifest', manifestPath, 'inventory', '--provider', 'claude'], { home });
  assert.equal(claudeInv.code, 0);
  assert.match(claudeInv.stdout, /^claude-skills\t/m);
  assert.match(claudeInv.stdout, /^canonical\talpha\t/m);
  assert.doesNotMatch(claudeInv.stdout, /agents-skills/);
  assert.doesNotMatch(claudeInv.stdout, /codex-only/);
});

test('destination resolving to canonical source stays real content without backup or self-link', (t) => {
  const base = makeTempDir(t);
  const home = path.join(base, 'home');
  const backupDir = path.join(base, 'backups');
  fs.mkdirSync(home, { recursive: true });

  const catalog = path.join(base, 'catalog');
  const gamma = createSkill(catalog, 'gamma', 'Canonical gamma body.\n', {
    'notes/keep.txt': 'Preserved canonical note.\n',
  });
  const originalSkillMd = fs.readFileSync(path.join(gamma, 'SKILL.md'), 'utf8');

  // Direct lexical equality: root ./catalog and canonical ./catalog/gamma
  const directManifest = writeManifest(path.join(base, 'direct.tsv'), [
    'root\tcatalog-root\t./catalog\tclaude\towner\tCatalog root',
    'skill\tgamma\t./catalog/gamma\tcatalog-root\towner\tCanonical in place',
  ]);

  const dryDirect = runSync(
    ['--manifest', directManifest, 'install', '--dry-run', '--backup-dir', backupDir],
    { home },
  );
  assert.equal(dryDirect.code, 0);
  assert.match(dryDirect.stdout, /skills: nothing to install/);
  assert.doesNotMatch(dryDirect.stdout, /would move|would link/);
  assert.equal(fs.existsSync(backupDir), false);

  const directInstall = runSync(
    ['--manifest', directManifest, 'install', '--backup-dir', backupDir],
    { home },
  );
  assert.equal(directInstall.code, 0);
  assert.match(directInstall.stdout, /skills: nothing to install/);
  assert.match(directInstall.stdout, /skills: 1 installs verified for all providers; 0 drift, 0 warnings/);
  assert.equal(fs.lstatSync(gamma).isSymbolicLink(), false);
  assert.equal(fs.lstatSync(gamma).isDirectory(), true);
  assert.equal(fs.readFileSync(path.join(gamma, 'SKILL.md'), 'utf8'), originalSkillMd);
  assert.equal(fs.readFileSync(path.join(gamma, 'notes', 'keep.txt'), 'utf8'), 'Preserved canonical note.\n');
  assert.equal(fs.existsSync(backupDir), false);

  const directCheck = runSync(['--manifest', directManifest, 'check'], { home });
  assert.equal(directCheck.code, 0);
  assert.match(directCheck.stdout, /skills: 1 installs verified for all providers; 0 drift, 0 warnings/);

  // Symlinked parent root resolving to the same canonical directory, alongside a normal symlink root
  const catalogAlias = path.join(base, 'catalog-alias');
  fs.symlinkSync(catalog, catalogAlias);
  const aliasManifest = writeManifest(path.join(base, 'alias.tsv'), [
    'root\talias-root\t./catalog-alias\tclaude\towner\tSymlinked parent root',
    'root\tcodex-skills\t~/.agents/skills\tcodex\towner\tSeparate symlink root',
    'skill\tgamma\t./catalog/gamma\talias-root,codex-skills\towner\tCanonical via symlinked root',
  ]);

  const aliasInstall = runSync(
    ['--manifest', aliasManifest, 'install', '--backup-dir', backupDir],
    { home },
  );
  assert.equal(aliasInstall.code, 0);
  assert.match(aliasInstall.stdout, /skills: 2 installs verified for all providers; 0 drift, 0 warnings/);
  assert.doesNotMatch(aliasInstall.stdout, /move identical copy/);
  assert.equal(fs.lstatSync(gamma).isSymbolicLink(), false);
  assert.equal(fs.lstatSync(gamma).isDirectory(), true);
  assert.equal(fs.lstatSync(catalogAlias).isSymbolicLink(), true);
  assert.equal(fs.readFileSync(path.join(gamma, 'SKILL.md'), 'utf8'), originalSkillMd);
  assert.equal(fs.existsSync(backupDir), false);
  const codexLink = path.join(home, '.agents', 'skills', 'gamma');
  assert.equal(fs.lstatSync(codexLink).isSymbolicLink(), true);
  assert.equal(fs.realpathSync(codexLink), fs.realpathSync(gamma));

  // Idempotent rerun through symlinked parent root
  const aliasRerun = runSync(
    ['--manifest', aliasManifest, 'install', '--backup-dir', backupDir],
    { home },
  );
  assert.equal(aliasRerun.code, 0);
  assert.match(aliasRerun.stdout, /skills: nothing to install/);
  assert.match(aliasRerun.stdout, /skills: 2 installs verified for all providers; 0 drift, 0 warnings/);
  assert.equal(fs.existsSync(backupDir), false);

  // Reversed direction: canonical path traverses symlinked parent, root is real directory
  const reversedManifest = writeManifest(path.join(base, 'reversed.tsv'), [
    'root\tcatalog-root\t./catalog\tclaude\towner\tReal catalog root',
    'skill\tgamma\t./catalog-alias/gamma\tcatalog-root\towner\tSource via symlinked parent',
  ]);
  const reversedInstall = runSync(
    ['--manifest', reversedManifest, 'install', '--backup-dir', backupDir],
    { home },
  );
  assert.equal(reversedInstall.code, 0);
  assert.match(reversedInstall.stdout, /skills: nothing to install/);
  assert.equal(fs.lstatSync(gamma).isSymbolicLink(), false);
  assert.equal(fs.existsSync(backupDir), false);

  // Nested destination strictly inside canonical source is refused without creating a symlink loop
  const nestedManifest = writeManifest(path.join(base, 'nested.tsv'), [
    'root\tinside-skill\t./catalog/gamma\tclaude\towner\tRoot inside skill',
    'skill\tgamma\t./catalog/gamma\tinside-skill\towner\tNested destination',
  ]);
  const nestedInstall = runSync(['--manifest', nestedManifest, 'install'], { home });
  assert.equal(nestedInstall.code, 1);
  assert.match(nestedInstall.stdout, /REFUSED gamma: destination .* overlaps canonical source/);
  assert.equal(fs.existsSync(path.join(gamma, 'gamma')), false);
});

test('provider filtering skips excluded providers missing or unreadable canonical sources', (t) => {
  const base = makeTempDir(t);
  const home = path.join(base, 'home');
  fs.mkdirSync(home, { recursive: true });

  const alpha = createSkill(path.join(base, 'skills'), 'alpha', 'Claude skill.\n');
  const lockedDir = path.join(base, 'locked');
  createSkill(lockedDir, 'locked-skill', 'Unreadable excluded skill.\n');
  fs.chmodSync(lockedDir, 0o000);

  try {
    const manifestPath = writeManifest(path.join(base, 'MANIFEST.tsv'), [
      'root\tclaude-skills\t~/.claude/skills\tclaude\towner\tClaude root',
      'root\tagents-skills\t~/.agents/skills\tcodex\towner\tCodex root',
      'skill\talpha\t./skills/alpha\tclaude-skills\towner\tClaude skill',
      'skill\tmissing-codex\t./skills/does-not-exist\tagents-skills\towner\tMissing Codex-only skill',
      'skill\tlocked-skill\t./locked/locked-skill\tagents-skills\towner\tUnreadable Codex-only skill',
    ]);

    // Dry-run for claude succeeds without touching excluded-provider sources or roots
    const claudeDry = runSync(['--manifest', manifestPath, 'install', '--provider', 'claude', '--dry-run'], { home });
    assert.equal(claudeDry.code, 0);
    assert.match(claudeDry.stdout, /would link .*\.claude\/skills\/alpha -> /);
    assert.doesNotMatch(claudeDry.stdout, /missing-codex|locked-skill|REFUSED/);
    assert.equal(fs.existsSync(path.join(home, '.claude')), false);
    assert.equal(fs.existsSync(path.join(home, '.agents')), false);

    // Install for claude links alpha, skips excluded missing/unreadable codex sources, and passes check
    const claudeInstall = runSync(['--manifest', manifestPath, 'install', '--provider', 'claude'], { home });
    assert.equal(claudeInstall.code, 0);
    assert.match(claudeInstall.stdout, /skills: 1 installs verified for claude; 0 drift, 0 warnings/);
    assert.doesNotMatch(claudeInstall.stdout, /missing-codex|locked-skill|REFUSED/);
    assert.equal(fs.lstatSync(path.join(home, '.claude', 'skills', 'alpha')).isSymbolicLink(), true);
    assert.equal(fs.realpathSync(path.join(home, '.claude', 'skills', 'alpha')), fs.realpathSync(alpha));
    assert.equal(fs.existsSync(path.join(home, '.agents')), false);

    // Check and inventory for claude agree with install
    const claudeCheck = runSync(['--manifest', manifestPath, 'check', '--provider', 'claude'], { home });
    assert.equal(claudeCheck.code, 0);
    assert.match(claudeCheck.stdout, /skills: 1 installs verified for claude; 0 drift, 0 warnings/);

    const claudeInv = runSync(['--manifest', manifestPath, 'inventory', '--provider', 'claude'], { home });
    assert.equal(claudeInv.code, 0);
    assert.match(claudeInv.stdout, /^claude-skills\t/m);
    assert.match(claudeInv.stdout, /^canonical\talpha\t/m);
    assert.doesNotMatch(claudeInv.stdout, /agents-skills|missing-codex|locked-skill/);

    // Selecting codex (or all providers) still fails cleanly on the missing/unreadable codex canonical sources
    const codexCheck = runSync(['--manifest', manifestPath, 'check', '--provider', 'codex'], { home });
    assert.equal(codexCheck.code, 1);
    assert.match(codexCheck.stdout, /FAIL missing-codex: canonical copy missing/);
    assert.match(codexCheck.stdout, /FAIL locked-skill: cannot read canonical copy/);

    const codexInstall = runSync(['--manifest', manifestPath, 'install', '--provider', 'codex'], { home });
    assert.equal(codexInstall.code, 1);
    assert.match(codexInstall.stdout, /REFUSED missing-codex: canonical copy missing/);
    assert.match(codexInstall.stdout, /REFUSED locked-skill: cannot read canonical copy/);
    assert.equal(fs.existsSync(path.join(home, '.agents')), false);

    const codexInv = runSync(['--manifest', manifestPath, 'inventory', '--provider', 'codex'], { home });
    assert.equal(codexInv.code, 1);
    assert.match(codexInv.stdout, /^canonical\tmissing-codex\t.*\tMISSING$/m);
    assert.match(codexInv.stdout, /^canonical\tlocked-skill\t.*\tUNREADABLE$/m);
    assert.match(codexInv.stderr, /ERROR cannot read canonical locked-skill/);

    // Whole-manifest syntax/reference validation remains intact even when filtering by provider
    const badRefManifest = writeManifest(path.join(base, 'bad-ref.tsv'), [
      'root\tclaude-skills\t~/.claude/skills\tclaude\towner\tClaude root',
      'root\tagents-skills\t~/.agents/skills\tcodex\towner\tCodex root',
      'skill\talpha\t./skills/alpha\tclaude-skills\towner\tClaude skill',
      'skill\tbroken-ref\t./skills/does-not-exist\tunknown-root\towner\tInvalid root ref',
    ]);
    const badRefCheck = runSync(['--manifest', badRefManifest, 'check', '--provider', 'claude'], { home });
    assert.equal(badRefCheck.code, 2);
    assert.match(badRefCheck.stderr, /unknown root/);
  } finally {
    fs.chmodSync(lockedDir, 0o700);
  }
});

test('unreadable canonical SKILL.md reports a read failure, not a missing source, and writes nothing', (t) => {
  const base = makeTempDir(t);
  const home = path.join(base, 'home');
  fs.mkdirSync(home, { recursive: true });

  // The canonical directory itself is listable from its parent but not searchable,
  // so the SKILL.md stat fails with a permission error rather than "not found".
  const sealed = createSkill(path.join(base, 'skills'), 'sealed', 'Sealed skill.\n');
  fs.chmodSync(sealed, 0o000);

  try {
    const manifestPath = writeManifest(path.join(base, 'MANIFEST.tsv'), [
      'root\tclaude-skills\t~/.claude/skills\tclaude\towner\tClaude root',
      'skill\tsealed\t./skills/sealed\tclaude-skills\towner\tSealed skill',
    ]);

    const checked = runSync(['--manifest', manifestPath, 'check'], { home });
    assert.equal(checked.code, 1);
    assert.match(checked.stdout, /FAIL sealed: cannot read canonical copy/);
    assert.doesNotMatch(checked.stdout, /canonical copy missing/);

    const installed = runSync(['--manifest', manifestPath, 'install'], { home });
    assert.equal(installed.code, 1);
    assert.match(installed.stdout, /REFUSED sealed: cannot read canonical copy/);
    assert.doesNotMatch(installed.stdout, /canonical copy missing/);
    assert.equal(fs.existsSync(path.join(home, '.claude')), false);
  } finally {
    fs.chmodSync(sealed, 0o700);
  }
});

test('shipped ops/templates/skills/MANIFEST.tsv parses and works end to end in an isolated fixture', (t) => {
  const base = makeTempDir(t);
  const home = path.join(base, 'home');
  const skillsDir = path.join(base, 'skills');
  fs.mkdirSync(home, { recursive: true });
  fs.mkdirSync(skillsDir, { recursive: true });

  const manifestCopy = path.join(skillsDir, 'MANIFEST.tsv');
  fs.copyFileSync(TEMPLATE, manifestCopy);

  // Satisfy template entries relative to skillsDir: ./team-handbook and ../transmogrify
  createSkill(skillsDir, 'team-handbook', 'Synthetic team handbook.\n');
  writeFile(path.join(base, 'transmogrify', 'package.json'), JSON.stringify({ name: 'transmogrify', version: '2.0.1' }) + '\n');
  for (const rel of ['.claude/skills/transmogrify', '.agents/skills/transmogrify']) {
    writeFile(path.join(home, rel, 'SKILL.md'), '# Installed bundle\n');
    writeFile(path.join(home, rel, '.transmogrify-install.json'), JSON.stringify({ version: '2.0.1' }) + '\n');
  }
  createSkill(path.join(home, '.claude', 'skills'), 'local-scratch', 'Ignored.\n');

  const res = runSync(['--manifest', manifestCopy, 'install'], { home });
  assert.equal(res.code, 0);
  assert.match(res.stdout, /skills: 4 installs verified for all providers; 0 drift, 0 warnings/);
});
