"""Derived links, recomputed deterministically so a rebuild gives the same answers
regardless of ingest order.

- relates_to: a queued input (enqueue / queued_command) -> the first later user text
  record in the same session with the same text. A relation only: equal text and time
  order do not say who queued it, so neither side's origin changes.
- alias_of, rule 1: the same globally unique native id (Claude uuid) in several sessions;
  the earliest (ts, session id) is the root.
- alias_of, rule 2: a session that declares a fork parent replays the parent's history;
  the replayed prefix is matched in order by content key and turn id.
Aliases always point at the root event (chains are flattened).
"""

import bisect
import time


def run(db, touched, log=lambda *a: None):
    """Post-process sessions touched by this run plus any left dirty by a killed run."""
    dirty = set(r[0] for r in db.execute("SELECT id FROM sess WHERE post_dirty=1"))
    ids = sorted(set(touched) | dirty)
    if not ids:
        db.commit()
        return
    t0 = time.time()
    n_rel = relates(db, ids)
    n_g = alias_global(db, ids)
    n_f = alias_forks(db, ids)
    if n_g or n_f:
        flatten(db)
    for ch in _chunks(ids):
        db.execute("UPDATE sess SET post_dirty=0 WHERE id IN (%s)" % ",".join("?" * len(ch)), ch)
    db.commit()
    log("post: relates_to=%d alias_global=%d alias_fork=%d in %.1fs"
        % (n_rel, n_g, n_f, time.time() - t0))


def _chunks(xs, n=500):
    for i in range(0, len(xs), n):
        yield xs[i:i + n]


def relates(db, sess_ids):
    n = 0
    for ch in _chunks(sess_ids):
        q = ",".join("?" * len(ch))
        rows = db.execute(
            "SELECT id, sess, ts, chash, text FROM event WHERE sess IN (%s) AND relates_to IS NULL "
            "AND kind IN ('enqueue','queued_command') AND text IS NOT NULL" % q, ch).fetchall()
        for eid, sess, ts, h, text in rows:
            cands = db.execute(
                "SELECT e.id, e.text FROM event e INDEXED BY event_sess_chash WHERE e.sess=? AND e.chash=? "
                "AND e.kind IN ('text','enqueue','queued_command') AND e.kind='text' "
                "AND e.role='user' AND (? IS NULL OR e.ts IS NULL OR e.ts >= ?) "
                "ORDER BY e.ts, e.native, e.block", (sess, h, ts, ts)).fetchall()
            for cid, ctext in cands:
                if (ctext or "").strip() == text.strip():
                    db.execute("UPDATE event SET relates_to=? WHERE id=?", (cid, eid))
                    n += 1
                    break
    return n


def alias_global(db, sess_ids):
    n = 0
    groups = set()
    for ch in _chunks(sess_ids):
        q = ",".join("?" * len(ch))
        for native, block in db.execute(
                "SELECT e.native, e.block FROM event e WHERE e.sess IN (%s) AND e.g=1 AND EXISTS("
                "SELECT 1 FROM event x WHERE x.g=1 AND x.native=e.native AND x.block=e.block AND x.sess<>e.sess)" % q,
                ch):
            groups.add((native, block))
    for native, block in sorted(groups):
        rows = db.execute(
            "SELECT e.id FROM event e JOIN sess s ON s.id=e.sess WHERE e.g=1 AND e.native=? AND e.block=? "
            "ORDER BY e.ts IS NULL, e.ts, s.client, s.sid", (native, block)).fetchall()
        root = rows[0][0]
        db.execute("UPDATE event SET alias_of=NULL WHERE id=? AND alias_of IS NOT NULL", (root,))
        for (eid,) in rows[1:]:
            n += db.execute("UPDATE event SET alias_of=? WHERE id=? AND alias_of IS NOT ?", (root, eid, root)).rowcount
    return n


def _ordinal(native):
    try:
        return int(native)
    except ValueError:
        return None


