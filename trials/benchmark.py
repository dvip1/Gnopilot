#!/usr/bin/python3
"""Reproducible isolated performance baseline for Gnopilot.

Measures three separated metrics against the existing fake ACP agent inside a
private headless Mutter Wayland session with a private D-Bus session bus,
in-memory GSettings, and temporary HOME/XDG directories:

1. Cold startup (fresh process launch -> window mapped, painted, and focused).
2. Warm activation to editor focus (hidden primary -> focused editor), broken
   down across three activation paths:
   - in-process `app.activate()` (pure GTK4 + Wayland/Mutter remap & focus)
   - D-Bus `org.freedesktop.Application.Activate` (IPC + remap & focus)
   - CLI shortcut `/usr/bin/python3 launcher.py` (exact GNOME shortcut path)
3. First fake reply (submit prompt -> first text chunk & turn completion),
   measured separately for a pre-warmed fake agent and a cold fake agent.

Run directly from the repository root:
    /usr/bin/python3 trials/benchmark.py

No real accounts, installs, or live desktop session are touched.
"""
import argparse
import json
import os
import platform
import shutil
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = Path(__file__).resolve()
BENCH_PREFIX = "BENCH_JSON:"
FAKE_PROMPT = "attached"
FAKE_EXPECTED = "[]"


def percentile(values, pct):
    ordered = sorted(values)
    if not ordered:
        return None
    if len(ordered) == 1:
        return ordered[0]
    pos = (len(ordered) - 1) * (pct / 100.0)
    lo = int(pos)
    hi = min(lo + 1, len(ordered) - 1)
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (pos - lo)


def summarize(samples):
    if not samples:
        return {"n": 0, "min": None, "p50": None, "p95": None, "max": None, "mean": None}
    return {
        "n": len(samples),
        "min": round(min(samples), 2),
        "p50": round(percentile(samples, 50), 2),
        "p95": round(percentile(samples, 95), 2),
        "max": round(max(samples), 2),
        "mean": round(statistics.fmean(samples), 2),
    }


def fake_command():
    return [sys.executable, str(ROOT / "tests/test_launcher.py"), "fake", "deepseek:deepseek-v4-flash"]


