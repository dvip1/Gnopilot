"""Stand-in desktops for the setup tests and trials/setup_screens.py. Nothing is bound or enabled."""
import os
from unittest.mock import Mock, patch

from gnopilot import desktops


class Fake(desktops.Direct):
    """A desktop whose shortcuts live in memory. taken and own map a key to what uses it."""

    def __init__(self, ident="gnome", keys=None, taken=None, own=None, slow=False, refuse=""):
        super().__init__(ident)
        self.keys, self.taken, self.own = dict(keys or {}), taken or {}, own or {}
        self.slow, self.refuse, self.calls = slow, refuse, []

    def bindings(self):
        return dict(self.keys)

    def conflicts(self, accel):
        return ([desktops.Conflict(name) for key, name in self.taken.items() if desktops.same(key, accel)]
                + [desktops.Conflict(name, False) for key, name in self.own.items() if desktops.same(key, accel)])

    def bind(self, accel, command, keep=None):
        self.calls.append(("bind", accel))
        used = [name for name in self.conflicts(accel) if name.blocking]
        if self.refuse or used:
            return desktops.Result(False, self.keys.get("toggle", ""),
                                   self.refuse or desktops.CONFLICT_WARNING.format(used[0]))
        self.keys = {"toggle": accel}
        return desktops.Result(True, accel)

    def unbind(self):
        self.calls.append(("unbind",))
        if self.refuse:
            return desktops.Result(False, self.keys.get("toggle", ""), self.refuse)
        self.keys = {}
        return desktops.Result(True)


GNOME = {"<Alt>space": "Window Menu", "<Super>space": "Switch Input Source"}
KRUNNER = {"<Alt>space": "KRunner"}


def desktop(ident, fake=None, extension="not-applicable", running=False):
    """Pretend to run on ident. Without fake, its real backend answers."""
    patches = [patch.dict(os.environ, GNOPILOT_DESKTOP=ident),
               patch.object(desktops, "extension_state", lambda: (extension, running)),
               patch.object(desktops, "extension_metadata", lambda: {"shell-version": ["51"]}),
               patch.object(desktops, "extension_enabled", lambda: extension == "enabled"),
               patch.object(desktops, "set_extension", Mock())]
    if fake is not None:
        patches.append(patch.object(desktops, "backend", lambda *_: fake))

    class Together:
        def __enter__(self):
            for item in patches:
                item.start()

        def __exit__(self, *_):
            for item in reversed(patches):
                item.stop()
    return Together()
