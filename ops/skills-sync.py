#!/usr/bin/python3 -I
"""Install, inventory, and drift-check agent skills from an explicit TSV manifest.

Local-only, model-free, standard-library Python. No default manifest path or
implicit home scan: pass --manifest explicitly.

Usage:
  /usr/bin/python3 -I ops/skills-sync.py --manifest FILE [check|install|inventory]
                                         [--provider NAME]
                                         [--backup-dir DIR]
                                         [--dry-run]

Commands:
  check       Verify configured canonical skills are symlinked in their roots
              (or already seated in place at their canonical path), external
              bundles exist and match across roots (with version drift warnings
              against a local checkout when configured), and no unignored stray
              entries sit in configured roots.
  install     Create missing symlinks for configured canonical skills, leaving
              a canonical directory that already sits at its own root path
              untouched in place. Replace a separate real directory only when
              it is byte-identical to its canonical copy and --backup-dir is
              configured outside all configured roots (the copy is moved there,
              never deleted). Leave divergent folders, files, and foreign or
              broken links untouched and report them. Never copies or upgrades
              external bundles.
  inventory   List every entry in configured roots and every canonical skill
              with its content hash.

Exit codes:
  0  Clean check, successful install or dry-run, or inventory printed.
  1  Drift detected, install refused an unsafe target, or read failure.
  2  Usage error or invalid/unreadable manifest, provider, or backup directory.
"""
import argparse
import datetime as dt
import errno
import fnmatch
import glob
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import sys

ROOT_ID_RE = re.compile(r'^[a-z0-9]+(?:[-_][a-z0-9]+)*$')
PROVIDER_RE = re.compile(r'^[a-z0-9]+(?:[-_][a-z0-9]+)*$')
SKILL_NAME_RE = re.compile(r'^[a-z0-9]+(?:-[a-z0-9]+)*$')


def expand_user_strict(text):
    expanded = os.path.expanduser(text)
    if text.startswith('~') and expanded.startswith('~'):
        raise ValueError(f'cannot expand user path {text!r}')
    return expanded


def expand(text, base_dir):
    if not text or text == '-':
        raise ValueError('empty path')
    expanded = expand_user_strict(text)
    if os.path.isabs(expanded):
        return Path(os.path.normpath(expanded))
    return Path(os.path.normpath(os.path.join(str(base_dir), expanded)))


def canonical_path(path):
    return Path(os.path.realpath(os.path.abspath(str(path))))


def is_within(child, parent):
    try:
        return os.path.commonpath([str(child), str(parent)]) == str(parent)
    except ValueError:
        return False


def destination_location(dest):
    return canonical_path(dest.parent) / dest.name


def is_same_canonical_dir(source_real, dest):
    if dest.is_symlink() or not dest.is_dir():
        return False
    if destination_location(dest) == source_real:
        return True
    try:
        return os.path.samefile(source_real, dest)
    except OSError:
        return False


# Errors that mean "absent" (matching classic pathlib); anything else is a read failure.
ABSENT_ERRNOS = (errno.ENOENT, errno.ENOTDIR, errno.EBADF, errno.ELOOP)


def stat_mode(path, follow_symlinks):
    """Return st_mode, or None when absent; raise OSError for other failures.

    Newer pathlib is_dir/is_file/is_symlink return False on any OSError, which
    would turn an unreadable canonical source into a misleading "missing" one.
    """
    try:
        return os.stat(path, follow_symlinks=follow_symlinks).st_mode
    except ValueError:
        return None
    except OSError as exc:
        if exc.errno in ABSENT_ERRNOS:
            return None
        raise


def canonical_source_ok(source, require_skill_md=True):
    """True for a real (non-link) directory, optionally holding a regular SKILL.md
    (followed). Raises OSError when the source cannot be read."""
    mode = stat_mode(source, follow_symlinks=False)
    if mode is None or not stat.S_ISDIR(mode):
        return False
    if not require_skill_md:
        return True
    skill_mode = stat_mode(source / 'SKILL.md', follow_symlinks=True)
    return skill_mode is not None and stat.S_ISREG(skill_mode)


def split_csv(text, field_name):
    parts = text.split(',')
    if not parts or any(not item for item in parts):
        raise ValueError(f'empty or malformed {field_name} list {text!r}')
    if len(parts) != len(set(parts)):
        raise ValueError(f'duplicate entry in {field_name} list {text!r}')
    return parts