def cleanup_profile(profile: Path):
    for mount in ("doc", "gvfs"):
        target = profile / mount
        if target.exists():
            subprocess.run(["fusermount3", "-u", "-z", str(target)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
    for _ in range(5):
        shutil.rmtree(profile, ignore_errors=True)
        if not profile.exists():
            return
        time.sleep(0.05)


def run_isolated_wrapper(args):
    profile = Path(tempfile.mkdtemp(prefix="hermes-bench-"))
    out_file = profile / "results.json"
    try:
        for sub in ("config", "data", "state"):
            (profile / sub).mkdir(parents=True, exist_ok=True)
        env = {
            "PATH": "/usr/bin:/bin",
            "LANG": "C.UTF-8",
            "HOME": str(profile),
            "XDG_RUNTIME_DIR": str(profile),
            "XDG_CONFIG_HOME": str(profile / "config"),
            "XDG_DATA_HOME": str(profile / "data"),
            "XDG_STATE_HOME": str(profile / "state"),
            "GSETTINGS_BACKEND": "memory",
        }
        cmd = [
            "dbus-run-session", "--",
            "mutter", "--headless", "--no-x11", "--virtual-monitor", "1280x800",
            "--", sys.executable, str(SCRIPT), "--in-session",
            "--output", str(out_file),
            "--cold", str(args.cold),
            "--warm", str(args.warm),
            "--cli-warm", str(args.cli_warm),
            "--reply", str(args.reply),
        ]
        proc = subprocess.run(cmd, cwd=str(ROOT), env=env, text=True, capture_output=True)
        if args.verbose:
            if proc.stdout:
                sys.stderr.write(proc.stdout)
            if proc.stderr:
                sys.stderr.write(proc.stderr)
        if proc.returncode != 0 or not out_file.is_file():
            sys.stderr.write(f"Benchmark runner failed (exit {proc.returncode}).\n")
            if proc.stdout:
                sys.stderr.write("--- stdout ---\n" + proc.stdout + "\n")
            if proc.stderr:
                sys.stderr.write("--- stderr ---\n" + proc.stderr + "\n")
            return proc.returncode or 1
        data = json.loads(out_file.read_text())
        if args.json:
            print(json.dumps(data, indent=2))
        else:
            print_report(data)
        return 0
    finally:
        cleanup_profile(profile)


def wait_for_focus(window, editor, on_done, *, require_transition=False):
    """Track first painted frame and compositor focus + editor focus target.

    In headless Mutter (`wl_seat.capabilities(0)`), compositor window focus is
    delivered via `xdg_toplevel.configure(ACTIVATED)` -> `Gdk.ToplevelState.FOCUSED`
    while `window.is_active()` / `editor.has_focus()` remain False because no
    virtual keyboard sends `wl_keyboard.enter`. We record both and complete once
    the window is mapped, painted (height > 0), holds `Gdk.ToplevelState.FOCUSED`
    (after any remap reset), and `window.get_focus() is editor and editor.is_focus()`.
    """
    from gi.repository import Gdk, GLib

    state = {
        "done": False,
        "paint_ns": None,
        "focused_ns": None,
        "saw_state_notify": not require_transition,
        "handlers": [],
    }

    def disconnect_all():
        for obj, hid in state["handlers"]:
            try:
                obj.disconnect(hid)
            except Exception:
                pass
        state["handlers"].clear()

    def check(*_):
        if state["done"]:
            return
        if not window.get_mapped():
            return
        surface = window.get_surface()
        if surface is None:
            return
        focused_flag = bool(surface.get_state() & Gdk.ToplevelState.FOCUSED)
        if not focused_flag or not state["saw_state_notify"]:
            return
        if window.get_height() <= 0 or state["paint_ns"] is None:
            return
        if window.get_focus() is editor and editor.is_focus():
            now = time.monotonic_ns()
            state["focused_ns"] = now
            state["done"] = True
            disconnect_all()
            on_done({
                "paint_ns": state["paint_ns"],
                "focused_ns": state["focused_ns"],
                "height": window.get_height(),
                "is_active": bool(window.is_active()),
                "editor_has_focus": bool(editor.has_focus()),
                "editor_is_focus": bool(editor.is_focus()),
                "toplevel_focused": focused_flag,
            })

    def on_state(*_):
        state["saw_state_notify"] = True
        check()

    def on_paint(*_):
        if state["done"]:
            return
        if window.get_mapped() and window.get_height() > 0:
            if state["paint_ns"] is None:
                state["paint_ns"] = time.monotonic_ns()
            check()

    def attach_surface(*_):
        surface = window.get_surface()
        if surface is not None:
            state["handlers"].append((surface, surface.connect("notify::state", on_state)))
        fc = window.get_frame_clock()
        if fc is not None:
            state["handlers"].append((fc, fc.connect("after-paint", on_paint)))

    state["handlers"].append((window, window.connect("notify::is-active", check)))
    state["handlers"].append((window, window.connect("notify::focus-widget", check)))
    state["handlers"].append((editor, editor.connect("notify::is-focus", check)))
    state["handlers"].append((editor, editor.connect("notify::has-focus", check)))
    attach_surface()
    if not window.get_surface():
        state["handlers"].append((window, window.connect("map", attach_surface)))
    GLib.idle_add(lambda: (check(), False)[1])
    return disconnect_all


def worker_cold(t0_ns: int):
    sys.path.insert(0, str(ROOT))
    from gnopilot.launcher import GLib, Hermes, Launcher

    t_import_ns = time.monotonic_ns()
    app = Launcher()
    app.backend = Hermes(app.event, fake_command())
    result = {}

    def on_activate(_):
        t_activate_ns = time.monotonic_ns()

        def finished(info):
            result.update({
                "import_ms": (t_import_ns - t0_ns) / 1e6,
                "activate_ms": (t_activate_ns - t0_ns) / 1e6,
                "first_paint_ms": (info["paint_ns"] - t0_ns) / 1e6,
                "focused_ms": (info["focused_ns"] - t0_ns) / 1e6,
                "height": info["height"],
                "is_active": info["is_active"],
                "editor_has_focus": info["editor_has_focus"],
                "toplevel_focused": info["toplevel_focused"],
            })
            app.quit()

        wait_for_focus(app.window, app.editor, finished, require_transition=False)

    app.connect_after("activate", on_activate)
    GLib.timeout_add_seconds(15, lambda: (result.setdefault("error", "cold startup timed out"), app.quit(), False)[2])
    app.run(["hermes-bench-cold"])
    print(BENCH_PREFIX + json.dumps(result), flush=True)
    return 0 if "error" not in result else 1


def worker_warm_server():
    sys.path.insert(0, str(ROOT))
    from gnopilot.launcher import GLib, Hermes, Launcher

    app = Launcher()
    app.backend = Hermes(app.event, fake_command())

    state = {
        "initialized": False,
        "armed_remote": False,
        "pending_cleanup": None,
        "watchdog": None,
    }

    def send(payload):
        print(BENCH_PREFIX + json.dumps(payload), flush=True)

    def clear_watchdog():
        if state["watchdog"] is not None:
            GLib.source_remove(state["watchdog"])
            state["watchdog"] = None
        if state["pending_cleanup"] is not None:
            state["pending_cleanup"]()
            state["pending_cleanup"] = None

    def hide_and_notify(tag="hidden"):
        clear_watchdog()
        app.window.hide()

        def check_hidden():
            if not app.window.get_visible() and not app.window.get_mapped():
                GLib.timeout_add(60, lambda: (send({"event": tag}), False)[1])
                return False
            return True

        GLib.timeout_add(10, check_hidden)

    def begin_focus_watch(t_activate_ns=None, t0_ns=None, kind="inproc"):
        clear_watchdog()

        def on_done(info):
            clear_watchdog()
            msg = {
                "event": "focused",
                "kind": kind,
                "t_activate_ns": t_activate_ns,
                "t_paint_ns": info["paint_ns"],
                "t_focused_ns": info["focused_ns"],
                "height": info["height"],
                "is_active": info["is_active"],
                "editor_has_focus": info["editor_has_focus"],
                "toplevel_focused": info["toplevel_focused"],
            }
            if t0_ns is not None:
                msg["activate_ms"] = (t_activate_ns - t0_ns) / 1e6
                msg["first_paint_ms"] = (info["paint_ns"] - t0_ns) / 1e6
                msg["focused_ms"] = (info["focused_ns"] - t0_ns) / 1e6
            send(msg)

        state["pending_cleanup"] = wait_for_focus(
            app.window, app.editor, on_done, require_transition=True
        )
        state["watchdog"] = GLib.timeout_add_seconds(
            10, lambda: (clear_watchdog(), send({"event": "error", "error": f"{kind} focus timed out"}), False)[2]
        )

    def on_activate(_):
        t_act = time.monotonic_ns()
        if not state["initialized"]:
            state["initialized"] = True

            def initial_done(_info):
                # Wait until warm backend initialization finishes before hiding.
                def check_warm():
                    b = app.backend
                    if b.initialized and not b.warming and not b.pending:
                        hide_and_notify("ready")
                        return False
                    return True

                GLib.timeout_add(15, check_warm)

            wait_for_focus(app.window, app.editor, initial_done, require_transition=False)
            return

        if state["armed_remote"]:
            state["armed_remote"] = False
            begin_focus_watch(t_activate_ns=t_act, kind="remote")

    def handle_command(cmd):
        action = cmd.get("cmd")
        if action == "quit":
            clear_watchdog()
            app.quit()
        elif action == "hide":
            hide_and_notify("hidden")
        elif action == "warm_inproc":
            t0 = time.monotonic_ns()
            app.activate()
            t_act = time.monotonic_ns()
            begin_focus_watch(t_activate_ns=t_act, t0_ns=t0, kind="inproc")
        elif action == "arm_remote":
            state["armed_remote"] = True
            send({"event": "armed"})
        return False

    def stdin_loop():
        for line in sys.stdin:
            line = line.strip()
            if not line:
                continue
            try:
                cmd = json.loads(line)
            except ValueError:
                continue
            GLib.idle_add(handle_command, cmd)
        GLib.idle_add(lambda: (app.quit(), False)[1])

    app.connect_after("activate", on_activate)
    threading.Thread(target=stdin_loop, daemon=True).start()
    app.run(["hermes-bench-warm"])
    return 0


def worker_reply(runs: int):
    sys.path.insert(0, str(ROOT))
    from gnopilot.launcher import GLib, Hermes, Launcher

    app = Launcher()
    app.backend = Hermes(app.event, fake_command())
    orig_event = app.event

    turn = {
        "active": False,
        "t0_ns": 0,
        "ready_ns": None,
        "first_chunk_ns": None,
        "done_ns": None,
        "error": None,
        "on_finish": None,
    }

    def wrapped_event(kind, value):
        now = time.monotonic_ns()
        if turn["active"]:
            if kind == "ready" and turn["ready_ns"] is None:
                turn["ready_ns"] = now
            elif kind == "text" and value and turn["first_chunk_ns"] is None:
                turn["first_chunk_ns"] = now
        orig_event(kind, value)
        if turn["active"] and kind in ("done", "error"):
            turn["done_ns"] = time.monotonic_ns()
            turn["active"] = False
            if kind == "error":
                turn["error"] = str(value)
            cb = turn["on_finish"]
            turn["on_finish"] = None
            if cb:
                GLib.idle_add(cb)

    app.event = wrapped_event
    app.backend.event = wrapped_event

    results = {"warm_backend": [], "cold_backend": [], "error": None}
    phase_order = [("warm_backend", True), ("cold_backend", False)]
    cursor = {"phase_idx": 0, "run_idx": 0}

    def start_next():
        if cursor["phase_idx"] >= len(phase_order):
            app.quit()
            return False
        name, warm = phase_order[cursor["phase_idx"]]
        if cursor["run_idx"] >= runs:
            cursor["phase_idx"] += 1
            cursor["run_idx"] = 0
            GLib.idle_add(start_next)
            return False

        app.reset()
        if warm:
            app.backend.warm()
            wait_cond = lambda: (app.backend.initialized and not app.backend.warming and not app.backend.pending)
        else:
            app.backend.close()
            wait_cond = lambda: app.backend.process is None

        deadline = time.monotonic() + 10.0

        def poll_ready():
            if not wait_cond():
                if time.monotonic() > deadline:
                    results["error"] = f"{name} setup timed out"
                    app.quit()
                    return False
                return True

            def fire():
                turn.update({
                    "active": True,
                    "t0_ns": time.monotonic_ns(),
                    "ready_ns": None,
                    "first_chunk_ns": None,
                    "done_ns": None,
                    "error": None,
                    "on_finish": finish_turn,
                })
                app.fill(FAKE_PROMPT)
                app.submit_prompt()
                return False

            # Short settle after close/warm so process teardown/startup is clean.
            GLib.timeout_add(30, fire)
            return False

        def finish_turn():
            if turn["error"]:
                results["error"] = f"{name} run {cursor['run_idx']}: {turn['error']}"
                app.quit()
                return False
            if app.last_answer != FAKE_EXPECTED:
                results["error"] = f"{name} run {cursor['run_idx']}: unexpected answer {app.last_answer!r}"
                app.quit()
                return False
            t0 = turn["t0_ns"]
            entry = {
                "first_chunk_ms": (turn["first_chunk_ns"] - t0) / 1e6 if turn["first_chunk_ns"] else None,
                "turn_done_ms": (turn["done_ns"] - t0) / 1e6 if turn["done_ns"] else None,
            }
            if turn["ready_ns"] is not None:
                entry["ready_ms"] = (turn["ready_ns"] - t0) / 1e6
            results[name].append(entry)
            cursor["run_idx"] += 1
            GLib.idle_add(start_next)
            return False

        GLib.timeout_add(10, poll_ready)
        return False

    def on_activate(_):
        wait_for_focus(app.window, app.editor, lambda _info: GLib.idle_add(start_next),
                       require_transition=False)

    app.connect_after("activate", on_activate)
    GLib.timeout_add_seconds(60, lambda: (results.update(error="reply benchmark timed out"), app.quit(), False)[2])
    app.run(["hermes-bench-reply"])
    print(BENCH_PREFIX + json.dumps(results), flush=True)
    return 0 if results["error"] is None else 1


def parse_bench_json(output: str):
    for line in reversed(output.splitlines()):
        if line.startswith(BENCH_PREFIX):
            return json.loads(line[len(BENCH_PREFIX):])
    raise RuntimeError(f"Missing {BENCH_PREFIX} payload in output:\n{output}")


def read_server_event(proc, timeout=15.0):
    box = {"line": None, "err": None}

    def reader():
        try:
            for line in proc.stdout:
                if line.startswith(BENCH_PREFIX):
                    box["line"] = line[len(BENCH_PREFIX):]
                    return
        except Exception as exc:
            box["err"] = exc

    t = threading.Thread(target=reader, daemon=True)
    t.start()
    t.join(timeout)
    if t.is_alive():
        raise TimeoutError("Timed out waiting for warm server event")
    if box["err"]:
        raise box["err"]
    if box["line"] is None:
        stderr = proc.stderr.read() if proc.stderr else ""
        raise RuntimeError(f"Warm server exited unexpectedly:\n{stderr}")
    return json.loads(box["line"])


def send_server_cmd(proc, payload):
    proc.stdin.write(json.dumps(payload) + "\n")
    proc.stdin.flush()


def run_cold_suite(runs: int):
    samples = []
    base = Path(os.environ["HOME"])
    for i in range(runs):
        sub = base / f"cold_{i}"
        for part in ("config", "data", "state"):
            (sub / part).mkdir(parents=True, exist_ok=True)
        env = os.environ.copy()
        env["XDG_CONFIG_HOME"] = str(sub / "config")
        env["XDG_DATA_HOME"] = str(sub / "data")
        env["XDG_STATE_HOME"] = str(sub / "state")
        t0_ns = time.monotonic_ns()
        proc = subprocess.run(
            [sys.executable, str(SCRIPT), "--worker", "cold", "--t0", str(t0_ns)],
            cwd=str(ROOT), env=env, text=True, capture_output=True, timeout=20,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"Cold run {i} failed:\n{proc.stdout}\n{proc.stderr}")
        samples.append(parse_bench_json(proc.stdout))
    return samples


def run_warm_suite(inproc_runs: int, dbus_runs: int, cli_runs: int):
    from gi.repository import Gio, GLib

    proc = subprocess.Popen(
        [sys.executable, str(SCRIPT), "--worker", "warm-server"],
        cwd=str(ROOT), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, text=True, bufsize=1,
    )
    inproc = []
    dbus_remote = []
    cli_shortcut = []
    try:
        ev = read_server_event(proc, timeout=20.0)
        if ev.get("event") != "ready":
            raise RuntimeError(f"Unexpected warm server startup event: {ev}")

        # One unmeasured warmup remap to settle GTK shader/layout caches.
        send_server_cmd(proc, {"cmd": "warm_inproc"})
        ev = read_server_event(proc)
        if ev.get("event") != "focused":
            raise RuntimeError(f"Warmup cycle failed: {ev}")
        send_server_cmd(proc, {"cmd": "hide"})
        read_server_event(proc)

        # 1. In-process app.activate()
        for _ in range(inproc_runs):
            send_server_cmd(proc, {"cmd": "warm_inproc"})
            ev = read_server_event(proc)
            if ev.get("event") != "focused":
                raise RuntimeError(f"In-process warm run failed: {ev}")
            inproc.append({
                "activate_ms": ev["activate_ms"],
                "first_paint_ms": ev["first_paint_ms"],
                "focused_ms": ev["focused_ms"],
                "is_active": ev["is_active"],
                "toplevel_focused": ev["toplevel_focused"],
            })
            send_server_cmd(proc, {"cmd": "hide"})
            read_server_event(proc)

        # 2. Direct D-Bus org.freedesktop.Application.Activate
        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        for _ in range(dbus_runs):
            send_server_cmd(proc, {"cmd": "arm_remote"})
            ev = read_server_event(proc)
            assert ev.get("event") == "armed", ev
            t0_ns = time.monotonic_ns()
            bus.call_sync(
                "io.github.Gnopilot",
                "/io/github/Gnopilot",
                "org.freedesktop.Application",
                "Activate",
                GLib.Variant("(a{sv})", ({},)),
                None,
                Gio.DBusCallFlags.NONE,
                5000,
                None,
            )
            ev = read_server_event(proc)
            if ev.get("event") != "focused":
                raise RuntimeError(f"D-Bus warm run failed: {ev}")
            dbus_remote.append({
                "activate_ms": (ev["t_activate_ns"] - t0_ns) / 1e6,
                "first_paint_ms": (ev["t_paint_ns"] - t0_ns) / 1e6,
                "focused_ms": (ev["t_focused_ns"] - t0_ns) / 1e6,
                "is_active": ev["is_active"],
                "toplevel_focused": ev["toplevel_focused"],
            })
            send_server_cmd(proc, {"cmd": "hide"})
            read_server_event(proc)

        # 3. CLI shortcut spawn (`/usr/bin/python3 launcher.py`)
        for _ in range(cli_runs):
            send_server_cmd(proc, {"cmd": "arm_remote"})
            ev = read_server_event(proc)
            assert ev.get("event") == "armed", ev
            t0_ns = time.monotonic_ns()
            cli = subprocess.Popen(
                [sys.executable, str(ROOT / "launcher.py")],
                cwd=str(ROOT), stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True,
            )
            ev = read_server_event(proc)
            cli_err = cli.communicate(timeout=10)[1]
            if cli.returncode != 0:
                raise RuntimeError(f"CLI shortcut helper failed ({cli.returncode}): {cli_err}")
            if ev.get("event") != "focused":
                raise RuntimeError(f"CLI warm run failed: {ev}")
            cli_shortcut.append({
                "activate_ms": (ev["t_activate_ns"] - t0_ns) / 1e6,
                "first_paint_ms": (ev["t_paint_ns"] - t0_ns) / 1e6,
                "focused_ms": (ev["t_focused_ns"] - t0_ns) / 1e6,
                "is_active": ev["is_active"],
                "toplevel_focused": ev["toplevel_focused"],
            })
            send_server_cmd(proc, {"cmd": "hide"})
            read_server_event(proc)

        send_server_cmd(proc, {"cmd": "quit"})
        proc.wait(timeout=10)
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
    return {"inproc": inproc, "dbus": dbus_remote, "cli_shortcut": cli_shortcut}


def run_reply_suite(runs: int):
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "--worker", "reply", "--reply", str(runs)],
        cwd=str(ROOT), text=True, capture_output=True, timeout=90,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"Reply suite failed:\n{proc.stdout}\n{proc.stderr}")
    return parse_bench_json(proc.stdout)


