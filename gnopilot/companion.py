"""Pip artwork and status for the launcher."""
from pathlib import Path

from gi.repository import Adw, GLib, GObject, Gtk

ICONS = Path(__file__).resolve().parents[1] / "icons"
LABELS = {
    "idle": "Gnopilot is ready",
    "listening": "Listening",
    "caught": "Selection attached",
    "caught-img": "Screenshot attached",
    "working": "Working",
    "attention": "Needs your approval",
    "done": "Answer ready",
    "oops": "Something went wrong",
    "asleep": "Agent isn’t running",
}


class LauncherWindow(Adw.ApplicationWindow):
    pip_state = GObject.Property(type=str, default="idle")


def status(approval, failed, recording, busy, caught, done, offline):
    # What the user is doing right now always wins over leftovers from the last turn,
    # so dictating or attaching after an error shows Pip reacting, not still drooping.
    if recording:
        return "listening"
    if approval:
        return "attention"
    if busy:
        return "working"
    if caught:
        return caught
    if failed:
        return "oops"
    if done:
        return "done"
    return "asleep" if offline else "idle"


CSS = """
.pip-button { padding: 2px; }
.pip .wing { transform-origin: 33% 42%; }
.pip .mark { transform-origin: 66% 30%; }
.pip.working .wing { transform: rotate(20deg); }
.pip.attention .wing { transform: rotate(66deg); }
.pip.attention .pebble { transform: translateY(-2px); }
.pip.caught .wing, .pip.caught-img .wing { transform: rotate(22deg); }
.pip.done .wing { transform: rotate(10deg); }
.pip.oops .wing { transform: rotate(-28deg); }
.pip.asleep .wing { transform: rotate(-12deg); }
.pip.oops .pebble, .pip.asleep .pebble { transform: translateY(1px); }
.pip.listening .wing { transform: rotate(38deg); }
.pip.idle.perk .wing, .pip-button:hover .pip.idle .wing,
.pip-hero:hover .pip.idle .wing { transform: rotate(24deg); }
@keyframes breathe {
    0%, 100% { transform: none; }
    50% { transform: translateY(-1px) scale(1.02, 0.98); }
}
@keyframes wave {
    0%, 86%, 100% { transform: none; }
    89% { transform: rotate(30deg); }
    92% { transform: rotate(8deg); }
    95% { transform: rotate(26deg); }
}
@keyframes flutter {
    0%, 100% { transform: rotate(4deg); }
    50% { transform: rotate(36deg); }
}
@keyframes bob {
    0%, 100% { transform: none; }
    50% { transform: translateY(-1.5px); }
}
@keyframes hop {
    0% { transform: translateY(0) scale(1.08, 0.9); }
    45% { transform: translateY(-5px) scale(0.95, 1.06); }
    75% { transform: translateY(0) scale(1.06, 0.94); }
    100% { transform: none; }
}
@keyframes alarm-hop {
    0% { transform: translateY(0) scale(1.08, 0.9); }
    60% { transform: translateY(-6px); }
    100% { transform: translateY(-2px); }
}
@keyframes shake {
    0%, 100% { transform: translateY(1px); }
    20% { transform: translate(-2px, 1px) rotate(-4deg); }
    40% { transform: translate(2px, 1px) rotate(4deg); }
    60% { transform: translate(-1px, 1px) rotate(-2deg); }
    80% { transform: translate(1px, 1px); }
}
@keyframes nudge {
    0%, 80%, 100% { transform: none; }
    86% { transform: rotate(-14deg) scale(1.15); }
    93% { transform: rotate(12deg); }
}
@keyframes catch-card {
    0% { opacity: 0; transform: translate(5px, -3px) rotate(14deg); }
    70% { opacity: 1; transform: rotate(-4deg); }
    100% { transform: none; }
}
@keyframes droop {
    from { transform: rotate(20deg); }
    to { transform: rotate(-28deg); }
}
@keyframes check-in {
    0% { opacity: 0; transform: scale(0.3) rotate(-30deg); }
    70% { opacity: 1; transform: scale(1.25); }
    100% { transform: none; }
}
@keyframes ear-pop {
    0% { transform: scale(0.85); }
    60% { transform: scale(1.08); }
    100% { transform: none; }
}
.motion .pip .wing { transition: transform 180ms ease-out; }
.motion .pip.idle .pebble { animation: breathe 3200ms ease-in-out infinite; }
.motion .pip.idle .wing { animation: wave 7s ease-in-out 1500ms infinite; }
.motion .pip.idle.perk .pebble { animation: hop 320ms ease-out; }
.motion .pip.idle.perk .wing, .motion .pip-button:hover .pip.idle .wing,
.motion .pip-hero:hover .pip.idle .wing { animation: none; }
.motion .pip.working .wing { animation: flutter 700ms ease-in-out infinite; }
.motion .pip.working .pebble { animation: bob 700ms ease-in-out infinite; }
.motion .pip.attention .pebble { animation: alarm-hop 280ms ease-out; }
.motion .pip.attention .mark { animation: nudge 2600ms ease-in-out infinite; }
.motion .pip.caught .pebble, .motion .pip.caught-img .pebble,
.motion .pip.done .pebble { animation: hop 360ms ease-out; }
.motion .pip.done .mark { animation: check-in 320ms ease-out; }
.motion .pip.oops .wing { animation: droop 300ms ease-out; }
.motion .pip.oops .pebble { animation: shake 420ms ease-out; }
.motion .pip.asleep .pebble { animation: breathe 5s ease-in-out infinite; }
.motion .pip .card { animation: catch-card 260ms ease-out; }
.motion .pip.listening .pebble { animation: ear-pop 240ms ease-out; }
.motion .pip.listening .wing { transition: transform 80ms linear; }
.motion .pip.listening.silent .mark { opacity: 0; }
""" + "".join(
    f".motion .pip.listening .wing.level-{i} {{ transform: rotate({i * 2}deg); }}\n"
    for i in range(21)
)


