"""Checks for tokens counted from the logs. Run with the others: python3 tests/test_agents.py"""
import json, os, tempfile, time
from pathlib import Path
from unittest import mock

import agents
from test_agents import NOON, compact, text, transcript, use_root
from test_follow import _TranscriptRead


def test_usage_resumes_after_read_error():
    at = 1_700_000_000
    day = time.localtime(at)[:3]
    stamp = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(at))
    first, second = [(compact({"type": "assistant", "timestamp": stamp, "message": {
        "id": key, "model": "claude-opus-5-5", "usage": {"output_tokens": count}, "content": [],
    }}) + "\n").encode() for key, count in (("first", 42), ("second", 9))]
    with tempfile.TemporaryDirectory() as tmp:
        log = Path(tmp) / "usage.jsonl"
        log.write_bytes(first + second)
        mtime = log.stat().st_mtime_ns
        state = agents._Usage()
        reader = _TranscriptRead(log, len(first), "read")
        with mock.patch.object(agents, "PIECE", len(first)), mock.patch.object(agents, "open", reader.open, create=True):
            read = agents._read_usage(log, state, 10_000, day)
            assert reader.seeks == [0, 153] and reader.errors == 1
            assert read == state.offset == len(first) == 153, "usage reports the 153 bytes processed before interruption"
            assert {key: reply[3] for key, reply in state.replies.items()} == {"first": 42}

            reader.fault = None
            reader.seeks.clear()
            assert agents._read_usage(log, state, 10_000, day) == len(second)
            assert reader.seeks[0] == 153 and 0 not in reader.seeks
            assert state.offset == len(first) + len(second) and log.stat().st_mtime_ns == mtime
            assert {key: reply[3] for key, reply in state.replies.items()} == {"first": 42, "second": 9}


def test_tokens_today_count_each_reply_once():
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        now, stamp = time.time(), time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime())
        old = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(now - 3 * 86400))
        part = lambda id, at, n: {"type": "assistant", "sessionId": "s1", "cwd": str(root), "timestamp": at,
                                  "message": {"id": id, "model": "claude-opus-5-5", "usage": {"input_tokens": n, "output_tokens": 1, "cache_read_input_tokens": 10**6}, "content": []}}
        transcript(root, "-x-app", "s1", [part("m1", stamp, 99), part("m1", stamp, 99), part("m2", old, 500), part("m3", stamp, 9)])
        agents._usage.clear()
        today = agents.tokens(now)
        assert today["total"] == 110, today
        log = root / "projects/-x-app/s1.jsonl"
        with log.open("a") as f:
            f.write(json.dumps(part("m4", stamp, 889)) + "\n" + '{"half": ')
        assert agents.tokens(now)["total"] == 1000, "only the new lines are read, and a half-written one waits"


def test_tokens_survive_odd_records():
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        now, stamp = time.time(), time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime())
        reply = lambda id, sid="s1": {"type": "assistant", "sessionId": sid, "cwd": str(root), "timestamp": stamp,
                                      "message": {"id": id, "model": "claude-opus-5-5", "usage": {"input_tokens": 40, "output_tokens": 2}, "content": []}}
        transcript(root, "-x-app", "s1", [reply("m0", sid=["s1"]), ["usage", "assistant"], reply("m1")])
        agents._usage.clear()
        assert agents.tokens(now)["total"] == 84, "a list id is no session, a list line is no reply, the good replies count"
        assert agents.tokens(now)["total"] == 84


def test_a_reply_on_a_line_of_32_megabytes_counts():
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        now, stamp = time.time(), time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime())
        reply = lambda id, text="", n=10: {"type": "assistant", "sessionId": "s1", "cwd": str(root), "timestamp": stamp,
                                           "message": {"id": id, "model": "claude-opus-5-5", "usage": {"input_tokens": n, "output_tokens": 1}, "content": [{"type": "text", "text": text}]}}
        transcript(root, "-x-app", "s1", [reply("a"), reply("big", "x" * ((32 << 20) - 4096), 700), reply("c")])
        agents._usage.clear()
        assert agents.tokens(now)["total"] == 11 + 701 + 11, "a long reply is read whole, not skipped"