def collect_meta():
    git_head = subprocess.run(
        ["git", "rev-parse", "--short", "HEAD"], cwd=str(ROOT),
        text=True, capture_output=True, check=False,
    ).stdout.strip()
    git_dirty = bool(subprocess.run(
        ["git", "status", "--porcelain"], cwd=str(ROOT),
        text=True, capture_output=True, check=False,
    ).stdout.strip())
    mutter_ver = subprocess.run(
        ["mutter", "--version"], text=True, capture_output=True, check=False,
    ).stdout.strip()
    import gi
    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    from gi.repository import Adw, Gdk, Gtk
    Gtk.init()
    display = Gdk.Display.get_default()
    seat = display.get_default_seat() if display else None
    return {
        "git_head": git_head,
        "git_dirty": git_dirty,
        "python": platform.python_version(),
        "gtk": f"{Gtk.get_major_version()}.{Gtk.get_minor_version()}.{Gtk.get_micro_version()}",
        "adw": f"{Adw.get_major_version()}.{Adw.get_minor_version()}.{Adw.get_micro_version()}",
        "mutter": mutter_ver,
        "wayland_display": os.environ.get("WAYLAND_DISPLAY", ""),
        "seat_capabilities": int(seat.get_capabilities()) if seat else 0,
        "machine": platform.machine(),
        "kernel": platform.release(),
        "fake_agent": "tests/test_launcher.py fake deepseek:deepseek-v4-flash",
        "fake_prompt": FAKE_PROMPT,
    }


