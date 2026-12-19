import Clutter from 'gi://Clutter';
import GLib from 'gi://GLib';
import Gio from 'gi://Gio';
import Meta from 'gi://Meta';
import St from 'gi://St';
import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import * as DND from 'resource:///org/gnome/shell/ui/dnd.js';
import * as PanelMenu from 'resource:///org/gnome/shell/ui/panelMenu.js';

const APP = 'io.github.Gnopilot';
const XML = `<node><interface name="io.github.Gnopilot.Bridge">
<method name="Context"><arg type="s" direction="out"/><arg type="s" direction="out"/></method>
<method name="Pin"><arg type="b" direction="in"/></method>
<method name="Paste"><arg type="s" direction="in"/><arg type="s" direction="in"/>
<arg type="b" direction="out"/></method>
</interface></node>`;

export default class GnopilotBridge extends Extension {
    enable() {
        this._watch = Gio.bus_watch_name(Gio.BusType.SESSION, APP, Gio.BusNameWatcherFlags.NONE,
            (_c, _name, owner) => this._owner = owner, () => this._owner = null);
        this._service = Gio.DBusExportedObject.wrapJSObject(XML, this);
        this._service.export(Gio.DBus.session, '/io/github/Gnopilot/Bridge');
        this._created = global.display.connect('window-created', (_display, win) => {
            if (win?.get_gtk_application_id() !== APP || win.get_transient_for())
                return;
            const actor = win.get_compositor_private();
            if (!actor)
                return;
            this._disconnectFirstFrame();
            const id = actor.connect('first-frame', () => {
                this._disconnectFirstFrame();
                if (this._valid(win) && !win.allows_resize()) {
                    this._center(win, true);
                    this._scheduleCenter(win);
                }
            });
            this._firstFrameActor = actor;
            this._firstFrame = id;
        });
        this._map = global.window_manager.connect('map', (_manager, actor) => {
            const win = actor.meta_window;
            if (win?.get_gtk_application_id() !== APP || win.get_transient_for())
                return;
            if (this._window !== win) {
                this._untrack();
                this._window = win;
                this._resize = win.connect('size-changed', () => this._center(win));
                this._closed = win.connect('unmanaged', () => this._untrack());
                this._appCentered = false;
            }
            this._bottom = null;
            this._center(win, true);
            this._scheduleCenter(win);
        });
        this._focus = global.display.connect('notify::focus-window', () => this._track());
        this._track();
        this._addIndicator();
    }

    _addIndicator() {
        const button = new PanelMenu.Button(0, 'Open Gnopilot', true);
        this._button = button;
        button.add_child(new St.Icon({
            gicon: new Gio.FileIcon({file: this.dir.get_child('pip-symbolic.svg')}),
            style_class: 'system-status-icon',
        }));
        const click = new Clutter.ClickGesture();
        click.connect('recognize', () => this._show());
        button.add_action(click);
        const keys = new Clutter.KeyController();
        keys.connect('key-press', () => {
            const [, key] = keys.get_key();
            if (![Clutter.KEY_Return, Clutter.KEY_KP_Enter, Clutter.KEY_space].includes(key))
                return Clutter.EVENT_PROPAGATE;
            this._show();
            return Clutter.EVENT_STOP;
        });
        button.add_action(keys);
        Main.panel.addToStatusArea(this.uuid, button);

        // Shell reports external drag motion. GTK receives the files on release.
        this._monitor = {dragMotion: ({source, targetActor}) => {
            if (source === Main.xdndHandler) {
                if (targetActor && (targetActor === button || button.contains(targetActor)))
                    this._hover();
                else
                    this._cancelHover();
            }
            return DND.DragMotionResult.CONTINUE;
        }};
        DND.addDragMonitor(this._monitor);
        this._dragEnd = Main.xdndHandler.connect('drag-end', () => {
            this._cancelHover();
            this._revealed = false;
        });
    }

    _hover() {
        if (this._hoverTimer || this._revealed)
            return;
        this._button.add_style_pseudo_class('active');
        this._hoverTimer = GLib.timeout_add(GLib.PRIORITY_DEFAULT, 350, () => {
            this._hoverTimer = 0;
            this._revealed = true;
            this._show();
            return GLib.SOURCE_REMOVE;
        });
    }

    _cancelHover() {
        if (!this._hoverTimer)
            return;
        GLib.Source.remove(this._hoverTimer);
        this._hoverTimer = 0;
        this._button.remove_style_pseudo_class('active');
    }

    _show() {
        if (Main.sessionMode.isLocked)
            return;
        Main.overview.hide();
        if (this._valid(this._window)) {
            Main.activateWindow(this._window);
            return;
        }
        const script = GLib.build_filenamev([GLib.get_user_data_dir(), 'gnopilot', 'launcher.py']);
        try {
            Gio.Subprocess.new(['/usr/bin/python3', script, '--show'], Gio.SubprocessFlags.NONE);
        } catch (error) {
            Main.notifyError('Could not open Gnopilot', error.message);
        }
    }

