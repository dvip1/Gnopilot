"""Run with trials/check. Simulated agents and an isolated desktop only."""
from pathlib import Path
import sys
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tests import test_launcher as tests
from gnopilot import doctor
from gnopilot.launcher import Launcher, GLib, Gdk, Gtk, Adw, VISUAL_HINT
from gnopilot.agents import DRIVERS, Driver
from gnopilot.onboarding import catalog_path, load_catalogs
from gnopilot.settings import Settings


def action_rows(widget):
    for child in widget:
        if isinstance(child, Adw.ActionRow):
            yield child
        yield from action_rows(child)


def clipboard_text(app, into):
    """Read the launcher's own clipboard (synthetic links only)."""
    into.clear()
    app.window.get_clipboard().read_text_async(None, lambda c, r: into.append(c.read_text_finish(r)))


def pick(app, key, value):
    row = app.picker_rows[key]
    row.set_selected(row.values.index(value))


def pill_text(app):
    parts = [app.agent_label.get_label()]
    if app.agent_thinking_label.get_visible() and app.agent_thinking_label.get_label():
        parts.append(app.agent_thinking_label.get_label())
    return " ".join(parts)


def soon(test):
    """Give a busy machine up to two seconds; the assertion that follows still decides."""
    for _ in range(35):
        if test():
            return
        yield


def model_search_and_refresh(app):
    """A long list can be searched, and opening the picker picks up models a CLI update added."""
    backend, saved = app.backend, dict(app.catalogs)
    old = {"models": {"opus": "Opus 5.5", **{f"m{n}": f"Model {n}" for n in range(8)}}, "model": "opus"}
    app.catalogs["agy"] = old
    app.agent_button.emit("clicked")
    # Opening puts the focus on the model list; typing starts after that.
    yield from soon(lambda: app.agent_picker.get_mapped() and app._picker_focus_key() == "model")
    yield
    entry, rows = app.picker_rows["search"], app.picker_rows["model"]
    shown = lambda: [row.value for row in app.picker_rows["model"] if row.get_child_visible()]
    assert len(shown()) == 9, shown()
    entry.set_text("model 3")
    entry.emit("search-changed")
    assert shown() == ["m3"], shown()
    entry.emit("activate")
    assert app.backend.preferred_config["model"] == "m3"
    entry.set_text("OPUS")
    # New models arrive while someone is typing: the search and the focus stay.
    entry.grab_focus()
    yield from soon(lambda: app._picker_focus_key() == "search")
    assert app._picker_focus_key() == "search", (app._picker_focus_key(), app.agent_picker.get_focus())
    new = {"models": {"opus": "Opus 5.6", "claude-opus-5-5": "Opus 5.5", **old["models"]}, "model": "opus"}
    new["models"]["opus"] = "Opus 5.6"
    app.store_catalog(new, "claude")
    assert app.picker_rows["search"] is entry, "another agent's list must not redraw this one"
    app.store_catalog(new, "agy")
    yield
    assert app.picker_rows["search"].get_text() == "OPUS" and shown() == ["opus", "claude-opus-5-5"], shown()
    yield from soon(lambda: app._picker_focus_key() == "search")
    assert app._picker_focus_key() == "search", (app._picker_focus_key(), app.agent_picker.get_focus())
    assert list(load_catalogs(catalog_path())["agy"]["models"])[:2] == ["opus", "claude-opus-5-5"]
    app.picker_rows["search"].set_text("nothing like this")
    app.picker_rows["search"].emit("search-changed")
    assert shown() == []
    assert app._agent_picker_key(None, Gdk.KEY_Escape, 0, 0) and app.agent_picker, "Escape clears the search first"
    assert app.picker_rows["search"].get_text() == ""
    app.close_agent_picker()
    yield
    # The refresh runs on its own connection, once per installed build, and never on the chat's.
    with patch("gnopilot.onboarding.Hermes") as made, \
            patch.object(backend, "driver", DRIVERS["claude"]), \
            patch.object(app, "_cli_build", return_value=("claude", 1)) as build:
        made.return_value.instance_id = "agy"
        made.return_value.close.return_value = None  # Like the real one, so the idle call runs once.
        app.open_agent_picker()
        yield
        event, finished = made.call_args.args[0], made.return_value.probe.call_args.args[0]
        assert app._model_spinner.get_visible() and not backend.pending
        event("catalog", old)
        finished("done", "")
        assert app.catalogs["agy"]["models"]["opus"] == "Opus 5.5" and not app._model_spinner.get_visible()
        yield
        yield from soon(lambda: made.return_value.close.called)
        made.return_value.close.assert_called_once()
        app.refresh_catalog()
        assert made.call_count == 1, "the same build is not asked again"
        build.return_value = ("claude", 2)
        app.refresh_catalog()
        assert made.call_count == 2, "an updated CLI is asked at once"
        app.close_agent_picker()
        assert app._refresher is None
        yield
    app.catalogs = saved
    app.store_catalog(saved["agy"], "agy")
    app.choose_setting("model", "a")


