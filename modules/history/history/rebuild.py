"""Rebuild history.db from the raw archive alone (no source file is read)."""

import hashlib
import os
import time
import types

from . import adapters, post
from .adapters.base import Ctx
from .ingest import Ingester


def _complete_identity(archive, client, stream, rows, grows, gen):
    """Return (recipient, raw_sha256) for one retained complete-file generation."""
    recipients = {row.get("recipient") for row in grows}
    if len(recipients) != 1:
        raise ValueError("canonical mail Note-ID recipient conflict")
    recipient = grows[0].get("recipient")
    if any(row.get("zst") for row in grows):
        raise ValueError("unsupported compressed complete-file generation")
    if len(grows) == 1 and grows[0].get("src_start") == 0:
        digest = grows[0].get("sha256")
        if isinstance(digest, str) and digest:
            return recipient, digest
    end = archive.committed(rows, gen)
    return recipient, hashlib.sha256(archive.read_src(client, stream, rows, gen, 0, end)).hexdigest()


def rebuild(cfg, db_path, log=lambda *a: None):
    if os.path.exists(db_path):
        raise SystemExit("refusing to overwrite %s" % db_path)
    cfg.db_path = db_path
    ing = Ingester(cfg, log=log)
    A = ing.archive
    t0 = time.time()
    streams = 0
    for client, stream in A.walk_streams():
        streams += 1
        ad = adapters.get(client)
        complete_file = getattr(ad, "complete_file", False)
        accepted = None
        rows = A.read_manifest(client, stream, repair=False)
        for gen in sorted(set(r["gen"] for r in rows)):
            try:
                grows = [r for r in rows if r["gen"] == gen]
                last = grows[-1]
                identity = None
                if complete_file:
                    identity = _complete_identity(A, client, stream, rows, grows, gen)
                    if accepted is not None:
                        if identity[0] != accepted[0]:
                            raise ValueError("canonical mail Note-ID recipient conflict")
                        if identity[1] != accepted[1]:
                            raise ValueError("canonical mail Note-ID raw-byte conflict")
                ctx = Ctx(ad.fallback_sid(last["src"]), cfg.agent_patterns, cfg.injected_patterns,
                          getattr(ad, "file_tag", lambda p: None)(last["src"]), recipient=last.get("recipient"))
                st = types.SimpleNamespace(st_ino=last.get("ino"), st_dev=last.get("dev"), st_size=None, st_mtime_ns=None)
                end = A.committed(rows, gen)
                if last.get("zst"):
                    rel = A.rel_of(client, stream, last["obj"])
                    ing._index(client, ad, [(rel, 0, None, 0, end)], {}, ctx, last["src"], stream, gen, st, end,
                               A.tailsum(rel, end), zst=True)
                else:
                    ing._index(client, ad, A.pieces(client, stream, rows, gen, 0), {}, ctx, last["src"], stream, gen, st,
                               end, A.tailsum_src(client, stream, rows, gen, end))
                if complete_file and accepted is None:
                    accepted = identity
            except ValueError as error:
                ing.db.rollback()
                # IDs inserted before a late parser failure may have rolled back.
                # Clear caches so the next valid generation cannot reuse orphan IDs.
                ing._sess.clear()
                ing._cwd.clear()
                ing._obj.clear()
                ing.touched.clear()  # durable post_dirty also covers earlier successes
                ing.stats["errors"] += 1
                log("rebuild error %s/%s generation=%d: %s: %s" %
                    (client, stream, gen, type(error).__name__, error))
    post.run(ing.db, ing.touched, log)
    ing.db.commit()
    ing.stats.update(streams=streams, seconds=round(time.time() - t0, 1))
    return ing.stats
