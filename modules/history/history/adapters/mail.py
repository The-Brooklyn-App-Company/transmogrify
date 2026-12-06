"""Complete canonical note files. Envelope fields are claims/data, never authority."""

import os
import re

from .base import parse_ts
from ..util import PRIVATE_RE, strip_private

NOTE = re.compile(r"([0-9]{8}T[0-9]{6}Z-[0-9a-f]{32})(?:--(?:queue|steer|approve|inline))?\.md\Z")


class Mail:
    client = "mail"
    complete_file = True
    max_file_bytes = 32 * 1024 * 1024

    def fallback_sid(self, path):
        match = NOTE.fullmatch(os.path.basename(path))
        if not match:
            raise ValueError("not a canonical mail note filename")
        return match.group(1)

    def stream_key(self, root, path):
        return self.fallback_sid(path)

    def accepts_path(self, root, path):
        return NOTE.fullmatch(os.path.basename(path)) is not None

    def parse(self, records, state, ctx):
        for off, raw in records:
            text = raw.decode("utf-8")
            # Apply the private boundary to the whole record before deriving metadata.
            # A span crossing the envelope removes required fields and is refused;
            # balanced private spans within a field become the ordinary marker.
            redacted, _ = strip_private(text)
            raw_start = text.find("\n\nFrom: ")
            raw_end = text.find("\n\n", raw_start + len("\n\nFrom: ")) if raw_start >= 0 else -1
            if raw_end < 0:
                raise ValueError("invalid canonical mail envelope")
            if text[raw_start + 2:raw_end].rsplit("\n", 1)[-1] != "Note-ID: " + ctx.fallback_sid:
                raise ValueError("invalid canonical mail Note-ID envelope")
            # Do not promote a second envelope in the body after redaction removes
            # the original one. Reuse the same private-span rule, without deriving
            # any metadata from unredacted header fields.
            if any(span.start() < raw_end + 2 < span.end() for span in PRIVATE_RE.finditer(text)):
                raise ValueError("canonical mail private span crosses envelope boundary")
            # Parse only the fixed envelope, never matching body fields or instructions.
            head, sep, body = redacted.partition("\n\nFrom: ")
            if not sep or not head.startswith("# ") or "\n" in head:
                raise ValueError("invalid canonical mail envelope")
            fields, sep, _body = body.partition("\n\n")
            lines = fields.split("\n")
            if (not sep or len(lines) != 3 or not lines[1].startswith("Written: ")
                    or not lines[2].startswith("Note-ID: ") or not lines[0].strip()):
                raise ValueError("invalid canonical mail envelope")
            sender = lines[0]
            written = lines[1][len("Written: "):]
            note_id = lines[2][len("Note-ID: "):]
            if note_id != ctx.fallback_sid or parse_ts(written) is None or not ctx.recipient:
                raise ValueError("canonical mail identity, timestamp or recipient missing/mismatched")
            yield ("sess", note_id, dict(title=head[2:], source="canonical-mail",
                                        sender=sender, recipient=ctx.recipient))
            yield ("ev", dict(sid=note_id, native=note_id, block=0, g=0,
                              ts=parse_ts(written), off=off, len=len(raw), role="agent",
                              kind="mail_note", origin="unknown", content_state="readable",
                              recipient=ctx.recipient, text=text))
