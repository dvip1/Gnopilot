"""Agent descriptions and advertised capabilities. No GTK or subprocess side effects."""
from dataclasses import dataclass, field
import os
from pathlib import Path
import re
import shutil
import sys

from .const import AGENT_TIMEOUT, ENV_ALLOWLIST


@dataclass(frozen=True)
class Driver:
    id: str
    name: str
    command: tuple[str, ...]
    login: tuple[str, ...] = ()
    install: tuple[str, ...] = ()
    install_hint: str = ""
    timeout: int = AGENT_TIMEOUT
    icon: str = "gnopilot-agent-generic"
    native: bool = False

    def resolve_cli(self):
        if not self.command:
            return ()
        binary, *args = self.command
        if self.native:
            binary = os.path.expanduser(os.environ.get(f"GNOPILOT_{self.id.upper()}_PATH") or binary)
        path = shutil.which(binary) or shutil.which(binary, path=str(Path.home() / ".local/bin"))
        return (os.path.abspath(path), *args) if path else ()

    def resolve(self):
        cli = self.resolve_cli()
        if not cli or not self.native:
            return cli
        root = str(Path(__file__).resolve().parents[1])
        bootstrap = ("import sys; sys.path.insert(0, sys.argv[1]); "
                     "from gnopilot.native_agent import main; main(*sys.argv[2:])")
        return (sys.executable, "-I", "-c", bootstrap, root, self.id, cli[0])

    def environment(self):
        env = environment()
        config = {"codex": "CODEX_HOME", "claude": "CLAUDE_CONFIG_DIR"}.get(self.id)
        if self.native and config and os.environ.get(config):
            env[config] = os.path.abspath(os.path.expanduser(os.environ[config]))
        return env


DRIVERS = {
    "hermes": Driver("hermes", "Hermes", ("hermes", "acp"), ("--setup",), icon="gnopilot-agent-hermes",
                     install_hint="Install the Hermes CLI using its official instructions, then verify `hermes acp --check`."),
    "agy": Driver("agy", "Antigravity", ("agy", "acp"), ("--login",), icon="gnopilot-agent-antigravity",
                  install_hint="Install the Antigravity CLI using its official instructions, then retry."),
    "codex": Driver("codex", "Codex", ("codex",), ("login",), native=True, icon="gnopilot-agent-codex-symbolic",
                    install_hint="Install the official Codex CLI, then run codex login."),
    "claude": Driver("claude", "Claude Code", ("claude",), ("auth", "login"), native=True, icon="gnopilot-agent-claude",
                     install_hint="Install the official Claude Code CLI, then run claude auth login."),
    "fake": Driver("fake", "Test agent", (), timeout=5),  # explicit test command required
}


PROVIDER_PREFIX = "api:"
# API providers are told apart by the protocol they speak, not by brand.
PROVIDER_ICONS = {"anthropic": "gnopilot-agent-messages-api", "openai": "gnopilot-agent-chat-api"}


def register_providers(providers):
    """Offer each configured API provider as an agent, replacing earlier registrations."""
    from . import api_agent  # Imported here: the doctor reads DRIVERS without GObject.
    for ident in [i for i in DRIVERS if i.startswith(PROVIDER_PREFIX)]:
        del DRIVERS[ident]
    for ident, provider in providers.items():
        DRIVERS[PROVIDER_PREFIX + ident] = Driver(PROVIDER_PREFIX + ident, provider.name,
                                                  api_agent.command(ident),
                                                  icon=PROVIDER_ICONS.get(provider.kind, Driver.icon))


def driver_name(instance_id):
    driver = DRIVERS.get(instance_id)
    return driver.name if driver else str(instance_id)


def driver_icon(instance_id):
    """A small colour icon for the agent, shown beside its chats and in the composer."""
    driver = DRIVERS.get(instance_id)
    return driver.icon if driver else Driver.icon


def environment():
    # Keep the desktop bus and display available. Pass no provider credentials.
    return {k: v for k, v in os.environ.items() if k in ENV_ALLOWLIST or k.startswith("LC_")}


def records(items):
    return [i for i in items if isinstance(i, dict)] if isinstance(items, list) else []


def mapping(item):
    return item if isinstance(item, dict) else {}


def auth_method_kind(method):
    mtype = method.get("type")
    if mtype in ("terminal", "env_var", "agent"):
        return mtype
    if method.get("id") in ("gemini-api-key", "agent-platform"):
        return "env_var"
    return "agent"


def _parse_version(text):
    m = re.match(r"^(?:v|agy_acp_server_)?(\d+)\.(\d+)\.(\d+)", str(text or "").strip())
    return tuple(int(g) for g in m.groups()) if m else None


