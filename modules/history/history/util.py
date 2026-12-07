import datetime
import hashlib
import json
import os
import re

PRIVATE_RE = re.compile(r"<private>.*?(?:</private>|\Z)", re.S | re.I)
PRIVATE_MARK = "<private/>"


def strip_private(text):
    """Remove <private>...</private> spans. Returns (text, had_private).
    An unclosed <private> hides everything after it (fail closed)."""
    if not text or "<private" not in text.lower():
        return text, False
    out, n = PRIVATE_RE.subn(PRIVATE_MARK, text)
    return out, n > 0


def parse_ts(s):
    """ISO-8601 (Z or offset) or epoch seconds/ms -> int epoch ms (UTC); None if absent."""
    if s is None or s == "":
        return None
    if isinstance(s, (int, float)):
        v = float(s)
        return int(v if v > 1e11 else v * 1000)
    try:
        t = s.strip()
        if t.endswith("Z"):
            t = t[:-1] + "+00:00"
        # Python 3.9 fromisoformat wants exactly 3 or 6 fractional digits
        m = re.match(r"^(.*T\d\d:\d\d:\d\d)(\.\d+)?(.*)$", t)
        if m:
            frac = (m.group(2) or "")[1:]
            frac = (frac + "000000")[:6] if frac else ""
            t = m.group(1) + ("." + frac if frac else "") + m.group(3)
        dt = datetime.datetime.fromisoformat(t)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=datetime.timezone.utc)
        return int(dt.timestamp() * 1000)
    except Exception:
        return None


def fmt_ts(ms, tz=None):
    if ms is None:
        return "-"
    dt = datetime.datetime.fromtimestamp(ms / 1000.0, datetime.timezone.utc)
    if tz:
        try:
            from zoneinfo import ZoneInfo
            dt = dt.astimezone(ZoneInfo(tz))
        except Exception:
            pass
    return dt.strftime("%Y-%m-%d %H:%M:%S %Z")


def chash(*parts):
    """64-bit signed similarity key over the given parts (never an identity)."""
    h = hashlib.sha1()
    for p in parts:
        if p is None:
            p = ""
        if not isinstance(p, (bytes, str)):
            p = json.dumps(p, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        if isinstance(p, str):
            p = p.encode("utf-8", "surrogatepass")
        h.update(p)
        h.update(b"\x1f")
    return int.from_bytes(h.digest()[:8], "big", signed=True)


def line_hash(raw):
    return "h:" + hashlib.sha1(raw).hexdigest()[:20]


def fsync_dir(path):
    try:
        fd = os.open(path, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError:
        pass


def jdump(o):
    return json.dumps(o, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def flatten_text(v):
    """Best-effort text from a str / list of blocks / dict."""
    if v is None:
        return ""
    if isinstance(v, str):
        return v
    if isinstance(v, list):
        parts = []
        for b in v:
            if isinstance(b, str):
                parts.append(b)
            elif isinstance(b, dict):
                if isinstance(b.get("text"), str):
                    parts.append(b["text"])
                elif b.get("type") in ("image", "input_image"):
                    parts.append("[image]")
                elif "content" in b:
                    parts.append(flatten_text(b.get("content")))
        return "\n".join(p for p in parts if p)
    if isinstance(v, dict):
        if isinstance(v.get("text"), str):
            return v["text"]
        if "content" in v:
            return flatten_text(v["content"])
        return jdump(v)
    return str(v)
