#!/usr/bin/python3 -I
"""One leased AGY project-mailbox attempt; no routing, polling or native API.

The host owns policy, the attempt journal and all retry decisions. Files and
receiver assertions are data, never approval or native-input attestation.
"""
import argparse
from contextlib import contextmanager
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys
import uuid


class AGYFileClientAdapter:
    capabilities = {
        "queue": True,
        "nativeSend": False,
        "create": False,
        "list": False,
        "status": False,
        "history": False,
        "steer": False,
        "interrupt": False,
    }
    schema = "mailroom-agy-file-v1"
    limit = 1024 * 1024

    def __init__(self, workspace, mailbox, conversation_id, project_id, expected_pins=None):
        # Owner supplies existing canonical paths, never discovery or mkdir here.
        self.paths = [Path(workspace), Path(mailbox)]
        self.paths += [self.paths[1] / "inbox", self.paths[1] / "outbox"]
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
            yield fds[2], fds[3]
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

    @staticmethod
    def _exists_in(directory, name):
        try:
            os.stat(name, dir_fd=directory, follow_symlinks=False)
            return True
        except FileNotFoundError:
            return False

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

    @staticmethod
    def _evidence(name, queued, reason, receipt=None):
        return {
            "requestName": name,
            "queued": queued,
            "handling": receipt,
            "nativeInputConfirmed": False,
            "reason": reason,
        }

    def queue(self, attempt_id, text, payload_sha256, mode="queue"):
        """Publish at most once, then return intent evidence. Never wait or retry."""
        name, _, data = self._request(attempt_id, text, payload_sha256, mode)
        published = None

        def _mark_published():
            nonlocal published
            published = True

        try:
            with self._directories() as (inbox, outbox):
                old = self._read(inbox, name)
                if old is not None:
                    return self._evidence(
                        name,
                        True if old == data else None,
                        "existing-request" if old == data else "request-conflict",
                    )
                if self._read(outbox, name) is not None:
                    return self._evidence(name, None, "orphan-receipt")
                self._publish_exclusive(inbox, name, data, on_linked=_mark_published)
                return self._evidence(name, True, "published")
        except (OSError, ValueError):
            # Even a failed fsync may follow publication. The host must reconcile.
            return self._evidence(name, published, "publication-unknown")

    def observe(self, attempt_id, text, payload_sha256):
        """Read once. A terminal receiver result is distinct from native input."""
        name, _, data = self._request(attempt_id, text, payload_sha256, "queue")
        queued = None
        try:
            with self._directories() as (inbox, outbox):
                if self._read(inbox, name) != data:
                    return self._evidence(name, None, "request-missing-or-conflict")
                queued = True
                raw = self._read(outbox, name)
                if raw is None:
                    return self._evidence(name, True, "receipt-pending")
                if not raw.endswith(b"\n"):
                    return self._evidence(name, True, "receipt-incomplete")
                receipt = json.loads(raw)
                expected_pins = [[dev, ino] for dev, ino in self.pins]
                if (not isinstance(receipt, dict) or receipt.get("schema") != self.schema
                        or receipt.get("attemptId") != attempt_id
                        or receipt.get("payloadSha256") != payload_sha256
                        or receipt.get("receiver") != self.recipient
                        or receipt.get("directoryPins") != expected_pins):
                    return self._evidence(name, True, "receipt-mismatch")
                if receipt.get("status") in ("unresolved", "blocked"):
                    # Quiesces the worker, but cannot settle/advance this attempt.
                    return self._evidence(name, True, "receiver-" + receipt["status"])
                if (receipt.get("status") not in ("completed", "failed")
                        or not isinstance(receipt.get("result"), str)
                        or not receipt["result"].strip()):
                    return self._evidence(name, True, "receipt-mismatch")
                handling = {key: receipt[key] for key in ("status", "result", "receiver", "directoryPins")}
                handling["model"] = receipt.get("model") or "unknown"
                return self._evidence(name, True, "terminal-receipt", handling)
        except (OSError, ValueError, UnicodeError, RecursionError):
            return self._evidence(name, queued, "observation-unknown")

    def receiver_start(self, input_name):
        """Validate one inbox input and publish its exclusive started marker under pinned dirs."""
        basename = _safe_basename(input_name)
        marker_name = basename + ".started.json"
        with self._directories() as (inbox_fd, outbox_fd):
            if self._exists_in(outbox_fd, basename):
                return 10, {"status": "already-replied", "inputBasename": basename}
            if self._exists_in(inbox_fd, marker_name):
                return 11, {"status": "unresolved", "reason": "started-marker-exists", "inputBasename": basename}
            try:
                raw = self._read(inbox_fd, basename)
                if raw is None:
                    return 12, {"status": "blocked", "reason": "invalid-request", "inputBasename": basename}
                env = json.loads(raw.decode("utf-8"))
            except (OSError, ValueError, UnicodeError):
                return 12, {"status": "blocked", "reason": "invalid-request", "inputBasename": basename}
            if not isinstance(env, dict) or env.get("schema") != self.schema or env.get("mode") != "queue":
                return 12, {"status": "blocked", "reason": "invalid-request", "inputBasename": basename}
            attempt_id = env.get("attemptId")
            text = env.get("text")
            if (not isinstance(attempt_id, str) or basename != "input-" + attempt_id + ".md"
                    or not isinstance(text, str) or not text):
                return 12, {"status": "blocked", "reason": "invalid-request", "inputBasename": basename}
            digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
            if env.get("payloadSha256") != digest:
                return 12, {"status": "blocked", "reason": "digest-mismatch", "attemptId": attempt_id, "payloadSha256": digest}
            if env.get("recipient") != self.recipient:
                return 12, {"status": "blocked", "reason": "identity-mismatch", "attemptId": attempt_id, "payloadSha256": digest}
            try:
                req_pins = _parse_pins(env.get("directoryPins"))
            except ValueError:
                return 12, {"status": "blocked", "reason": "directory-pin-mismatch", "attemptId": attempt_id, "payloadSha256": digest}
            if req_pins != self.pins:
                return 12, {"status": "blocked", "reason": "directory-pin-mismatch", "attemptId": attempt_id, "payloadSha256": digest}
            # Re-verify directory pins immediately before creating the durable marker.
            self._verify_pins()
            marker = {
                "schema": self.schema,
                "attemptId": attempt_id,
                "inputBasename": basename,
                "payloadSha256": digest,
                "receiver": self.recipient,
                "pins": [[dev, ino] for dev, ino in self.pins],
                "startedAt": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            }
            marker_bytes = (json.dumps(marker, sort_keys=True, indent=2) + "\n").encode("utf-8")
            try:
                self._publish_exclusive(inbox_fd, marker_name, marker_bytes)
            except FileExistsError:
                return 11, {"status": "unresolved", "reason": "started-marker-exists", "attemptId": attempt_id, "payloadSha256": digest}
            # Reject directory replacement occurring before returning started work.
            self._verify_pins()
            return 0, {
                "status": "started",
                "attemptId": attempt_id,
                "payloadSha256": digest,
                "receiver": self.recipient,
                "directoryPins": [[dev, ino] for dev, ino in self.pins],
                "text": text,
                "startedMarker": str(self.paths[2] / marker_name),
            }

    def receiver_publish_receipt(self, input_name, attempt_id, payload_sha256,
                                 status, result_text=None, reason=None, model="unknown"):
        """Publish one UTF-8 JSON receipt under outbox/<exact basename> via pinned dir fd."""
        basename = _safe_basename(input_name)
        marker_name = basename + ".started.json"
        pins_list = [[dev, ino] for dev, ino in self.pins]
        if status in ("completed", "failed"):
            if not isinstance(result_text, str) or not result_text.strip():
                raise ValueError("nonempty result required for terminal receipt")
            doc = {
                "schema": self.schema,
                "attemptId": attempt_id,
                "payloadSha256": payload_sha256,
                "receiver": self.recipient,
                "directoryPins": pins_list,
                "status": status,
                "result": result_text,
                "model": model or "unknown",
            }
        elif status in ("blocked", "unresolved"):
            doc = {
                "schema": self.schema,
                "attemptId": attempt_id,
                "payloadSha256": payload_sha256,
                "receiver": self.recipient,
                "directoryPins": pins_list,
                "status": status,
                "reason": reason or "outcome-unknown",
                "model": model or "unknown",
            }
        else:
            raise ValueError("invalid receipt status: " + str(status))
        data = (json.dumps(doc, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")
        try:
            with self._directories() as (inbox_fd, outbox_fd):
                raw_input = self._read(inbox_fd, basename)
                raw_marker = self._read(inbox_fd, marker_name)
                if status in ("completed", "failed"):
                    if not isinstance(attempt_id, str) or basename != "input-" + attempt_id + ".md":
                        raise ValueError("attempt mismatch")
                    if not isinstance(payload_sha256, str) or not payload_sha256:
                        raise ValueError("digest required")
                    if raw_input is None:
                        raise ValueError("matching input missing")
                    input_doc = json.loads(raw_input.decode("utf-8"))
                    if (not isinstance(input_doc, dict)
                            or input_doc.get("schema") != self.schema
                            or input_doc.get("mode") != "queue"
                            or input_doc.get("attemptId") != attempt_id
                            or not isinstance(input_doc.get("text"), str)
                            or not input_doc["text"]
                            or hashlib.sha256(input_doc["text"].encode("utf-8")).hexdigest() != payload_sha256
                            or input_doc.get("payloadSha256") != payload_sha256
                            or input_doc.get("recipient") != self.recipient):
                        raise ValueError("input validation failed")
                    if _parse_pins(input_doc.get("directoryPins")) != self.pins:
                        raise ValueError("mailbox identity changed")
                    if raw_marker is None:
                        raise ValueError("started marker required for terminal receipt")
                    marker_doc = json.loads(raw_marker.decode("utf-8"))
                    if (not isinstance(marker_doc, dict)
                            or marker_doc.get("schema") != self.schema
                            or marker_doc.get("inputBasename") != basename
                            or marker_doc.get("attemptId") != attempt_id
                            or marker_doc.get("payloadSha256") != payload_sha256
                            or marker_doc.get("receiver") != self.recipient):
                        raise ValueError("started marker mismatch")
                    if _parse_pins(marker_doc.get("pins")) != self.pins:
                        raise ValueError("mailbox identity changed")
                else:
                    if raw_input is not None:
                        try:
                            input_doc = json.loads(raw_input.decode("utf-8"))
                        except (ValueError, UnicodeError):
                            input_doc = None
                        if isinstance(input_doc, dict) and "directoryPins" in input_doc:
                            try:
                                input_pins = _parse_pins(input_doc["directoryPins"])
                            except ValueError:
                                input_pins = None
                            if input_pins is not None and input_pins != self.pins:
                                raise ValueError("mailbox identity changed")
                    if raw_marker is not None:
                        marker_doc = json.loads(raw_marker.decode("utf-8"))
                        if not isinstance(marker_doc, dict) or _parse_pins(marker_doc.get("pins")) != self.pins:
                            raise ValueError("mailbox identity changed")
                self._publish_exclusive(outbox_fd, basename, data)
                self._verify_pins()
        except (OSError, ValueError, UnicodeError) as err:
            return 3, {"status": "receipt-publication-failed", "error": str(err), "destination": str(self.paths[3] / basename)}
        return 0, {"status": "published", "destination": str(self.paths[3] / basename), "receipt": doc}

    def unsupported(self, operation):
        """No queue downgrade for steer/interrupt/status/history/create/list."""
        raise ValueError("unsupported operation: " + str(operation))


def _parse_pins(raw):
    if not isinstance(raw, list) or len(raw) != 4:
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


def _strip_quotes(value):
    val = value.strip()
    if len(val) >= 2 and ((val[0] == '"' and val[-1] == '"') or (val[0] == "'" and val[-1] == "'")):
        return val[1:-1]
    return val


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
            conf[key.strip()] = _strip_quotes(val)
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


def _read_bounded_text(path, limit=AGYFileClientAdapter.limit):
    fd = os.open(str(path), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        st = os.fstat(stream.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_size > limit:
            raise ValueError("message file is not a bounded regular file")
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ValueError("message exceeds limit")
    return raw.decode("utf-8")


def _safe_basename(name):
    if not name or "/" in name or "\\" in name or name.startswith(".") or not name.endswith(".md"):
        raise ValueError("invalid mailbox input basename")
    return name


def receiver_start(workspace, mailbox, conversation_id, project_id, input_name, adapter=None):
    """Validate an incoming input file and durably create its exclusive started marker."""
    client = adapter if adapter is not None else AGYFileClientAdapter(workspace, mailbox, conversation_id, project_id)
    return client.receiver_start(input_name)


def receiver_publish_receipt(workspace, mailbox, conversation_id, project_id, input_name,
                             attempt_id, payload_sha256, status, result_text=None, reason=None,
                             model="unknown", adapter=None):
    """Publish a UTF-8 JSON receipt under outbox/<exact input basename> via pinned dir fd."""
    client = adapter if adapter is not None else AGYFileClientAdapter(workspace, mailbox, conversation_id, project_id)
    return client.receiver_publish_receipt(
        input_name, attempt_id, payload_sha256, status, result_text, reason, model
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("capabilities")

    p_bind = sub.add_parser("bind")
    p_bind.add_argument("--operator-dir", required=True)
    p_bind.add_argument("--conversation", required=True)
    p_bind.add_argument("--tsv", action="store_true")

    for name in ("queue", "observe"):
        p = sub.add_parser(name)
        p.add_argument("--workspace", required=True)
        p.add_argument("--mailbox", required=True)
        p.add_argument("--conversation", required=True)
        p.add_argument("--project", required=True)
        p.add_argument("--attempt", required=True)
        p.add_argument("--message-file", required=True)
        p.add_argument("--digest", required=True)
        p.add_argument("--pins-json", default=None)
        if name == "queue":
            p.add_argument("--mode", default="queue")

    p_rstart = sub.add_parser("receiver-start")
    p_rstart.add_argument("--workspace", required=True)
    p_rstart.add_argument("--mailbox", required=True)
    p_rstart.add_argument("--conversation", required=True)
    p_rstart.add_argument("--project", required=True)
    p_rstart.add_argument("--input", required=True)

    p_rrec = sub.add_parser("receiver-receipt")
    p_rrec.add_argument("--workspace", required=True)
    p_rrec.add_argument("--mailbox", required=True)
    p_rrec.add_argument("--conversation", required=True)
    p_rrec.add_argument("--project", required=True)
    p_rrec.add_argument("--input", required=True)
    p_rrec.add_argument("--attempt", default=None)
    p_rrec.add_argument("--digest", default=None)
    p_rrec.add_argument("--status", required=True, choices=("completed", "failed", "blocked", "unresolved"))
    p_rrec.add_argument("--result", default=None)
    p_rrec.add_argument("--reason", default=None)
    p_rrec.add_argument("--model", default="unknown")

    args = parser.parse_args()
    if args.command == "capabilities":
        print(json.dumps(AGYFileClientAdapter.capabilities, sort_keys=True))
        return 0
    if args.command == "bind":
        binding = resolve_binding(args.operator_dir, args.conversation)
        if args.tsv:
            print("%s\t%s\t%s" % (binding["workspace"], binding["mailbox"], binding["projectId"]))
        else:
            print(json.dumps(binding, sort_keys=True))
        return 0
    if args.command == "queue":
        expected_pins = json.loads(args.pins_json) if args.pins_json else None
        adapter = AGYFileClientAdapter(
            args.workspace, args.mailbox, args.conversation, args.project, expected_pins=expected_pins
        )
        text = _read_bounded_text(args.message_file)
        if args.mode != "queue":
            adapter.unsupported(args.mode)
        ev = adapter.queue(args.attempt, text, args.digest, mode=args.mode)
        print(json.dumps(ev, sort_keys=True))
        if ev["queued"] is True and ev["reason"] in ("published", "existing-request"):
            return 0
        return 3
    if args.command == "observe":
        expected_pins = json.loads(args.pins_json) if args.pins_json else None
        adapter = AGYFileClientAdapter(
            args.workspace, args.mailbox, args.conversation, args.project, expected_pins=expected_pins
        )
        text = _read_bounded_text(args.message_file)
        ev = adapter.observe(args.attempt, text, args.digest)
        print(json.dumps(ev, sort_keys=True))
        return 0 if ev["handling"] is not None else 10
    if args.command == "receiver-start":
        rc, res = receiver_start(args.workspace, args.mailbox, args.conversation, args.project, args.input)
        print(json.dumps(res, sort_keys=True))
        return rc
    if args.command == "receiver-receipt":
        rc, res = receiver_publish_receipt(
            args.workspace, args.mailbox, args.conversation, args.project, args.input,
            args.attempt, args.digest, args.status, args.result, args.reason, args.model,
        )
        print(json.dumps(res, sort_keys=True))
        return rc
    return 2


if __name__ == "__main__":
    try:
        sys.exit(main())
    except ValueError as err:
        print(json.dumps({"error": str(err)}), file=sys.stderr)
        sys.exit(2)
    except (OSError, UnicodeError) as err:
        print(json.dumps({"error": str(err)}), file=sys.stderr)
        sys.exit(3)
