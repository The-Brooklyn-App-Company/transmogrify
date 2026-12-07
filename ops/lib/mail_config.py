"""Profile values exported by ops/mail; no private default paths or identity."""
import os
from pathlib import Path

def root():
    value = os.environ.get('AO_HOME')
    return Path(value or '/nonexistent/transmogrify-profile-required')

def inbox(home):
    return Path(os.environ.get('AO_MAIL_INBOX') or Path(home) / 'inbox')

def lanes(home):
    return Path(os.environ.get('AO_MAIL_LANES') or Path(home) / 'operators/LANES.tsv')

def keeper(home):
    return Path(os.environ.get('AO_MAIL_KEEPER') or lanes(home).parent / 'ORACLE-LOCK')

def grants_file(home):
    """The owner's GRANTS.md; the holder-approval relay is enabled only by its opt-in grant."""
    return Path(os.environ.get('AO_GRANTS_FILE') or Path(home) / 'operators/GRANTS.md')

def approval_journal(home):
    """The owner's dated source journal; relayed words must already appear there."""
    return Path(os.environ.get('AO_APPROVAL_JOURNAL') or Path(home) / 'JOURNAL.md')

def _configured_command(env_name, label):
    value = os.environ.get(env_name, '')
    if not value:
        return None
    path = Path(value)
    if not path.is_absolute() or '..' in path.parts:
        raise ValueError(label + ' must be an absolute normalized path')
    return path

def grant_reader_command():
    return _configured_command('AO_MAIL_GRANT_READER', 'grant reader command')

def primary_gate_command():
    return _configured_command('AO_MAIL_PRIMARY_GATE', 'primary gate command')

DEFAULT_PRIMARY_DOCUMENTS = {
    'AGENTS.md': 32768,
    'BACKLOG.md': 32768,
    'SCHEDULES.md': 32768,
    'KIT.local.md': 8192,
    'MANDATE.md': 16384,
}

def primary_documents():
    raw = os.environ.get('AO_MAIL_PRIMARY_DOCS', '').strip()
    if not raw:
        return dict(DEFAULT_PRIMARY_DOCUMENTS)
    docs = {}
    items = [part.strip() for part in raw.split(',') if part.strip()]
    if not items or len(items) > 16:
        raise ValueError('invalid primary documents configuration')
    for item in items:
        name, sep, limit_raw = item.partition(':')
        name = name.strip()
        if (not name or name == '.' or name.startswith('/') or '..' in Path(name).parts
                or os.path.normpath(name) != name
                or any(ord(c) < 32 or ord(c) == 127 for c in name)
                or name == 'JOURNAL.md' or name in docs):
            raise ValueError('invalid primary document path')
        if sep:
            if not limit_raw.strip().isdigit():
                raise ValueError('invalid primary document size bound')
            limit = int(limit_raw.strip())
            if not 1 <= limit <= 65536:
                raise ValueError('primary document size bound out of range')
        else:
            limit = 32768
        docs[name] = limit
    return docs

def command(): return Path(__file__).resolve().parent.parent / 'mail'
def real_adapters(): return Path(__file__).resolve().parent.parent / 'adapters/mail'
def adapters():
    selected = os.environ.get('AO_MAIL_TEST_ADAPTERS')
    if selected:
        path = Path(selected)
        if os.environ.get('AO_MAIL_FIXTURE_MODE') != 'on' or not path.is_absolute() or path.resolve() == real_adapters().resolve() or root().resolve() not in path.resolve().parents:
            raise ValueError('fixture adapter directory refused')
        return path
    return real_adapters()
def fixture_guard(): return os.environ.get('TRANSMOGRIFY_MAIL_TEST') == '1' or os.environ.get('AO_MAIL_FIXTURE_MODE') == 'on'

def helper(): return Path(__file__).resolve().parent / 'codex-mail-helper.cjs'
def grants_command(): return Path(__file__).resolve().parent.parent / 'grants.sh'
def push_command():
    value = os.environ.get('AO_MAIL_PUSH')
    if not value: raise ValueError('no push command configured')
    return Path(value)

def oracle_key(): return os.environ.get('AO_ORACLE_KEY','oracle')

def sent(home): return Path(os.environ.get('AO_MAIL_SENT') or inbox(home) / 'sent')

def is_archive_lane(directory):
    configured = os.environ.get('AO_MAIL_SENT')
    return Path(directory).parent == Path(configured) if configured else Path(directory).parent.name == 'sent'

def profile():
    value = os.environ.get('AO_PROFILE')
    if not value: raise ValueError('explicit profile identity required')
    return Path(value).expanduser().resolve(strict=True)

def legacy_state(home): return Path(os.environ.get('AO_MAIL_LEGACY_STATE') or Path(home)/'state')
def legacy_hooks(home): return Path(os.environ.get('AO_MAIL_LEGACY_HOOKS') or Path(home)/'hooks')
def legacy_hold_paths(home,lane):
    return (legacy_state(home)/'holds'/lane,legacy_state(home)/'mailroom-pause',legacy_hooks(home)/'gate')