def load(manifest_path):
    manifest_file = Path(expand_user_strict(str(manifest_path)))
    if not manifest_file.is_file():
        raise OSError(f'not a regular file: {manifest_file}')
    base_dir = manifest_file.resolve().parent
    roots, rows = {}, []
    for number, line in enumerate(manifest_file.read_text(encoding='utf-8').splitlines(), 1):
        if not line.strip() or line.startswith('#') or line.startswith('kind\t'):
            continue
        cols = line.split('\t')
        if len(cols) != 6:
            raise ValueError(f'{manifest_file.name}:{number}: expected 6 tab-separated columns')
        kind, name, where, use, owner, _note = cols
        if kind == 'root':
            if not ROOT_ID_RE.fullmatch(name):
                raise ValueError(f'{manifest_file.name}:{number}: bad root id {name!r}')
            if name in roots:
                raise ValueError(f'{manifest_file.name}:{number}: duplicate root {name!r}')
            providers = split_csv(use, 'provider')
            for provider in providers:
                if not PROVIDER_RE.fullmatch(provider):
                    raise ValueError(f'{manifest_file.name}:{number}: bad provider {provider!r}')
            pattern = str(expand(where, base_dir))
            roots[name] = {'pattern': pattern, 'providers': providers}
        elif kind in ('skill', 'external', 'ignore'):
            if not SKILL_NAME_RE.fullmatch(name):
                raise ValueError(f'{manifest_file.name}:{number}: bad skill name {name!r}')
            root_ids = split_csv(use, 'root')
            if kind == 'skill':
                if glob.has_magic(where):
                    raise ValueError(f'{manifest_file.name}:{number}: skill path cannot be a glob {where!r}')
                resolved = str(expand(where, base_dir))
            elif kind == 'external':
                if where in ('', '-'):
                    resolved = ''
                elif glob.has_magic(where):
                    raise ValueError(f'{manifest_file.name}:{number}: external path cannot be a glob {where!r}')
                else:
                    resolved = str(expand(where, base_dir))
            else:
                resolved = where
            rows.append({
                'kind': kind,
                'name': name,
                'path': resolved,
                'roots': root_ids,
                'owner': owner,
            })
        else:
            raise ValueError(f'{manifest_file.name}:{number}: unknown kind {kind!r}')
    if not roots:
        raise ValueError(f'{manifest_file.name}: manifest defines no roots')
    for row in rows:
        unknown = [rid for rid in row['roots'] if rid not in roots]
        if unknown:
            raise ValueError(f'{row["name"]}: unknown root(s) {unknown}')
        if row['kind'] != 'ignore' and any(glob.has_magic(roots[rid]['pattern']) for rid in row['roots']):
            raise ValueError(f'{row["name"]}: installs need a concrete root, not a pattern')
    names = [(row['kind'] != 'ignore', row['name']) for row in rows]
    if len(names) != len(set(names)):
        raise ValueError('duplicate skill rows')
    return roots, rows


def declared_providers(roots):
    providers = set()
    for root in roots.values():
        providers.update(root['providers'])
    return sorted(providers)


def root_dirs(roots, provider=None):
    """Yield (root_id, concrete Path) pairs, expanding globs and filtering by provider."""
    for rid, root in roots.items():
        if provider and provider not in root['providers']:
            continue
        pattern = root['pattern']
        paths = sorted(glob.glob(pattern)) if glob.has_magic(pattern) else [pattern]
        for path in paths:
            yield rid, Path(path)