def _flatten_options(items):
    out = {}
    for entry in records(items):
        if isinstance(entry.get("value"), str) and entry["value"]:
            out[entry["value"]] = str(entry.get("name") or entry["value"])
        elif isinstance(entry.get("options"), list):
            out.update(_flatten_options(entry["options"]))
    return out


@dataclass
class Status:
    installed: bool = False
    version: str = ""
    auth: str = "unknown"
    can_list: bool = False
    can_load: bool = False
    can_resume: bool = False
    can_close: bool = False
    can_logout: bool = False
    can_catalog: bool = False
    subagents: bool = False
    antigravity: bool = False
    system_prompt_append: bool = False
    eager_mcp: bool = False
    image: bool = False
    audio: bool = False
    embedded: bool = False
    auth_methods: tuple = ()
    models: dict = field(default_factory=dict)
    commands: dict = field(default_factory=dict)
    config_options: dict = field(default_factory=dict)
    model_config: str = ""
    model: str = ""

    @property
    def thought_level(self):
        return self.config_options.get("thought_level", {}).get("current", "")

    @property
    def thought_levels(self):
        return self.config_options.get("thought_level", {}).get("options", {})

    @property
    def mode(self):
        return self.config_options.get("mode", {}).get("current", "")

    @property
    def modes(self):
        return self.config_options.get("mode", {}).get("options", {})

    def initialize(self, result):
        self.version = str(mapping(result.get("agentInfo")).get("version", ""))
        caps = mapping(result.get("agentCapabilities"))
        sessions = mapping(caps.get("sessionCapabilities") or caps.get("session_capabilities"))
        self.can_list = isinstance(sessions.get("list"), dict)
        self.can_load = (caps.get("loadSession") is True or caps.get("load_session") is True)
        self.can_resume = isinstance(sessions.get("resume"), dict)
        self.can_close = isinstance(sessions.get("close"), dict)
        self.can_logout = isinstance(mapping(caps.get("auth")).get("logout"), dict)
        agy_meta = mapping(mapping(caps.get("_meta")).get("antigravity"))
        self.antigravity = bool(agy_meta) and not mapping(mapping(caps.get("_meta")).get("gnopilot"))
        native_meta = mapping(mapping(caps.get("_meta")).get("gnopilot"))
        self.can_catalog = native_meta.get("catalog") is True
        self.subagents = native_meta.get("subagents") is True or self.antigravity
        if native_meta.get("auth") in ("authenticated", "unauthenticated", "unknown"):
            self.auth = native_meta["auth"]
        self.system_prompt_append = mapping(agy_meta.get("systemPrompt")).get("append") is True
        parsed = _parse_version(self.version)
        self.eager_mcp = bool(self.antigravity and parsed and parsed >= (1, 5, 26))
        prompt = mapping(caps.get("promptCapabilities"))
        self.image = prompt.get("image") is True
        self.audio = prompt.get("audio") is True
        self.embedded = prompt.get("embeddedContext") is True
        self.auth_methods = tuple(m for m in records(result.get("authMethods"))
                                  if isinstance(m.get("id"), str))

    def clear_session(self):
        self.commands.clear()
        self.models.clear()
        self.config_options.clear()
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
        if "modes" in data:
            legacy_modes = mapping(data["modes"])
            opts = choices(legacy_modes.get("availableModes"), "id")
            if opts and "mode" not in self.config_options:
                self.config_options["mode"] = {
                    "id": "mode", "name": "Mode", "category": "mode",
                    "current": str(legacy_modes.get("currentModeId") or ""),
                    "options": opts,
                }
        if "currentModeId" in data and isinstance(data.get("currentModeId"), str):
            if "mode" in self.config_options:
                self.config_options["mode"]["current"] = data["currentModeId"]
        if "configOptions" in data:
            # Replace select config options from the authoritative snapshot.
            fresh = {}
            found_model = False
            for opt in records(data.get("configOptions")):
                opt_id = opt.get("id")
                if not isinstance(opt_id, str) or not opt_id:
                    continue
                if opt.get("type", "select") != "select":
                    continue
                category = str(opt.get("category") or opt_id)
                opts = _flatten_options(opt.get("options"))
                current = str(opt.get("currentValue") or "")
                # Antigravity orchestrator models may advertise effort choices without an active
                # value; sending these unsupported choices fails model switching.
                if self.antigravity and category == "thought_level" and current not in opts:
                    self.config_options.pop("thought_level", None)
                    continue
                fresh[category] = {
                    "id": opt_id, "name": str(opt.get("name") or opt_id),
                    "category": category, "current": current, "options": opts,
                }
                if category == "model":
                    found_model = True
                    self.model_config = opt_id
                    self.model = current
                    self.models = opts
            if fresh:
                if "mode" not in fresh and "mode" in self.config_options:
                    fresh["mode"] = self.config_options["mode"]
                if not found_model:
                    self.model_config = ""
                self.config_options = fresh
