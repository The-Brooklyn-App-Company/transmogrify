"""Synthetic transcripts in the Claude Code and Codex on-disk formats.

Every word here is invented. Never add real transcript text to this directory.
"""

import json
import os
import uuid as _uuid

LONG_LAST = "The final paragraph says the walrus ledger closes on Thursday at noon sharp."


def _u(n):
    return str(_uuid.UUID(int=n))


def _w(path, records, mode="w"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, mode) as f:
        for r in records:
            f.write(json.dumps(r) + "\n")


def claude_session(root, sid="11111111-1111-4111-8111-111111111111", project="-home-demo-alpha",
                   cwd="/workspace/demo/alpha", n_extra=0, base=1000):
    ts = lambda s: "2030-01-02T10:%02d:%02d.000Z" % (s // 60 % 60, s % 60)
    common = dict(sessionId=sid, cwd=cwd, version="9.9.9", entrypoint="cli", userType="external", gitBranch="main")
    long_text = "\n\n".join(["Paragraph %d about the walrus ledger and nothing else." % i for i in range(100)] + [LONG_LAST])
    recs = [
        dict(common, type="user", uuid=_u(base + 1), parentUuid=None, promptId="p-1", timestamp=ts(1),
             origin={"kind": "human"}, message={"role": "user", "content": "Please count the purple pelicans by Friday."}),
        dict(common, type="assistant", uuid=_u(base + 2), parentUuid=_u(base + 1), timestamp=ts(2),
             message={"role": "assistant", "id": "msg_a", "content": [
                 {"type": "thinking", "thinking": "Considering pelican counts.", "signature": "sig"},
                 {"type": "text", "text": "I will count the pelicans."},
                 {"type": "tool_use", "id": "toolu_A1", "name": "Bash", "input": {"command": "count pelicans"}}]}),
        dict(common, type="user", uuid=_u(base + 3), parentUuid=_u(base + 2), timestamp=ts(3), toolUseResult={"x": 1},
             message={"role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_A1",
                                                   "content": "pelicans: 42"}]}),
        dict(common, type="assistant", uuid=_u(base + 4), parentUuid=_u(base + 3), timestamp=ts(4),
             message={"role": "assistant", "id": "msg_b", "content": [{"type": "redacted_thinking", "data": "xyz"}]}),
        {"type": "queue-operation", "operation": "enqueue", "timestamp": ts(5), "sessionId": sid,
         "content": "also check the flamingo budget"},
        {"type": "queue-operation", "operation": "dequeue", "timestamp": ts(6), "sessionId": sid},
        dict(common, type="user", uuid=_u(base + 5), parentUuid=_u(base + 4), promptId="p-2", timestamp=ts(7),
             origin={"kind": "human"}, message={"role": "user", "content": "also check the flamingo budget"}),
        dict(common, type="user", uuid=_u(base + 6), parentUuid=_u(base + 5), timestamp=ts(8), isMeta=True,
             message={"role": "user", "content": "<system-reminder>internal note</system-reminder>"}),
        dict(common, type="user", uuid=_u(base + 7), parentUuid=_u(base + 6), promptId="p-3", timestamp=ts(9),
             message={"role": "user", "content": "keep this <private>my locker code is 9911</private> between us"}),
        dict(common, type="user", uuid=_u(base + 8), parentUuid=_u(base + 7), promptId="p-4", timestamp=ts(10),
             origin={"kind": "human"}, message={"role": "user", "content": long_text}),
        dict(common, type="assistant", uuid=_u(base + 9), parentUuid=_u(base + 8), timestamp=ts(11), isSidechain=False,
             message={"role": "assistant", "id": "msg_c", "content": [{"type": "text", "text": "yes"}]}),
        dict(common, type="assistant", uuid=_u(base + 10), parentUuid=_u(base + 9), timestamp=ts(12),
             message={"role": "assistant", "id": "msg_d", "content": [{"type": "text", "text": "yes"}]}),
        {"type": "mode", "mode": "normal", "sessionId": sid},
        {"type": "mode", "mode": "normal", "sessionId": sid},
        {"type": "custom-title", "customTitle": "Pelican census", "sessionId": sid},
        dict(common, type="attachment", uuid=_u(base + 11), parentUuid=_u(base + 10), timestamp=ts(13),
             attachment={"type": "queued_command", "prompt": "<task-notification>job done</task-notification>"}),
        {"type": "brand-new-record-type", "sessionId": sid, "payload": 1},
    ]
    for i in range(n_extra):
        recs.append(dict(common, type="user" if i % 2 == 0 else "assistant", uuid=_u(base + 100 + i),
                         parentUuid=_u(base + 99 + i), timestamp=ts(20 + i),
                         message={"role": "user" if i % 2 == 0 else "assistant",
                                  "content": "synthetic filler message number %d about otters" % i}))
    path = os.path.join(root, project, sid + ".jsonl")
    _w(path, recs)
    return path


