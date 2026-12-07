"""Offline v0 -> v1 routing migration. No provider, UI, grants or job effects.

Stage a validated table, then activate with one atomic profile replacement.
The owner must stop existing legacy jobs/callers first. Existing notes and
holds stay in place; legacy tables are retained as inert historical metadata.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import mail_config as config
import mail_lanes as L
import mail_cli as M
import mail_check as C

LIMIT = 1024 * 1024

def profile_path():
    value = os.environ.get('AO_PROFILE')
    if not value: raise ValueError('profile required')
    return Path(value)

def signature(data): return hashlib.sha256(data).hexdigest()

def legacy(path):
    rows = {}
    for line in L.read_bytes(path).decode().splitlines():
        if not line.strip() or line.startswith('#'): continue
        cols = line.split('\t')
        if len(cols) not in (4,5) or cols[0] in rows: raise ValueError('invalid legacy registry')
        L.safe_key(cols[0])
        rows[cols[0]] = cols
    return rows

LEASE_ACTION=('legacy .operator/lease custody present in a legacy operator home; v0 routing lets it override '
              'or fence the registry row, so the owner must settle and preserve it through the existing '
              'ops/lease.sh flow and retire the record before migration; nothing was changed; regenerate plan')

class LegacyLeaseCustody(ValueError):
    """A v0 home still has a lease record; migration has no lease disposition."""

def preserve_legacy(registry, rows):
    for key,cols in legacy(registry).items():
        # Version zero used mailroom-* keys; v1 reserves bridge-* roles.
        new_key = 'bridge-'+key[len('mailroom-'):] if key.startswith('mailroom-') else key
        if new_key not in rows: raise ValueError('legacy identity missing from proposed table')
        row = rows[new_key]
        home = Path(cols[2]).expanduser()
        # v0 ao_operator_resolve lets any lease record (held, assigned, released or
        # invalid) override or fence this raw row. Any presence, including a
        # directory or dangling link, is unconverted custody: refuse, never clear.
        if os.path.lexists(home/'.operator'/'lease'): raise LegacyLeaseCustody(str(home))
        if row['name'] != cols[1] or row['home'] != str(home): raise ValueError('legacy ownership mismatch')
        if len(cols)!=5 or cols[4] not in L.PROVIDERS:
            raise ValueError('unsupported legacy provider; owner must resolve without guessing')
        if row['active_provider'] != cols[4]: raise ValueError('migration cannot change active provider')
        if row[cols[4]+'_address'] != cols[3]: raise ValueError('legacy address missing from proposed table')

def legacy_clear(root, rows):
    state=Path(os.environ.get('AO_MAIL_LEGACY_STATE') or root/'state')
    hooks=Path(os.environ.get('AO_MAIL_LEGACY_HOOKS') or root/'hooks')
    bridge=Path(os.environ.get('AO_MAIL_LEGACY_BRIDGE') or config.inbox(root)/'.mailroom')
    def present(path): return os.path.lexists(path)
    def nonempty(path):
        if not present(path):return False
        M.folder(path)
        return next(path.iterdir(),None) is not None
    if present(state/'mailroom-pause') or present(hooks/'gate') or nonempty(state/'holds'):
        raise ValueError('legacy hold or owner gate present; no expiry inferred')
    box=config.inbox(root)
    if box.exists():
        M.folder(box)
        for path in box.glob('*/.claimed'):
            if nonempty(path):raise ValueError('legacy claimed custody present')
        for path in box.glob('*/.relay-pending'):
            if C.regular(path).st_size:raise ValueError('legacy pending custody present')
    if bridge.exists():
        M.folder(bridge)
        for provider in ('claude','codex'):
            folder=bridge/provider
            if not folder.exists():continue
            M.folder(folder)
            if any(C.basename(p.name) for p in folder.iterdir()):raise ValueError('legacy ring custody present')
            for name in ('handing','sending','fence','unknown','queue','claims','holding','escalating','t1'):
                if nonempty(folder/'.watcher'/name):raise ValueError('legacy watcher custody present')
    for row in rows.values():
        for name in ('new','cur'):
            if nonempty(Path(row['home'])/'.operator/inbox'/name):raise ValueError('legacy mailbox custody present')

def plan(root, proposed):
    profile = profile_path()
    data = L.read_bytes(profile)
    if os.environ.get('AO_MAIL_VERSION') != '0': raise ValueError('migration requires explicit version zero')
    rows = L.read_lanes(proposed)
    oracle = os.environ.get('AO_ORACLE_KEY','oracle')
    if oracle not in rows or rows[oracle]['role'] != 'oracle': raise ValueError('configured Oracle role required')
    if sum(r['role']=='oracle' for r in rows.values()) != 1: raise ValueError('one Oracle required')
    registry = Path(os.environ.get('AO_MAIL_LEGACY_REGISTRY') or root/'operators/REGISTRY.tsv')
    preimage = L.read_bytes(registry)
    preserve_legacy(registry,rows)
    legacy_clear(root,rows)
    return {'schema':'mailroom-migration-v1','profile':str(profile),
            'profile_sha256':signature(data),'registry':str(registry),'registry_sha256':signature(preimage),
            'lanes_sha256':signature(L.encode_lanes(rows)), 'lanes':[rows[k] for k in rows],
            'effects':['stage LANES.tsv','create mail folders','atomically set mailroom_version=1'],
            'required_owner_step':'quiesce all old relay, bridge, doorbell, lease and direct sender calls',
            'provider_effects':False,'grants_changed':False,'live_proof':'not measured'}

def publish(path,data):
    fd,tmp=tempfile.mkstemp(prefix='.mailroom-',dir=path.parent)
    try:
        with os.fdopen(fd,'wb') as stream:
            stream.write(data);stream.flush();os.fsync(stream.fileno())
        os.replace(tmp,path);C.sync_dir(path.parent)
    finally:
        if os.path.exists(tmp):os.unlink(tmp)

def apply(root, packet, *, quiesced=False):
    if not quiesced: raise ValueError('owner must confirm legacy callers stopped')
    if packet.get('schema')!='mailroom-migration-v1': raise ValueError('unsupported migration plan')
    profile=profile_path()
    M.folder(profile.parent)
    if packet.get('profile')!=str(profile): raise ValueError('profile identity mismatch')
    rows=L.validate_rows(packet['lanes'])
    encoded=L.encode_lanes(rows)
    if signature(encoded)!=packet['lanes_sha256']: raise ValueError('proposed table changed')
    target=config.lanes(root)
    M.folder(target.parent,create=True)
    with L.directory_lock(target.parent):
        raw=L.read_bytes(profile)
        if signature(raw)!=packet['profile_sha256'] or signature(L.read_bytes(Path(packet['registry'])))!=packet['registry_sha256']:
            raise ValueError('migration preimage changed; regenerate plan')
        preserve_legacy(Path(packet['registry']),rows)
        legacy_clear(root,rows)  # same checks under the apply lock, after preimage verification
        if os.path.lexists(target) and L.read_bytes(target)!=encoded: raise ValueError('existing LANES differs')
        M.folder(config.inbox(root),create=True)
        M.folder(config.sent(root),create=True)
        for name in ('logs','state',*rows): M.folder(config.inbox(root)/name,create=True)
        # Stage table before activation. A crash leaves old routing active and no v1 sender.
        publish(target,encoded)
        if L.read_bytes(target)!=encoded: raise ValueError('table readback mismatch')
        text=raw.decode()
        lines=[line for line in text.splitlines() if not re.match(r'^\s*mailroom_version\s*=',line)]
        new=('\n'.join(lines)+'\nmailroom_version=1\n').encode()
        if L.read_bytes(profile)!=raw: raise ValueError('profile changed before activation')
        publish(profile,new)
        if L.read_bytes(profile)!=new: raise ValueError('activation readback mismatch')
    return {'activated':True,'version':1,'lanes_sha256':signature(encoded),
            'legacy':'entry points refuse; old tables are inert','provider_effects':False}

def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--root',type=Path,default=config.root())
    sub=p.add_subparsers(dest='verb',required=True)
    q=sub.add_parser('plan');q.add_argument('--lanes',type=Path,required=True)
    q=sub.add_parser('apply');q.add_argument('--plan',type=Path,required=True);q.add_argument('--quiesced',action='store_true')
    a=p.parse_args(argv)
    try:
        result=plan(a.root,a.lanes) if a.verb=='plan' else apply(a.root,C.json_file(a.plan,LIMIT),quiesced=a.quiesced)
        print(json.dumps(result,sort_keys=True));return 0
    except LegacyLeaseCustody as error:
        print(json.dumps({'ok':False,'error':'migration-refused','reason':'legacy-lease-custody',
                          'home':str(error),'action':LEASE_ACTION}),file=sys.stderr)
        return 2
    except (OSError,ValueError,KeyError,TypeError):
        print(json.dumps({'ok':False,'error':'migration-refused','action':'check proposed identities, quiescence and exact preimages; regenerate plan'}),file=sys.stderr)
        return 2
if __name__=='__main__':raise SystemExit(main())