def run_in_session(args):
    meta = collect_meta()
    cold = run_cold_suite(args.cold)
    warm = run_warm_suite(args.warm, args.warm, args.cli_warm)
    reply = run_reply_suite(args.reply)

    report = {
        "meta": meta,
        "summary": {
            "cold_startup": {
                "import_ms": summarize([s["import_ms"] for s in cold]),
                "activate_ms": summarize([s["activate_ms"] for s in cold]),
                "first_paint_ms": summarize([s["first_paint_ms"] for s in cold]),
                "focused_ms": summarize([s["focused_ms"] for s in cold]),
            },
            "warm_focus_inproc": {
                "activate_ms": summarize([s["activate_ms"] for s in warm["inproc"]]),
                "first_paint_ms": summarize([s["first_paint_ms"] for s in warm["inproc"]]),
                "focused_ms": summarize([s["focused_ms"] for s in warm["inproc"]]),
            },
            "warm_focus_dbus": {
                "activate_ms": summarize([s["activate_ms"] for s in warm["dbus"]]),
                "first_paint_ms": summarize([s["first_paint_ms"] for s in warm["dbus"]]),
                "focused_ms": summarize([s["focused_ms"] for s in warm["dbus"]]),
            },
            "warm_focus_cli_shortcut": {
                "activate_ms": summarize([s["activate_ms"] for s in warm["cli_shortcut"]]),
                "first_paint_ms": summarize([s["first_paint_ms"] for s in warm["cli_shortcut"]]),
                "focused_ms": summarize([s["focused_ms"] for s in warm["cli_shortcut"]]),
            },
            "first_fake_reply_warm_backend": {
                "first_chunk_ms": summarize([s["first_chunk_ms"] for s in reply["warm_backend"] if s["first_chunk_ms"] is not None]),
                "turn_done_ms": summarize([s["turn_done_ms"] for s in reply["warm_backend"] if s["turn_done_ms"] is not None]),
            },
            "first_fake_reply_cold_backend": {
                "ready_ms": summarize([s["ready_ms"] for s in reply["cold_backend"] if s.get("ready_ms") is not None]),
                "first_chunk_ms": summarize([s["first_chunk_ms"] for s in reply["cold_backend"] if s["first_chunk_ms"] is not None]),
                "turn_done_ms": summarize([s["turn_done_ms"] for s in reply["cold_backend"] if s["turn_done_ms"] is not None]),
            },
        },
        "diagnostics": {
            "cold_is_active_any": any(s["is_active"] for s in cold),
            "warm_inproc_is_active_any": any(s["is_active"] for s in warm["inproc"]),
            "cold_toplevel_focused_all": all(s["toplevel_focused"] for s in cold),
            "warm_inproc_toplevel_focused_all": all(s["toplevel_focused"] for s in warm["inproc"]),
            "warm_dbus_toplevel_focused_all": all(s["toplevel_focused"] for s in warm["dbus"]),
            "warm_cli_toplevel_focused_all": all(s["toplevel_focused"] for s in warm["cli_shortcut"]),
        },
        "raw": {
            "cold_startup": cold,
            "warm_focus": warm,
            "first_fake_reply": reply,
        },
    }
    if args.output:
        Path(args.output).write_text(json.dumps(report, indent=2))
    elif args.json:
        print(json.dumps(report, indent=2))
    else:
        print_report(report)
    return 0


