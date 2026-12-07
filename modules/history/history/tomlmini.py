"""Minimal TOML reader for the subset the history module's config uses.

The system Python on macOS is 3.9 (no tomllib), and the module must run with
`python3 -I` and no third-party packages. Supported: comments, [table],
[[array-of-tables]], bare keys, basic and literal strings, integers, floats,
booleans, and (multi-line) arrays of those scalars. Dotted keys and inline
tables are not supported and raise ValueError.
"""

import re

_BARE = re.compile(r"[A-Za-z0-9_-]+$")


class _Src:
    def __init__(self, text):
        self.s = text
        self.i = 0

    def peek(self):
        return self.s[self.i] if self.i < len(self.s) else ""

    def skip_ws(self, newlines=False):
        while self.i < len(self.s):
            c = self.s[self.i]
            if c in " \t\r" or (newlines and c == "\n"):
                self.i += 1
            elif c == "#":
                while self.i < len(self.s) and self.s[self.i] != "\n":
                    self.i += 1
            else:
                break


_ESC = {"n": "\n", "t": "\t", "r": "\r", '"': '"', "\\": "\\", "b": "\b", "f": "\f"}


def _string(src):
    q = src.peek()
    src.i += 1
    out = []
    while True:
        if src.i >= len(src.s):
            raise ValueError("unterminated string")
        c = src.s[src.i]
        if c == "\n":
            raise ValueError("newline in string")
        if c == q:
            src.i += 1
            return "".join(out)
        if q == '"' and c == "\\":
            n = src.s[src.i + 1]
            if n in _ESC:
                out.append(_ESC[n])
                src.i += 2
            elif n == "u":
                out.append(chr(int(src.s[src.i + 2:src.i + 6], 16)))
                src.i += 6
            else:
                raise ValueError("bad escape \\%s" % n)
            continue
        out.append(c)
        src.i += 1


def _value(src):
    src.skip_ws()
    c = src.peek()
    if c in "\"'":
        return _string(src)
    if c == "[":
        src.i += 1
        arr = []
        while True:
            src.skip_ws(newlines=True)
            if src.peek() == "]":
                src.i += 1
                return arr
            arr.append(_value(src))
            src.skip_ws(newlines=True)
            if src.peek() == ",":
                src.i += 1
            elif src.peek() == "]":
                src.i += 1
                return arr
            else:
                raise ValueError("bad array")
    if c == "{":
        raise ValueError("inline tables are not supported")
    m = re.compile(r"[^\s,\]#]+").match(src.s, src.i)
    if not m:
        raise ValueError("missing value")
    tok = m.group(0)
    src.i = m.end()
    if tok == "true":
        return True
    if tok == "false":
        return False
    t = tok.replace("_", "")
    try:
        return int(t)
    except ValueError:
        pass
    try:
        return float(t)
    except ValueError:
        raise ValueError("bad value %r" % tok)


def _key(src):
    src.skip_ws()
    if src.peek() in "\"'":
        return _string(src)
    m = re.compile(r"[A-Za-z0-9_-]+").match(src.s, src.i)
    if not m:
        raise ValueError("bad key at %d" % src.i)
    src.i = m.end()
    if src.peek() == ".":
        raise ValueError("dotted keys are not supported")
    return m.group(0)


def loads(text):
    root = {}
    cur = root
    src = _Src(text)
    line = 1
    while True:
        src.skip_ws(newlines=True)
        if src.i >= len(src.s):
            return root
        if src.s.startswith("[[", src.i):
            end = src.s.index("]]", src.i)
            name = src.s[src.i + 2:end].strip()
            if not _BARE.match(name):
                raise ValueError("bad table name %r" % name)
            src.i = end + 2
            lst = root.setdefault(name, [])
            if not isinstance(lst, list):
                raise ValueError("%s is not an array of tables" % name)
            cur = {}
            lst.append(cur)
        elif src.peek() == "[":
            end = src.s.index("]", src.i)
            name = src.s[src.i + 1:end].strip()
            if not _BARE.match(name):
                raise ValueError("bad table name %r" % name)
            src.i = end + 1
            cur = root.setdefault(name, {})
            if not isinstance(cur, dict):
                raise ValueError("%s is not a table" % name)
        else:
            k = _key(src)
            src.skip_ws()
            if src.peek() != "=":
                raise ValueError("expected = after %r" % k)
            src.i += 1
            if k in cur:
                raise ValueError("duplicate key %r" % k)
            cur[k] = _value(src)
        src.skip_ws()
        if src.i < len(src.s) and src.peek() != "\n":
            raise ValueError("trailing characters near offset %d" % src.i)
        line += 1


def load(path):
    with open(path, "r", encoding="utf-8") as f:
        return loads(f.read())
