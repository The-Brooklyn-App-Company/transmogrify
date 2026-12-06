"""Bound direct-project Antigravity nudges; no native API or policy attestation."""
import mail_config as config
import argparse
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import uuid

import mail_cli as mail
import mail_check as check
from mail_lanes import read_lanes, resolve
from agy_file_transport import AGYFileClientAdapter, resolve_binding, _parse_pins, _safe_basename

TEXT_LIMIT = 24 * 1024  # Declared common source limit, not measured native admission.
PATH = 'antigravity-file'
import mail_agy_wait as _wait


class Refused(Exception):
    """Safe fixed reason only; never wrap raw errors or private binding metadata."""


def report(reason, outcome='unavailable'):
    return {'path':PATH, 'reason':reason, 'fallback_count':0, 'outcome':outcome}


def route_for(root, address, generation=None):
    rows = read_lanes(config.lanes(root))
    matches = [row for row in rows.values() if row['active_provider']=='antigravity'
               and row['antigravity_address']==address]
    if len(matches)!=1:
        raise Refused('agy-binding-unavailable')
    row = resolve(rows,matches[0]['key'])
    if generation is not None and (type(generation) is not int or generation!=row['generation']):
        raise Refused('agy-route-parked')
    return row


def bound(root,address,generation=None):
    row = route_for(root,address,generation)
    binding = resolve_binding(row['home'],address)
    client = AGYFileClientAdapter(binding['workspace'],binding['mailbox'],address,
                                 binding['projectId'],expected_pins=binding['pins'])
    return row,binding,client


def guard(client,now=None):
    mailbox = client.paths[1]
    # Preserve STOP including an unreadable/broken-symlink marker. No marker body.
    if os.path.lexists(mailbox/'STOP'):
        raise Refused('agy-held')
    budget = mailbox/'budget.json'
    if os.path.lexists(budget):
        # Reuse the reviewed budget semantics, but refuse a non-regular link before
        # that metadata reader can follow it. Missing budget remains optional.
        check.regular(budget)
        event,_ = _wait._check_guards(mailbox/'STOP',budget,None,now or _wait._now())
        if event is not None:
            raise Refused('agy-held')
    client._verify_pins()


def ring(root,address,mode,text,attempt):
    # Never relabel queue as steer or silently retry the same path as a second.
    if mode=='steer':return report('unsupported-steer')
    if attempt==2:return report('second-path-unavailable')
    if mode!='queue' or attempt!=1:return report('invalid-ring')
    if not text or '\x00' in text or len(text.encode('utf-8'))>TEXT_LIMIT:
        return report('text-limit')
    published=False
    def linked():
        nonlocal published
        published=True
    try:
        row,binding,client=bound(root,address)
        guard(client)
        token=uuid.uuid4().hex  # Envelope identifier only; no attempt journal.
        name,_,data=client._request(token,text,hashlib.sha256(text.encode('utf-8')).hexdigest(),'queue')
        with client._directories() as inbox:
            guard(client)
            # Recheck sole route authority immediately before publication.
            current=route_for(root,address,row['generation'])
            if current!=row:raise Refused('agy-route-parked')
            client._publish_exclusive(inbox,name,data,on_linked=linked)
            client._verify_pins()
        return report('requested','submitted')
    except Refused as exc:
        return report(str(exc))
    except (OSError,ValueError,KeyError,TypeError):
        return report('agy-publication-unknown' if published else 'agy-binding-unavailable')


def correlated_ring(root,row,text):
    """Recognize the existing canonical fetch; this is correlation, not authority."""
    if not isinstance(text,str):return None
    match=re.search(r' --ring ([1-9][0-9]{0,9})$',text)
    if match is None:return None
    ring=int(match.group(1))
    if ring>2**31-1:return None
    from mail_dispatch import command
    return ring if text=='You have mail. Run: '+command(root,row,ring) else None