    _disconnectFirstFrame() {
        if (this._firstFrame && this._firstFrameActor) {
            try {
                this._firstFrameActor.disconnect(this._firstFrame);
            } catch (_error) {
                // Actor already disposed
            }
        }
        this._firstFrame = 0;
        this._firstFrameActor = null;
    }

    _cancelCenterTimers() {
        if (this._centerIdle) {
            GLib.Source.remove(this._centerIdle);
            this._centerIdle = 0;
        }
        if (this._centerTimer) {
            GLib.Source.remove(this._centerTimer);
            this._centerTimer = 0;
        }
    }

    _scheduleCenter(win) {
        this._cancelCenterTimers();
        this._centerIdle = GLib.idle_add(GLib.PRIORITY_DEFAULT_IDLE, () => {
            this._centerIdle = 0;
            if (this._window === win && this._valid(win) && !win.allows_resize())
                this._center(win, true);
            return GLib.SOURCE_REMOVE;
        });
        this._centerTimer = GLib.timeout_add(GLib.PRIORITY_DEFAULT, 40, () => {
            this._centerTimer = 0;
            if (this._window === win && this._valid(win) && !win.allows_resize())
                this._center(win, true);
            return GLib.SOURCE_REMOVE;
        });
    }

    _untrack() {
        this._cancelCenterTimers();
        if (this._window) {
            // Raising the app window from a shortcut remaps it as a new window. Remember where
            // the user put it so it comes back there instead of jumping to the centre.
            const win = this._window;
            const maximized = win.is_maximized?.() ?? win.get_maximized?.();
            this._appFrame = win.allows_resize() && !maximized ? win.get_frame_rect() : null;
            this._window.disconnect(this._resize);
            this._window.disconnect(this._closed);
            this._window = null;
        }
    }

    _targetMonitor(win, initial) {
        if (initial) {
            if (this._valid(this._previous))
                return this._previous.get_monitor();
            return global.display.get_current_monitor();
        }
        return win.get_monitor();
    }

    _center(win, initial = false) {
        if (win.is_fullscreen())
            return;
        // The expanded app window is a normal resizable window: center it once when it grows,
        // then leave moving, resizing and tiling to the user. The compact launcher has no drag
        // handle and always stays centered on the focused monitor.
        const app = win.allows_resize();
        if (app && (win.is_above() || this._appCentered || (win.is_maximized?.() ?? win.get_maximized?.())))
            return;
        if (!app && this._appCentered)
            this._bottom = null;
        const saved = app ? this._appFrame : null;
        this._appCentered = app;
        this._appFrame = null;
        const monitor = app ? win.get_monitor() : this._targetMonitor(win, initial);
        const area = Main.layoutManager.getWorkAreaForMonitor(monitor) ?? win.get_work_area_for_monitor(monitor);
        const frame = win.get_frame_rect();
        if (frame.width <= 0 || frame.height <= 0)
            return;
        if (saved && saved.width === frame.width) {
            const x = Math.min(Math.max(area.x, saved.x), Math.max(area.x, area.x + area.width - frame.width));
            const y = Math.min(Math.max(area.y, saved.y), Math.max(area.y, area.y + area.height - frame.height));
            win.move_frame(true, x, y);
            return;
        }
        // Grow search results above the editor. Keep the original anchor when
        // a tall list hits the top edge and a shorter query brings it back.
        const centered = area.y + Math.max(0, Math.round((area.height - frame.height) / 2));
        if (initial || this._bottom == null || win.get_title() !== 'Quick actions — Gnopilot')
            this._bottom = centered + frame.height;
        const bottom = Math.min(area.y + area.height, this._bottom);
        win.move_frame(true, area.x + Math.max(0, Math.round((area.width - frame.width) / 2)),
            Math.max(area.y, bottom - frame.height));
    }

    _track() {
        const win = global.display.get_focus_window();
        if (!win || win.get_gtk_application_id() === APP)
            return;
        if (win.get_window_type() === Meta.WindowType.NORMAL) {
            if (this._previous !== win)
                this._grant = null;
            this._previous = win;
        } else {
            this._previous = null;
            this._grant = null;
        }
    }

    _launcher(invocation) {
        const win = global.display.get_focus_window();
        if (!Main.sessionMode.isLocked && win?.get_gtk_application_id() === APP &&
            this._owner === invocation.get_sender() && win.get_gtk_unique_bus_name() === invocation.get_sender())
            return win;
        invocation.return_dbus_error('org.freedesktop.DBus.Error.AccessDenied',
            'The launcher must be focused');
        return null;
    }

    _valid(win) {
        return win && global.get_window_actors().some(a => a.meta_window === win);
    }