def validate_backup_dir(backup_arg, roots, rows):
    if not backup_arg or not backup_arg.strip():
        raise ValueError('empty backup directory')
    expanded = expand_user_strict(backup_arg)
    raw = Path(expanded)
    if raw.is_symlink() and not raw.is_dir():
        raise ValueError(f'backup path is a broken or non-directory symlink: {raw}')
    if raw.exists() and not raw.is_dir():
        raise ValueError(f'backup path is not a directory: {raw}')
    backup_real = canonical_path(raw)
    for rid, root in roots.items():
        pattern = root['pattern']
        if glob.has_magic(pattern):
            for matched in glob.glob(pattern):
                root_real = canonical_path(matched)
                if is_within(backup_real, root_real):
                    raise ValueError(f'backup directory {backup_real} is inside root {rid} ({root_real})')
            # Also reject paths whose ancestors match a glob root pattern directly.
            candidate = backup_real
            pattern_real = str(canonical_path(pattern))
            while True:
                if fnmatch.fnmatch(str(candidate), pattern) or fnmatch.fnmatch(str(candidate), pattern_real):
                    raise ValueError(f'backup directory {backup_real} matches root pattern {rid} ({pattern})')
                if candidate.parent == candidate:
                    break
                candidate = candidate.parent
        else:
            root_real = canonical_path(pattern)
            if is_within(backup_real, root_real):
                raise ValueError(f'backup directory {backup_real} is inside root {rid} ({root_real})')
    for row in rows:
        if row['kind'] == 'skill' and row['path']:
            source_real = canonical_path(row['path'])
            if is_within(backup_real, source_real):
                raise ValueError(f'backup directory {backup_real} is inside canonical skill {row["name"]} ({source_real})')
    return backup_real


def tree_hash(path):
    digest = hashlib.sha256()
    base = Path(os.path.realpath(path))
    for current, dirs, files in os.walk(base, followlinks=False):
        cur = Path(current)
        kept_dirs = []
        for name in sorted(dirs):
            if name == 'node_modules':
                continue
            full = cur / name
            rel = full.relative_to(base).as_posix().encode('utf-8')
            if full.is_symlink():
                digest.update(b'L\0' + rel + b'\0' + os.readlink(full).encode('utf-8') + b'\0')
            else:
                digest.update(b'D\0' + rel + b'\0')
                kept_dirs.append(name)
        dirs[:] = kept_dirs
        for name in sorted(files):
            if name == '.DS_Store':
                continue
            full = cur / name
            rel = full.relative_to(base).as_posix().encode('utf-8')
            if full.is_symlink():
                digest.update(b'L\0' + rel + b'\0' + os.readlink(full).encode('utf-8') + b'\0')
            else:
                st = os.lstat(full)
                if stat.S_ISREG(st.st_mode):
                    digest.update(b'F\0' + rel + b'\0')
                    digest.update(hashlib.sha256(full.read_bytes()).digest())
                else:
                    digest.update(b'O\0' + rel + b'\0')
    return digest.hexdigest()[:12]


def snapshot_tree(base):
    entries = []
    for current, dirs, files in os.walk(base, followlinks=False):
        cur = Path(current)
        kept_dirs = []
        for name in sorted(dirs):
            full = cur / name
            rel = full.relative_to(base).as_posix()
            if full.is_symlink():
                entries.append(('L', rel, os.readlink(full)))
            else:
                entries.append(('D', rel, None))
                kept_dirs.append(name)
        dirs[:] = kept_dirs
        for name in sorted(files):
            full = cur / name
            rel = full.relative_to(base).as_posix()
            if full.is_symlink():
                entries.append(('L', rel, os.readlink(full)))
            else:
                st = os.lstat(full)
                if not stat.S_ISREG(st.st_mode):
                    return None
                entries.append(('F', rel, hashlib.sha256(full.read_bytes()).digest()))
    entries.sort()
    return entries


def trees_identical(source, dest):
    src_base = Path(os.path.realpath(source))
    dst_base = Path(os.path.realpath(dest))
    src_entries = snapshot_tree(src_base)
    dst_entries = snapshot_tree(dst_base)
    if src_entries is None or dst_entries is None or src_entries != dst_entries:
        return False
    for kind, rel, _ in src_entries:
        if kind == 'F' and (src_base / rel).read_bytes() != (dst_base / rel).read_bytes():
            return False
    return True


def describe(path):
    if path.is_symlink():
        target = os.readlink(path)
        if not path.exists():
            return 'broken-link', target, None
        if path.is_dir():
            return 'link', target, tree_hash(path)
        return 'link', target, None
    if path.is_dir():
        return 'real', None, tree_hash(path)
    if not path.exists():
        return 'missing', None, None
    return 'file', None, None


def transmogrify_version(path):
    try:
        data = json.loads((path / '.transmogrify-install.json').read_text(encoding='utf-8'))
        version = data.get('version')
        return str(version) if version is not None else None
    except (OSError, ValueError, AttributeError):
        return None


