"""Explicit bounded maintenance inside existing receipt folders and ledger.

No payload reads, deletion of receipts, background worker, index or new store.
"""
import mail_config as config
from contextlib import ExitStack
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import tempfile

import mail_check as C
import mail_cli as M
import mail_lanes as L

VERSION = 1
BATCH = 100
MAINTENANCE_LIMIT = 4 * 1024 * 1024


def archive_state(events):
    state = {'phase': 'committed', 'offset_after': 0}
    for event in events:
        if event['event'] == 'archive-maintenance':
            data = json.loads(event['detail'])
            if data.get('version') != VERSION or data.get('phase') not in ('planned', 'committed'):
                raise ValueError('archive maintenance metadata invalid')
            state = data
    return state


def archive_offset(events):
    state = archive_state(events)
    if state['phase'] != 'committed':
        raise ValueError('archive-maintenance-incomplete; resume explicit maintenance')
    value = state['offset_after']
    if type(value) is not int or value < 0:
        raise ValueError('archive offset invalid')
    return value


def row_bytes(event):
    return ('\t'.join(event[k] for k in ('at','lane','event','note','detail'))+'\n').encode()


def retain(events, pending):
    """Keep decisions, not an unbounded history: current caps and streak seeds."""
    from mail_metrics import aggregates, failed_episodes
    latest, episodes, keep, mandatory = {}, {}, set(), set()
    for i, event in enumerate(events):
        if event['event'] in ('read-observed','ring-attempt'):
            d = json.loads(event['detail'])
            if 'episode' in d:
                latest[event['lane']] = d['episode']
            if 'archive_count' in d:
                keep.discard(latest.get(('observation',event['lane']),-1))
                latest[('observation',event['lane'])] = i; keep.add(i)
        if event['event'] in ('ensure-attempt','archive-maintenance','provider-degradation','push-attempt','push-outcome','ring-consumed'):
            key = (event['event'],event['lane'])
            keep.discard(latest.get(key,-1));latest[key]=i;keep.add(i)
        if event['event'] in ('ring-attempt','ring-outcome'):
            d=json.loads(event['detail']);key=(event['lane'],d['episode'])
            item=episodes.setdefault(key,{'indices':[],'provider':d['provider']})
            item['indices'].append(i)
            if d['class']=='urgent' and event['note'] in pending.get(event['lane'],set()):
                mandatory.add(i)  # observation turnover must not erase unread urgent IDs
    seeds=aggregates(events);failed=failed_episodes(events)
    for provider in L.PROVIDERS:
        ordered=[key for key,item in episodes.items() if item['provider']==provider]
        selected=set(ordered[-3:])
        for value in seeds[provider]['degradation'] or []:
            lane,episode=value.split(':',1);selected.add((lane,episode))
        # Latest closed streak breaker: same first-attempt predicate as the metric.
        closed_break=[key for key in ordered if key not in failed and latest.get(key[0])!=key[1]]
        if closed_break:selected.add(closed_break[-1])
        for key in ordered:
            if latest.get(key[0])==key[1]:selected.add(key)
        for key in selected:
            keep.update(episodes[key]['indices'])
    keep.update(mandatory)
    # Refused-before-write rings sent nothing. Keep only each lane's latest such
    # pair, so a long outage cannot fill the ledger, while the latest ring number
    # survives for monotonic numbering.
    attempts={};freed=[]
    for i,event in enumerate(events):
        if event['event'] in ('ring-attempt','ring-outcome'):
            d=json.loads(event['detail'])
            key=(event['lane'],event['at'],event['note'],d.get('class'),d.get('attempt'),d.get('ring'))
            if event['event']=='ring-attempt':attempts[key]=i
            elif d.get('custody') in ('not-sent','not-started') and key in attempts and d.get('ring') is not None:
                freed.append((event['lane'],attempts[key],i))
    last={}
    for lane,a,o in freed:last[lane]=(a,o)
    for lane,a,o in freed:
        if last[lane]!=(a,o):keep.discard(a);keep.discard(o)
    # Single-reservation custody: an epoch never releases a ring, so every
    # outstanding targeted attempt (and its outcome row) survives whatever its
    # episode, including one a committed transition released (its witness is
    # canonical LANES, outside the ledger), and every retained settled attempt
    # keeps its exact ack, or it would resurrect. Target-less legacy rows block
    # nothing, so they keep the existing episode rules.
    from mail_dispatch import ring_settlement
    states,_=ring_settlement(events)
    live=set()
    for i,s in states.items():
        if s['state']=='outstanding':
            keep.add(i)
            if s['outcome_index'] is not None:keep.add(s['outcome_index'])
            d=json.loads(events[i]['detail'])
            live.add((events[i]['lane'],d.get('ring'),d.get('target'),d.get('generation')))
    # Claude relay commission/claim/result custody (mail_relay) lives and dies with its
    # exact targeted ring: kept while that ring is outstanding, so compaction neither
    # blocks a first claim nor permits a second; droppable once the ring settles.
    for i,event in enumerate(events):
        if event['event'] in ('relay-commission','relay-claim','relay-result'):
            d=json.loads(event['detail'])
            if isinstance(d,dict) and (event['lane'],d.get('ring'),d.get('target'),d.get('generation')) in live:
                keep.add(i)
    for i,s in states.items():
        if i in keep and s['ack_index'] is not None:keep.add(s['ack_index'])
    return [event for i,event in enumerate(events) if i in keep]