def claude_subagent(root, sid="11111111-1111-4111-8111-111111111111", project="-home-demo-alpha", base=5000):
    common = dict(sessionId=sid, cwd="/workspace/demo/alpha", version="9.9.9", entrypoint="cli", userType="external",
                  isSidechain=True, agentId="a123")
    recs = [
        dict(common, type="user", uuid=_u(base + 1), parentUuid=None, timestamp="2030-01-02T11:00:00.000Z",
             message={"role": "user", "content": "Subagent: tally the herons."}),
        dict(common, type="assistant", uuid=_u(base + 2), parentUuid=_u(base + 1), timestamp="2030-01-02T11:00:01.000Z",
             message={"role": "assistant", "content": [{"type": "text", "text": "Herons tallied: 7."}]}),
    ]
    path = os.path.join(root, project, sid, "subagents", "agent-a123.jsonl")
    _w(path, recs)
    return path


def claude_fork(root, parent_path, new_sid="22222222-2222-4222-8222-222222222222", project="-home-demo-alpha"):
    """A resumed/forked file that copies the parent's records (same uuids) under a new sessionId."""
    recs = []
    with open(parent_path) as f:
        for line in f:
            d = json.loads(line)
            if d.get("type") in ("user", "assistant") and d.get("uuid"):
                d["sessionId"] = new_sid
                recs.append(d)
    recs.append(dict(type="user", uuid=_u(9001), parentUuid=recs[-1]["uuid"], sessionId=new_sid, cwd="/workspace/demo/alpha",
                     timestamp="2030-01-03T09:00:00.000Z", origin={"kind": "human"},
                     message={"role": "user", "content": "continuing in the fork about kiwis"}))
    path = os.path.join(root, project, new_sid + ".jsonl")
    _w(path, recs)
    return path