def check(roots, rows, provider=None):
    fails, warns, ok = [], [], 0
    wanted = {rid for rid, _ in root_dirs(roots, provider)}
    expected = {}
    for row in rows:
        if row['kind'] not in ('skill', 'external'):
            continue
        for rid in row['roots']:
            if rid in wanted and not glob.has_magic(roots[rid]['pattern']):
                expected[(Path(roots[rid]['pattern']), row['name'])] = row
    for row in rows:
        if row['kind'] == 'skill':
            selected_roots = [rid for rid in row['roots'] if rid in wanted]
            if not selected_roots:
                continue
            source = Path(row['path'])
            try:
                bad_source = not canonical_source_ok(source)
            except OSError as exc:
                fails.append(f'{row["name"]}: cannot read canonical copy ({source}): {exc}')
                continue
            if bad_source:
                fails.append(f'{row["name"]}: canonical copy missing or itself a link: {source}')
                continue
            source_real = canonical_path(source)
            for rid in selected_roots:
                dest = Path(roots[rid]['pattern']) / row['name']
                try:
                    kind, target, _digest = describe(dest)
                except OSError as exc:
                    fails.append(f'{row["name"]}: cannot read {rid} ({dest}): {exc}')
                    continue
                if kind == 'real' and is_same_canonical_dir(source_real, dest):
                    ok += 1
                    continue
                dest_loc = destination_location(dest)
                if is_within(dest_loc, source_real) or is_within(source_real, dest_loc):
                    fails.append(f'{row["name"]}: {rid} ({dest}) overlaps canonical source {source_real}')
                    continue
                if kind == 'link' and os.path.realpath(dest) == str(source_real):
                    ok += 1
                elif kind == 'missing':
                    fails.append(f'{row["name"]}: not installed in {rid} ({dest})')
                elif kind == 'link':
                    fails.append(f'{row["name"]}: {rid} links elsewhere ({target})')
                elif kind == 'broken-link':
                    fails.append(f'{row["name"]}: {rid} holds a broken link ({target})')
                elif kind == 'real':
                    try:
                        identical = trees_identical(source, dest)
                    except OSError as exc:
                        fails.append(f'{row["name"]}: cannot compare {rid} ({dest}): {exc}')
                        continue
                    if identical:
                        fails.append(f'{row["name"]}: {rid} holds a real copy (identical; run install with --backup-dir)')
                    else:
                        fails.append(f'{row["name"]}: {rid} holds a divergent real copy; merge into {source} first')
                else:
                    fails.append(f'{row["name"]}: {rid} holds a divergent {kind} copy; remove or merge into {source} first')
        elif row['kind'] == 'external':
            selected_roots = [rid for rid in row['roots'] if rid in wanted]
            if not selected_roots:
                continue
            copies = {}
            for rid in selected_roots:
                dest = Path(roots[rid]['pattern']) / row['name']
                if not dest.is_dir():
                    fails.append(f'{row["name"]}: installer copy missing in {rid} ({dest})')
                    continue
                try:
                    digest = tree_hash(dest)
                except OSError as exc:
                    fails.append(f'{row["name"]}: cannot read {rid} ({dest}): {exc}')
                    continue
                copies[rid] = (digest, transmogrify_version(dest))
                ok += 1
            if len({c[0] for c in copies.values()}) > 1:
                fails.append(f'{row["name"]}: installer copies differ across {sorted(copies)}; rerun its installer')
            if row['path']:
                repo = Path(row['path'])
                try:
                    raw_version = json.loads((repo / 'package.json').read_text(encoding='utf-8')).get('version')
                    current = str(raw_version) if raw_version is not None else None
                except (OSError, ValueError, AttributeError):
                    current = None
                installed = {c[1] for c in copies.values()}
                if current and installed and installed != {current}:
                    labels = sorted(v if v is not None else 'unknown' for v in installed)
                    warns.append(
                        f'{row["name"]}: installed {",".join(labels)}, '
                        f'source checkout {current}; update through its installer, not by copying'
                    )
    for rid, directory in root_dirs(roots, provider):
        if not directory.is_dir():
            continue
        try:
            entries = sorted(directory.iterdir())
        except OSError as exc:
            fails.append(f'cannot read {rid} ({directory}): {exc}')
            continue
        for entry in entries:
            if entry.name.startswith('.'):
                continue
            if (directory, entry.name) in expected:
                continue
            if any(r['kind'] == 'ignore' and r['name'] == entry.name and rid in r['roots'] for r in rows):
                continue
            try:
                kind, target, _ = describe(entry)
            except OSError as exc:
                fails.append(f'cannot read stray entry in {rid} ({entry}): {exc}')
                continue
            fails.append(f'stray {kind} in {rid}: {entry}' + (f' -> {target}' if target else ''))
    return fails, warns, ok


