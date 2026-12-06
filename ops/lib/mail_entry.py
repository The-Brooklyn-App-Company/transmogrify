"""Single public command dispatch; imports only the selected bounded operation."""
import json
import sys
from pathlib import Path
import mail_config as config

def main():
    args = sys.argv[1:]
    if not args: return 2
    verb = args.pop(0)
    modules = {'check':'mail_check','tick':'mail_tick','health':'mail_health',
               'switch':'mail_switch','lanes':'mail_lanes','migrate':'mail_migrate',
               'relay':'mail_relay'}  # Claude bridge commission claim/result only
    try:
        import os
        if os.environ.get('AO_MAIL_VERSION') != '1' and verb not in ('migrate','lanes'):
            raise ValueError('mailroom v1 not activated; use mail migrate')
        if verb == 'helper-codex':
            node = os.environ.get('AO_MAIL_NODE')
            if not node or not os.environ.get('AO_MAIL_CODEX_SERVER'): raise ValueError('configured native runtime required')
            os.execvp(node,[node,str(config.helper()),'--root',str(config.root())])
        if verb.startswith('adapter-'):
            provider = verb.removeprefix('adapter-')
            if provider == 'antigravity':
                from mail_agy import main as execute
                return execute(['--root',str(config.root()),*args])
            if provider in ('claude','codex'):
                from mail_adapters import main as execute
                return execute(provider,args)
            raise ValueError('unknown provider')
        if verb == 'receive-antigravity':
            from mail_agy import main as execute
            return execute(['--root',str(config.root()),'receive',*args])
        if verb == 'wait-antigravity':
            import mail_agy_wait
            sys.argv = ['mail_agy_wait.py',*args]
            mail_agy_wait.main()
            return 0
        if verb in modules:
            import importlib
            return importlib.import_module(modules[verb]).main(['--root',str(config.root()),*(['check'] if verb == 'check' else []),*args])
        from mail_cli import main as execute
        return execute(['--root',str(config.root()),verb,*args])
    except (OSError,ValueError,KeyError,TypeError):
        print(json.dumps({'ok':False,'error':'mail-refused'}),file=sys.stderr)
        return 2

if __name__ == '__main__': raise SystemExit(main())
