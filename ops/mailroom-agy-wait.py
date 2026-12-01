#!/usr/bin/python3 -I
"""Model-free filesystem waiter for an Antigravity project mailbox.

Watches one bound project mailbox (inbox/ and mailbox root) using kernel kqueue
on macOS (bounded poll fallback where kqueue is unavailable). Emits one startup
JSON line and exits with one wake event JSON line. Guards (STOP, hard expiry,
budget expiry / nonzero spend / hard limit) are checked BEFORE pending input
and RE-CHECKED after the settle window before emitting pending_inbox:
  - stop:           <mailbox>/STOP present
  - waiter_expired: --max-seconds reached
  - budget_*:       <mailbox>/budget.json missing/unreadable/expired/nonzero-spend/hard-limit (when enabled)
  - pending_inbox:  regular non-hidden inbox/*.md lacking an exact same-basename outbox file
  - terminated:     SIGTERM/SIGINT

Zero model turns while empty; no daemon, cron, or extra watchers.
"""
import argparse
import datetime as dt
import json
import os
from pathlib import Path
import select
import signal
import stat
import sys
import time


def _now():
    return dt.datetime.now(dt.timezone.utc).astimezone()


def _emit(payload):
    print(json.dumps(payload, sort_keys=True), flush=True)


def _check_budget(budget_file, now):
    if budget_file is None:
        return False, None, None
    if not budget_file.is_file():
        return True, "budget_missing", None
    try:
        data = json.loads(budget_file.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return True, "budget_invalid", None
        if data.get("new_spend", 0) != 0 or data.get("paid_overage", 0) != 0:
            return True, "budget_nonzero_spend", data.get("valid_until")
        if data.get("provider_hard_limit_reached"):
            return True, "budget_provider_hard_limit", data.get("valid_until")
        vu_raw = data.get("valid_until")
        if not isinstance(vu_raw, str) or not vu_raw.strip():
            return True, "budget_missing_expiry", None
        vu = dt.datetime.fromisoformat(vu_raw.replace("Z", "+00:00"))
        if vu.tzinfo is None:
            vu = vu.replace(tzinfo=now.tzinfo)
        return (now >= vu), ("budget_expired" if now >= vu else None), vu.isoformat()
    except (OSError, ValueError, UnicodeError, TypeError) as err:
        return True, "budget_unreadable:" + type(err).__name__, None


def _check_guards(stop_file, budget_file, hard_expiry, now):
    """Evaluate STOP, hard expiry, and budget guards before allowing a work wake."""
    if stop_file.exists():
        return {"event": "stop", "seen": now.isoformat(), "pid": os.getpid()}, None
    if hard_expiry is not None and now >= hard_expiry:
        return {"event": "waiter_expired", "seen": now.isoformat(), "pid": os.getpid()}, None
    expired, reason, vu = _check_budget(budget_file, now)
    if expired:
        return {"event": reason, "valid_until": vu, "seen": now.isoformat(), "pid": os.getpid()}, vu
    return None, vu


def _pending_files(inbox, outbox, ignore):
    if not inbox.is_dir():
        return []
    found = []
    for entry in sorted(inbox.iterdir()):
        name = entry.name
        if name.startswith(".") or not name.endswith(".md") or name in ignore:
            continue
        try:
            st = entry.lstat()
        except OSError:
            continue
        if not stat.S_ISREG(st.st_mode):
            continue
        if not (outbox / name).exists():
            found.append(name)
    return found


def _validate_mailbox(mailbox):
    mb = Path(mailbox)
    if not mb.is_absolute() or mb.resolve(strict=True) != mb:
        raise ValueError("canonical existing mailbox path required")
    for sub in (mb, mb / "inbox", mb / "outbox"):
        if not sub.is_dir() or sub.is_symlink():
            raise ValueError("existing mailbox, inbox and outbox directories required")
    return mb, mb / "inbox", mb / "outbox"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mailbox", required=True, help="Canonical absolute path to project mailbox/")
    parser.add_argument("--budget", default=None, help="Budget JSON path (default: <mailbox>/budget.json if present)")
    parser.add_argument("--require-budget", action="store_true", help="Exit if budget file is absent")
    parser.add_argument("--no-budget", action="store_true", help="Disable budget.json expiry checks")
    parser.add_argument("--max-seconds", type=float, default=None, help="Optional hard max wait duration")
    parser.add_argument("--settle-ms", type=int, default=200, help="Settle window after detecting pending inbox file")
    parser.add_argument("--ignore", action="append", default=[], help="Initial inbox basename to ignore")
    args = parser.parse_args()

    mb, inbox, outbox = _validate_mailbox(args.mailbox)
    stop_file = mb / "STOP"
    ignore = set(args.ignore)

    if args.no_budget:
        budget_file = None
    elif args.budget is not None:
        budget_file = Path(args.budget)
    else:
        default_budget = mb / "budget.json"
        budget_file = default_budget if (args.require_budget or default_budget.exists()) else None

    start = _now()
    hard_expiry = (start + dt.timedelta(seconds=args.max_seconds)) if args.max_seconds is not None else None

    def _on_term(signum, _frame):
        _emit({"event": "terminated", "signal": signum, "seen": _now().isoformat(), "pid": os.getpid()})
        sys.exit(0)

    signal.signal(signal.SIGTERM, _on_term)
    signal.signal(signal.SIGINT, _on_term)

    kq = None
    fds = []
    use_kqueue = hasattr(select, "kqueue") and hasattr(select, "KQ_FILTER_VNODE")
    if use_kqueue:
        kq = select.kqueue()
        open_flags = getattr(os, "O_EVTONLY", os.O_RDONLY)
        fds = [os.open(str(inbox), open_flags), os.open(str(mb), open_flags)]
        ev_flags = select.KQ_EV_ADD | select.KQ_EV_CLEAR
        fflags = (
            select.KQ_NOTE_WRITE
            | select.KQ_NOTE_EXTEND
            | select.KQ_NOTE_ATTRIB
            | select.KQ_NOTE_RENAME
            | select.KQ_NOTE_DELETE
        )
        kq.control(
            [select.kevent(fd, filter=select.KQ_FILTER_VNODE, flags=ev_flags, fflags=fflags) for fd in fds],
            0,
            0,
        )

    _, _, initial_vu = _check_budget(budget_file, start)
    _emit({
        "status": "waiting",
        "pid": os.getpid(),
        "started": start.isoformat(),
        "mechanism": "kqueue" if use_kqueue else "poll",
        "mailbox": str(mb),
        "budget_valid_until": initial_vu,
        "hard_expiry": hard_expiry.isoformat() if hard_expiry else None,
        "dedup_rule": "exact_same_basename_in_outbox",
        "watching": [str(inbox), str(mb)],
    })

    settle_sec = max(0.0, args.settle_ms / 1000.0)
    try:
        while True:
            now = _now()
            guard_ev, vu = _check_guards(stop_file, budget_file, hard_expiry, now)
            if guard_ev is not None:
                _emit(guard_ev)
                return 0
            pending = _pending_files(inbox, outbox, ignore)
            if pending:
                detected = now.isoformat()
                if settle_sec > 0:
                    time.sleep(settle_sec)
                guard_after, _ = _check_guards(stop_file, budget_file, hard_expiry, _now())
                if guard_after is not None:
                    _emit(guard_after)
                    return 0
                pending = _pending_files(inbox, outbox, ignore)
                if pending:
                    _emit({
                        "event": "pending_inbox",
                        "files": pending,
                        "detected": detected,
                        "seen": _now().isoformat(),
                        "pid": os.getpid(),
                    })
                    return 0
            rem = 5.0 if use_kqueue else 0.5
            if hard_expiry is not None:
                rem = min(rem, max(0.05, (hard_expiry - now).total_seconds()))
            if vu:
                vu_dt = dt.datetime.fromisoformat(vu)
                rem = min(rem, max(0.05, (vu_dt - now).total_seconds()))
            if use_kqueue:
                kq.control([], 4, rem)
            else:
                time.sleep(rem)
    finally:
        for fd in fds:
            try:
                os.close(fd)
            except OSError:
                pass
        if kq is not None:
            kq.close()


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError) as err:
        print(json.dumps({"event": "error", "error": str(err)}), file=sys.stderr)
        sys.exit(2)