def test_tokens_catch_up_on_large_logs():
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        now, stamp = time.time(), time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime())
        reply = lambda id: {"type": "assistant", "sessionId": "s1", "cwd": str(root), "timestamp": stamp,
                            "message": {"id": id, "model": "claude-opus-5-5", "usage": {"input_tokens": 10, "output_tokens": 1}, "content": []}}
        transcript(root, "-x-app", "a", [reply(f"a{i}") for i in range(30)])
        transcript(root, "-x-app", "b", [reply(f"b{i}") for i in range(30)])
        agents._usage.clear()
        totals = []
        with mock.patch.object(agents, "USAGE_LIMIT", 2000), mock.patch.object(agents, "PIECE", 512):
            for _ in range(30):
                totals.append(agents.tokens(now)["total"])
        assert totals == sorted(totals) and totals[0] < 660 and max(totals) <= 660, totals
        assert totals[-1] == 660, "the following calls count the rest, each reply once"


def test_a_token_log_rewritten_shorter_is_counted_from_its_start():
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        now, stamp = time.time(), time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime())
        reply = lambda id, n: {"type": "assistant", "sessionId": "s1", "cwd": str(root), "timestamp": stamp,
                               "message": {"id": id, "model": "claude-opus-5-5", "usage": {"input_tokens": n, "output_tokens": 1}, "content": []}}
        transcript(root, "-x-app", "s1", [reply("a", 100), reply("b", 200), reply("c", 300)])
        agents._usage.clear()
        assert agents.tokens(now)["total"] == 101 + 201 + 301
        transcript(root, "-x-app", "s1", [reply("z", 5)])
        assert agents.tokens(now)["total"] == 6, "the old replies are gone with the old file"


def test_the_newest_log_is_counted_first():
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        now = NOON
        midnight = time.mktime(time.localtime(now)[:3] + (0, 0, 0, 0, 0, -1))
        stamp = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(now))
        reply = lambda id, n: {"type": "assistant", "sessionId": "s1", "cwd": str(root), "timestamp": stamp,
                               "message": {"id": id, "model": "claude-opus-5-5", "usage": {"input_tokens": n, "output_tokens": 1}, "content": []}}
        for i in range(5):
            transcript(root, "-x-app", f"old{i}", [reply(f"o{i}-{j}", 10) for j in range(30)])
            os.utime(root / "projects" / "-x-app" / f"old{i}.jsonl", (midnight + 60 + i,) * 2)
        transcript(root, "-x-app", "new", [reply("n1", 1000)])
        os.utime(root / "projects/-x-app/new.jsonl", (now,) * 2)
        agents._usage.clear()
        with mock.patch.object(agents, "USAGE_LIMIT", 2000):
            assert agents.tokens(now)["total"] >= 1001, "the newest log is read first, so a short budget reaches it"


def test_tokens_open_each_log_once_per_call_over_many_logs():
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        now, stamp = time.time(), time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime())
        for i in range(3000):
            transcript(root, "-x-app", f"s{i}", [{"type": "assistant", "sessionId": f"s{i}", "timestamp": stamp,
                                                   "message": {"id": f"m{i}", "model": "claude-opus-5-5", "usage": {"input_tokens": 1}, "content": []}}])
        agents._usage.clear()
        real_open, opened = open, []

        def counting(path, *a, **k):
            opened.append(str(path))
            return real_open(path, *a, **k)
        with mock.patch.object(agents, "open", counting, create=True):
            assert agents.tokens(now)["total"] == 3000
            opened.clear()
            assert agents.tokens(now)["total"] == 3000
        assert len([p for p in opened if p.endswith(".jsonl")]) == 3000, "each log is opened once per call, no rescan"