def fmt_row(name, stats):
    if not stats or stats["n"] == 0:
        return f"  {name:<36} {'n/a':>6}"
    return (f"  {name:<36} n={stats['n']:<3} "
            f"min={stats['min']:7.2f}  p50={stats['p50']:7.2f}  "
            f"p95={stats['p95']:7.2f}  max={stats['max']:7.2f}  mean={stats['mean']:7.2f} ms")


def print_report(data):
    m = data["meta"]
    s = data["summary"]
    d = data["diagnostics"]
    dirty = " (dirty working tree)" if m.get("git_dirty") else ""
    print(f"Gnopilot Performance Baseline — git {m['git_head']}{dirty}")
    print(f"Environment: {m['mutter']} | GTK {m['gtk']} | Adw {m['adw']} | Python {m['python']} | {m['machine']} {m['kernel']}")
    print(f"Display: headless Wayland ({m['wayland_display']}) | Fake agent: {m['fake_agent']} (prompt={m['fake_prompt']!r})")
    print()
    print("1. Cold startup (fresh process -> mapped, painted, editor focused)")
    print(fmt_row("import_ms", s["cold_startup"]["import_ms"]))
    print(fmt_row("activate_ms (build + present)", s["cold_startup"]["activate_ms"]))
    print(fmt_row("first_paint_ms", s["cold_startup"]["first_paint_ms"]))
    print(fmt_row("focused_ms (ToplevelState.FOCUSED)", s["cold_startup"]["focused_ms"]))
    print()
    print("2. Warm activation to editor focus (hidden primary -> focused editor; target p95 < 250 ms)")
    print(fmt_row("in-process activate -> focused", s["warm_focus_inproc"]["focused_ms"]))
    print(fmt_row("  (in-process first_paint)", s["warm_focus_inproc"]["first_paint_ms"]))
    print(fmt_row("D-Bus Activate -> focused", s["warm_focus_dbus"]["focused_ms"]))
    print(fmt_row("  (D-Bus first_paint)", s["warm_focus_dbus"]["first_paint_ms"]))
    print(fmt_row("CLI launcher.py -> focused", s["warm_focus_cli_shortcut"]["focused_ms"]))
    print(fmt_row("  (CLI first_paint)", s["warm_focus_cli_shortcut"]["first_paint_ms"]))
    print()
    print("3. First fake reply (submit -> first chunk & turn complete; separate from startup/focus)")
    print(fmt_row("warm backend -> first_chunk", s["first_fake_reply_warm_backend"]["first_chunk_ms"]))
    print(fmt_row("warm backend -> turn_done", s["first_fake_reply_warm_backend"]["turn_done_ms"]))
    print(fmt_row("cold backend -> ready", s["first_fake_reply_cold_backend"]["ready_ms"]))
    print(fmt_row("cold backend -> first_chunk", s["first_fake_reply_cold_backend"]["first_chunk_ms"]))
    print(fmt_row("cold backend -> turn_done", s["first_fake_reply_cold_backend"]["turn_done_ms"]))
    print()
    print("Focus-signal note:")
    print(f"  Gdk.ToplevelState.FOCUSED + editor.is_focus() all passed: "
          f"cold={d['cold_toplevel_focused_all']}, warm_inproc={d['warm_inproc_toplevel_focused_all']}, "
          f"warm_dbus={d['warm_dbus_toplevel_focused_all']}, warm_cli={d['warm_cli_toplevel_focused_all']}")
    print(f"  GtkWindow.is_active() observed: cold={d['cold_is_active_any']}, warm={d['warm_inproc_is_active_any']} "
          f"(headless Mutter advertises wl_seat.capabilities(0) without wl_keyboard.enter; "
          f"real keyboard focus check belongs to phase 6)")