def allocate_backup_path(backup_root, stamp, rid, name):
    candidate = backup_root / stamp / rid / name
    if not candidate.exists() and not candidate.is_symlink():
        return candidate
    index = 1
    while True:
        candidate = backup_root / f'{stamp}-{index}' / rid / name
        if not candidate.exists() and not candidate.is_symlink():
            return candidate
        index += 1


def install(roots, rows, provider=None, backup_root=None, dry_run=False):
    stamp = dt.datetime.now().strftime('%Y%m%dT%H%M%S')
    actions, refused = [], []
    for row in rows:
        if row['kind'] != 'skill':
            continue
        selected_roots = [
            rid for rid in row['roots']
            if not provider or provider in roots[rid]['providers']
        ]
        if not selected_roots:
            continue
        raw_source = Path(row['path'])
        try:
            bad_source = not canonical_source_ok(raw_source)
        except OSError as exc:
            refused.append(f'{row["name"]}: cannot read canonical copy ({raw_source}): {exc}')
            continue
        if bad_source:
            refused.append(f'{row["name"]}: canonical copy missing or itself a link: {raw_source}')
            continue
        source = canonical_path(raw_source)
        for rid in selected_roots:
            dest = Path(roots[rid]['pattern']) / row['name']
            try:
                kind, target, _digest = describe(dest)
            except OSError as exc:
                refused.append(f'{row["name"]}: cannot read {dest}: {exc}')
                continue
            if kind == 'real' and is_same_canonical_dir(source, dest):
                continue
            dest_loc = destination_location(dest)
            if is_within(dest_loc, source) or is_within(source, dest_loc):
                refused.append(
                    f'{row["name"]}: destination {dest} overlaps canonical source {source}; leave untouched'
                )
                continue
            if kind == 'link' and os.path.realpath(dest) == str(source):
                continue
            if kind == 'link':
                refused.append(
                    f'{row["name"]}: foreign link at {dest} (-> {target}); leave untouched and fix manually'
                )
                continue
            if kind == 'broken-link':
                refused.append(
                    f'{row["name"]}: broken link at {dest} (-> {target}); leave untouched and fix manually'
                )
                continue
            if kind == 'file':
                refused.append(f'{row["name"]}: a file sits at {dest}; leave untouched')
                continue
            if kind == 'real':
                try:
                    identical = trees_identical(source, dest)
                except OSError as exc:
                    refused.append(f'{row["name"]}: cannot compare {dest} against {source}: {exc}')
                    continue
                if not identical:
                    refused.append(
                        f'{row["name"]}: divergent real copy at {dest}; merge it into {source}, then rerun'
                    )
                    continue
                if backup_root is None:
                    refused.append(
                        f'{row["name"]}: identical real copy at {dest}; pass --backup-dir outside all skill roots to preserve and replace it'
                    )
                    continue
                backup = allocate_backup_path(backup_root, stamp, rid, row['name'])
                actions.append(f'move identical copy {dest} -> {backup}')
                if not dry_run:
                    try:
                        backup.parent.mkdir(parents=True, exist_ok=True)
                        shutil.move(str(dest), str(backup))
                    except OSError as exc:
                        refused.append(f'{row["name"]}: could not back up {dest} to {backup}: {exc}')
                        continue
            actions.append(f'link {dest} -> {source}')
            if not dry_run:
                try:
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    os.symlink(source, dest)
                except OSError as exc:
                    refused.append(f'{row["name"]}: could not link {dest} -> {source}: {exc}')
                    continue
    return actions, refused


