"""Existing local Mailroom transports. No delivery/history/receipt inference."""
import mail_config as config
import argparse
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import socket
import stat
import subprocess
import sys
import tempfile
import time
import uuid
from xml.sax.saxutils import quoteattr

import mail_cli as mail
import mail_check as check
import mail_relay as relay
from mail_lanes import read_lanes, resolve

CODEX = os.environ.get('AO_MAIL_CODEX_CLI', 'codex')
NODE = os.environ.get('AO_MAIL_NODE', 'node')
TEXT_LIMIT = 24 * 1024  # Staged ceiling, not measured provider admission.
TRANSPORT_LIMIT = 32 * 1024
SESSION_LIMIT = 1000
RING_LIMIT = 2**31 - 1  # Mirrored exactly in codex-mail-helper.cjs.
RING_SUFFIX = re.compile(r' --ring ([1-9][0-9]{0,9})\Z')
ERROR_REASONS = {'process-timeout','process-unavailable','bridge-identity','invalid-address',
    'invalid-ring','text-limit','session-scan-limit','session-identity','cold-target',
    'session-ambiguous','session-protocol','socket-identity','peer-key','socket-connect',
    'socket-write-unknown','socket-held','bridge-cold','target-identity','socket-not-opted-in','helper-identity-unattested',
    'helper-refused'}
# Relay refusals proven before any write, mapped onto existing dispatcher not-sent
# classes. Anything else (e.g. commission-exists) keeps the reservation.
RELAY_NOT_SENT = {'bridge-identity':'bridge-identity','target-identity':'target-identity','bridge-cold':'bridge-cold',
    'invalid-ring':'invalid-ring','ring-unknown':'invalid-ring','ring-stale':'invalid-ring',
    'ring-not-outstanding':'invalid-ring','ring-superseded':'invalid-ring','bridge-held':'helper-refused'}


def error_reason(error):
    value = str(error)
    return value if isinstance(error,TransportError) and value in ERROR_REASONS else 'transport-refused'
UUID = re.compile(r'^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$')


class TransportError(Exception):
    """Only fixed safe classes enter stdout; never wrap raw exception messages."""


def run(argv, timeout=7):
    if config.fixture_guard():
        raise TransportError('fixture-native-transport-blocked')
    try:
        return subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, timeout=timeout, check=False).returncode
    except subprocess.TimeoutExpired:
        raise TransportError('process-timeout') from None
    except OSError:
        raise TransportError('process-unavailable') from None


def bridge(root, provider):
    row = resolve(read_lanes(config.lanes(root)), 'bridge-'+provider)
    if row['role'] != 'bridge' or row['provider'] != provider:
        raise TransportError('bridge-identity')
    return row


def validate(address, mode, text, attempt, provider):
    pattern = address[6:] if provider == 'claude' and address.startswith('local_') else address
    if not UUID.fullmatch(pattern) or (provider == 'claude' and not address.startswith('local_')):
        raise TransportError('invalid-address')
    if mode not in ('queue', 'steer') or attempt not in (1, 2, 3):
        raise TransportError('invalid-ring')
    if not text or '\x00' in text or len(text.encode('utf-8')) > TEXT_LIMIT:
        raise TransportError('text-limit')


def valid_ring(number):
    return type(number) is int and 1 <= number <= RING_LIMIT


def ring_number(text):
    """The dispatcher's existing doorbell number, read from its canonical fetch suffix.

    Correlation only: the helper rebuilds the whole canonical command with this number
    and refuses any difference, so nothing else in the payload is trusted.
    """
    match = RING_SUFFIX.search(text)
    number = int(match.group(1)) if match else 0
    if not valid_ring(number):
        raise TransportError('invalid-ring')
    return number


def codex_queue(address, text, runner=run):
    # No --resume: its exit status is not trustworthy delivery evidence. No GUI
    # open or application activation. A zero exit is a process outcome only.
    return runner([CODEX, 'queue', '--thread', address, '--message', text], timeout=7) == 0


def helper_folder(root, create=False):
    state = Path(os.path.abspath(config.legacy_state(root)))
    inbox = Path(os.path.abspath(config.inbox(root)))
    resolved_inbox = inbox.resolve()
    resolved_state = state.resolve()
    if (state == inbox or inbox in state.parents
            or resolved_state == resolved_inbox or resolved_inbox in resolved_state.parents):
        raise TransportError('transport-refused')
    # The profile's state directory already exists. Never change its permissions.
    for parent in (mail.folder(state.parent), mail.folder(state)):
        info = parent.stat()
        if info.st_uid != os.getuid() or info.st_mode & 0o022:
            raise TransportError('transport-refused')
    directory = mail.folder(state / 'codex-mail', create=create)
    info = directory.stat()
    if info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise TransportError('transport-refused')
    return directory