def alias_forks(db, sess_ids):
    """Rule 2 for Codex-style forks. Parents are processed before children.

    A child whose parent gained events is matched again: its replay may now extend past
    what the parent held when the child was last matched. Grandchildren need no revisit;
    their matches depend only on their own parent's rows, and flatten() moves their
    targets to the root."""
    q = ",".join(str(int(i)) for i in sess_ids)
    rows = db.execute(
        "SELECT s.id, s.client, s.sid, s.parent_sid, s.fork_end FROM sess s "
        "WHERE s.parent_kind='fork' AND s.parent_sid IS NOT NULL "
        "AND (s.alias_state IS NULL OR s.alias_state='pending' OR s.id IN (%s) OR EXISTS("
        "SELECT 1 FROM sess p WHERE p.client=s.client AND p.sid=s.parent_sid AND p.id IN (%s)))" % (q, q)
    ).fetchall()
    by_sid = {(r[1], r[2]): r for r in rows}

    def depth(r, seen=()):
        p = by_sid.get((r[1], r[3]))
        if not p or p[0] in seen:
            return 0
        return 1 + depth(p, seen + (r[0],))

    n = 0
    for r in sorted(rows, key=lambda r: (depth(r), r[1], r[2])):
        sid_id, client, sid, parent_sid, fork_end = r
        if parent_sid == sid:
            db.execute("UPDATE sess SET alias_state='done' WHERE id=?", (sid_id,))
            continue
        prow = db.execute("SELECT id FROM sess WHERE client=? AND sid=?", (client, parent_sid)).fetchone()
        if not prow:
            db.execute("UPDATE sess SET alias_state='pending' WHERE id=?", (sid_id,))
            continue
        pid = prow[0]
        P = [x for x in db.execute("SELECT id, native, block, chash, turn, alias_of FROM event WHERE sess=?", (pid,))]
        P = [x for x in P if _ordinal(x[1]) is not None]
        P.sort(key=lambda x: (_ordinal(x[1]), x[2]))
        if fork_end is not None:
            P = [x for x in P if _ordinal(x[1]) < fork_end]
        if not P:
            db.execute("UPDATE sess SET alias_state='pending' WHERE id=?", (sid_id,))
            continue
        pturns = set(x[4] for x in P if x[4])
        C = [x for x in db.execute("SELECT id, native, block, chash, turn FROM event WHERE sess=?", (sid_id,))]
        C = [x for x in C if _ordinal(x[1]) is not None]
        C.sort(key=lambda x: (_ordinal(x[1]), x[2]))
        pos = {}
        for k, x in enumerate(P):
            pos.setdefault((x[3], x[2]), []).append(k)
        j = 0
        for cid, native, block, h, turn in C:
            if _ordinal(native) == 0:
                continue                      # the child's own session_meta
            if turn and turn not in pturns:
                break                         # first turn of the child's own: replay ended
            lst = pos.get((h, block))
            if not lst:
                continue                      # a re-stamped replay record without a twin
            i = bisect.bisect_left(lst, j)
            if i == len(lst):
                continue
            k = lst[i]
            if P[k][0] == cid:
                continue
            target = P[k][5] or P[k][0]          # point at the root when the parent row is itself a replay
            n += db.execute("UPDATE event SET alias_of=? WHERE id=? AND alias_of IS NOT ?", (target, cid, target)).rowcount
            j = k + 1
        db.execute("UPDATE sess SET alias_state='done' WHERE id=?", (sid_id,))
    return n


def flatten(db):
    for _ in range(20):
        c = db.execute(
            "UPDATE event SET alias_of=(SELECT a.alias_of FROM event a WHERE a.id=event.alias_of) "
            "WHERE id IN (SELECT e.id FROM event e INDEXED BY event_alias JOIN event a ON a.id=e.alias_of "
            "WHERE e.alias_of IS NOT NULL AND a.alias_of IS NOT NULL)")
        if c.rowcount == 0:
            break
