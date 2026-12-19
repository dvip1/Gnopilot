#!/usr/bin/python3
"""1,000-turn scripted soak test with resets (plan 7.2).

Verifies:
- < 20% settled RSS memory growth between warm-up (turn 100) and turn 1000
- 0 orphan child processes after close
- 0 cross-chat output leaks across two simulated agent instances
- 0 stuck pending/permission/stopping controls
"""
import argparse
import gc
import json
import os
from pathlib import Path
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from gi.repository import GLib
from gnopilot.backend import Hermes


def fake_soak_agent():
    """Fast deterministic ACP agent that echoes turn markers and supports list/close/new."""
    session_counter = 0
    for line in sys.stdin:
        msg = json.loads(line)
        method, ident = msg.get("method"), msg.get("id")
        if method == "initialize":
            print(json.dumps({
                "jsonrpc": "2.0", "id": ident,
                "result": {
                    "protocolVersion": 1,
                    "agentCapabilities": {
                        "loadSession": True,
                        "sessionCapabilities": {"list": {}, "close": {}},
                    },
                },
            }), flush=True)
        elif method == "session/new":
            session_counter += 1
            sid = f"soak-{session_counter}"
            print(json.dumps({
                "jsonrpc": "2.0", "id": ident,
                "result": {"sessionId": sid, "models": {"currentModelId": "soak-v1"}},
            }), flush=True)
        elif method == "session/close":
            print(json.dumps({"jsonrpc": "2.0", "id": ident, "result": {}}), flush=True)
        elif method == "session/list":
            print(json.dumps({
                "jsonrpc": "2.0", "id": ident,
                "result": {"sessions": [{"sessionId": f"soak-{session_counter}", "title": "Soak"}]},
            }), flush=True)
        elif method == "session/prompt":
            sid = msg["params"]["sessionId"]
            text = msg["params"]["prompt"][0]["text"]
            # Emit a decoy update for a wrong session to verify routing isolation.
            print(json.dumps({
                "jsonrpc": "2.0", "method": "session/update",
                "params": {"sessionId": "wrong-session", "update": {
                    "sessionUpdate": "agent_message_chunk",
                    "content": {"type": "text", "text": "LEAK"},
                }},
            }), flush=True)
            print(json.dumps({
                "jsonrpc": "2.0", "method": "session/update",
                "params": {"sessionId": sid, "update": {
                    "sessionUpdate": "agent_message_chunk",
                    "content": {"type": "text", "text": f"ack:{sid}:{text}"},
                }},
            }), flush=True)
            print(json.dumps({
                "jsonrpc": "2.0", "id": ident,
                "result": {"stopReason": "end_turn"},
            }), flush=True)


def rss_kib():
    for line in Path("/proc/self/status").read_text().splitlines():
        if line.startswith("VmRSS:"):
            return int(line.split()[1])
    return 0


def child_pids():
    pids = set()
    base = Path("/proc/self/task")
    for task in base.iterdir():
        try:
            for pid in (task / "children").read_text().split():
                pids.add(int(pid))
        except OSError:
            pass
    return pids


def run_soak(turns=1000, reset_every=25):
    cmd = [sys.executable, str(Path(__file__).resolve()), "--agent"]
    ctx = GLib.MainContext.default()
    with tempfile.TemporaryDirectory(prefix="gnopilot-soak-") as folder:
        events = {"hermes": [], "agy": []}
        clients = {
            name: Hermes(lambda k, v, n=name: events[n].append((k, v)), cmd, driver=name)
            for name in ("hermes", "agy")
        }
        for c in clients.values():
            c._scratch = c.cwd = folder
            c.warm()

        def wait_until(pred, label):
            deadline = time.monotonic() + 10
            while not pred():
                if time.monotonic() > deadline:
                    raise TimeoutError(f"Soak timed out at {label}")
                ctx.iteration(False)
                time.sleep(0.0005)

        for name, c in clients.items():
            wait_until(lambda c=c: c.initialized, f"init-{name}")

        rss_warmup = None
        started = time.monotonic()
        for i in range(1, turns + 1):
            name = "hermes" if i % 2 else "agy"
            c = clients[name]
            ev = events[name]
            ev.clear()
            if i % reset_every == 0:
                c.new_session()
                listed = []
                c.list_sessions(lambda k, v: listed.append((k, v)))
                wait_until(lambda: bool(listed), f"list-{i}")
                assert listed[0][0] == "sessions", listed
            token = f"turn-{i}-{name}"
            c.submit(token)
            wait_until(lambda: any(k in ("done", "error") for k, _ in ev), f"turn-{i}")
            text = "".join(v for k, v in ev if k == "text")
            expected = f"ack:{c.session}:{token}"
            assert text == expected, f"Mismatch at {i}: got {text!r}, want {expected!r}"
            assert "LEAK" not in text
            assert c.turn_complete and not c.pending and not c.permissions and not c.stopping
            if i == min(100, turns // 2):
                gc.collect()
                rss_warmup = rss_kib()

        gc.collect()
        rss_end = rss_kib()
        elapsed = time.monotonic() - started
        for c in clients.values():
            c.close()
        # Allow daemon reaper threads to finish wait().
        wait_until(lambda: not child_pids(), "reap-children")

    growth_pct = ((rss_end - rss_warmup) / rss_warmup * 100.0) if rss_warmup else 0.0
    print(f"Soak complete: {turns} turns in {elapsed:.2f}s "
          f"| RSS warmup={rss_warmup} KiB -> end={rss_end} KiB ({growth_pct:+.2f}%) "
          f"| orphans={len(child_pids())}")
    assert growth_pct < 20.0, f"Memory growth {growth_pct:.2f}% exceeded 20% gate"
    assert not child_pids(), f"Orphan processes remain: {child_pids()}"


if __name__ == "__main__":
    if "--agent" in sys.argv:
        fake_soak_agent()
        sys.exit(0)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--turns", type=int, default=1000)
    parser.add_argument("--reset-every", type=int, default=25)
    args = parser.parse_args()
    run_soak(args.turns, args.reset_every)