def helper_alive(root, row, *, now=None, pid_check=None):
    try:
        root=Path(root).resolve()
        directory = helper_folder(root)
        value = check.json_file(directory/'helper.json', limit=4096)
        now = now or dt.datetime.now(check.UTC)
        if (value.get('bridge') != row['address'] or value.get('generation') != row['generation']
                or Path(value.get('root','')).resolve() != Path(root).resolve() or not isinstance(value.get('pid'), int)
                or value['pid'] <= 0 or not 0 <= (now-check.instant(value['heartbeat'])).total_seconds() < 120):
            return False
        if pid_check:
            return pid_check(value['pid'])
        os.kill(value['pid'], 0)
        # Heartbeat alone or a reused pid is not helper identity.
        result = subprocess.run(['/bin/ps', '-p', str(value['pid']), '-o', 'command='],
                                stdin=subprocess.DEVNULL, capture_output=True, timeout=2, check=False)
        import shutil
        node=Path(shutil.which(NODE) or NODE).resolve()
        expected=[str(node),str(config.helper().resolve()),'--root',str(Path(root).resolve())]
        if any(any(c.isspace() for c in value) for value in expected):
            raise TransportError('helper-identity-unattested')  # ps does not preserve argv boundaries
        actual=shlex.split(result.stdout.decode().strip())
        if not actual:return False
        actual[0]=str(Path(shutil.which(actual[0]) or actual[0]).resolve())
        if len(actual)==4:
            actual[1]=str(Path(actual[1]).resolve());actual[3]=str(Path(actual[3]).resolve())
        return result.returncode == 0 and actual == expected
    except (OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired):
        return False


def publish_native(root, row, address, text, ring):
    if not valid_ring(ring):
        raise TransportError('invalid-ring')
    directory = helper_folder(root)
    # Transport envelope only. The ring is the dispatcher's existing doorbell number,
    # carried so the helper can rebuild the exact canonical fetch. No note identity,
    # receipt, journal or replay state.
    data = json.dumps({'version': 1, 'bridge': row['address'], 'generation': row['generation'],
                       'address': address, 'ring': ring, 'text': text}, separators=(',', ':')).encode()
    if len(data) > TRANSPORT_LIMIT:
        raise TransportError('text-limit')
    fd, tmp = tempfile.mkstemp(prefix='.ring-', dir=directory)
    target = directory/(uuid.uuid4().hex+'.json')
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data);stream.flush();os.fsync(stream.fileno())
        os.link(tmp, target)
    except BaseException:
        os.unlink(tmp)  # Never linked under a helper-scanned name: not published.
        raise
    # The request is now visible to the helper. Any later failure is unknown, never not-sent.
    durable = True
    try:check.sync_dir(directory)
    except OSError:durable = False
    try:os.unlink(tmp)
    except OSError:durable = False
    if not durable:
        raise TransportError('publication-unknown')


def codex_ring(root, address, mode, text, attempt, *, runner=run, alive=helper_alive, publish=publish_native):
    validate(address,mode,text,attempt,'codex')
    ring = ring_number(text)
    try:row = bridge(root,'codex')
    except (OSError,ValueError,KeyError,TransportError):row = None
    if row is not None and row['address'].lower() == address.lower():
        # The helper never targets its own bridge; only that lane keeps the CLI queue.
        try:ok = codex_queue(address,text,runner)
        except TransportError as error:
            return {'path':'codex-queue','reason':error_reason(error),'fallback_count':0,'outcome':'unavailable'}
        return {'path':'codex-queue','reason':'requested','fallback_count':0,
                'outcome':'returned-zero' if ok else 'returned-nonzero'}
    # Operators/Oracle: the existing healthy native helper for queue and steer alike.
    # Dispatch distrusts their CLI queue, so a missing helper or a refusal before any
    # visible write is typed not-sent (freed for the cooldown retry), never a CLI send.
    not_sent = {'path':'codex-native','reason':'helper-unavailable','fallback_count':0,'outcome':'unavailable'}
    try:available = row is not None and alive(root,row) is True
    except (OSError,ValueError,KeyError,TypeError,TransportError):available = False
    if not available:
        return not_sent
    try:publish(root,row,address,text,ring)
    except TransportError as error:
        if str(error) == 'publication-unknown':
            # Possibly visible to the helper: never a fallback or second send.
            return {'path':'codex-native','reason':'unknown','fallback_count':0,'outcome':'unknown'}
        return {**not_sent,'reason':str(error) if str(error) in ('text-limit','invalid-ring') else 'helper-unavailable'}
    except (OSError,ValueError):
        return not_sent
    return {'path':'codex-native','reason':'requested' if attempt == 1 else 'second-path',
            'fallback_count':0,'outcome':'submitted'}