def layer(name, style, size):
    return Gtk.Image(icon_name="hermes-pip-" + name, pixel_size=size, css_classes=[style])


class Pip(Gtk.Overlay):
    def __init__(self, state, size=24):
        super().__init__(css_classes=["pip", state], halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER)
        self.update_property([Gtk.AccessibleProperty.LABEL], [LABELS[state]])
        self.set_tooltip_text(LABELS[state])
        self.perk_timer = None
        # Pip is replaced on every state change; never leave a timer behind on a dead widget.
        self.connect("unmap", lambda *_: self.settle())
        self.wing = layer("wing", "wing", size)
        pebble = Gtk.Overlay(child=self.wing, css_classes=["pebble"])
        body = "caught" if state == "caught-img" else state
        pebble.add_overlay(layer(body + "-body", "body", size))
        if state in ("working", "attention"):
            self.set_child(layer(state + "-base-symbolic", "base", size))
            self.add_overlay(pebble)
        else:
            self.set_child(pebble)
        if state.startswith("caught"):
            self.add_overlay(layer(state + "-card", "card", size))
        elif state not in ("idle", "working"):
            self.mark = layer(state + "-mark-symbolic", "mark", size)
            self.add_overlay(self.mark)

    def perk(self):
        """Lift the wing and hop while the user types; settle after a short pause."""
        if self.perk_timer:
            GLib.source_remove(self.perk_timer)
        self.add_css_class("perk")
        self.perk_timer = GLib.timeout_add(650, self.settled)

    def settled(self):
        self.perk_timer = None
        return self.settle()

    def settle(self):
        if self.perk_timer:
            GLib.source_remove(self.perk_timer)
        self.perk_timer = None
        self.remove_css_class("perk")
        return False

    def level(self, value):
        if not self.has_css_class("listening"):
            return
        self.wing.set_css_classes(["wing", f"level-{round(value * 20)}"])
        if value < .08:
            self.add_css_class("silent")
        else:
            self.remove_css_class("silent")
        arcs = "low" if value < .4 else "mark"
        self.mark.set_from_icon_name(f"hermes-pip-listening-{arcs}-symbolic")
