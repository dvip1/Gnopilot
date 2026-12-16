"""Pip artwork and status for the launcher."""
from pathlib import Path

from gi.repository import Adw, GObject, Gtk

ICONS = Path(__file__).resolve().parent / "icons"
LABELS = {
    "idle": "Hermes is ready",
    "listening": "Listening",
    "caught": "Selection attached",
    "caught-img": "Screenshot attached",
    "working": "Hermes is working",
    "attention": "Hermes needs your approval",
    "done": "Answer ready",
    "oops": "Something went wrong",
    "asleep": "Hermes isn’t running",
}


class LauncherWindow(Adw.ApplicationWindow):
    pip_state = GObject.Property(type=str, default="idle")


def status(approval, failed, recording, busy, caught, done, offline):
    if approval:
        return "attention"
    if failed:
        return "oops"
    if recording:
        return "listening"
    if busy:
        return "working"
    if caught:
        return caught
    if done:
        return "done"
    return "asleep" if offline else "idle"


CSS = """
.pip .wing { transform-origin: 8px 10px; }
.pip.working .wing { transform: rotate(20deg); }
.pip.attention .wing { transform: rotate(66deg); }
.pip.attention .pebble { transform: translateY(-2px); }
.pip.caught .wing, .pip.caught-img .wing { transform: rotate(22deg); }
.pip.done .wing { transform: rotate(10deg); }
.pip.oops .wing { transform: rotate(-28deg); }
.pip.asleep .wing { transform: rotate(-12deg); }
.pip.oops .pebble, .pip.asleep .pebble { transform: translateY(1px); }
.pip.listening .wing { transform: rotate(38deg); }
@keyframes flutter {
    0%, 100% { transform: rotate(8deg); }
    50% { transform: rotate(32deg); }
}
@keyframes hop {
    0%, 100% { transform: translateY(-2px); }
    60% { transform: translateY(-5px); }
}
@keyframes nudge {
    0%, 80%, 100% { transform: none; }
    86% { transform: rotate(-12deg); }
    93% { transform: rotate(10deg); }
}
@keyframes catch-card {
    from { opacity: 0; transform: translateX(3px); }
    to { opacity: 1; transform: none; }
}
@keyframes droop {
    from { transform: rotate(20deg); }
    to { transform: rotate(-28deg); }
}
@keyframes check-in {
    from { opacity: 0; transform: scale(0.3); }
    to { opacity: 1; transform: none; }
}
.motion .pip.working .wing { animation: flutter 1600ms ease-in-out infinite; }
.motion .pip.attention .pebble { animation: hop 240ms ease-out; }
.motion .pip.attention .mark { transform-origin: 21px 8px; animation: nudge 4s ease-in-out infinite; }
.motion .pip.done .mark { transform-origin: 21px 4px; animation: check-in 200ms ease-out; }
.motion .pip.oops .wing { animation: droop 300ms ease-out; }
.motion .pip .card { animation: catch-card 180ms ease-out; }
.motion .pip.listening .wing { transition: transform 80ms linear; }
.motion .pip.listening.silent .mark { opacity: 0; }
""" + "".join(
    f".motion .pip.listening .wing.level-{i} {{ transform: rotate({i * 2}deg); }}\n"
    for i in range(21)
)


def layer(name, style):
    return Gtk.Image(icon_name="hermes-pip-" + name, pixel_size=24, css_classes=[style])


class Pip(Gtk.Overlay):
    def __init__(self, state):
        super().__init__(css_classes=["pip", state], halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER)
        self.update_property([Gtk.AccessibleProperty.LABEL], [LABELS[state]])
        self.set_tooltip_text(LABELS[state])
        self.wing = layer("wing", "wing")
        pebble = Gtk.Overlay(child=self.wing, css_classes=["pebble"])
        body = "caught" if state == "caught-img" else state
        pebble.add_overlay(layer(body + "-body", "body"))
        if state in ("working", "attention"):
            self.set_child(layer(state + "-base-symbolic", "base"))
            self.add_overlay(pebble)
        else:
            self.set_child(pebble)
        if state.startswith("caught"):
            self.add_overlay(layer(state + "-card", "card"))
        elif state not in ("idle", "working"):
            self.mark = layer(state + "-mark-symbolic", "mark")
            self.add_overlay(self.mark)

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
