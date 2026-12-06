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