def main():
    parser = argparse.ArgumentParser(description="Isolated Gnopilot performance baseline")
    parser.add_argument("--cold", type=int, default=5, help="Cold startup runs (default: 5)")
    parser.add_argument("--warm", type=int, default=20, help="Warm in-process and D-Bus runs (default: 20)")
    parser.add_argument("--cli-warm", type=int, default=10, help="Warm CLI shortcut helper runs (default: 10)")
    parser.add_argument("--reply", type=int, default=10, help="First fake reply runs per backend state (default: 10)")
    parser.add_argument("--json", action="store_true", help="Emit JSON output")
    parser.add_argument("--verbose", action="store_true", help="Show Mutter/D-Bus stderr logs")
    parser.add_argument("--in-session", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--output", help=argparse.SUPPRESS)
    parser.add_argument("--worker", choices=("cold", "warm-server", "reply"), help=argparse.SUPPRESS)
    parser.add_argument("--t0", type=int, help=argparse.SUPPRESS)
    args = parser.parse_args()

    if args.worker == "cold":
        return worker_cold(args.t0)
    if args.worker == "warm-server":
        return worker_warm_server()
    if args.worker == "reply":
        return worker_reply(args.reply)
    if args.in_session:
        return run_in_session(args)
    return run_isolated_wrapper(args)


if __name__ == "__main__":
    sys.exit(main())
