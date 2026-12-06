"""Reviewed project-file transport primitives, trimmed to immutable nudges.
No started markers, terminal receipts, observation, attempts journal or native API.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import uuid
from contextlib import contextmanager

class AGYFileClientAdapter:
    schema = "mailroom-agy-file-v1"
    limit = 32 * 1024  # envelope bound; text itself is capped at24KiB

    def __init__(self, workspace, mailbox, conversation_id, project_id, expected_pins=None):
        # Owner supplies existing canonical paths, never discovery or mkdir here.
        self.paths = [Path(workspace), Path(mailbox)]
        self.paths += [self.paths[1] / "inbox"]
        for path in self.paths:
            if not path.is_absolute() or path.resolve(strict=True) != path:
                raise ValueError("canonical existing paths required")
        if self.paths[0] not in self.paths[1].parents:
            raise ValueError("mailbox must be inside workspace")
        if not all(isinstance(v, str) and v.strip() for v in (conversation_id, project_id)):
            raise ValueError("explicit recipient identity required")
        self.recipient = {
            "conversationId": conversation_id,
            "projectId": project_id,
            "workspace": str(self.paths[0]),
        }
        self.pins = []
        for path in self.paths:
            s = path.stat()
            if not stat.S_ISDIR(s.st_mode):
                raise ValueError("mailbox directories required")
            self.pins.append((s.st_dev, s.st_ino))
        if expected_pins is not None:
            want = _parse_pins(expected_pins)
            if self.pins != want:
                raise ValueError("mailbox identity changed")


    @contextmanager
    def _directories(self):
        fds = []
        try:
            for path, pin in zip(self.paths, self.pins):
                fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
                fds.append(fd)
                s = os.fstat(fd)
                if path.resolve(strict=True) != path or (s.st_dev, s.st_ino) != pin:
                    raise ValueError("mailbox identity changed")
            yield fds[2]
        finally:
            for fd in fds:
                os.close(fd)


    def _verify_pins(self):
        """Re-check every pinned canonical directory identity."""
        with self._directories():
            return


    @staticmethod
    def _stamp(s):
        return (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)


    def _read(self, directory, name):
        try:
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        except FileNotFoundError:
            return None
        try:
            before = os.fstat(fd)
            if not stat.S_ISREG(before.st_mode) or before.st_size > self.limit:
                raise ValueError("not a bounded regular file")
            with os.fdopen(fd, "rb", closefd=False) as stream:
                data = stream.read(self.limit + 1)
            after = os.fstat(fd)
            named = os.stat(name, dir_fd=directory, follow_symlinks=False)
            if (len(data) > self.limit or self._stamp(before) != self._stamp(after)
                    or self._stamp(after) != self._stamp(named)):
                raise ValueError("file changed during observation")
            return data
        finally:
            os.close(fd)


    def _publish_exclusive(self, directory, name, data, on_linked=None):
        """Atomically publish immutable bytes into a pinned directory via temp + fsync + exclusive link."""
        tmp = "." + name + "." + uuid.uuid4().hex + ".tmp"
        fd = os.open(
            tmp,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
            0o600,
            dir_fd=directory,
        )
        published = False
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            os.link(tmp, name, src_dir_fd=directory, dst_dir_fd=directory, follow_symlinks=False)
            published = True
            if on_linked is not None:
                on_linked()
            os.fsync(directory)
        finally:
            try:
                os.unlink(tmp, dir_fd=directory)
            except FileNotFoundError:
                pass
        return published


    def _request(self, attempt_id, text, payload_sha256, mode):
        if mode != "queue":
            raise ValueError("unsupported operation: " + str(mode))
        if not isinstance(attempt_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", attempt_id):
            raise ValueError("invalid host attempt ID")
        if not isinstance(text, str) or not text:
            raise ValueError("nonempty text required")
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
        if payload_sha256 != digest:
            raise ValueError("payload digest mismatch")
        request = {
            "schema": self.schema,
            "attemptId": attempt_id,
            "mode": mode,
            "recipient": self.recipient,
            "directoryPins": [[dev, ino] for dev, ino in self.pins],
            "payloadSha256": digest,
            "text": text,
        }
        data = (json.dumps(request, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8")
        if len(data) > self.limit:
            raise ValueError("request exceeds mailbox limit")
        return "input-" + attempt_id + ".md", request, data


def _parse_pins(raw):
    if not isinstance(raw, list) or len(raw) != 3:
        raise ValueError("invalid directory pins")
    parsed = []
    for pair in raw:
        if (not isinstance(pair, (list, tuple)) or len(pair) != 2
                or isinstance(pair[0], bool) or isinstance(pair[1], bool)
                or not isinstance(pair[0], int) or not isinstance(pair[1], int)
                or pair[0] < 0 or pair[1] < 0):
            raise ValueError("invalid directory pins")
        parsed.append((pair[0], pair[1]))
    return parsed



def parse_operator_conf(path):
    """Read flat key=value lines from operator.conf literally; never source."""
    conf = {}
    fd = os.open(str(path), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "r", encoding="utf-8") as handle:
        st = os.fstat(handle.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_size > 256 * 1024:
            raise ValueError("operator.conf is not a bounded regular file")
        for line in handle:
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            if "=" not in stripped:
                continue
            key, val = stripped.split("=", 1)
            conf[key.strip()] = val.strip()
    return conf



def resolve_binding(operator_dir, conversation_id):
    """Resolve and strictly validate per-recipient AGY mailbox binding."""
    if not isinstance(conversation_id, str) or not conversation_id.strip():
        raise ValueError("conversation id required")
    op_path = Path(operator_dir)
    if not op_path.is_absolute() or not op_path.is_dir():
        raise ValueError("operator directory must exist as an absolute path")
    conf_path = op_path / "operator.conf"
    if not conf_path.is_file():
        raise ValueError("operator.conf missing for agy binding")
    conf = parse_operator_conf(conf_path)
    project_id = conf.get("agy.project", "").strip()
    if not project_id:
        raise ValueError("agy.project is required in operator.conf")
    conf_conv = conf.get("agy.conversation", "").strip()
    if conf_conv and conf_conv != conversation_id:
        raise ValueError("agy.conversation does not match registry session")
    ws_raw = conf.get("agy.workspace", "").strip() or str(op_path)
    ws_path = Path(os.path.expanduser(ws_raw))
    mb_raw = conf.get("agy.mailbox", "").strip() or "mailbox"
    mb_exp = Path(os.path.expanduser(mb_raw))
    mb_path = mb_exp if mb_exp.is_absolute() else (ws_path / mb_exp)
    # Require canonical existing directories without creating or rebinding anything.
    adapter = AGYFileClientAdapter(str(ws_path), str(mb_path), conversation_id, project_id)
    return {
        "conversationId": conversation_id,
        "projectId": project_id,
        "workspace": str(ws_path),
        "mailbox": str(mb_path),
        "pins": [[dev, ino] for dev, ino in adapter.pins],
    }



def _safe_basename(name):
    if not name or "/" in name or "\\" in name or name.startswith(".") or not name.endswith(".md"):
        raise ValueError("invalid mailbox input basename")
    return name