def codex_session(root, tid="0a000000-0000-7000-8000-000000000001", thread_source="user", trigger="composer",
                  name=None, extra_turns=0):
    o = [0]

    def rec(t, payload, ts_s, **kw):
        r = dict(timestamp="2030-02-03T08:%02d:%02d.000Z" % (ts_s // 60 % 60, ts_s % 60), ordinal=o[0], type=t,
                 payload=payload)
        r.update(kw)
        o[0] += 1
        return r
    turn = "turn-%s-1" % tid[-4:]
    recs = [
        rec("session_meta", {"id": tid, "cwd": "/workspace/demo/beta", "source": "vscode", "thread_source": thread_source,
                             "originator": "Codex Desktop", "timestamp": "2030-02-03T08:00:00Z"}, 0),
        rec("event_msg", {"type": "task_started", "turn_id": turn,
                          "turn_attribution": {"turn_id": turn, "turn_trigger": trigger, "initiating_agent_path": None}}, 1),
        rec("turn_context", {"turn_id": turn, "cwd": "/workspace/demo/beta", "model": "m"}, 1),
        rec("response_item", {"type": "message", "role": "developer", "content": [
            {"type": "input_text", "text": "<permissions instructions>sandbox rules</permissions instructions>"}]}, 2),
        rec("response_item", {"type": "message", "role": "user", "content": [
            {"type": "input_text", "text": "# AGENTS.md instructions for /workspace/demo/beta\nbe nice"}]}, 2),
        rec("response_item", {"type": "message", "role": "user", "content": [
            {"type": "input_text", "text": "Draft the capybara itinerary for March."}]}, 3),
        rec("response_item", {"type": "reasoning", "summary": [], "encrypted_content": "gAAAAB" + "x" * 40}, 4),
        rec("response_item", {"type": "reasoning", "summary": [{"type": "summary_text", "text": "Planning capybara route."}],
                              "encrypted_content": "gAAAAB"}, 5),
        rec("response_item", {"type": "function_call", "name": "exec_command", "arguments": "{\"cmd\":\"ls itinerary\"}",
                              "call_id": "call_X1"}, 6),
        rec("response_item", {"type": "function_call_output", "call_id": "call_X1", "output": "itinerary.md"}, 7),
        rec("response_item", {"type": "message", "role": "assistant", "content": [
            {"type": "output_text", "text": "Itinerary drafted: capybaras visit the lagoon."}]}, 8),
        rec("event_msg", {"type": "task_complete", "turn_id": turn}, 9),
        rec("compacted", {"message": "Summary: capybara itinerary drafted.", "replacement_history": []}, 10),
        rec("mystery_record", {"anything": True}, 11),
    ]
    for k in range(extra_turns):
        t2 = "turn-%s-%d" % (tid[-4:], k + 2)
        recs.append(rec("event_msg", {"type": "task_started", "turn_id": t2,
                                      "turn_attribution": {"turn_id": t2, "turn_trigger": "queue", "initiating_agent_path": None}}, 12 + k))
        recs.append(rec("response_item", {"type": "message", "role": "user", "content": [
            {"type": "input_text", "text": "follow-up %d about tapirs" % k}]}, 12 + k))
    name = name or "rollout-2030-02-03T08-00-00-%s.jsonl" % tid
    path = os.path.join(root, "2030", "02", "03", name)
    _w(path, recs)
    return path, recs


def codex_fork(root, parent_recs, tid="0a000000-0000-7000-8000-0000000000f1", parent="0a000000-0000-7000-8000-000000000001"):
    """A forked thread: own session_meta, then the parent's history replayed with new ordinals
    and re-stamped timestamps, then its own turn."""
    out = []
    o = 0
    out.append(dict(timestamp="2030-02-04T09:00:00.000Z", ordinal=o, type="session_meta",
                    payload={"id": tid, "forked_from_id": parent, "cwd": "/workspace/demo/beta", "source": "vscode",
                             "thread_source": "user"}))
    for r in parent_recs:
        o += 1
        r2 = dict(r)
        r2["ordinal"] = o
        r2["timestamp"] = "2030-02-04T09:00:01.000Z"
        out.append(r2)
    turn = "turn-fork-own"
    o += 1
    out.append(dict(timestamp="2030-02-04T09:01:00.000Z", ordinal=o, type="event_msg",
                    payload={"type": "task_started", "turn_id": turn,
                             "turn_attribution": {"turn_id": turn, "turn_trigger": "composer"}}))
    o += 1
    out.append(dict(timestamp="2030-02-04T09:01:01.000Z", ordinal=o, type="response_item",
                    payload={"type": "message", "role": "user", "content": [
                        {"type": "input_text", "text": "In the fork: add wombats to the itinerary."}],
                        "internal_chat_message_metadata_passthrough": {"turn_id": turn}}))
    path = os.path.join(root, "2030", "02", "04", "rollout-2030-02-04T09-00-00-%s.jsonl" % tid)
    _w(path, out)
    return path


def claude_queue_cases(root, sid="44444444-4444-4444-8444-444444444444", project="-home-demo-alpha", base=60000):
    """Queued inputs whose text equals a later human, agent or unrelated record, plus queued
    commands that carry their own origin metadata. Returns (path, expected origins by text
    for the queue events)."""
    ts = lambda s: "2030-01-05T10:%02d:%02d.000Z" % (s // 60 % 60, s % 60)
    common = dict(sessionId=sid, cwd="/workspace/demo/alpha", version="9.9.9", entrypoint="cli")

    def enq(text, s):
        return {"type": "queue-operation", "operation": "enqueue", "timestamp": ts(s), "sessionId": sid, "content": text}

    def user(n, text, s, **kw):
        return dict(common, type="user", uuid=_u(base + n), timestamp=ts(s), message={"role": "user", "content": text}, **kw)

    def qc(n, text, s, origin=None):
        a = {"type": "queued_command", "prompt": text}
        if origin:
            a["origin"] = {"kind": origin}
        return dict(common, type="attachment", uuid=_u(base + n), timestamp=ts(s), attachment=a)

    recs = [
        enq("queue matches a human line", 1),
        user(1, "queue matches a human line", 2, origin={"kind": "human"}),
        enq("queue matches a meta line", 3),
        user(2, "queue matches a meta line", 4, isMeta=True),
        enq("giraffe twice over", 5),
        user(3, "an unrelated message in between", 6, origin={"kind": "human"}),
        user(4, "giraffe twice over", 40, origin={"kind": "human"}),    # later, unrelated, identical text
        qc(5, "queued with its own human origin", 41, origin="human"),
        qc(6, "queued by a scheduled origin", 42, origin="scheduled"),
        qc(7, "queued with no origin at all", 43),
        user(8, "queued with no origin at all", 44, origin={"kind": "human"}),
    ]
    path = os.path.join(root, project, sid + ".jsonl")
    _w(path, recs)
    return path, {
        "queue matches a human line": "unknown",
        "queue matches a meta line": "unknown",
        "giraffe twice over": "unknown",
        "queued with its own human origin": "human",
        "queued by a scheduled origin": "agent",
        "queued with no origin at all": "unknown",
    }


def claude_malformed_origin_cases(root, sid="66666666-6666-4666-8666-666666666666", project="-home-demo-alpha",
                                  base=80000):
    """Records whose origin fields are supplied but not strings (empty and nonempty containers,
    booleans, null), alone and against a human claim, plus one well-formed human control so a
    rolled-back file is visible. Returns (path, expected origins by text)."""
    ts = lambda s: "2030-01-07T10:00:%02d.000Z" % s
    common = dict(sessionId=sid, cwd="/workspace/demo/alpha", version="9.9.9", entrypoint="cli")
    H = {"kind": "human"}
    exp = {}
    recs = []

    def user(text, want, **kw):
        n = len(recs) + 1
        recs.append(dict(common, type="user", uuid=_u(base + n), timestamp=ts(n),
                         message={"role": "user", "content": text}, **kw))
        exp[text] = want

    def qc(text, want, **a):
        n = len(recs) + 1
        recs.append(dict(common, type="attachment", uuid=_u(base + n), timestamp=ts(n),
                         attachment=dict({"type": "queued_command", "prompt": text}, **a)))
        exp[text] = want

    user("well formed human control", "human", origin=H)
    user("empty list kind alone", "unknown", origin={"kind": []})
    user("empty object kind alone", "unknown", origin={"kind": {}})
    user("empty list kind against human turn", "unknown", origin={"kind": []}, turnOrigin="human")
    user("empty object kind against human turn", "unknown", origin={"kind": {}}, turnOrigin="human")
    user("false kind against human turn", "unknown", origin={"kind": False}, turnOrigin="human")
    user("human kind with empty list turn", "unknown", origin=H, turnOrigin=[])
    user("human kind with empty object turn", "unknown", origin=H, turnOrigin={})
    user("human kind with zero turn", "unknown", origin=H, turnOrigin=0)
    user("human kind with null turn", "unknown", origin=H, turnOrigin=None)
    user("empty list turn alone", "unknown", turnOrigin=[])
    user("empty list origin against human turn", "unknown", origin=[], turnOrigin="human")
    qc("queued with an empty list kind", "unknown", origin={"kind": []})
    qc("queued human kind with empty object turn", "unknown", origin=H, turnOrigin={})
    path = os.path.join(root, project, sid + ".jsonl")
    _w(path, recs)
    return path, exp


class CodexRecs:
    """Builder for synthetic Codex rollout records with sequential ordinals. Only record
    shapes the adapter already reads are used; no new native fields are invented."""

    def __init__(self, tid, day="2030-02-06"):
        self.tid, self.day, self.recs = tid, day, []

    def rec(self, t, payload, **kw):
        n = len(self.recs)
        r = dict(timestamp="%sT08:%02d:%02d.000Z" % (self.day, n // 60 % 60, n % 60), ordinal=n, type=t, payload=payload)
        r.update(kw)
        self.recs.append(r)
        return r

    def meta(self, thread_source="user"):
        return self.rec("session_meta", {"id": self.tid, "cwd": "/workspace/demo/beta", "source": "vscode",
                                         "thread_source": thread_source})

    def started(self, turn, trigger="composer", iap=None, attribution=True):
        p = {"type": "task_started", "turn_id": turn}
        if attribution:
            p["turn_attribution"] = {"turn_id": turn, "turn_trigger": trigger, "initiating_agent_path": iap}
        return self.rec("event_msg", p)

    def context(self, turn):
        return self.rec("turn_context", {"turn_id": turn, "cwd": "/workspace/demo/beta", "model": "m"})

    def done(self, turn):
        return self.rec("event_msg", {"type": "task_complete", "turn_id": turn})

    def user(self, text, turn=None, **kw):
        p = {"type": "message", "role": "user", "content": [{"type": "input_text", "text": text}]}
        if turn:
            p["internal_chat_message_metadata_passthrough"] = {"turn_id": turn}
        return self.rec("response_item", p, **kw)

    def assistant(self, text):
        return self.rec("response_item", {"type": "message", "role": "assistant",
                                          "content": [{"type": "output_text", "text": text}]})

    def tool(self, call_id):
        self.rec("response_item", {"type": "function_call", "name": "exec_command", "arguments": "{}", "call_id": call_id})
        return self.rec("response_item", {"type": "function_call_output", "call_id": call_id, "output": "ok"})

    def inter_agent(self):
        return self.rec("inter_agent_communication_metadata", {"trigger_turn": True})

    def write(self, root, recs=None, mode="w"):
        path = os.path.join(root, "2030", "02", "06", "rollout-2030-02-06T08-00-00-%s.jsonl" % self.tid)
        _w(path, self.recs if recs is None else recs, mode=mode)
        return path


def antigravity_session(root, sid="77777777-7777-4777-8777-777777777777"):
    """Bounded native-shape fixture, synthetic text only."""
    common = dict(status="DONE", created_at="2030-03-01T12:34:56.123456789Z")
    recs = [
        dict(common, step_index=0, type="USER_INPUT", source="USER_EXPLICIT",
             content="Please count the violet kestrels. <private>hidden-aviary-code</private>"),
        dict(common, step_index=1, type="PLANNER_RESPONSE", source="MODEL", model="synthetic-model",
             input_tokens=101, cache_read_tokens=41, output_tokens=23,
             content="There are seven violet kestrels.", thinking="Consider the nesting boxes.",
             tool_calls=[dict(name="count_birds", args={"species": "kestrel"}),
                         dict(name="record_count", args="seven")]),
        dict(common, step_index=2, type="GENERIC", source="MODEL", content="Recorded seven birds."),
        dict(common, step_index=3, type="SYSTEM_MESSAGE", source="SYSTEM_SDK",
             content="Partial system context", truncated_fields=["content"]),
        dict(common, step_index=4, type="ERROR_MESSAGE", source="SYSTEM_SDK", error="Synthetic tool error"),
        dict(common, step_index=5, type="CHECKPOINT", source="SYSTEM", content="Checkpoint summary",
             input_tokens=50, cache_read_tokens=10, output_tokens=5),
        dict(common, step_index=6, type="USER_INPUT", source="USER_EXPLICIT", content="Look at this bird.",
             media=[{"mime_type": "image/png", "path": "/synthetic/bird.png"}]),
        dict(common, step_index=7, type="FUTURE_STEP", source="MODEL", content="Unverified shape"),
        dict(common, step_index=8, type="PLANNER_RESPONSE", source="MODEL", content="Partial answer",
             thinking="Partial thought", tool_calls=[dict(name="count_birds", args={})],
             truncated_fields=["content", "thinking", "tool_calls"]),
    ]
    path = os.path.join(root, sid, ".system_generated", "logs", "transcript.jsonl")
    _w(path, recs)
    return path, recs


def codex_origin_cases(tid="0c000000-0000-7000-8000-0000000000a1"):
    """One rollout whose turns each pin an origin rule. Returns (builder, expected, split):
    expected maps each user text to its origin; split is the record count of a prefix that
    ends with the first message of turn t-two (for append/resume checks). No Codex message
    is expected human: composer names what started a turn, not who wrote a message."""
    b = CodexRecs(tid)
    exp = {}

    def user(text, origin, **kw):
        b.user(text, **kw)
        exp[text] = origin

    b.meta()
    b.started("t-solo")
    b.context("t-solo")
    b.user("# AGENTS.md instructions for /workspace/demo/beta\nbe kind")
    exp["# AGENTS.md instructions for /workspace/demo/beta\nbe kind"] = "agent"
    user("solo heron waits by the reeds", "unknown")    # the composer turn's only candidate: still not proof
    b.assistant("noted the heron")
    b.done("t-solo")

    b.started("t-two")
    user("first pangolin note", "unknown")
    split = len(b.recs)
    b.tool("call_P1")
    b.assistant("working on pangolins")
    user("second pangolin note", "unknown")
    b.done("t-two")

    b.started("t-iap", iap="/root/worker")
    user("narwhal under an agent path", "unknown")       # composer against an agent path: conflict
    b.started("t-queue-iap", trigger="queue", iap="/root/worker")
    user("queued by agent walrus", "agent")
    b.started("t-queue", trigger="queue")
    user("queued plain marmot", "unknown")               # humans can queue too
    b.started("t-remote", trigger="remote_unrecognized")
    user("remote quokka message", "unknown")
    b.started("t-future", trigger="future_trigger")
    user("future ibis message", "unknown")
    b.started("t-noattr", attribution=False)
    user("unattributed gecko message", "unknown")
    b.started("t-notif")
    user("<task-notification>job finished</task-notification>", "agent")
    b.started("t-mcp")
    user("mcp delivered okapi", "unknown",
         metadata={"mcp_attribution": {"status": "complete", "sources": ["srv"]}})
    b.started("t-relay")
    user("composer lemur request", "unknown")
    b.inter_agent()
    b.assistant("acknowledged")                           # must not consume the inter-agent flag
    user("relayed lemur reply", "agent")
    b.done("t-relay")
    b.started("t-after-relay")
    b.inter_agent()
    user("relayed yak reply", "agent")
    user("after relay yak line", "unknown")              # the inter-agent flag covers only the next message
    b.done("t-after-relay")
    b.started("t-ghost-ctx")
    b.context("t-other")                                  # another turn's context, no task_started
    user("context switched civet", "unknown")
    b.started("t-complete")
    b.done("t-complete")
    user("after completion emu", "unknown")              # no task_started since the last completion
    b.started("t-fwd")
    user("forward bound tern", "unknown", turn="t-elsewhere")   # message bound to another turn
    # pending inter-agent metadata with no user reply in its turn: dropped at the boundary
    b.started("t-relay-done")
    b.inter_agent()
    b.assistant("relay noted, nothing to answer")
    b.done("t-relay-done")
    user("after relay completion ocelot", "unknown")     # no machine evidence of its own
    b.started("t-relay-ctx")
    b.inter_agent()
    b.assistant("relay noted before a context switch")
    b.context("t-relay-other")                            # another turn's context, no task_started
    user("after relay context switch kiwi", "unknown")
    b.started("t-relay-fwd")
    b.inter_agent()
    b.assistant("relay noted, reply pending")
    user("stray bound gannet", "unknown", turn="t-relay-elsewhere")   # other turn: cannot use it
    user("relayed gannet reply", "agent", turn="t-relay-fwd")         # its own turn's next message
    b.done("t-relay-fwd")
    return b, exp, split


def big_claude(root, n=4000, sid="33333333-3333-4333-8333-333333333333"):
    """A larger file for random-kill tests."""
    recs = []
    for i in range(n):
        recs.append(dict(type="user" if i % 2 == 0 else "assistant", uuid=_u(100000 + i), sessionId=sid,
                         cwd="/workspace/demo/gamma", timestamp="2030-03-01T00:%02d:%02d.000Z" % (i // 60 % 60, i % 60),
                         message={"role": "user" if i % 2 == 0 else "assistant",
                                  "content": "record %d " % i + "lorem ipsum dolor " * 40}))
    path = os.path.join(root, "-home-demo-gamma", sid + ".jsonl")
    _w(path, recs)
    return path


def config_text(tmp, zstd=""):
    return """
data_dir = "{d}/data"
display_tz = "UTC"
[ingest]
tool_cap = 50
chunk_bytes = 65536
segment_bytes = 20000
[tools]
zstd = "{z}"
[origin]
agent_patterns = ['^\\s*<task-notification>']
injected_patterns = ['^\\s*<system-reminder>', '^# AGENTS\\.md instructions for ']
[lanes]
default_scope = "unknown"
[[lane]]
name = "alpha"
paths = ["/workspace/demo/alpha"]
scope = "private"
[[lane]]
name = "beta"
paths = ["/workspace/demo/beta"]
scope = "company"
[[source]]
client = "claude-code"
root = "{d}/src/claude"
include = ["*.jsonl"]
[[source]]
client = "codex"
root = "{d}/src/codex"
include = ["rollout-*.jsonl", "rollout-*.jsonl.zst"]
""".format(d=tmp, z=zstd)


def codex_continuation(root, parent_recs, tid="0a000000-0000-7000-8000-000000000001",
                       seg="0b000000-0000-7000-8000-0000000000c1", branch_at=10):
    """A continuation file of the same thread whose ordinals restart at `branch_at`, while the
    original file also holds ordinals >= branch_at (a branch), as Codex does for long threads."""
    out = [dict(timestamp="2030-02-05T09:00:00.000Z", ordinal=branch_at, type="session_meta",
                payload={"id": tid, "cwd": "/workspace/demo/beta", "source": "vscode", "thread_source": "user",
                         "history_base": {"thread_id": tid, "end_ordinal_exclusive": branch_at}})]
    turn = "turn-cont"
    out.append(dict(timestamp="2030-02-05T09:00:01.000Z", ordinal=branch_at + 1, type="event_msg",
                    payload={"type": "task_started", "turn_id": turn,
                             "turn_attribution": {"turn_id": turn, "turn_trigger": "composer"}}))
    out.append(dict(timestamp="2030-02-05T09:00:02.000Z", ordinal=branch_at + 2, type="response_item",
                    payload={"type": "message", "role": "user", "content": [
                        {"type": "input_text", "text": "Continuation: book the okapi tour."}]}))
    path = os.path.join(root, "2030", "02", "05", "rollout-2030-02-05T09-00-00-%s_%s.jsonl" % (tid, seg))
    _w(path, out)
    return path
