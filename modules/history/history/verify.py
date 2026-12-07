"""Daily verify: re-checksum every manifest range, compare sources against cursors for
anything missed, and (when configured) check that Time Machine covers the data directory."""

import datetime
import fcntl
import json
import os
import re
import subprocess
import tempfile
import time

from .archive import Archive, sha256_range
from .ingest import Ingester

TMUTIL = "/usr/bin/tmutil"


def _tm_isexcluded(path):
    r = subprocess.run([TMUTIL, "isexcluded", path], capture_output=True, text=True, timeout=60)
    out = r.stdout.strip()
    if out.startswith("[Included]"):
        return False
    if out.startswith("[Excluded]"):
        return True
    return None


def _tm_plist_latest():
    """UTC datetime of the newest completed snapshot in Time Machine preferences, or None."""
    try:
        r = subprocess.run(["/usr/bin/defaults", "read", "/Library/Preferences/com.apple.TimeMachine"],
                           capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode:
        return None
    best = None
    text = "\n".join(b for b in re.findall(r"SnapshotDates\s*=\s*\((.*?)\);", r.stdout or "", re.S))  # completed only
    for m in re.finditer(r'"(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) \+0000"', text):
        try:
            dt = datetime.datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S").replace(tzinfo=datetime.timezone.utc)
        except ValueError:
            continue
        best = dt if best is None or dt > best else best
    return best


def _tm_latest():
    """(path, aware datetime) of the latest completed backup, or (None, None)."""
    try:
        r = subprocess.run([TMUTIL, "latestbackup"], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return None, None
    if r.returncode:
        return None, None
    p = r.stdout.strip().splitlines()[-1] if r.stdout.strip() else ""
    # APFS uses a .backup suffix; HFS+ uses a bare date directory. Never accept .inprogress.
    m = re.fullmatch(r"(\d{4}-\d\d-\d\d-\d{6})(?:\.backup)?", os.path.basename(p.rstrip("/")))
    if not m:
        return None, None
    try:
        return p, datetime.datetime.strptime(m.group(1), "%Y-%m-%d-%H%M%S").astimezone()
    except ValueError:
        return None, None


def _tm_remember(memo, observed):
    """Serialize backup observations and atomically persist only the newest timestamp."""
    newest = observed
    try:
        os.makedirs(os.path.dirname(memo), exist_ok=True)
        # Lock a stable sibling: replacing the memo must not replace the locked inode.
        with open(memo + ".lock", "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                with open(memo) as f:
                    last = datetime.datetime.fromisoformat(f.read().strip()).astimezone()
            except (OSError, ValueError):
                last = None
            if last is not None and (newest is None or last >= newest):
                return last
            if newest is not None:
                fd, tmp = tempfile.mkstemp(prefix="last-tm-backup-", dir=os.path.dirname(memo))
                try:
                    with os.fdopen(fd, "w") as f:
                        f.write(newest.isoformat())
                        f.flush()
                        os.fsync(f.fileno())
                    os.replace(tmp, memo)
                finally:
                    if os.path.exists(tmp):
                        os.unlink(tmp)
    except OSError:
        pass
    return newest


def time_machine(cfg, newest_rel, rows_ts):
    """Expected coverage: the archive, config and data dir included; the live index directory
    excluded (rebuildable, and rewritten by every ingest) when backup.exclude_index is set.
    Also backup freshness and, when the backup volume happens to be mounted, a direct look."""
    out = dict(checked=True, wrong=[], unknown=[], latest_backup=None, backup_age_hours=None,
               ranges_newer_than_backup=0, content_check="not attempted", findings=[])
    want = [(cfg.data_dir, False), (cfg.raw_dir, False)]
    if cfg.path:
        want.append((cfg.path, False))
    if newest_rel:
        want.append((os.path.join(cfg.raw_dir, newest_rel), False))
    idx_dir = os.path.dirname(cfg.db_path)
    if idx_dir not in (cfg.data_dir, cfg.raw_dir):
        want.append((idx_dir, bool(cfg.backup.get("exclude_index", False))))
    for p, should_exclude in want:
        if not os.path.exists(p):
            continue
        x = _tm_isexcluded(p)
        if x is None:
            out["unknown"].append(p)
        elif x != should_exclude:
            out["wrong"].append("%s is %s, expected %s" % (p, "excluded" if x else "included",
                                                            "excluded" if should_exclude else "included"))
    out["expected"] = {p: ("excluded" if e else "included") for p, e in want}
    if out["wrong"]:
        out["findings"].append("Time Machine coverage wrong: %s" % "; ".join(out["wrong"]))
    bpath, bdt = _tm_latest()
    memo = os.path.join(cfg.data_dir, "verify", "last-tm-backup.txt")
    # Both sources share the same read/compare/replace lock, including manual verifies.
    last = _tm_remember(memo, bdt if bdt is not None else _tm_plist_latest())
    if bdt is None:
        # The launchd run often can't see the backup (destination unmounted after a run), but the system
        # Time Machine preferences list completed snapshots and stay readable without the mount.
        # tmutil can't see the backup when the destination isn't mounted (common for the launchd run).
        # Fall back to the last time we did see one; only a stale or never-seen backup is a finding.
        out["unknown"].append("latest backup not readable now (destination not mounted?)")
        if last is None:
            out["findings"].append("could not read the latest Time Machine backup, and none seen before")
        else:
            age = (datetime.datetime.now(datetime.timezone.utc) - last).total_seconds() / 3600.0
            out["latest_backup"] = last.isoformat(sep=" ") + " (last seen)"
            out["backup_age_hours"] = round(age, 1)
            if age > float(cfg.backup.get("max_backup_age_hours", 26)):
                out["findings"].append("latest Time Machine backup seen is %.0f h old" % age)
        return out
    out["latest_backup"] = bdt.isoformat(sep=" ")
    age = (datetime.datetime.now(datetime.timezone.utc) - bdt).total_seconds() / 3600.0
    out["backup_age_hours"] = round(age, 1)
    if age > float(cfg.backup.get("max_backup_age_hours", 26)):
        out["findings"].append("latest Time Machine backup is %.0f h old" % age)
    bts = bdt.timestamp()
    out["ranges_newer_than_backup"] = sum(1 for t in rows_ts if t > bts)
    # direct check, read-only, only if the snapshot is already mounted (never mounts it)
    rel_data = cfg.data_dir.lstrip("/")
    for base in (os.path.join(bpath, "Data"), os.path.join(bpath, "Macintosh HD - Data"), bpath):
        cand = os.path.join(base, rel_data)
        try:
            if os.path.isdir(cand):
                n = 0
                for dp, dn, fn in os.walk(cand):
                    n += sum(1 for f in fn if f == "manifest.jsonl")
                out["content_check"] = "backup holds %s with %d manifests" % (cand, n)
                if n == 0:
                    out["findings"].append("latest backup holds the data directory but no archive manifests")
                break
        except OSError:
            continue
    else:
        out["content_check"] = "backup volume not mounted: inferred from inclusion and backup time"
    return out


def verify(cfg, db, log=lambda *a: None, behind_grace_s=600):
    t0 = time.time()
    A = Archive(cfg.raw_dir, cfg.zstd)
    res = dict(ts=datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
               ranges=0, bytes=0, mismatches=[], sources={}, cursors={}, findings=[], time_machine=None)
    committed = {}
    rows_ts = []
    newest = (0, None)
    for client, stream in A.walk_streams():
        rows = A.read_manifest(client, stream, repair=False)
        for r in rows:
            rel = "%s/%s/%s" % (client, stream, r["obj"])
            k = (client, stream, r["gen"])
            committed[k] = max(committed.get(k, 0), r["src_end"])
            h, ok = sha256_range(A.abspath(rel), r["arch_start"], r["arch_end"])
            res["ranges"] += 1
            res["bytes"] += r["arch_end"] - r["arch_start"]
            rows_ts.append(r.get("ts", 0))
            if r.get("ts", 0) > newest[0]:
                newest = (r.get("ts", 0), rel)
            if not ok or h != r["sha256"]:
                res["mismatches"].append("%s [%d,%d)" % (rel, r["arch_start"], r["arch_end"]))
    # cursors never point past committed archive bytes
    bad = n = 0
    for path, client, stream, gen, off in db.execute("SELECT path, client, stream, gen, off FROM cursor"):
        n += 1
        if committed.get((client, stream, gen), -1) < off:
            bad += 1
            res["findings"].append("cursor beyond archive: %s" % path)
    res["cursors"] = dict(total=n, beyond_archive=bad)
    # sources vs archive
    ing = Ingester.__new__(Ingester)
    ing.cfg = cfg
    total = behind = unseen = missing_src = 0
    now = time.time()
    seen_paths = set()
    for src, path, st in Ingester.scan(ing):
        total += 1
        seen_paths.add(path)
        r = db.execute("SELECT off, zst FROM cursor WHERE path=?", (path,)).fetchone()
        if r is None:
            if st.st_size and now - st.st_mtime > behind_grace_s:
                unseen += 1
                if unseen <= 20:
                    res["findings"].append("source never ingested: %s" % path)
            continue
        off, zst = r
        if zst:
            if off != st.st_size and now - st.st_mtime > behind_grace_s:
                behind += 1
                res["findings"].append("compressed source changed, not re-ingested: %s" % path)
            continue
        if st.st_size > off and now - st.st_mtime > behind_grace_s:
            with open(path, "rb") as f:
                f.seek(off)
                tail = f.read(min(st.st_size - off, 1 << 24))
            if b"\n" in tail:
                behind += 1
                if behind <= 20:
                    res["findings"].append("source has complete lines past the cursor: %s" % path)
    for (path,) in db.execute("SELECT path FROM cursor"):
        if path not in seen_paths and not os.path.exists(path):
            missing_src += 1
    res["sources"] = dict(total=total, behind=behind, unseen=unseen, deleted_after_ingest=missing_src)
    if res["mismatches"]:
        res["findings"].append("%d archive ranges fail their checksum" % len(res["mismatches"]))
    if cfg.backup.get("time_machine"):
        tm = time_machine(cfg, newest[1], rows_ts)
        res["time_machine"] = tm
        res["findings"].extend(tm.pop("findings"))
    res["seconds"] = round(time.time() - t0, 1)
    write_result(cfg, res)
    summary = {k: res[k] for k in ("ranges", "bytes", "sources", "cursors")}
    summary["findings"] = len(res["findings"])
    db.execute("INSERT INTO run_log(kind,started,finished,detail) VALUES('verify',?,?,?)",
               (int(t0), int(time.time()), json.dumps(summary)))
    db.commit()
    return res


def write_result(cfg, res):
    d = os.path.join(cfg.data_dir, "verify")
    os.makedirs(d, exist_ok=True)
    day = res["ts"][:10]
    for p in (os.path.join(d, "latest.json"), os.path.join(d, "%s.json" % day)):
        tmp = p + ".tmp"
        with open(tmp, "w") as f:
            json.dump(res, f, indent=1)
        os.replace(tmp, p)
    keep = int(cfg.verify.get("keep_days", 30))
    files = sorted(f for f in os.listdir(d) if f[:4].isdigit() and f.endswith(".json"))
    for f in files[:-keep] if keep > 0 else []:
        os.unlink(os.path.join(d, f))
    fd = cfg.verify.get("findings_dir")
    if res["findings"] and fd and os.path.isdir(fd):
        p = os.path.join(fd, "continuity-verify-%s.md" % day)
        with open(p + ".tmp", "w") as f:
            f.write("# Continuity history verify %s: %d finding(s)\n\n" % (res["ts"], len(res["findings"])))
            for x in res["findings"][:50]:
                f.write("- %s\n" % x)
            f.write("\nRanges checked: %d (%d bytes). Full result: %s\n" % (
                res["ranges"], res["bytes"], os.path.join(d, "latest.json")))
        os.replace(p + ".tmp", p)


def due(cfg, db):
    """True when the daily verify should run now (after the configured hour, once a day)."""
    now = datetime.datetime.now()
    if now.hour < int(cfg.ingest.get("verify_after_hour", 3)):
        return False
    r = db.execute("SELECT MAX(started) FROM run_log WHERE kind='verify'").fetchone()
    last = r[0] if r else None
    return last is None or time.time() - last > float(cfg.ingest.get("verify_every_hours", 20)) * 3600