def run():
    app = Launcher()
    app.set_application_id("io.github.Gnopilot.SetupTest")
    app.bridge = Mock()
    app.send_notification = Mock()
    errors = []

    def scenario():
        while not app.window or not app.window.get_mapped():
            yield
        app.fill("Synthetic draft")
        assert app.backend.unavailable
        app.action()
        assert app.agent_dialog and app.app_mode and not app.backend.process
        app.choose_agent(None, "local")
        while app.agent_dialog:
            yield
        assert app.local_only and app.input() == "Synthetic draft"
        assert app.agent_label.get_label() == "Local", app.agent_label.get_label()
        app.settings = Settings.load(app.preferences_path)
        app.local_only = False
        app.init_agents()
        assert app.local_only and not app.backend.process
        app.fill("= 2+2")
        assert app.rows[0][0] == "4"
        app.fill("Synthetic draft")
        # Test missing dependency notice, simulated install command and large text scaling without opening a session.
        app.window.get_settings().set_property("gtk-xft-dpi", 150 * 1024)
        with patch.object(doctor, "report", return_value={"checks": ["missing_typelib"], "agents": {}}), \
                patch("gnopilot.onboarding.spawn_reaped") as spawned, \
                patch("gnopilot.onboarding.terminal_wrap", return_value=["ptyxis", "--", "echo", "install"]):
            DRIVERS["hermes"] = Driver("hermes", "Hermes", (), install=("echo", "install"),
                                       install_hint="Simulated install")
            app.show_setup()
            titles = [r.get_title() for r in action_rows(app.agent_dialog)]
            assert "Missing typelib" in titles, titles
            app.show_install_command(None, DRIVERS["hermes"])
            app.run_install_command(None, DRIVERS["hermes"])
            spawned.assert_called_once()
            app.agent_dialog.close()
        while app.agent_dialog:
            yield
        app.window.get_settings().reset_property("gtk-xft-dpi")
        app.show_setup()
        DRIVERS["hermes"] = Driver("hermes", "Hermes", tuple(tests.command()))
        app.choose_agent(None, "hermes")
        while app.agent_dialog or not app.backend.initialized:
            yield
        assert not app.backend.session and app.input() == "Synthetic draft"
        pixels = GLib.Bytes.new(bytes((50, 80, 125, 255)))
        app.attach_texture(Gdk.MemoryTexture.new(1, 1, Gdk.MemoryFormat.R8G8B8A8, pixels, 4))
        assert app.select_agent("agy")
        while not app.backend.initialized:
            yield
        assert not app.backend.session and not app.backend.status.image
        # Warming a newly selected agent imports its chats without waiting for a turn.
        while "agy" not in app.imported:
            yield
        assert any(s["instance"] == "agy" for s in app.sessions), app.sessions
        # 4.1 Before first chat: Agent default, unsupported env_var and terminal rows appear without creating a session.
        app.show_setup()
        assert app.app_mode and app.app_title.get_subtitle() == "Automatic Topic" and not app.space_button.get_visible()
        assert app.panel_toggle.get_valign() == Gtk.Align.CENTER
        titles = [r.get_title() for r in action_rows(app.agent_dialog)]
        assert "Agent Default" in titles, titles
        assert "Credential fields unavailable" in titles, titles
        assert "Sign in using Terminal" in titles, titles
        terminal = next(r for r in action_rows(app.agent_dialog) if r.get_title() == "Sign in using Terminal")
        assert "--login" in terminal.get_subtitle() and "Retry Connection" in terminal.get_subtitle()
        assert not app.backend.session
        app.agent_dialog.close()
        while app.agent_dialog:
            yield
        # The composer's agent menu, before any chat: no cached models yet, so it offers Load models.
        # Opening it never starts a session and never dismisses an unpinned compact launcher.
        app.set_app_mode(False)
        yield
        app.was_active = True
        app.pinned = False
        assert app.agent_label.get_label() == "Antigravity", app.agent_label.get_label()
        app.agent_button.emit("clicked")
        yield
        app.focus_changed(app.window)
        assert app.window.get_visible(), "opening agent picker must not dismiss unpinned compact launcher"
        assert app.agent_picker.get_visible() and "load" in app.picker_rows and "model" not in app.picker_rows
        assert app.agent_picker.has_css_class("background"), "the picker lost the theme's text colour"
        assert app.agent_picker.get_modal() and app.agent_picker.get_transient_for() is app.window
        assert app.picker_rows["agent"].current == "agy"
        assert not app.backend.session and not app.backend.pending
        app.picker_rows["load"].grab_focus()
        app.picker_rows["load"].emit("clicked")
        while "model" not in app.picker_rows:
            yield
        yield
        focus = app.agent_picker.get_focus()
        assert focus and (focus is app.picker_rows["model"] or focus.is_ancestor(app.picker_rows["model"])), focus
        model_scroll = app.picker_rows["model"].get_ancestor(app.entry_scroll.__class__)
        assert model_scroll and model_scroll.get_max_content_height() == 260, model_scroll.get_max_content_height()
        assert not app.backend.session and not app.backend.used and not app.backend.status.models
        cache = catalog_path()
        assert cache.stat().st_mode & 0o777 == 0o600, oct(cache.stat().st_mode)
        assert load_catalogs(cache)["agy"]["models"] == {"a": "First", "b": "Second"}
        assert pill_text(app) == "First · High", pill_text(app)
        assert app.agent_thinking_label.get_visible() and app.agent_thinking_label.get_label() == "· High"
        # Choosing before a chat saves the choice for new chats and updates the pill at once.
        rows = list(app.picker_rows["model"])
        app.picker_rows["model"].emit("row-activated", rows[1])
        assert app.backend.preferred_config["model"] == "b" and pill_text(app) == "Second · High"
        assert Settings.load(app.preferences_path).agent["agy"].model == "b"
        pick(app, "mode", "plan")
        assert app.backend.preferred_config["mode"] == "plan" and "Mode: Plan" in app.agent_button.get_tooltip_text()
        pick(app, "mode", "default")
        app.picker_rows["model"].emit("row-activated", rows[0])
        assert pill_text(app) == "First · High"
        app.close_agent_picker()
        yield
        yield from model_search_and_refresh(app)
        yield from soon(lambda: app.window.get_focus() is app.editor)
        focus = app.window.get_focus()
        assert focus is app.editor or (focus and focus.is_ancestor(app.editor)), focus
        assert not app.backend.session
        app.action()
        assert app.input() == "Synthetic draft" and app.items and not app.busy
        assert app.chips.get_first_child().image_warning.get_visible()
        app.remove_item(None, app.items[0])
        # 4.4 Bridge OSError fallback completes turn with text without resending.
        app.settings.replies.display_bridge = True
        with patch("gnopilot.launcher.Bridge", side_effect=OSError("no socket")):
            app.prepare_bridge()
            assert not app.backend.mcp_servers
        phases = []
        set_status = app.set_status
        app.set_status = lambda phase, detail=None: (phases.append(phase), set_status(phase, detail))
        app.action()
        while not app.approvals:
            yield
        app.set_status = set_status
        assert "thinking" in phases, phases
        assert app.visual_bridge and app.backend.mcp_servers
        # Antigravity carries the visual hint as a system prompt addition, not in the message.
        assert app.system_hint and app.backend.system_prompt_append == VISUAL_HINT.strip()
        assert VISUAL_HINT not in app.backend.text
        app.decide(None, next(iter(app.approvals)), True)
        while app.busy:
            yield
        assert app.backend.model == "a" and app.backend.status.commands == {"review": "review"}
        # During a chat the same menu changes the live session.
        app.agent_button.emit("clicked")
        yield
        assert app.picker_rows["thought_level"].current == "high"
        pick(app, "thought_level", "low")
        while app.backend.pending:
            yield
        assert app.backend.status.thought_level == "low" and pill_text(app) == "First · Low"
        assert Settings.load(app.preferences_path).agent["agy"].thought_level == "low"
        pick(app, "thought_level", "high")
        while app.backend.pending:
            yield
        assert app.backend.status.thought_level == "high"
        app.close_agent_picker()
        # Local actions stay separate from advertised agent commands.
        app.begin_search("/rev")
        assert any(row[0] == "/review" for row in app.rows), app.rows
        app.leave_search()
        assert app.backend.set_model("b", lambda *_: app.update_agent_button())
        while app.backend.pending:
            yield
        assert "Second" in app.agent_label.get_label()
        assert "Thinking: High" in app.agent_button.get_tooltip_text()
        # A new chat, or a restart, shows the remembered choices before any session exists.
        app.catalogs = load_catalogs(catalog_path())
        app.new_chat()
        assert not app.backend.session and not app.backend.status.models
        assert pill_text(app) == "First · High", pill_text(app)
        # A sign-in link printed by the agent becomes a one-click offer, with Copy link for any browser.
        copied = []
        app.event("auth_url", "https://example.com/auth")
        assert app.offer_button.get_visible() and app.offer_button.get_label() == "Open sign-in link"
        assert app.offer_extra.get_visible() and app.offer_extra.get_label() == "Copy link"
        app.offer_extra.emit("clicked")
        assert app.offer_extra.get_label() == "Copied" and app.offer_button.get_visible()
        clipboard_text(app, copied)
        while not copied:
            yield
        assert copied == ["https://example.com/auth"], copied
        # In Setup, the signing-in row offers Copy link beside Open link, Cancel clears the toast,
        # and choosing a working folder reveals Reset immediately.
        app.show_setup()
        assert not app._cwd_reset_button.get_visible()
        fake_folder = Mock(get_path=lambda: str(Path.home()))
        fake_dialog = Mock(select_folder_finish=lambda r: fake_folder)
        def fake_select(_win, _cancellable, cb):
            cb(fake_dialog, None)
        with patch("gnopilot.onboarding.Gtk.FileDialog", return_value=Mock(select_folder=fake_select)):
            app.choose_working_dir(app._cwd_row, app._cwd_reset_button)
        assert app._cwd_reset_button.get_visible() and app._cwd_row.get_subtitle() == str(Path.home())
        app._cwd_reset_button.emit("clicked")
        assert not app._cwd_reset_button.get_visible() and "Scratch space" in app._cwd_row.get_subtitle()
        app.show_auth_link("https://example.com/auth?step=2")
        assert app._auth_row.get_visible() and app._auth_copy_button.get_visible()
        assert app._auth_link_button.get_visible() and app._auth_toast is not None
        app._auth_copy_button.emit("clicked")
        assert app._auth_copy_button.get_label() == "Copied"
        clipboard_text(app, copied)
        while not copied:
            yield
        assert copied == ["https://example.com/auth?step=2"], copied
        app._auth_cancel_button.emit("clicked")
        assert app._auth_toast is None and app.auth_link is None
        app.agent_dialog.close()
        while app.agent_dialog:
            yield
        # Saved per-agent choices are applied to the next backend for that agent.
        app.save_preference("thought_level", "low")
        assert app.make_backend("agy").preferred_config["thought_level"] == "low"
        # Signed-out (-32000) surfaces a chat-level Sign in action.
        app.fill("auth")
        app.action()
        while app.busy:
            yield
        assert app.backend.status.auth == "unauthenticated"
        assert app.offer_button.get_visible() and app.offer_button.get_label() == "Sign in"
        app.fill("Next")
        assert app.select_agent("hermes")
        while not app.backend.initialized:
            yield
        app.fill("attached")
        app.action()
        while app.busy:
            yield
        assert app.last_answer == "[]"
        app.fill("Remaining draft")
        old = next(row for row in app.chat_list if row.session["instance"] == "agy")
        app.open_chat(None, old)
        while app.busy:
            yield
        assert app.backend.instance_id == "agy" and app.backend.session == "s"
        assert app.input() == "Remaining draft"
        assert not app.last_answer
        app.show_setup()
        assert app.agent_dialog
        app.agent_dialog.close()
        while app.agent_dialog:
            yield
        app.quit()

    steps = scenario()

    def advance():
        try:
            return next(steps, False) is None
        except Exception as exc:
            errors.append(exc)
            app.quit()
            return False

    def timeout():
        errors.append(TimeoutError(f"Setup stalled at {steps.gi_frame.f_lineno}"))
        app.quit()

    GLib.timeout_add(60, advance)
    GLib.timeout_add_seconds(15, timeout)
    app.run([sys.argv[0]])
    if errors:
        raise errors[0]
    print("Setup, agent switching and resume passed")


if __name__ == "__main__":
    cmd = (sys.executable, str(Path(__file__).resolve().parents[1] / "tests/test_backend.py"), "scripted", "ok")
    with patch.dict(DRIVERS, hermes=Driver("hermes", "Hermes", ()),
                    agy=Driver("agy", "Antigravity", cmd)):
        run()
