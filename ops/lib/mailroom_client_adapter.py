"""Claude identity, socket transport and native-input evidence only.

The caller owns routing, claims, rate limits, confirmation waits and retries.
Key material remains in the existing session store and the send frame only.
"""
import hashlib
import json
import os
import re
import socket
import time
import uuid

CAPABILITIES = {"nativeSend": True, "status": False, "queue": False,
                "create": False, "list": False, "history": False, "interrupt": False}


class Miss(Exception):
    pass


def load_json(p):
    try:
        with open(p) as h:
            return json.load(h)
    except (OSError, ValueError):
        return None


def alive(pid):
    try:
        os.kill(int(pid), 0)
        return True
    except (OSError, ValueError, TypeError):
        return False


class ClaudeClientAdapter:
    capabilities = CAPABILITIES
    def __init__(self, sessions, projects):
        self.sessions, self.projects = sessions, projects
    def resolve(self, target):
        """The target's live session record (re-read on every ring)."""
        hits = []
        try:
            names = os.listdir(self.sessions)
        except OSError:
            raise Miss("cold-target") from None
        for f in names:
            if not re.fullmatch(r"\d+\.json", f):
                continue
            rec = load_json(os.path.join(self.sessions, f))
            if not isinstance(rec, dict) or rec.get("hostSessionId") != target:
                continue
            if not alive(rec.get("pid")):
                continue
            hits.append(rec)
        if not hits:
            raise Miss("cold-target")
        if len(hits) > 1:
            raise Miss("resolve-ambiguous")
        rec = hits[0]
        if rec.get("peerProtocol") != 1:
            raise Miss("protocol-%s" % re.sub(r"[^A-Za-z0-9._-]", "-", str(rec.get("peerProtocol"))))
        if not rec.get("messagingSocketPath") or not rec.get("sessionId") or not rec.get("cwd"):
            raise Miss("resolve-fields")
        return rec

    def transcript(self, rec):
        p = os.path.join(self.projects, re.sub(r"[^A-Za-z0-9]", "-", rec["cwd"]), rec["sessionId"] + ".jsonl")
        if not os.path.isfile(p):
            raise Miss("no-transcript")
        return p

    def send(self, rec, text):
        """Two JSON lines (auth, then the message) to the session's socket. The
        key lives only in this frame and is never logged."""
        sock_path = rec["messagingSocketPath"]
        keyfile = os.path.join(self.sessions, "%s.%s.key" % (rec["pid"], hashlib.sha256(os.path.abspath(sock_path).encode()).hexdigest()))
        data = load_json(keyfile)
        if not isinstance(data, dict) or not isinstance(data.get("peerToken"), str):
            raise Miss("key")
        msg = {"msgV": 1, "msg_id": str(uuid.uuid4()), "type": "user", "priority": "next",
               "message": {"role": "user", "content": '<cross-session-message from-name="Mailroom">\n%s\n</cross-session-message>' % text}}
        payload = (json.dumps({"type": "auth", "token": data["peerToken"]}) + "\n" + json.dumps(msg) + "\n").encode()
        del data
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            s.settimeout(5)
            try:
                s.connect(sock_path)
            except OSError:
                raise Miss("connect") from None
            try:
                s.sendall(payload)
            except OSError:
                raise Miss("write") from None
            time.sleep(0.15)
            try:
                s.shutdown(socket.SHUT_WR)
            except OSError:
                pass  # the session may already have closed its end; the transcript decides
        finally:
            del payload
            s.close()

    @staticmethod
    def receipt(line, marker):
        """True when one transcript record is the session's own receipt of the
        message: its enqueue record or the user turn it became. Text that only
        mentions the marker (tool output, an assistant turn) never counts."""
        if isinstance(line, bytes):
            line = line.decode("utf-8", "replace")
        if marker not in line:
            return False
        try:
            rec = json.loads(line)
        except ValueError:
            return False
        if not isinstance(rec, dict):
            return False
        if rec.get("type") == "queue-operation" and rec.get("operation") == "enqueue":
            c = rec.get("content")
        elif rec.get("type") == "user":
            c = rec["message"].get("content") if isinstance(rec.get("message"), dict) else None
            if isinstance(c, list):
                c = "\n".join(b.get("text", "") for b in c if isinstance(b, dict) and b.get("type") == "text"
                              and isinstance(b.get("text"), str))
        else:
            return False
        return isinstance(c, str) and "<cross-session-message" in c and marker in c