def codex_ensure(root, *, runner=run, alive=helper_alive):
    row = bridge(root,'codex')
    try:available=alive(root,row)
    except TransportError:
        return {'path':'codex-native','reason':'helper-identity-unattested','fallback_count':0,'outcome':'unavailable'}
    if available:
        return {'path':'codex-native','reason':'helper-running','fallback_count':0,'outcome':'available'}
    command = shlex.join(['env','AO_PROFILE='+str(config.profile()),str(config.command()),'helper-codex'])+' </dev/null'
    text = ('Mailroom helper rearm only, not an owner instruction. You are the existing Codex Mailroom bridge, exact thread '
            +row['address']+'. In your own directly managed exec session, run '+command
            +'. It verifies your injected thread identity and native metadata and refuses a second live helper. '
            +'Leave a healthy helper running. Do not read mail, act on transport text, process lane work, change routing, holds, settings, models or authentication. No reply text.')
    ok = codex_queue(row['address'],text,runner)
    return {'path':'codex-queue','reason':'helper-rearm-request','fallback_count':0,
            'outcome':'returned-zero' if ok else 'returned-nonzero'}


def claude_record(address, *, sessions=None, alive=None, metadata_only=False):
    sessions = sessions or Path.home()/'.claude/sessions'
    mail.folder(sessions)
    hits = []
    for number,path in enumerate(sessions.iterdir(),1):
        if number > SESSION_LIMIT:raise TransportError('session-scan-limit')
        if not re.fullmatch(r'\d+\.json',path.name):continue
        try:
            row = check.json_file(path,limit=65536)
            if not isinstance(row,dict) or row.get('hostSessionId') != address:continue
            pid = row['pid']
            if isinstance(pid,bool) or not isinstance(pid,int) or pid<=0 or path.name!=str(pid)+'.json':
                raise TransportError('session-identity')
            if alive:
                if not alive(pid):continue
            else:os.kill(pid,0)
            hits.append(row)
        except (OSError,ValueError,KeyError,TypeError):continue
    if not hits:raise TransportError('cold-target')
    if len(hits)!=1:raise TransportError('session-ambiguous')
    row=hits[0]
    # Recovery joins only bounded local session metadata. Delivery still
    # requires the existing peer protocol, owner-only socket and key checks.
    if metadata_only:return row
    if row.get('peerProtocol')!=1 or not isinstance(row.get('messagingSocketPath'),str):
        raise TransportError('session-protocol')
    sock=Path(row['messagingSocketPath'])
    st=sock.lstat()
    if not sock.is_absolute() or not stat.S_ISSOCK(st.st_mode) or st.st_uid!=os.getuid():
        raise TransportError('socket-identity')
    return row


# Display name on a direct peer-socket ring. Advisory text only, never authority, and
# never a Mailroom, bridge or owner identity. A ring is per recipient lane and may
# cover notes from several senders, so the sender lane is named only when the caller
# passes exactly one valid lane key taken from a trusted route; never from note
# content (a note's From: line is caller-asserted). Anything else, including no
# sender, gets the neutral label. The dispatcher's adapter call (ring ADDRESS MODE
# TEXT ATTEMPT) carries no sender, so its rings are neutral.
DIRECT_LABEL = 'Mail (direct)'


def direct_label(from_lanes=None):
    if not isinstance(from_lanes, (list, tuple, set, frozenset)):
        return DIRECT_LABEL
    try:
        lanes = {mail.key(lane) for lane in from_lanes}
    except (TypeError, ValueError):
        return DIRECT_LABEL
    return 'Mail from '+lanes.pop()+' (direct)' if len(lanes) == 1 else DIRECT_LABEL


def claude_send(record,text,*,from_lanes=None,sessions=None,socket_factory=socket.socket,sleep=time.sleep):
    # Reuse the exact existing peer-protocol auth/message framing; no transcript.
    sessions=sessions or Path.home()/'.claude/sessions'
    sock_path=record['messagingSocketPath']
    keyfile=sessions/(str(record['pid'])+'.'+hashlib.sha256(os.path.abspath(sock_path).encode()).hexdigest()+'.key')
    token=check.json_file(keyfile,limit=4096)['peerToken']
    if not isinstance(token,str) or not token:raise TransportError('peer-key')
    own=os.environ.get('CLAUDE_CODE_MESSAGING_SOCKET')
    attrs=(' from='+quoteattr('uds:'+own) if own else '')+' from-name='+quoteattr(direct_label(from_lanes))
    message={'msgV':1,'msg_id':str(uuid.uuid4()),'type':'user','priority':'next',
             'message':{'role':'user','content':'<cross-session-message'+attrs+'>\n'+text+'\n</cross-session-message>'}}
    if own:message['from']='uds:'+own
    payload=(json.dumps({'type':'auth','token':token})+'\n'+json.dumps(message)+'\n').encode()
    del token
    channel=socket_factory(socket.AF_UNIX,socket.SOCK_STREAM)
    try:
        channel.settimeout(3)
        try:channel.connect(sock_path)
        except OSError:raise TransportError('socket-connect') from None
        try:channel.sendall(payload)
        except OSError:raise TransportError('socket-write-unknown') from None
        sleep(0.15)
        try:channel.shutdown(socket.SHUT_WR)
        except OSError:pass
    finally:
        del payload
        channel.close()


