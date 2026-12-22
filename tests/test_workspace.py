"""Headless unit tests for workspace files, read-only Git inspection, subagent normalization, and doctor checks."""
import json
import os
from pathlib import Path
import queue
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch

from gnopilot import doctor
from gnopilot.agents import DRIVERS, Status
from gnopilot.workspace_files import (
    ExternalEditor,
    editor_argv,
    is_external_document,
    parse_file_uri,
    read_workspace_file,
    resolve_within_root,
    resolve_workspace_root,
    scan_workspace_files,
)
from gnopilot.workspace_git import (
    GitChange,
    parse_porcelain_v2_z,
    parse_unified_diff,
    read_git_patch,
    read_git_status,
)
from gnopilot.workspace_subagents import SubagentStore, extract_related_files
from gnopilot.workspace_tracking import WorkspaceEvidence, locate_project, tool_workspace


def _git(repo, *args):
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "test@example.com",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "test@example.com",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_SYSTEM": "/dev/null",
    }
    res = subprocess.run(["git", *args], cwd=str(repo), env=env, capture_output=True, text=True, check=True)
    return res.stdout


class WorkspaceTrackingTests(unittest.TestCase):
    def test_prefers_completed_tool_evidence_over_titles_or_unrelated_output(self):
        base = "/tmp/scratch"
        project = Path("/tmp/sample project")
        command = "/usr/bin/bash -lc 'cd \"/tmp/sample project\" && pwd -P'"
        self.assertEqual(
            tool_workspace({"status": "completed", "rawInput": {"command": command},
                            "rawOutput": {"stdout": f"{project}\n"}}, base),
            WorkspaceEvidence(project, explicit=True),
        )
        self.assertEqual(
            tool_workspace({"status": "completed", "rawInput": {"Cwd": str(project)}}, base),
            WorkspaceEvidence(project),
        )
        self.assertEqual(
            tool_workspace({"status": "completed", "kind": "edit",
                            "locations": [{"path": str(project / "file.py")}]}, base),
            WorkspaceEvidence(project),
        )
        self.assertIsNone(tool_workspace({"status": "failed", "rawInput": {"cwd": str(project)}}, base))
        self.assertIsNone(tool_workspace({"status": "completed", "rawInput": {"cwd": str(project), "exitCode": 1}}, base))
        self.assertIsNone(tool_workspace({"status": "completed", "rawInput": {"command": "ls"}}, base, str(project)))

    def test_normalizes_nested_dirs_to_their_own_git_worktree(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            repo, checkout, scratch = (root / name for name in ("repo", "checkout", "scratch"))
            repo.mkdir()
            scratch.mkdir()
            _git(repo, "init", "-b", "main")
            _git(repo, "commit", "--allow-empty", "-m", "initial")
            _git(repo, "worktree", "add", "-b", "review", str(checkout))
            nested = checkout / "src"
            nested.mkdir()
            self.assertEqual(locate_project(WorkspaceEvidence(nested), scratch), checkout)
            self.assertIsNone(locate_project(WorkspaceEvidence(scratch, explicit=True), scratch))


class WorkspaceFilesTests(unittest.TestCase):
    def test_resolve_workspace_root_validation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "project"
            root.mkdir()
            ok = resolve_workspace_root(str(root))
            self.assertTrue(ok.available)
            self.assertEqual(ok.resolved, root.resolve())
            self.assertEqual(ok.title, "project")

            missing = resolve_workspace_root(str(root / "gone"), is_replay=True)
            self.assertFalse(missing.available)
            self.assertIn("unavailable", missing.reason.lower())

            no_recorded = resolve_workspace_root(str(root), is_replay=True, explicit_cwd=False)
            self.assertFalse(no_recorded.available)
            self.assertIn("recorded", no_recorded.reason.lower())

            for unsafe in ("/", "/proc", "/sys", "/dev", "/run", "/proc/self"):
                res = resolve_workspace_root(unsafe)
                self.assertFalse(res.available, unsafe)

    def test_symlink_boundaries_and_scan_limits(self):
        with tempfile.TemporaryDirectory() as tmp:
            outside = Path(tmp) / "outside.txt"
            outside.write_text("secret\n")
            outside_dir = Path(tmp) / "outside_dir"
            outside_dir.mkdir()
            (outside_dir / "leak.py").write_text("x = 1\n")

            ws = Path(tmp) / "ws"
            ws.mkdir()
            (ws / "a.py").write_text("print('hi')\n")
            (ws / "sub").mkdir()
            (ws / "sub" / "b.py").write_text("b = 2\n")
            (ws / ".git").mkdir()
            (ws / ".git" / "config").write_text("[core]\n")
            (ws / "__pycache__").mkdir()
            (ws / "__pycache__" / "a.pyc").write_bytes(b"\x00\x01")
            (ws / "escape_file.txt").symlink_to(outside)
            (ws / "escape_dir").symlink_to(outside_dir)
            (ws / "inside_link.py").symlink_to(ws / "sub" / "b.py")

            self.assertIsNone(resolve_within_root(ws, "escape_file.txt"))
            self.assertIsNone(resolve_within_root(ws, "../outside.txt"))
            self.assertIsNotNone(resolve_within_root(ws, "inside_link.py"))
            self.assertIsNone(resolve_within_root(ws, "inside_link.py", no_symlinks=True))

            scan = scan_workspace_files(ws)
            self.assertFalse(scan.cancelled)
            self.assertEqual(scan.error, "")
            self.assertIn("a.py", scan.files)
            self.assertIn("sub/b.py", scan.files)
            self.assertIn("inside_link.py", scan.files)
            self.assertNotIn("escape_file.txt", scan.files)
            self.assertNotIn("escape_dir/leak.py", scan.files)
            self.assertNotIn(".git/config", scan.files)
            self.assertNotIn("__pycache__/a.pyc", scan.files)

            capped = scan_workspace_files(ws, max_entries=1)
            self.assertTrue(capped.truncated)
            self.assertEqual(len(capped.files), 1)

            cancel = threading.Event()
            cancel.set()
            cancelled = scan_workspace_files(ws, cancel_event=cancel)
            self.assertTrue(cancelled.cancelled)

    def test_read_workspace_file_checks(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            (ws / "code.py").write_text("line1\r\nline2\r\nline3\n", encoding="utf-8")
            (ws / "bin.dat").write_bytes(b"abc\x00def")
            (ws / "badutf8.txt").write_bytes(b"\xff\xfe\xfd")
            (ws / "big.txt").write_text("x" * 2048, encoding="utf-8")
            fifo = ws / "pipe.fifo"
            os.mkfifo(fifo)

            ok = read_workspace_file(ws, "code.py")
            self.assertTrue(ok.ok)
            self.assertEqual(ok.text, "line1\nline2\nline3\n")
            self.assertEqual(ok.line_count, 3)

            binary = read_workspace_file(ws, "bin.dat")
            self.assertFalse(binary.ok)
            self.assertEqual(binary.error_kind, "binary")

            badutf8 = read_workspace_file(ws, "badutf8.txt")
            self.assertFalse(badutf8.ok)
            self.assertEqual(badutf8.error_kind, "binary")

            too_big = read_workspace_file(ws, "big.txt", max_bytes=1024)
            self.assertFalse(too_big.ok)
            self.assertEqual(too_big.error_kind, "too_large")

            non_reg = read_workspace_file(ws, "pipe.fifo")
            self.assertFalse(non_reg.ok)
            self.assertEqual(non_reg.error_kind, "unavailable")

    def test_uri_parsing_and_external_docs(self):
        self.assertEqual(parse_file_uri("file:///tmp/a%20b.py#L42"), ("/tmp/a b.py", 42))
        self.assertEqual(parse_file_uri("file:///tmp/a.py#L12-L20"), ("/tmp/a.py", 12))
        self.assertEqual(parse_file_uri("file:///tmp/a.py"), ("/tmp/a.py", 1))
        self.assertIsNone(parse_file_uri("https://example.com/a.py"))
        self.assertTrue(is_external_document(Path("report.pdf")))
        self.assertTrue(is_external_document(Path("photo.png")))
        self.assertFalse(is_external_document(Path("answers.py")))
        self.assertFalse(is_external_document(Path("README.md")))
        ed = ExternalEditor("vscode", "Open in VS Code", "/usr/bin/code", "--goto")
        self.assertEqual(editor_argv(ed, Path("/tmp/a b.py"), 17), ["/usr/bin/code", "--goto", "/tmp/a b.py:17"])


class WorkspaceGitTests(unittest.TestCase):
    def test_porcelain_v2_z_rename_and_dual_changes(self):
        raw = (
            b"# branch.oid 1234567\0"
            b"# branch.head main\0"
            b"1 MM N... 100644 100644 100644 aaa bbb src/both file.py\0"
            b"2 R. N... 100644 100644 100644 aaa bbb R100 src/new name.py\0src/old name.py\0"
            b"? untracked file.txt\0"
            b"! ignored.log\0"
        )
        branch, staged, unstaged, untracked, truncated = parse_porcelain_v2_z(raw)
        self.assertEqual(branch, "main")
        self.assertFalse(truncated)
        self.assertEqual([(c.path, c.code, c.orig_path) for c in staged], [
            ("src/both file.py", "M", None),
            ("src/new name.py", "R", "src/old name.py"),
        ])
        self.assertEqual([(c.path, c.code) for c in unstaged], [("src/both file.py", "M")])
        self.assertEqual([(c.path, c.code) for c in untracked], [("untracked file.txt", "?")])
        self.assertFalse(staged[0].can_open_working_file)
        self.assertTrue(unstaged[0].can_open_working_file)
        self.assertTrue(untracked[0].can_open_working_file)

    def test_real_git_repo_status_patches_and_safety(self):
        with tempfile.TemporaryDirectory() as tmp:
            not_repo = Path(tmp) / "plain"
            not_repo.mkdir()
            self.assertEqual(read_git_status(not_repo).state, "not_repo")

            with patch("gnopilot.workspace_git.shutil.which", return_value=None):
                self.assertEqual(read_git_status(not_repo).state, "missing_git")

            repo = Path(tmp) / "repo"
            repo.mkdir()
            _git(repo, "init", "-b", "main")
            (repo / "sub").mkdir()
            (repo / "a.py").write_text("one\ntwo\nthree\n")
            (repo / "old.py").write_text("keep1\nkeep2\n")
            (repo / "deleted.py").write_text("bye\n")
            _git(repo, "add", ".")
            _git(repo, "commit", "-m", "initial")

            # Staged rename + edit
            _git(repo, "mv", "old.py", "sub/renamed file.py")
            # Unstaged edit to a.py
            (repo / "a.py").write_text("one\nTWO\nthree\n")
            # Deleted unstaged file
            (repo / "deleted.py").unlink()
            # Untracked regular file + untracked escaping symlink + untracked binary
            (repo / "fresh.txt").write_text("hello\nworld\n")
            outside = Path(tmp) / "secret.txt"
            outside.write_text("secret\n")
            (repo / "escape_link.txt").symlink_to(outside)
            (repo / "bin.dat").write_bytes(b"\x00\x01\x02")

            # Configure malicious diff.external and textconv; verify they are NEVER invoked.
            marker = Path(tmp) / "marker"
            _git(repo, "config", "diff.external", f"touch {marker}")
            _git(repo, "config", "diff.evil.textconv", f"touch {marker}")
            (repo / ".gitattributes").write_text("*.py diff=evil\n")

            # Run from subdir to verify worktree_root resolution
            status = read_git_status(repo / "sub")
            self.assertEqual(status.state, "ok")
            self.assertEqual(status.worktree_root, repo.resolve())
            self.assertEqual(status.branch, "main")

            staged_by_path = {c.path: c for c in status.staged}
            self.assertIn("sub/renamed file.py", staged_by_path)
            rename_change = staged_by_path["sub/renamed file.py"]
            self.assertEqual(rename_change.code, "R")
            self.assertEqual(rename_change.orig_path, "old.py")
            self.assertFalse(rename_change.can_open_working_file)

            unstaged_by_path = {c.path: c for c in status.unstaged}
            self.assertIn("a.py", unstaged_by_path)
            self.assertIn("deleted.py", unstaged_by_path)
            self.assertFalse(unstaged_by_path["deleted.py"].can_open_working_file)

            untracked_by_path = {c.path: c for c in status.untracked}
            self.assertIn("fresh.txt", untracked_by_path)
            self.assertIn("escape_link.txt", untracked_by_path)

            # Unstaged patch has working line 2; external diff / textconv not executed
            unstaged_patch = read_git_patch(status.worktree_root, unstaged_by_path["a.py"])
            self.assertEqual(unstaged_patch.state, "ok")
            self.assertEqual(unstaged_patch.first_working_line, 2)
            self.assertFalse(marker.exists())

            # Staged rename patch NEVER sets first_working_line
            staged_patch = read_git_patch(status.worktree_root, rename_change)
            self.assertEqual(staged_patch.state, "ok")
            self.assertIsNone(staged_patch.first_working_line)

            # Untracked regular file preview works; symlink and binary are blocked cleanly
            fresh_patch = read_git_patch(status.worktree_root, untracked_by_path["fresh.txt"])
            self.assertEqual(fresh_patch.state, "ok")
            self.assertEqual(fresh_patch.first_working_line, 1)
            self.assertEqual([l.text for l in fresh_patch.lines if l.tag == "added"], ["+hello", "+world"])

            link_patch = read_git_patch(status.worktree_root, untracked_by_path["escape_link.txt"])
            self.assertNotEqual(link_patch.state, "ok")

            bin_patch = read_git_patch(status.worktree_root, untracked_by_path["bin.dat"])
            self.assertEqual(bin_patch.state, "binary")

            # Both status and direct patch loads honor the filter guard.
            _git(repo, "config", "filter.evil.clean", f"touch {marker}")
            self.assertEqual(read_git_status(repo).state, "filters_paused")
            self.assertEqual(read_git_patch(status.worktree_root, unstaged_by_path["a.py"]).state, "error")
            self.assertFalse(marker.exists())

            # Cancellation works immediately
            cancel = threading.Event()
            cancel.set()
            self.assertEqual(read_git_status(repo, cancel_event=cancel).state, "cancelled")

    def test_parse_unified_diff_binary_and_staged_guard(self):
        self.assertEqual(parse_unified_diff("Binary files a/x.png and b/x.png differ\n").state, "binary")
        sample = "diff --git a/x.py b/x.py\n--- a/x.py\n+++ b/x.py\n@@ -4,2 +4,3 @@\n keep\n+added\n keep2\n"
        staged = parse_unified_diff(sample, record_working_line=False)
        self.assertEqual(staged.state, "ok")
        self.assertIsNone(staged.first_working_line)
        unstaged = parse_unified_diff(sample, record_working_line=True)
        self.assertEqual(unstaged.first_working_line, 5)


FAKE_CODEX_SUBAGENTS = r'''#!/usr/bin/python3
import json, os, sys

session = "thr-parent-1"

def emit(**message):
    print(json.dumps(message), flush=True)

def notify(method, thread_id=session, **params):
    emit(method=method, params={"threadId": thread_id, **params})

for line in sys.stdin:
    msg = json.loads(line)
    method, ident = msg.get("method"), msg.get("id")
    params = msg.get("params", {})
    if method is None:
        continue
    elif method == "initialize":
        emit(id=ident, result={"userAgent": "codex/1.0"})
    elif method == "account/read":
        emit(id=ident, result={"account": {"type": "chatgpt"}, "requiresOpenaiAuth": True})
    elif method == "model/list":
        emit(id=ident, result={"data": [{"model": "gpt-5", "displayName": "GPT-5", "isDefault": True}]})
    elif method in ("thread/start", "thread/resume"):
        emit(id=ident, result={"thread": {"id": session, "turns": []}, "model": "gpt-5"})
    elif method == "thread/items/list":
        emit(id=ident, result={"data": [
            {"item": {"type": "userMessage", "content": [{"type": "text", "text": "delegate"}]}},
            {"item": {
                "type": "collabAgentToolCall",
                "id": "call-1",
                "tool": "spawnAgent",
                "status": "completed",
                "senderThreadId": session,
                "receiverThreadIds": ["thr-child-1"],
                "prompt": "Audit gnopilot/answers.py for edge cases",
                "model": "gpt-5-mini",
                "agentsStates": {"thr-child-1": {"status": "completed", "message": "Checked gnopilot/answers.py:12"}}
            }},
            {"item": {"type": "agentMessage", "text": "All done."}},
        ]})
    elif method == "turn/start":
        emit(id=ident, result={"turn": {"id": "turn-1"}})
        notify("turn/started", turn={"id": "turn-1"})
        # Child-thread notification must be ignored and never leak into parent chat
        notify("item/agentMessage/delta", thread_id="thr-child-1", turnId="child-turn", itemId="c1", delta="CHILD LEAK")
        # Child-thread approval must be declined automatically
        emit(id="child-approval", method="item/commandExecution/requestApproval",
             params={"threadId": "thr-child-1", "turnId": "child-turn", "itemId": "c-cmd", "command": "printf child"})
        # Parent collabAgentToolCall start + completion
        notify("item/started", turnId="turn-1", item={
            "type": "collabAgentToolCall",
            "id": "call-1",
            "tool": "spawnAgent",
            "status": "inProgress",
            "senderThreadId": session,
            "receiverThreadIds": [],
            "prompt": "Review gnopilot/answers.py",
            "model": "gpt-5-mini",
            "agentsStates": {}
        })
        notify("item/completed", turnId="turn-1", item={
            "type": "collabAgentToolCall",
            "id": "call-1",
            "tool": "spawnAgent",
            "status": "completed",
            "senderThreadId": session,
            "receiverThreadIds": ["thr-child-1"],
            "prompt": "Review gnopilot/answers.py",
            "model": "gpt-5-mini",
            "agentsStates": {"thr-child-1": {"status": "running", "message": None}}
        })
        notify("item/completed", turnId="turn-1", item={
            "type": "subAgentActivity",
            "id": "act-1",
            "agentPath": "reviewers/layout_checker",
            "agentThreadId": "thr-child-1",
            "kind": "completed",
            "model": "gpt-5-mini"
        })
        notify("item/completed", turnId="turn-1", item={
            "type": "collabAgentToolCall",
            "id": "call-2",
            "tool": "wait",
            "status": "completed",
            "senderThreadId": session,
            "receiverThreadIds": ["thr-child-1"],
            "agentsStates": {"thr-child-1": {"status": "completed", "message": "Verified gnopilot/answers.py"}}
        })
        notify("item/completed", turnId="turn-1", item={"type": "agentMessage", "id": "m1", "text": "Parent reply"})
        notify("turn/completed", turn={"id": "turn-1", "status": "completed"})
        # Parent-scoped task activity can arrive after turn/completed.
        notify("item/completed", turnId="turn-1", item={
            "type": "collabAgentToolCall",
            "id": "call-late",
            "tool": "spawnAgent",
            "status": "completed",
            "senderThreadId": session,
            "receiverThreadIds": ["thr-late"],
            "agentsStates": {"thr-late": {"status": "running"}}
        })
    elif method == "thread/unsubscribe":
        emit(id=ident, result={})
'''


class SubagentTests(unittest.TestCase):
    def test_store_scoping_placeholder_reconcile_and_no_state_inference(self):
        store = SubagentStore()
        # Early pending placeholder during spawnAgent inProgress
        rec1 = store.apply("codex", "parent-1", {
            "provider": "codex",
            "parentSessionId": "parent-1",
            "subagentId": "pending:call-1",
            "callId": "call-1",
            "itemType": "collabAgentToolCall",
            "tool": "spawnAgent",
            "callStatus": "inProgress",
            "prompt": "Inspect files",
            "model": "gpt-5-mini",
        })
        self.assertEqual(rec1.status, "running")
        # spawnAgent tool completed WITHOUT agentsStates must NOT infer completed!
        rec2 = store.apply("codex", "parent-1", {
            "provider": "codex",
            "parentSessionId": "parent-1",
            "subagentId": "child-1",
            "callId": "call-1",
            "itemType": "collabAgentToolCall",
            "tool": "spawnAgent",
            "callStatus": "completed",
            "agentStatus": "",
            "prompt": "Inspect files",
            "model": "gpt-5-mini",
        })
        self.assertEqual(rec2.subagent_id, "child-1")
        self.assertEqual(rec2.status, "running")
        running, finished = store.list_for("codex", "parent-1")
        self.assertEqual(len(running), 1)
        self.assertEqual(len(finished), 0)

        # Mismatched parent session is ignored
        self.assertIsNone(store.apply("codex", "parent-1", {
            "provider": "codex",
            "parentSessionId": "parent-2",
            "subagentId": "child-9",
            "agentStatus": "completed",
        }))
        # Different chat has empty state
        self.assertEqual(store.list_for("codex", "parent-2"), ([], []))

        # Completion with message moves to finished
        rec3 = store.apply("codex", "parent-1", {
            "provider": "codex",
            "parentSessionId": "parent-1",
            "subagentId": "child-1",
            "callId": "call-2",
            "itemType": "collabAgentToolCall",
            "tool": "wait",
            "callStatus": "completed",
            "agentStatus": "completed",
            "message": "Done checking gnopilot/answers.py:12",
        })
        self.assertEqual(rec3.status, "completed")
        self.assertIn("gnopilot/answers.py", rec3.result)
        running, finished = store.list_for("codex", "parent-1")
        self.assertEqual(len(running), 0)
        self.assertEqual(len(finished), 1)

    def test_extract_related_files_stays_within_workspace(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "ws"
            ws.mkdir()
            (ws / "src").mkdir()
            (ws / "src" / "app.py").write_text("pass\n")
            outside = Path(tmp) / "outside.py"
            outside.write_text("pass\n")
            store = SubagentStore()
            rec = store.apply("codex", "p1", {
                "subagentId": "c1",
                "agentStatus": "completed",
                "prompt": f"Check `src/app.py:7` and `{outside}` and `missing.py`",
            })
            self.assertEqual(extract_related_files(rec, ws), [("src/app.py", 7)])

    def test_extract_related_files_keeps_most_precise_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "ws"
            ws.mkdir()
            (ws / "src").mkdir()
            (ws / "src" / "app.py").write_text("pass\n")
            store = SubagentStore()
            # The result mentions the file without a line first; the task names line 3.
            rec = store.apply("codex", "p1", {
                "subagentId": "c1",
                "agentStatus": "completed",
                "prompt": "Check src/app.py:3 for the change",
                "message": "Edited src/app.py",
            })
            self.assertEqual(extract_related_files(rec, ws), [("src/app.py", 3)])

    def test_codex_adapter_subagent_live_replay_and_isolation(self):
        with tempfile.TemporaryDirectory() as tmp:
            binary = Path(tmp) / "codex"
            binary.write_text(FAKE_CODEX_SUBAGENTS)
            binary.chmod(0o700)
            driver = DRIVERS["codex"]
            with patch.dict(os.environ, {"GNOPILOT_CODEX_PATH": str(binary)}):
                proc = subprocess.Popen(
                    driver.resolve(), cwd=tmp, env=driver.environment(),
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                )
            messages = queue.Queue()
            serial = 0

            def read():
                for raw in proc.stdout:
                    messages.put(json.loads(raw))
                messages.put(None)

            threading.Thread(target=read, daemon=True).start()

            def call(method, **params):
                nonlocal serial
                serial += 1
                ident = serial
                proc.stdin.write((json.dumps({"jsonrpc": "2.0", "id": ident, "method": method, "params": params}) + "\n").encode())
                proc.stdin.flush()
                updates = []
                approvals = []
                while True:
                    msg = messages.get(timeout=6)
                    if msg is None:
                        raise AssertionError("Adapter disconnected")
                    if msg.get("id") == ident:
                        if "error" in msg:
                            raise AssertionError(msg["error"])
                        return msg["result"], updates, approvals
                    if msg.get("method") == "session/request_permission":
                        approvals.append(msg)
                    elif msg.get("method") == "session/update":
                        updates.append(msg["params"]["update"])

            try:
                init, _, _ = call("initialize")
                status = Status()
                status.initialize(init)
                self.assertTrue(status.subagents)

                opened, _, _ = call("session/new", cwd=tmp, mcpServers=[])
                sid = opened["sessionId"]
                result, updates, approvals = call("session/prompt", sessionId=sid,
                                                  prompt=[{"type": "text", "text": "go"}])
                self.assertEqual(result["stopReason"], "end_turn")
                # A subagent's question goes to the user and says who asks. It is never answered for them.
                # It may arrive just after the reply, once the new subagent is known by name.
                later = []
                while not approvals:
                    msg = messages.get(timeout=6)
                    (approvals if msg.get("method") == "session/request_permission" else later).append(msg)
                self.assertEqual([a["params"]["toolCall"]["subagentId"] for a in approvals], ["thr-child-1"])
                self.assertTrue(approvals[0]["params"]["toolCall"]["subagent"])
                # No tool_call cards leaked for collabAgentToolCall/subAgentActivity
                self.assertEqual([u for u in updates if u["sessionUpdate"] in ("tool_call", "tool_call_update")], [])
                # Child text never leaked into parent chat
                parent_texts = [u["content"]["text"] for u in updates if u["sessionUpdate"] == "agent_message_chunk"]
                self.assertEqual(parent_texts, ["Parent reply"])

                sub_updates = [u for u in updates if u["sessionUpdate"] == "subagent_update"]
                self.assertTrue(sub_updates)
                store = SubagentStore()
                for u in sub_updates:
                    store.apply("codex", sid, u)
                running, finished = store.list_for("codex", sid)
                self.assertEqual(len(running), 0)
                self.assertEqual(len(finished), 1)
                self.assertEqual(finished[0].subagent_id, "thr-child-1")
                self.assertEqual(finished[0].title, "layout_checker")
                self.assertEqual(finished[0].status, "completed")
                self.assertIn("Verified gnopilot/answers.py", finished[0].result)
                # The prompt response precedes the late task update.
                late = later.pop(0) if later else messages.get(timeout=6)
                self.assertEqual(late["method"], "session/update")
                self.assertEqual(late["params"]["sessionId"], sid)
                late_update = late["params"]["update"]
                self.assertEqual(late_update["subagentId"], "thr-late")
                self.assertEqual(store.apply("codex", sid, late_update).status, "running")

                # Replay reproduces subagents cleanly
                call("session/close", sessionId=sid)
                _, replay_updates, _ = call("session/load", sessionId=sid, cwd=tmp, mcpServers=[])
                replay_subs = [u for u in replay_updates if u["sessionUpdate"] == "subagent_update"]
                self.assertEqual({u["subagentId"] for u in replay_subs}, {"thr-child-1"})
                self.assertTrue(all(u["replay"] for u in replay_subs))
                self.assertTrue(replay_subs[-1]["hasMore"], "its steps are read when it is opened")
                store.replace_session("codex", sid)
                store.apply("codex", sid, replay_subs[0])
                _, replay_finished = store.list_for("codex", sid)
                self.assertEqual(len(replay_finished), 1)
                self.assertEqual(replay_finished[0].status, "completed")
            finally:
                proc.stdin.close()
                proc.wait(timeout=5)
                proc.stdout.close()
                proc.stderr.close()


class DoctorGtkSourceTests(unittest.TestCase):
    def test_missing_gtksource_reported_in_doctor(self):
        import gi
        real_require = gi.require_version

        def fake_require(ns, ver):
            if ns == "GtkSource":
                raise ValueError("Namespace GtkSource not available")
            return real_require(ns, ver)

        with patch.object(gi, "require_version", side_effect=fake_require):
            rep = doctor.report()
        self.assertIn("missing_gtksource", rep["checks"])
        self.assertIn("missing_gtksource", doctor.FIXES)


if __name__ == "__main__":
    unittest.main()
