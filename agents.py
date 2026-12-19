"""Agent descriptions and advertised capabilities. No GTK or subprocess side effects."""
from dataclasses import dataclass, field
import os
from pathlib import Path
import shutil


@dataclass(frozen=True)
class Driver:
    id: str
    name: str
    command: tuple[str, ...]
    login: tuple[str, ...] = ()
    install: tuple[str, ...] = ()
    install_hint: str = ""
    timeout: int = 60

    def resolve(self):
        if not self.command:
            return ()
        binary, *args = self.command
        path = shutil.which(binary) or shutil.which(binary, path=str(Path.home() / ".local/bin"))
        return (os.path.abspath(path), *args) if path else ()


DRIVERS = {
    "hermes": Driver("hermes", "Hermes", ("hermes", "acp"), ("--setup",),
                     install_hint="Install the Hermes CLI using its official instructions, then verify `hermes acp --check`."),
    "agy": Driver("agy", "Antigravity", ("agy", "acp"), ("--login",),
                  install_hint="Install the Antigravity CLI using its official instructions, then retry."),
    "fake": Driver("fake", "Test agent", (), timeout=5),  # explicit test command required
}


def driver_name(instance_id):
    driver = DRIVERS.get(instance_id)
    return driver.name if driver else str(instance_id)


def environment():
    # Keep the desktop bus and display available. Pass no provider credentials.
    keep = {"PATH", "HOME", "USER", "LOGNAME", "SHELL", "LANG", "LANGUAGE", "TERM",
            "DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY", "DBUS_SESSION_BUS_ADDRESS",
            "SSH_AUTH_SOCK", "TMPDIR", "TZ", "SSL_CERT_FILE", "SSL_CERT_DIR",
            "XDG_RUNTIME_DIR", "XDG_DATA_HOME", "XDG_DATA_DIRS", "XDG_CACHE_HOME",
            "XDG_STATE_HOME", "XDG_CONFIG_HOME", "XDG_CONFIG_DIRS", "XDG_CURRENT_DESKTOP"}
    return {k: v for k, v in os.environ.items() if k in keep or k.startswith("LC_")}


def records(items):
    return [i for i in items if isinstance(i, dict)] if isinstance(items, list) else []


def mapping(item):
    return item if isinstance(item, dict) else {}


@dataclass
class Status:
    installed: bool = False
    version: str = ""
    auth: str = "unknown"
    can_list: bool = False
    can_load: bool = False
    can_resume: bool = False
    image: bool = False
    audio: bool = False
    embedded: bool = False
    auth_methods: tuple = ()
    models: dict = field(default_factory=dict)
    commands: dict = field(default_factory=dict)
    model_config: str = ""
    model: str = ""

    def initialize(self, result):
        self.version = str(mapping(result.get("agentInfo")).get("version", ""))
        caps = mapping(result.get("agentCapabilities"))
        sessions = mapping(caps.get("sessionCapabilities"))
        self.can_list = isinstance(sessions.get("list"), dict)
        self.can_load = caps.get("loadSession") is True
        self.can_resume = isinstance(sessions.get("resume"), dict)
        prompt = mapping(caps.get("promptCapabilities"))
        self.image = prompt.get("image") is True
        self.audio = prompt.get("audio") is True
        self.embedded = prompt.get("embeddedContext") is True
        self.auth_methods = tuple(m for m in records(result.get("authMethods"))
                                  if isinstance(m.get("id"), str))

    def clear_session(self):
        self.commands.clear()
        self.models.clear()
        self.model = self.model_config = ""

    def configure(self, data):
        def choices(items, key):
            return {r[key]: str(r.get("name") or r[key]) for r in records(items)
                    if isinstance(r.get(key), str) and r[key]}

        if "availableCommands" in data:
            self.commands = choices(data["availableCommands"], "name")
        if "models" in data:
            legacy = mapping(data["models"])
            self.models = choices(legacy.get("availableModels"), "modelId")
            self.model = str(legacy.get("currentModelId") or "")
        for opt in records(data.get("configOptions")):
            if opt.get("category") == "model" and isinstance(opt.get("id"), str):
                self.model_config = opt["id"]
                self.model = str(opt.get("currentValue") or "")
                self.models = choices(opt.get("options"), "value")