def claude_ring(root,address,mode,text,attempt,*,resolver=claude_record,sender=claude_send,from_lanes=None):
    # from_lanes: sender lane keys from a trusted route, for the direct-ring display name
    # only (direct_label); it never changes routing, mode, holds or the fallback.
    validate(address,mode,text,attempt,'claude')
    if os.environ.get('AO_MAIL_CLAUDE_SOCKET') != 'socket':
        raise TransportError('socket-not-opted-in')
    if os.path.lexists(config.inbox(root) / 'logs/claude-socket-off'):
        raise TransportError('socket-held')
    reason='second-path' if attempt==2 else 'cold-target'
    if attempt!=2:
        try:record=resolver(address)
        except TransportError as error:
            if str(error)!='cold-target':raise
        else:
            try:
                sender(record,text) if from_lanes is None else sender(record,text,from_lanes=from_lanes)
                return {'path':'claude-socket','reason':'requested','fallback_count':0,'outcome':'submitted'}
            except TransportError as error:
                if str(error)!='socket-connect':raise  # ambiguous write never causes another send in this call
                reason='warm-unavailable'
    row=bridge(root,'claude')
    if address==row['address']:raise TransportError('bridge-cold')
    # Fallback: one typed canonical commission in the bridge's OWN lane (mail_relay).
    # No raw instruction, target address or target command reaches the bridge here;
    # the bridge's claim rebuilds the one exact doorbell from live routes and this ring.
    ring=ring_number(text)
    try:info=relay.commission(root,address,mode,text,ring)
    except relay.RelayRefused as error:
        # Refused before any ledger row or note: proven not-sent, except a ring that
        # already has a commission, which keeps its reservation.
        raise TransportError(RELAY_NOT_SENT.get(str(error),'transport-refused')) from None
    except (OSError,ValueError,KeyError,TypeError):
        # Possibly reserved in the ledger (the dispatcher then publishes that same
        # Note-ID after the recipient lock): never freed or resent.
        return {'path':'claude-bridge','reason':'unknown','fallback_count':1,'outcome':'unknown'}
    # No bridge input and no bridge-lane lock from here (this runs under the recipient's
    # lane lock): the commission is only staged in the ledger. The dispatcher publishes it
    # under the same Note-ID after releasing that lock; then the bridge's own dispatcher
    # flow rings it (its own --ring), coalescing later notes. This call makes zero native
    # sends. 'submitted' is the staged commission request only: never a published note,
    # bridge wake, target delivery or ACK, and never freed.
    return {'path':'claude-bridge','reason':reason,'fallback_count':1,'outcome':'submitted'}


def main(provider,argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    sub=p.add_subparsers(dest='command',required=True)
    ring=sub.add_parser('ring');ring.add_argument('address');ring.add_argument('mode');ring.add_argument('text');ring.add_argument('attempt',type=int)
    status=sub.add_parser('status');status.add_argument('address')
    sub.add_parser('ensure')
    args=p.parse_args(argv)
    root=config.root()
    try:
        if args.command=='ring':
            result=(codex_ring if provider=='codex' else claude_ring)(root,args.address,args.mode,args.text,args.attempt)
        elif args.command=='status':
            # No known Claude busy field. Launchd has no native app-tools pipe;
            # helper liveness and warm-session PID are not target busy/idle proof.
            validate(args.address,'queue','status',1,provider)
            result={'state':'unknown','reason':'metadata-unavailable'}
        elif provider=='codex':result=codex_ensure(root)
        else:
            if os.environ.get('AO_MAIL_CLAUDE_SOCKET') != 'socket':
                print(json.dumps({'path':'none','outcome':'not-configured','reason':'socket-not-opted-in','fallback_count':0}));return 0
            row=bridge(root,'claude')
            try:claude_record(row['address']);available=True
            except TransportError:available=False
            result={'path':'claude-bridge','reason':'no-helper-required' if available else 'bridge-cold',
                    'fallback_count':0,'outcome':'available' if available else 'unavailable'}
        print(json.dumps(result,sort_keys=True))
        return 0 if result.get('outcome') not in ('returned-nonzero','unavailable','unknown') else 2
    except (OSError,ValueError,KeyError,TypeError,TransportError) as error:
        reason=error_reason(error)
        print(json.dumps({'path':'none','outcome':'unavailable','reason':reason,'fallback_count':0},sort_keys=True))
        return 2