    _pasteBlocked(win) {
        return /terminal|ptyxis|console|kgx|konsole|kitty|alacritty|wezterm|ghostty|xterm|tilix|terminator|urxvt|foot|warp|tabby|password|1password|keepass|bitwarden|vaultwarden|enpass|authy|world\.secrets/i.test(
            [win.get_wm_class(), win.get_gtk_application_id()].join(' '));
    }

    ContextAsync(_args, invocation) {
        if (!this._launcher(invocation))
            return;
        const win = this._previous;
        this._grant = null;
        if (!this._valid(win)) {
            invocation.return_value(new GLib.Variant('(ss)', ['', '']));
            return;
        }
        // Preserve title capture while declining to grant synthetic paste.
        const token = this._pasteBlocked(win) ? 'blocked' : GLib.uuid_string_random();
        if (token !== 'blocked')
            this._grant = {win, token, expiry: GLib.get_monotonic_time() + 30000000};
        invocation.return_value(new GLib.Variant('(ss)', [token,
            [win.get_wm_class(), win.get_title()].filter(Boolean).join(' — ')]));
    }

    PinAsync([enabled], invocation) {
        const win = this._launcher(invocation);
        if (!win)
            return;
        if (enabled)
            win.make_above();
        else
            win.unmake_above();
        this._pinned = enabled ? win : null;
        invocation.return_value(null);
    }

    PasteAsync([token, digest], invocation) {
        const launcher = this._launcher(invocation);
        if (!launcher)
            return;
        const grant = this._grant;
        this._grant = null;
        const done = ok => invocation.return_value(new GLib.Variant('(b)', [ok]));
        if (grant?.token !== token || !this._valid(grant.win) ||
            grant.expiry < GLib.get_monotonic_time() || this._pasteTimer) {
            done(false);
            return;
        }
        const target = grant.win;
        // Never send synthetic input to a terminal or a password manager.
        if (this._pasteBlocked(target)) {
            done(false);
            return;
        }
        target.activate(global.get_current_time());
        const deadline = GLib.get_monotonic_time() + 1500000;
        this._pasteDone = done;
        this._pasteTimer = GLib.timeout_add(GLib.PRIORITY_DEFAULT, 45, () => {
            const focused = global.display.get_focus_window();
            if (focused === launcher && GLib.get_monotonic_time() < deadline)
                return GLib.SOURCE_CONTINUE;
            this._pasteTimer = 0;
            this._pasteDone = null;
            if (focused !== target || Main.sessionMode.isLocked) {
                done(false);
                return GLib.SOURCE_REMOVE;
            }
            St.Clipboard.get_default().get_text(St.ClipboardType.CLIPBOARD, (_cb, text) => {
                const held = global.get_pointer()[2] & (Clutter.ModifierType.SHIFT_MASK |
                    Clutter.ModifierType.CONTROL_MASK | Clutter.ModifierType.MOD1_MASK |
                    Clutter.ModifierType.SUPER_MASK);
                if (held || !this._service || !text || GLib.get_monotonic_time() > deadline ||
                    Main.sessionMode.isLocked || Main.overview.visible || Main.modalCount > 0 ||
                    global.display.get_focus_window() !== target || this._pasteBlocked(target) ||
                    GLib.compute_checksum_for_string(GLib.ChecksumType.SHA256, text, -1) !== digest) {
                    done(false);
                    return;
                }
                this._keyboard ??= global.stage.context.get_backend().get_default_seat()
                    .create_virtual_device(Clutter.InputDeviceType.KEYBOARD_DEVICE);
                const key = (sym, state) => this._keyboard.notify_keyval(GLib.get_monotonic_time(), sym, state);
                key(Clutter.KEY_Control_L, Clutter.KeyState.PRESSED);
                key(Clutter.KEY_v, Clutter.KeyState.PRESSED);
                key(Clutter.KEY_v, Clutter.KeyState.RELEASED);
                key(Clutter.KEY_Control_L, Clutter.KeyState.RELEASED);
                done(true);
            });
            return GLib.SOURCE_REMOVE;
        });
    }

    disable() {
        DND.removeDragMonitor(this._monitor);
        Main.xdndHandler.disconnect(this._dragEnd);
        this._cancelHover();
        this._button.destroy();
        this._button = this._monitor = null;
        this._revealed = false;
        this._disconnectFirstFrame();
        this._untrack();
        global.display.disconnect(this._created);
        global.window_manager.disconnect(this._map);
        Gio.bus_unwatch_name(this._watch);
        global.display.disconnect(this._focus);
        if (this._pasteTimer)
            GLib.Source.remove(this._pasteTimer);
        this._pasteTimer = 0;
        if (this._pasteDone) {
            this._pasteDone(false);
            this._pasteDone = null;
        }
        if (this._valid(this._pinned))
            this._pinned.unmake_above();
        this._keyboard?.run_dispose();
        this._service.unexport();
        this._service = this._keyboard = this._previous = this._pinned = this._grant = null;
    }
}
