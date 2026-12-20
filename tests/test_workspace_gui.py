#!/usr/bin/python3
"""Headless Mutter GUI verification for the native workspace sidebar in the real Gnopilot app."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tests import test_launcher as tests  # noqa: E402
from gnopilot.launcher import Launcher, Hermes, Adw, Gdk, Gio, GLib, Gtk  # noqa: E402
from gnopilot.workspace_ui import WorkspacePane  # noqa: E402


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
    subprocess.run(["git", *args], cwd=str(repo), env=env, capture_output=True, text=True, check=True)


def run():
    tmp = tempfile.TemporaryDirectory()
    repo = Path(tmp.name) / "sample_repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    (repo / "gnopilot").mkdir()
    (repo / "gnopilot" / "answers.py").write_text("line 1\nline 2\nline 3\nline 4\nline 5\n")
    (repo / "old_name.py").write_text("alpha = 1\nbeta = 2\n")
    (repo / "report.pdf").write_bytes(b"%PDF-1.4\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "initial")

    # Staged rename, unstaged edit, untracked file
    _git(repo, "mv", "old_name.py", "renamed.py")
    (repo / "gnopilot" / "answers.py").write_text("line 1\nline 2\nLINE THREE\nline 4\nline 5\n")
    (repo / "notes.txt").write_text("untracked note\nsecond line\n")
    chosen = Path(tmp.name) / "Gnopilot"
    chosen.mkdir()
    _git(chosen, "init", "-b", "agent-project")
    chosen_file = chosen / "project.py"
    chosen_file.write_text("answer = 1\n")
    _git(chosen, "add", "project.py")
    _git(chosen, "commit", "-m", "initial")
    chosen_file.write_text("answer = 2\n")

    app = Launcher()
    app.set_application_id("io.github.Gnopilot.WorkspaceGuiTest")
    app.backend = Hermes(app.event, [*tests.command(), str(chosen), str(repo)])
    app.bridge = Mock()
    app.connect_after("activate", lambda *_: app.pin_icon.set_active(True))
    failures = []
    ctrl = Gdk.ModifierType.CONTROL_MASK
    plain = Gdk.ModifierType(0)

    def press(key, mods=plain):
        return app.key(None, key, 0, mods)

    def focused(widget):
        focus = app.window.get_focus()
        return focus is widget or bool(focus and focus.is_ancestor(widget))

    def exercise():
        try:
            while not app.window or not app.window.get_mapped():
                yield
            for _ in range(3):
                yield

            # 1. Compact mode remains untouched; Ctrl+P still pins in compact mode.
            assert not app.app_mode
            assert press(Gdk.KEY_p, ctrl)
            assert not app.pinned  # toggled off from True
            app.pin_icon.set_active(True)

            # A conversation starts in scratch. The agent reports the project in a later turn.
            app.fill("hi")
            app.submit_prompt()
            while app.busy:
                yield
            scratch = Path(app.backend.cwd)
            assert scratch == app.scratch_dir() and app._agent_workspace is None
            app.set_app_mode(True)
            app.workspace.show_page("diff")
            app.fill("work on Gnopilot")
            app.submit_prompt()
            while (app.busy or app.workspace._git_loading
                   or app.workspace.root.resolved != chosen.resolve()):
                yield
            status = app.workspace._git_status
            assert status.worktree_root == chosen and status.branch == "agent-project"
            assert [entry.path for entry in status.unstaged] == ["project.py"]
            reply = app.response.get_first_child()
            assert f"{chosen}/project.py#L1" in reply.get_label()
            app.workspace.open_patch(status.unstaged[0])
            while app.workspace._current_patch is None:
                yield
            chosen_file.write_text("answer = 3\n")
            app.fill("check project changes")
            app.submit_prompt()
            while app.busy or not any(line.text == "+answer = 3" for line in app.workspace._current_patch.lines):
                yield
            assert app.workspace.diff_stack.get_visible_child_name() == "patch"
            app.workspace.browse_files()
            while app.workspace._files_loading:
                yield
            assert "project.py" in app.workspace._scanned_files
            chat = next(row for row in app.index.recent() if row["sessionId"] == app.backend.session)
            assert chat["workspace"] == str(chosen) and chat["cwd"] == str(scratch)
            assert app.restore(chat)
            while app.busy:
                yield
            assert app.workspace.root.resolved == chosen
            assert Path(app.backend.cwd) == scratch
            app.workspace.show_page("diff")
            app.fill("switch to Sample")
            app.submit_prompt()
            while app.busy or app.workspace._git_loading or app.workspace.root.resolved != repo:
                yield
            assert app.workspace._git_status.worktree_root == repo
            assert app.space_crumb_label.get_label() == repo.name
            app.reset()
            app.set_app_mode(False)

            # 2. Expand to app mode with real repo cwd bound to live chat.
            app.backend.set_cwd(str(repo))
            app.set_app_mode(True)
            app.sync_workspace(cwd=str(repo), is_replay=False, explicit_cwd=True)
            for _ in range(4):
                yield
            assert app.app_mode
            assert app.workspace.root.available and app.workspace.root.resolved == repo.resolve()
            assert app.inner.get_min_sidebar_width() == 300
            assert app.inner.get_max_sidebar_width() == 480
            assert not app.inner.get_show_sidebar()
            assert app.center_bar.get_show_end_title_buttons()

            # Opening workspace sidebar moves end window controls to workspace header
            app.inner.set_show_sidebar(True)
            for _ in range(3):
                yield
            assert not app.center_bar.get_show_end_title_buttons()
            assert app.workspace.header.get_show_end_title_buttons()
            # Wide split leaves chat readable alongside open workspace
            assert app.clamp.get_width() >= 480, app.clamp.get_width()
            assert app.workspace_panel.get_width() >= 300, app.workspace_panel.get_width()

            # Breadcrumb always opens Context tab and preserves Space/Context UI
            app.workspace.show_page("files")
            app.focus_space_panel()
            assert app.workspace.views.get_visible_child_name() == "context"
            assert app.context_box.get_first_child() is not None

            # 3. Files tab: Ctrl+P in app mode opens file browser & focuses search (not stolen by editor!)
            assert press(Gdk.KEY_p, ctrl)
            for _ in range(5):
                yield
            assert app.workspace.views.get_visible_child_name() == "files"
            assert app.workspace.files_stack.get_visible_child_name() == "browse"
            assert focused(app.workspace.search_entry)
            while app.workspace._files_loading:
                yield
            assert "gnopilot/answers.py" in app.workspace._scanned_files

            # Search filters rows; Enter opens first matching file; Escape backs out step by step
            app.workspace.search_entry.set_text("answers")
            app.workspace._render_file_rows()
            app.workspace.search_entry.emit("activate")
            for _ in range(3):
                yield
            assert app.workspace.files_stack.get_visible_child_name() == "source"
            assert app.workspace._current_file_rel == "gnopilot/answers.py"
            assert focused(app.workspace.source_view)
            buf = app.workspace.source_view.get_buffer()
            text = buf.get_text(buf.get_start_iter(), buf.get_end_iter(), False)
            assert "LINE THREE" in text

            # Style scheme syncs with Adw.StyleManager dark/light
            if app.workspace.gtksource is not None:
                sm = Adw.StyleManager.get_default()
                sm.set_color_scheme(Adw.ColorScheme.FORCE_DARK)
                yield
                assert app.workspace.source_view.get_buffer().get_style_scheme().get_id() == "Adwaita-dark"
                sm.set_color_scheme(Adw.ColorScheme.FORCE_LIGHT)
                yield
                assert app.workspace.source_view.get_buffer().get_style_scheme().get_id() == "Adwaita"
                sm.set_color_scheme(Adw.ColorScheme.DEFAULT)

            # Ctrl+C inside source_view never steals chat thread selection
            buf.select_range(buf.get_start_iter(), buf.get_iter_at_offset(6))
            assert not press(Gdk.KEY_c, ctrl), "Ctrl+C should pass through to GtkSourceView selection"

            # Escape from browse clears search first, then returns to open file
            app.workspace.browse_files()
            yield
            app.workspace.search_entry.set_text("ans")
            assert press(Gdk.KEY_Escape)
            assert app.workspace.search_entry.get_text() == ""
            assert app.workspace.files_stack.get_visible_child_name() == "browse"
            assert press(Gdk.KEY_Escape)
            assert app.workspace.files_stack.get_visible_child_name() == "source"

            # 4. File/line link from chat AnswerView opens code in Files at line 3,
            # while binary PDF still opens externally via Gio.AppInfo.launch_default_for_uri.
            from gnopilot.answers import FILE_SCHEME
            import re
            ans = app.answer_view("See [answers.py:3](gnopilot/answers.py#L3) and [report.pdf](report.pdf)")
            app.history.show()
            app.thread.append(ans)
            yield
            labels = app.thread_selection._collect_labels(ans)
            hrefs = re.findall(r'href="([^"]+)"', labels[0].get_label())
            code_uri = next(h for h in hrefs if h.startswith(FILE_SCHEME) and "answers.py" in h)
            assert "#L3" in code_uri, code_uri
            assert ans.activate_link(ans, code_uri)
            yield
            assert app.workspace.views.get_visible_child_name() == "files"
            assert app.workspace._current_file_line == 3
            ins_iter = buf.get_iter_at_mark(buf.get_insert())
            assert ins_iter.get_line() == 2, ins_iter.get_line()

            pdf_uri = next(h for h in hrefs if h.startswith(FILE_SCHEME) and "report.pdf" in h)
            with patch.object(Gio.AppInfo, "launch_default_for_uri") as launch:
                assert ans.activate_link(ans, pdf_uri)
                launch.assert_called_once()

            # 5. Diff tab: Staged rename, Unstaged edit, Untracked file
            app.workspace.show_page("diff")
            while app.workspace._git_loading or app.workspace._git_status is None:
                yield
            status = app.workspace._git_status
            assert status.state == "ok", status
            assert len(status.staged) == 1 and status.staged[0].orig_path == "old_name.py"
            assert len(status.unstaged) == 1 and status.unstaged[0].path == "gnopilot/answers.py"
            assert len(status.untracked) == 1 and status.untracked[0].path == "notes.txt"

            # Staged patch hides "Open working file" button (never maps staged lines onto working tree!)
            app.workspace.open_patch(status.staged[0])
            while app.workspace._current_patch is None:
                yield
            assert app.workspace.diff_stack.get_visible_child_name() == "patch"
            assert not app.workspace.source_button.get_visible()
            # Escape from patch goes back to diff list when workspace focused
            app.workspace.patch_view.grab_focus()
            assert press(Gdk.KEY_Escape)
            assert app.workspace.diff_stack.get_visible_child_name() == "list"

            # Unstaged patch shows "Open working file" button and opens working file at changed line 3
            app.workspace.open_patch(status.unstaged[0])
            while app.workspace._current_patch is None:
                yield
            assert app.workspace.source_button.get_visible()
            assert app.workspace._current_patch.first_working_line == 3
            app.workspace.open_changed_file()
            yield
            assert app.workspace.views.get_visible_child_name() == "files"
            assert app.workspace._current_file_rel == "gnopilot/answers.py"
            assert app.workspace._current_file_line == 3

            # 6. Subagents tab: unsupported provider shows empty/unavailable; Codex events populate list & detail
            app.workspace.show_page("subagents")
            yield
            assert app.workspace.subagents_stack.get_visible_child_name() == "empty"
            assert "Unavailable" in app.workspace.subagents_empty.get_title()

            # Simulate Codex session receiving verified subagent updates (without polluting thread!)
            thread_children_before = 0
            c = app.thread.get_first_child()
            while c:
                thread_children_before += 1
                c = c.get_next_sibling()
            app.backend.instance_id = "codex"
            app.backend.session = "thr-1"
            app.backend.status.subagents = True
            app.event("subagent", ("codex", "thr-1", {
                "provider": "codex",
                "parentSessionId": "thr-1",
                "subagentId": "child-1",
                "callId": "c1",
                "itemType": "collabAgentToolCall",
                "tool": "spawnAgent",
                "callStatus": "completed",
                "agentStatus": "completed",
                "prompt": "Check gnopilot/answers.py:3",
                "model": "gpt-5-mini",
                "message": "Found edit in gnopilot/answers.py",
            }))
            yield
            thread_children_after = 0
            c = app.thread.get_first_child()
            while c:
                thread_children_after += 1
                c = c.get_next_sibling()
            assert thread_children_after == thread_children_before, "Subagent updates must stay out of parent chat"
            assert app.workspace.subagents_stack.get_visible_child_name() == "list"
            app.workspace.open_subagent("child-1")
            yield
            assert app.workspace.subagents_stack.get_visible_child_name() == "detail"
            app.workspace.subagent_detail.grab_focus()
            app.workspace.back_button.grab_focus()
            assert press(Gdk.KEY_Escape)
            assert app.workspace.subagents_stack.get_visible_child_name() == "list"

            # 7. Replay with missing recorded cwd shows unavailable empty state (does not silently mount scratch)
            app.sync_workspace(cwd=None, is_replay=True, explicit_cwd=False)
            yield
            assert not app.workspace.root.available
            assert app.workspace.files_stack.get_visible_child_name() == "empty"
            assert app.workspace.diff_stack.get_visible_child_name() == "empty"

            # 8. Optional GtkSourceView 5 fallback works cleanly when gtksource=None
            fallback_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
            fallback = WorkspacePane(app, fallback_box, gtksource=None, _use_default_gtksource=False)
            assert fallback.gtksource is None
            assert fallback.source_fallback_banner.get_revealed()
            fallback.set_workspace(str(repo), is_replay=False, explicit_cwd=True)
            assert fallback.open_file("gnopilot/answers.py", line=2, reveal=False)
            fallback_buf = fallback.source_view.get_buffer()
            assert "LINE THREE" in fallback_buf.get_text(fallback_buf.get_start_iter(), fallback_buf.get_end_iter(), False)
            fallback.close()

            # 9. Adaptive narrow layout: collapsed overlays remain mutually exclusive & Escape returns focus to editor
            app.inner.set_collapsed(True)
            app.app_layout.set_collapsed(True)
            app.inner.set_show_sidebar(True)
            app.app_layout.set_show_sidebar(True)
            assert app.app_layout.get_show_sidebar() and not app.inner.get_show_sidebar()
            app.inner.set_show_sidebar(True)
            assert app.inner.get_show_sidebar() and not app.app_layout.get_show_sidebar()
            assert press(Gdk.KEY_Escape)
            assert not app.inner.get_show_sidebar()
            for _ in range(4):
                yield
            assert focused(app.editor)

            app.set_app_mode(False)
        except Exception as exc:
            failures.append(exc)
        app.quit()

    steps = exercise()
    GLib.timeout_add(120, lambda: next(steps, False) is None)

    def timed_out():
        failures.append(TimeoutError(f"Workspace GUI test stalled at line {steps.gi_frame.f_lineno}"))
        app.quit()

    GLib.timeout_add_seconds(35, timed_out)
    app.run([sys.argv[0]])
    tmp.cleanup()
    if failures:
        raise failures[0]
    print("Workspace GUI tests passed")


if __name__ == "__main__":
    run()