def receive(root,address,generation,project,workspace,mailbox,input_name,output):
    """Claims are checked, not authenticated. Run only in the accepted native context.

    Validate the existing envelope, ignore its text as authority, run the exact
    common fetch in this process, then remove only this unchanged transport file.
    No .started marker/outbox receipt/journal/observe path exists. A crash may
    repeat the harmless nudge; archive membership remains the fetch receipt.
    """
    row,binding,client=bound(root,address,generation)
    if (project!=binding['projectId'] or workspace!=binding['workspace'] or mailbox!=binding['mailbox']):
        raise Refused('agy-binding-unavailable')
    guard(client)
    name=_safe_basename(input_name)
    with client._directories() as inbox:
        before=os.stat(name,dir_fd=inbox,follow_symlinks=False)
        data=client._read(inbox,name)
        if data is None:raise Refused('agy-nudge-invalid')
        envelope=json.loads(data)
        if not isinstance(envelope,dict):raise Refused('agy-nudge-invalid')
        _parse_pins(envelope.get('directoryPins'))
        expected_name,expected,_=client._request(envelope.get('attemptId'),envelope.get('text'),
                                                envelope.get('payloadSha256'),envelope.get('mode'))
        if (name!=expected_name or envelope!=expected
                or client._stamp(before)!=client._stamp(os.stat(name,dir_fd=inbox,follow_symlinks=False))):
            raise Refused('agy-nudge-invalid')
        guard(client)
        # mail next independently rechecks generation/holds under its inbox flock
        # before any note body opens; transported text is never executed/printed.
        ring=correlated_ring(root,row,envelope.get('text'))
        fetched=mail.next_mail(Path(root),row['key'],generation,'antigravity',address,output,ring=ring)
        if fetched['parked']:raise Refused('agy-route-parked')
        guard(client)
        if client._stamp(before)!=client._stamp(os.stat(name,dir_fd=inbox,follow_symlinks=False)):
            raise Refused('agy-nudge-changed')
        os.unlink(name,dir_fd=inbox)
        os.fsync(inbox)
        client._verify_pins()
    return {'transport':'removed','read':fetched['read'],'remaining':fetched['remaining'],
            'ring_consumed':fetched.get('ring_consumed','not-requested'),
            'native_identity':'unattested','handling':'not-attested'}


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root',type=Path,default=config.root())
    sub=parser.add_subparsers(dest='command',required=True)
    p=sub.add_parser('ring');p.add_argument('address');p.add_argument('mode');p.add_argument('text');p.add_argument('attempt',type=int)
    p=sub.add_parser('status');p.add_argument('address')
    sub.add_parser('ensure')
    p=sub.add_parser('receive')
    for field in ('address','project','workspace','mailbox','input'):
        p.add_argument('--'+field,required=True)
    p.add_argument('--generation',type=int,required=True)
    args=parser.parse_args(argv)
    try:
        if args.command=='ring':result=ring(args.root,args.address,args.mode,args.text,args.attempt)
        elif args.command=='status':result={'state':'unknown','reason':'metadata-unavailable'}
        elif args.command=='ensure':result=report('agy-rearm-held')
        else:
            receive(args.root,args.address,args.generation,args.project,args.workspace,args.mailbox,args.input,sys.stdout.buffer)
            return 0
        print(json.dumps(result,sort_keys=True))
        return 2 if result.get('outcome')=='unavailable' else 0
    except Refused as error:
        reason=str(error)
        if reason not in {'agy-binding-unavailable','agy-route-parked','agy-held','agy-nudge-invalid','agy-nudge-changed'}:
            reason='agy-receiver-refused'
        try:ignore=_safe_basename(getattr(args,'input',None))
        except (ValueError,TypeError):ignore=None
        print(json.dumps({'state':'parked' if reason=='agy-route-parked' else 'blocked','reason':reason,'ignore':ignore}),file=sys.stderr)
        return 2
    except (OSError,ValueError,KeyError,TypeError):
        # No envelope text, bindings, addresses, filesystem or raw errors.
        try:ignore=_safe_basename(getattr(args,'input',None))
        except (ValueError,TypeError):ignore=None
        print(json.dumps({'state':'blocked','reason':'agy-receiver-refused','ignore':ignore}),file=sys.stderr)
        return 2


if __name__=='__main__':raise SystemExit(main())