def inventory(roots, rows, provider=None):
    lines = []
    errors = []
    wanted = set()
    for rid, directory in root_dirs(roots, provider):
        wanted.add(rid)
        if not directory.is_dir():
            lines.append(f'{rid}\t{directory}\t(absent)')
            continue
        try:
            entries = sorted(directory.iterdir())
        except OSError as exc:
            lines.append(f'{rid}\t{directory}\t(unreadable)')
            errors.append(f'cannot read {rid} ({directory}): {exc}')
            continue
        for entry in entries:
            if entry.name.startswith('.') and entry.name != '.system':
                continue
            try:
                kind, target, digest = describe(entry)
            except OSError as exc:
                lines.append(f'{rid}\t{entry}\tunreadable\t-')
                errors.append(f'cannot read {entry}: {exc}')
                continue
            lines.append(f'{rid}\t{entry}\t{kind}\t{digest or "-"}' + (f'\t-> {target}' if target else ''))
    for row in rows:
        if row['kind'] != 'skill':
            continue
        if provider and not (set(row['roots']) & wanted):
            continue
        source = Path(row['path'])
        try:
            missing_source = not canonical_source_ok(source, require_skill_md=False)
        except OSError as exc:
            lines.append(f'canonical\t{row["name"]}\t{source}\tUNREADABLE')
            errors.append(f'cannot read canonical {row["name"]} ({source}): {exc}')
            continue
        if missing_source:
            lines.append(f'canonical\t{row["name"]}\t{source}\tMISSING')
            continue
        try:
            digest = tree_hash(source)
        except OSError as exc:
            lines.append(f'canonical\t{row["name"]}\t{source}\tUNREADABLE')
            errors.append(f'cannot read canonical {row["name"]} ({source}): {exc}')
            continue
        lines.append(f'canonical\t{row["name"]}\t{source}\t{digest}')
    return lines, errors


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        'command',
        nargs='?',
        default='check',
        choices=('check', 'install', 'inventory'),
    )
    parser.add_argument(
        '--manifest',
        required=True,
        help='path to the TSV skill manifest (relative paths resolve against its directory)',
    )
    parser.add_argument(
        '--provider',
        help='filter roots and skills to one provider declared in the manifest',
    )
    parser.add_argument(
        '--backup-dir',
        help='outside-catalog directory where install preserves byte-identical real copies',
    )
    parser.add_argument(
        '--dry-run',
        action='store_true',
        help='preview install actions without changing the filesystem',
    )
    args = parser.parse_args(argv)

    if args.dry_run and args.command != 'install':
        print('skills: --dry-run is only valid with install', file=sys.stderr)
        return 2

    try:
        roots, rows = load(args.manifest)
    except (OSError, UnicodeDecodeError) as exc:
        print(f'skills: manifest unreadable: {exc}', file=sys.stderr)
        return 2
    except ValueError as exc:
        print(f'skills: manifest invalid: {exc}', file=sys.stderr)
        return 2

    providers = declared_providers(roots)
    if args.provider is not None:
        if not PROVIDER_RE.fullmatch(args.provider) or args.provider not in providers:
            print(
                f'skills: unknown provider {args.provider!r} (manifest declares: {", ".join(providers)})',
                file=sys.stderr,
            )
            return 2

    backup_root = None
    if args.backup_dir is not None:
        try:
            backup_root = validate_backup_dir(args.backup_dir, roots, rows)
        except ValueError as exc:
            print(f'skills: invalid backup directory: {exc}', file=sys.stderr)
            return 2

    if args.command == 'inventory':
        lines, errors = inventory(roots, rows, args.provider)
        if lines:
            print('\n'.join(lines))
        for line in errors:
            print('ERROR ' + line, file=sys.stderr)
        return 1 if errors else 0

    if args.command == 'install':
        actions, refused = install(roots, rows, args.provider, backup_root, args.dry_run)
        prefix = 'would ' if args.dry_run else ''
        for line in actions:
            print(prefix + line)
        for line in refused:
            print('REFUSED ' + line)
        if not actions and not refused:
            print('skills: nothing to install')
        if refused:
            return 1
        if args.dry_run:
            return 0

    fails, warns, ok = check(roots, rows, args.provider)
    for line in fails:
        print('FAIL ' + line)
    for line in warns:
        print('WARN ' + line)
    scope = args.provider or 'all providers'
    print(f'skills: {ok} installs verified for {scope}; {len(fails)} drift, {len(warns)} warnings')
    return 1 if fails else 0


if __name__ == '__main__':
    raise SystemExit(main())