def compact_locked(root, events, pending, now):
    kept=retain(events,pending)
    data=b''.join(row_bytes(e) for e in kept)
    old=config.inbox(root) / 'mail-ledger.tsv'
    before=old.read_bytes() if old.exists() else b''  # caller already bounded this under writer lock
    detail={'version':VERSION,'prior_sha256':hashlib.sha256(before).hexdigest(),
            'kept_sha256':hashlib.sha256(data).hexdigest(),'kept_bytes':len(data),
            'history':'older counts unknown; retained custody rows only'}
    checkpoint=C.ledger_row(now,config.oracle_key(),'maintenance-checkpoint','-',json.dumps(detail,sort_keys=True))
    data=checkpoint+data
    from mail_dispatch import LEDGER_LIMIT
    if len(data)>LEDGER_LIMIT//2:
        raise ValueError('active custody exceeds maintenance bound; no compaction or reset')
    fd,tmp=tempfile.mkstemp(prefix='.mail-ledger-',dir=config.inbox(root))
    try:
        with os.fdopen(fd,'wb') as stream:
            stream.write(data);stream.flush();os.fsync(stream.fileno())
        os.replace(tmp,old);C.sync_dir(old.parent)
    finally:
        if os.path.exists(tmp):os.unlink(tmp)
    return {'bytes':len(data),'retained_events':len(kept)}


def signature(st):
    return [st.st_dev,st.st_ino,st.st_size,st.st_mtime_ns]


def maintain(root, lane, *, apply=False, now=None):
    """Dry-run by default; caller owns actual maintenance and capacity proof."""
    from mail_dispatch import bounded_events_unlocked, bounded_notes
    root=Path(root).absolute();now=now or dt.datetime.now(C.UTC)
    rows=L.read_lanes(config.lanes(root));L.resolve(rows,lane)
    with ExitStack() as stack:
        # Same lane locks as fetch/dispatch, then the stable ledger writer lock.
        for key in sorted(set(rows)|{config.oracle_key()}):
            directory=config.inbox(root)/key
            if directory.exists():stack.enter_context(L.directory_lock(directory))
        stack.enter_context(C.ledger_lock(root))
        events=bounded_events_unlocked(root,limit=MAINTENANCE_LIMIT)
        pending={key:{M.identity(p.name) for p in bounded_notes(config.inbox(root)/key)}
                 for key in rows if (config.inbox(root)/key).exists()}
        state=archive_state([e for e in events if e['lane']==lane])
        archive=config.sent(root)/lane
        moves=[]
        if state['phase']=='planned':
            moves=state['moves'];plan=state
            if not isinstance(moves,list) or len(moves)>BATCH:raise ValueError('maintenance plan invalid')
        else:
            if archive.exists():
                M.folder(archive)
                for n,path in enumerate(archive.iterdir(),1):
                    if n>10000:raise ValueError('archive discovery bound; no changes')
                    if not C.basename(path.name):continue
                    if any(ord(c)<32 or ord(c)==127 for c in path.name):raise ValueError('unsafe archive name')
                    if M.find(archive,M.identity(path.name))!=path:raise ValueError('duplicate archive identity')
                    moves.append({'name':path.name,'stat':signature(C.regular(path))})
                    if len(moves)==BATCH:break
            offset=state['offset_after']
            plan={'version':VERSION,'phase':'planned','offset_before':offset,'offset_after':offset+len(moves),'moves':moves}
        result={'dry_run':not apply,'lane':lane,'move_count':len(moves),
                'lookup':'v1: flat compatibility + one hash bucket, at most12 exact metadata probes per ID',
                'receipt_bodies':'immutable and never opened','old_ledger_bytes':(config.inbox(root) / 'mail-ledger.tsv').stat().st_size if (config.inbox(root) / 'mail-ledger.tsv').exists() else 0}
        if not apply:
            result['proposed_retained_events']=len(retain(events,pending));return result
        # First compaction leaves enough room for the bounded durable move plan.
        result['compaction']=compact_locked(root,events,pending,now)
        if moves:
            if state['phase']!='planned':
                C.append_ledger_unlocked(root,now,lane,'archive-maintenance','-',json.dumps(plan,sort_keys=True))
            for item in moves:
                name=item['name']
                if not C.basename(name) or any(ord(c)<32 or ord(c)==127 for c in name):raise ValueError('move name invalid')
                bucket=hashlib.sha256(M.identity(name).encode()).hexdigest()[:2]
                source=archive/name;dest=archive/'.receipts-v1'/bucket/name
                M.folder(dest.parent,create=True)
                if os.path.lexists(dest):
                    if os.path.lexists(source) or signature(C.regular(dest))!=item['stat']:
                        raise ValueError('retained receipt conflict; no overwrite')
                else:
                    if signature(C.regular(source))!=item['stat']:raise ValueError('receipt changed; resume required')
                    M.rename_no_replace(source,dest);C.sync_dir(dest.parent);C.sync_dir(archive)
            C.append_ledger_unlocked(root,now,lane,'archive-maintenance','-',
                json.dumps({'version':VERSION,'phase':'committed','offset_after':plan['offset_after']},sort_keys=True))
        # Verify exact prefix hash/rows and the offset; interrupted plans remain
        # fail-closed until this same explicit command resumes them.
        final=bounded_events_unlocked(root,limit=MAINTENANCE_LIMIT)
        result['archive_offset']=archive_offset([e for e in final if e['lane']==lane])
        result['compaction']=compact_locked(root,final,pending,now)
        bounded_events_unlocked(root)
        return result
