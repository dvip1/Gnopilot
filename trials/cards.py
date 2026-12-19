"""Run a text-only ACP trial with the configured DeepSeek model. Uses API credits."""
import argparse
import json
import os
import re
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import sys

import yaml
from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import gi
gi.require_version("Adw", "1")
from gnopilot.interactive import CARD_HINT
from gnopilot.answers import VISUAL_HINT
HINT = VISUAL_HINT + CARD_HINT
CASES = {
    "merge": "can you explain me merge sort with illustration",
    "search": "Explain binary search with an interactive illustration.",
    "sort": "can you explain me bubble sort with illustration and examples",
    "wave": "Show how frequency changes a sine wave with an interactive slider.",
    "simple": "What is bubble sort? Answer in one sentence.",
    "code": "Give me only Python code for bubble sort.",
    "off": "Explain bubble sort with illustrations and examples.",
}


def cards(text):
    # Diagnostic only. No document is rendered or executed.
    pattern = r"(?ms)^(`{3,}|~{3,})hermes-ui[ \t]*\n(.*?)^\1[ \t]*$"
    return [match[2] for match in re.finditer(pattern, text)]


def request(proc, method, **params):
    msg = dict(jsonrpc="2.0", id=1, method=method, params=params)
    proc.stdin.write(json.dumps(msg) + "\n")
    proc.stdin.flush()
    chunks = []
    for line in proc.stdout:
        event = json.loads(line)
        if "method" in event:
            if "id" in event:
                raise RuntimeError("Unexpected server request")
            update = event.get("params", {}).get("update", {})
            kind = update.get("sessionUpdate")
            if kind == "agent_message_chunk":
                chunks.append(update["content"]["text"])
            elif kind == "tool_call":
                print(method, "tool", update.get("title"))
            continue
        if "error" in event:
            raise RuntimeError(event["error"])
        return event["result"], "".join(chunks)
    raise RuntimeError("ACP disconnected")


def start(home, env):
    adapter = """
import hermes_bootstrap
import acp, asyncio
from acp_adapter.server import HermesACPAgent
from acp_adapter.session import SessionManager
asyncio.run(acp.run_agent(HermesACPAgent(SessionManager()), use_unstable_protocol=True))
"""
    env["PYTHONPATH"] = str(Path.home() / ".hermes/hermes-agent")
    runtimes = list((Path.home() / ".hermes/installs").glob("*/environments/*/venv/bin/python"))
    if len(runtimes) != 1:
        raise RuntimeError("Expected one managed Hermes Python environment")
    proc = subprocess.Popen([runtimes[0], "-c", adapter], cwd=home, env=env, text=True,
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=None)
    try:
        request(proc, "initialize", protocolVersion=1, clientCapabilities={},
                clientInfo={"name": "hermes-launcher", "version": "1"})
    except BaseException:
        stop(proc)
        raise
    return proc


def stop(proc):
    proc.stdin.close()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()


def trial(home, cases, output):
    profile = Path.home() / ".hermes"
    model = yaml.safe_load((profile / "config.yaml").read_text())["model"]
    if model["provider"] != "deepseek":
        raise ValueError("Trial requires DeepSeek")
    print(model["default"])
    config = dict(model={k: model[k] for k in ("default", "provider")},
                  platform_toolsets={"acp": ["skills"]},
                  agent={"disabled_toolsets": ["skill_manage"], "max_turns": 5})
    (home / "config.yaml").write_text(yaml.safe_dump(config))
    shutil.copytree(ROOT / "skills/generative-ui", home / "skills/generative-ui")
    env = dict(PATH=os.environ["PATH"], HOME=str(Path.home()), HERMES_HOME=str(home),
               DEEPSEEK_API_KEY=dotenv_values(profile / ".env")["DEEPSEEK_API_KEY"])
    args = dict(cwd=str(home), mcpServers=[])
    proc = start(home, env)
    saved = {}
    failures = []
    try:
        for name in cases:
            result, _ = request(proc, "session/new", **args)
            sid = result["sessionId"]
            before = time.monotonic()
            prompt = CASES[name] + ("" if name == "off" else HINT)
            status, answer = request(proc, "session/prompt", sessionId=sid,
                                     prompt=[dict(type="text", text=prompt)])
            print(name, round(time.monotonic()-before, 1), status, len(answer))
            documents = cards(answer)
            expected = name in ("sort", "wave", "merge", "search")
            print(name, "closed", len(documents))
            if not answer.strip() or status["stopReason"] != "end_turn":
                failures.append((name, "incomplete response"))
            if expected:
                if len(documents) != 1 or "</html>" not in documents[0].lower():
                    failures.append((name, "missing or incomplete card"))
            elif "hermes-ui" in answer:
                failures.append((name, "unexpected card marker"))
            (output / (name + ".txt")).write_text(answer)
            saved[name] = sid, answer
    finally:
        stop(proc)
    proc = start(home, env)
    try:
        for name, (sid, answer) in saved.items():
            _, replay = request(proc, "session/load", sessionId=sid, **args)
            print(name, "exact", answer == replay, "trimmed", answer.strip() == replay.strip(),
                  "card match", bool(cards(answer)) and cards(answer) == cards(replay))
            if answer.strip() != replay.strip() or cards(answer) != cards(replay):
                failures.append((name, "replay mismatch"))
            if name == "sort" and cards(replay):
                status, _ = request(proc, "session/prompt", sessionId=sid,
                                    prompt=[dict(type="text", text="What is its worst-case time complexity? One sentence.")])
                print("follow-up", status)
    finally:
        stop(proc)

    if failures:
        raise SystemExit(f"Trial failed: {failures}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cases", nargs="*", help=", ".join(CASES))
    cases = parser.parse_args().cases or list(CASES)
    if set(cases) - CASES.keys():
        parser.error("Unknown case")
    output = Path(tempfile.mkdtemp(prefix="hermes-card-replies-"))
    print("Inert transcripts", output)
    with tempfile.TemporaryDirectory(dir=Path.home() / ".hermes", prefix=".card-trial-") as tmp:
        trial(Path(tmp), cases, output)
